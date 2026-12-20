# SPDX-License-Identifier: 0BSD
"""One authenticated connection. Store credentials locally only after key confirmation."""

from dataclasses import replace
from hashlib import sha256
import hmac
import json
import os
from pathlib import Path
import tempfile

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from .wire import AUTH, RESPONSE, Message, fields, parse


def point(key):
    return key.public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)[1:]


def public(raw):
    if not isinstance(raw, bytes) or len(raw) != 64:
        raise ValueError("Bad point size")
    return ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), b"\x04" + raw)


def seal(key, body):
    nonce = os.urandom(12)
    encrypted = AESGCM(key).encrypt(nonce, body, None)
    return len(nonce).to_bytes(4, "big") + nonce + len(encrypted).to_bytes(4, "big") + encrypted


def unseal(key, body):
    """Only return data if every segment authenticates."""
    if not body:
        raise ValueError("Missing protected payload")
    cipher = AESGCM(key)
    offset = 0
    result = bytearray()
    while offset < len(body):
        if len(body) - offset < 36 or int.from_bytes(body[offset : offset + 4], "big") != 12:
            raise ValueError("Bad AES-GCM envelope")
        nonce = body[offset + 4 : offset + 16]
        length = int.from_bytes(body[offset + 16 : offset + 20], "big")
        offset += 20
        if length < 16 or offset + length > len(body):
            raise ValueError("Bad AES-GCM record size")
        result.extend(cipher.decrypt(nonce, body[offset : offset + length], None))
        offset += length
    return bytes(result)


def protect(key, message):
    return replace(message, body=seal(key, message.body)).pack()


def open_message(key, message):
    return replace(message, body=unseal(key, message.body))


def save(path, contents):
    f = tempfile.NamedTemporaryFile(dir=path.parent, delete=False)
    tmp = Path(f.name)
    try:
        with f:
            f.write(contents)
            f.flush()
            os.fsync(f.fileno())
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


class Pairing:
    """Limit state to one transport and one pending proof. The PIN comes from the local display."""

    def __init__(self, directory, pin):
        self.directory = Path(directory)
        self.directory.mkdir(mode=0o700, exist_ok=True, parents=True)
        self.pin = pin.encode("ascii")
        self.session_key = None
        self.confirmed = False
        self.pending = None
        self.started = False

    def handle(self, message):
        if self.confirmed or message.channel != AUTH:
            raise ValueError("Unexpected AUTH state")
        data = parse(message.body)
        if message.method == 3 and self.session_key is not None:
            confirmation = unseal(self.session_key, data[1])
            if not 0 < len(confirmation) <= 4096:
                raise ValueError("Bad confirmation")
            # Never use the payload as a dial-back address. The accepted TCP peer owns this session.
            if self.pending:
                path, peers = self.pending
                save(path, json.dumps(peers, sort_keys=True).encode("ascii"))
                self.pending = None
            self.confirmed = True
            self.pin = b""
            return None
        if message.method != 1 or self.started:
            raise ValueError("Expected pairing request")
        self.started = True
        peer_id, nonce, ephemeral, signature = (data[k] for k in (7, 6, 4, 5))
        if not all(isinstance(item, bytes) for item in (peer_id, nonce, ephemeral, signature)):
            raise ValueError("Invalid AUTH fields")
        if not 0 < len(peer_id) <= 512 or len(nonce) != 32 or len(ephemeral) != 64:
            raise ValueError("Invalid AUTH sizes")
        name = sha256(peer_id).hexdigest()
        peer_file = self.directory / "peers.json"
        peers = json.loads(peer_file.read_text("ascii")) if peer_file.exists() else {}
        signing_file = self.directory / "receiver.pem"
        first = bool(data.get(2) or data.get(3))
        if first:
            peer = data[2]
            if not self.pin.isdigit() or len(self.pin) != 6 or not isinstance(peer, bytes) or len(peer) != 64:
                raise ValueError("Initial pairing requires the displayed PIN")
            proof = hmac.digest(sha256(nonce + self.pin).digest(), peer, "sha256")
            if not hmac.compare_digest(proof, data[3]):
                raise ValueError("PIN proof failed")
        elif name in peers and signing_file.exists():
            peer = bytes.fromhex(peers[name])
        else:
            # Unknown quick-pair identity. Ask the phone to initiate a full handshake.
            self.started = False
            return Message(AUTH, 2, message.seq, fields({1: 1, 7: 1}), RESPONSE).pack()

        public(peer).verify(signature, ephemeral + nonce, ec.ECDSA(hashes.SHA256()))
        local = ec.generate_private_key(ec.SECP256R1())
        shared = local.exchange(ec.ECDH(), public(ephemeral))
        if signing_file.exists():
            signing = serialization.load_pem_private_key(signing_file.read_bytes(), password=None)
            if not isinstance(signing, ec.EllipticCurvePrivateKey) or not isinstance(
                signing.curve, ec.SECP256R1
            ):
                raise ValueError("Invalid receiver identity")
        else:
            signing = ec.generate_private_key(ec.SECP256R1())
            save(
                signing_file,
                signing.private_bytes(
                    serialization.Encoding.PEM,
                    serialization.PrivateFormat.PKCS8,
                    serialization.NoEncryption(),
                ),
            )
            peers = {}

        challenge = os.urandom(32)
        outgoing = {1: 1}
        if first:
            receiver = point(signing.public_key())
            mac_key = sha256(challenge + nonce + self.pin).digest()
            outgoing[2] = receiver
            outgoing[3] = hmac.digest(mac_key, receiver + peer, "sha256")
            if name not in peers and len(peers) >= 16:
                raise ValueError("Peer store full")
            peers[name] = peer.hex()
            self.pending = (peer_file, peers)
        outgoing[4] = point(local.public_key())
        outgoing[5] = signing.sign(outgoing[4] + ephemeral + challenge + nonce, ec.ECDSA(hashes.SHA256()))
        outgoing[6] = challenge
        self.session_key = HKDF(
            hashes.SHA256(), 16, sha256(nonce + challenge).digest(), b"session_key"
        ).derive(shared)
        return Message(AUTH, 2, message.seq, fields(outgoing), RESPONSE).pack()
