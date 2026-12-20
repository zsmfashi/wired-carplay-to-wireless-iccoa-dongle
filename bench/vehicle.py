# SPDX-License-Identifier: GPL-3.0-only
"""Receiver additions shared by the isolated test and the interactive display."""

import hashlib
import plistlib
import threading
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
import carplay_receiver_sim as sim

sim.log = lambda *_: None
armed = threading.Event()
ref = sim.info_plist


def capabilities(width, height):
    item = ref(width, height)
    item["hidDevices"] = [
        {
            "uuid": "screen1",
            "name": "Touch Screen",
            "hidDescriptor": bytes.fromhex(
                "050d0904a1018501094215002501750195018102750795018103050109300931150026ff7f751095028102c0"
            ),
        },
        {
            "uuid": 88,
            "name": "Consumer keypad",
            "hidDescriptor": bytes.fromhex(
                "050c0901a101150025017501950609b509b609cd09b009b109b78102750295018103c0"
            ),
        },
        {
            "uuid": "buttons",
            "name": "Back",
            "hidDescriptor": bytes.fromhex("050c0901a10115002501750195010a24028102750795018103c0"),
        },
    ]
    return item


sim.info_plist = capabilities
orig_handle = sim.Session.handle


def bench_setup(self, method, uri, headers, body):
    if method == "SETUP" and body.startswith(b"bplist"):
        for st in plistlib.loads(body).get("streams", []):
            if st["type"] == 110:
                sid = str(st["streamConnectionID"] & 0xFFFFFFFFFFFFFFFF).encode()
                key, iv = [
                    hashlib.sha512(b"AirPlayStream" + x + sid + bytes(16)).digest()[:16]
                    for x in (b"Key", b"IV")
                ]
                self._test_stream = Cipher(algorithms.AES(key), modes.CTR(iv)).decryptor()
    return orig_handle(self, method, uri, headers, body)


sim.Session.handle = bench_setup


def arm_input(self):
    try:
        sock = self.event_conn
        sock.settimeout(5)
        buf = b""
        modes = set()
        while len(modes) < 3:
            while b"\r\n\r\n" not in buf:
                z = sock.recv(8192)
                if not z:
                    raise EOFError()
                buf += z
            header, buf = buf.split(b"\r\n\r\n", 1)
            assert header.startswith(b"POST /command RTSP")
            fields = dict(row.split(b": ", 1) for row in header.split(b"\r\n")[1:])
            length = int(fields[b"Content-Length"])
            while len(buf) < length:
                z = sock.recv(8192)
                if not z:
                    raise EOFError()
                buf += z
            command = plistlib.loads(buf[:length])
            buf = buf[length:]
            assert command["type"] == "hidSetInputMode" and command["params"]["hidInputMode"] == 0
            modes.add(command["params"]["uuid"])
            sock.sendall(b"RTSP/1.0 200 OK\r\nCSeq: " + fields[b"CSeq"] + b"\r\nContent-Length: 0\r\n\r\n")
        assert modes == {"screen1", "88", "buttons"}
        armed.set()
    except Exception:
        self.dead = True


sim.Session._car_borrows_audio = arm_input
