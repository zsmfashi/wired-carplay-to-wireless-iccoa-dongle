# SPDX-License-Identifier: 0BSD
"""A synthetic phone holds its own keys. No pairing files leave the temporary directory."""

import hashlib
import hmac
import os
from pathlib import Path
import secrets
import sys
import tempfile
import unittest

from cryptography.exceptions import InvalidSignature, InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "box"))
from carlink import pairing, wire


class PairingTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.pin = f"{secrets.randbelow(1_000_000):06d}"
        self.identity = ec.generate_private_key(ec.SECP256R1())
        self.device = secrets.token_bytes(16)
        self.peers = self.folder / "peers.json"

    def hello(self, initial):
        self.receiver = pairing.Pairing(self.folder, self.pin)
        self.ephemeral = ec.generate_private_key(ec.SECP256R1())
        ephemeral = pairing.point(self.ephemeral.public_key())
        nonce = secrets.token_bytes(32)
        signature = self.identity.sign(ephemeral + nonce, ec.ECDSA(hashes.SHA256()))
        body = {1: 1, 4: ephemeral, 5: signature, 6: nonce, 7: self.device}
        if initial:
            body[2] = pairing.point(self.identity.public_key())
            body[3] = hmac.digest(hashlib.sha256(nonce + self.pin.encode()).digest(), body[2], "sha256")
        return body

    def respond(self, body):
        req = wire.Message(3, 1, 32, wire.fields(body), wire.REQUEST, source=1)
        response = wire.Message.unpack(self.receiver.handle(req))
        self.assertEqual((response.seq, response.method, response.kind), (32, 2, wire.RESPONSE))
        return wire.parse(response.body)

    def test_first_pair_and_quick_reconnect(self):
        old_key = None
        for initial in (True, False):
            req = self.hello(initial)
            reply = self.respond(req)
            if initial:
                self.assertFalse(self.peers.exists())
                known = pairing.public(reply[2])
                secret = hashlib.sha256(reply[6] + req[6] + self.pin.encode()).digest()
                self.assertEqual(reply[3], hmac.digest(secret, reply[2] + req[2], "sha256"))
            else:
                self.assertEqual(set(reply), {1, 4, 5, 6})
            known.verify(reply[5], reply[4] + req[4] + reply[6] + req[6], ec.ECDSA(hashes.SHA256()))
            secret = self.ephemeral.exchange(ec.ECDH(), pairing.public(reply[4]))
            key = HKDF(
                hashes.SHA256(), 16, hashlib.sha256(req[6] + reply[6]).digest(), b"session_key"
            ).derive(secret)
            self.assertNotEqual(old_key, key)
            old_key = key
            proof = wire.fields({1: pairing.seal(key, b"127.0.0.2:57219")})
            confirm = wire.Message(3, 3, 33, proof, wire.REQUEST, source=1)
            self.assertIsNone(self.receiver.handle(confirm))
            self.assertTrue(self.receiver.confirmed)
            self.assertNotIn(self.device, self.peers.read_bytes())
            if os.name == "posix":
                self.assertFalse(self.peers.stat().st_mode & 0o077)
                self.assertFalse((self.folder / "receiver.pem").stat().st_mode & 0o077)
            with self.assertRaises(ValueError):
                self.receiver.handle(confirm)

    def test_unknown_quick_pair_needs_initial_pair(self):
        self.assertEqual(self.respond(self.hello(False)), {1: 1, 7: 1})
        self.assertFalse(self.receiver.confirmed)
        self.assertFalse(self.peers.exists())

    def test_failed_proof_or_signature_does_not_enroll(self):
        body = self.hello(True)
        body[3] = bytes(32)
        with self.assertRaises(ValueError):
            self.respond(body)
        body = self.hello(True)
        body[5] = self.identity.sign(b"wrong", ec.ECDSA(hashes.SHA256()))
        with self.assertRaises(InvalidSignature):
            self.respond(body)
        self.assertFalse(self.peers.exists())

    def test_confirmation_must_authenticate(self):
        self.respond(self.hello(True))
        payload = pairing.seal(secrets.token_bytes(16), b"test")
        with self.assertRaises(InvalidTag):
            self.receiver.handle(wire.Message(3, 3, 33, wire.fields({1: payload})))
        self.assertFalse(self.receiver.confirmed)
        self.assertFalse(self.peers.exists())

    def test_multiple_records_and_truncation(self):
        key = secrets.token_bytes(16)
        data = pairing.seal(key, b"first") + pairing.seal(key, b"second")
        self.assertEqual(pairing.unseal(key, data), b"firstsecond")
        for bad in [data[:-1], data + b"a", b"", bytes(36)]:
            with self.assertRaises(ValueError):
                pairing.unseal(key, bad)
        plain = wire.heartbeat(77)
        sent = wire.Message.unpack(pairing.protect(key, plain))
        self.assertEqual(pairing.open_message(key, sent), plain)
