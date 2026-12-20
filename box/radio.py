# SPDX-License-Identifier: 0BSD
"""Native mgmt + fixed CID ATT on the Pi's dedicated Bluetooth controller."""

import ctypes
import json
import os
from pathlib import Path
import secrets
import socket
import struct
import time
from logbook import emit
from carlink.discovery import Identity, AccessPoint, accepts_ap
from carlink.att import Attributes
from viewport import wireless
from iccoa import Receiver
from media import Media, RUN

STORE = Path("/var/lib/picarlink")
LOCAL = "192.168.77.1"
LIBC = ctypes.CDLL(None, use_errno=True)
LIBC.bind.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_uint32]
LIBC.bind.restype = ctypes.c_int


def bind_native(sock, raw):
    if LIBC.bind(sock.fileno(), raw, len(raw)) < 0:
        err = ctypes.get_errno()
        raise OSError(err, os.strerror(err))


class Radio:
    def __init__(self, identity, receiver, hotspot):
        self.identity = identity
        self.receiver = receiver
        self.hotspot = hotspot
        self.mgmt = socket.socket(socket.AF_BLUETOOTH, socket.SOCK_RAW, 1)
        bind_native(self.mgmt, struct.pack("<HHH", 31, 0xFFFF, 3))
        self.mgmt.settimeout(8)
        self.index = 0xFFFF
        for _ in range(80):
            entries = self.command(3)
            if len(entries) >= 4:
                for (idx,) in struct.iter_unpack("<H", entries[2:]):
                    if "serial" in str(Path(f"/sys/class/bluetooth/hci{idx}").resolve()):
                        self.index = idx
                        break
            if self.index != 0xFFFF:
                break
            time.sleep(0.1)
        if self.index == 0xFFFF:
            raise OSError(19, "no onboard Bluetooth")
        info = self.command(4)
        flags = int.from_bytes(info[13:17], "little")
        if not flags & 512:
            self.command(13, b"\1")
        if not flags & 1:
            self.command(5, b"\1")
        self.att = socket.socket(socket.AF_BLUETOOTH, socket.SOCK_SEQPACKET, 0)
        bind_native(self.att, struct.pack("<HH6sHBB", 31, 0, b"\0" * 6, 4, 1, 0))
        self.att.listen(2)
        self.att.settimeout(1)
        self.advertising = False
        self.recheck = 0
        self.serial = secrets.randbelow(256)
        self.remove()
        emit("radio", "ready")

    def command(self, opcode, args=b""):
        self.mgmt.send(struct.pack("<HHH", opcode, self.index, len(args)) + args)
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            data = self.mgmt.recv(4096)
            if len(data) < 9:
                continue
            event, idx, _, op, status = struct.unpack_from("<HHHHB", data)
            if idx == self.index and event in (1, 2) and op == opcode:
                if status:
                    emit("radio", "failure", stage=40, code=status, type=opcode)
                    raise OSError(5, "mgmt rejected request")
                return data[9:]
        raise TimeoutError()

    def remove(self):
        info = self.command(0x3D)
        if len(info) > 8 and 1 in info[8:]:
            self.command(0x3F, b"\x01")
        self.advertising = False

    def advertise(self):
        primary, response = self.identity.advertise(self.serial)
        adv = bytes.fromhex("0201060303fbfc12160100") + primary
        # Preserve the 16-byte ICCOA INFO2 exactly. The remaining 11 bytes
        # fit one standard Complete Local Name for the OS Bluetooth picker.
        scan = bytes.fromhex("13160200") + response + b"\x0a\x09PiCarLink"
        if len(adv) != 26 or len(scan) != 31:
            raise ValueError("invalid legacy advertising size")
        features = self.command(0x3D)
        if len(features) < 8:
            raise OSError(5, "short mgmt feature response")
        interval_ms = 0
        if int.from_bytes(features[:4], "little") & (1 << 14):
            # MGMT_ADV_PARAM_INTERVALS uses 0.625 ms units. No secondary
            # PHY flags: legacy, connectable ADV_IND on channels 37/38/39.
            try:
                caps = self.command(0x54, struct.pack("<BIHHIIb", 1, 1 | (1 << 14), 0, 0, 160, 160, 127))
                if len(caps) < 4 or caps[0] != 1 or caps[2] < len(adv) or caps[3] < len(scan):
                    raise OSError(90, "unexpected controller limits")
                reply = self.command(0x55, bytes([1, len(adv), len(scan)]) + adv + scan)
                if reply != b"\x01":
                    raise OSError(5, "unexpected instance")
                interval_ms = 100
            except OSError:
                self.remove()
                emit("radio", "retry", stage=47)
        if not interval_ms:
            packet = struct.pack("<BIHHBB", 1, 1, 0, 0, len(adv), len(scan)) + adv + scan
            if self.command(0x3E, packet) != b"\x01":
                raise OSError(5, "unexpected instance")
        self.advertising = True
        self.recheck = time.monotonic() + 8
        emit("radio", "ble_adv", ms=interval_ms, tx=len(adv), rx=len(scan))

    def run(self):
        while True:
            try:
                fresh = (RUN / "passphrase").read_text().strip()
            except FileNotFoundError:
                fresh = ""
            if not fresh or not secrets.compare_digest(fresh, self.hotspot.passphrase):
                emit("radio", "retry", stage=46)
                self.remove()
                return  # systemd reopens the radio with the new AP configuration
            live = self.receiver.media.dst is not None
            if live and not self.receiver.active:
                if not self.advertising:
                    self.advertise()
                if not self.receiver.pin:
                    self.receiver.pairing()
                if time.monotonic() > self.recheck:
                    info = self.command(0x3D)
                    if len(info) <= 8 or 1 not in info[8:]:
                        self.advertise()
                    self.recheck = time.monotonic() + 8
            elif self.advertising:
                self.remove()
                self.serial = (self.serial + 1) % 256
            if not live:
                with self.receiver.lock:
                    self.receiver.allowed = False
                    if self.receiver.pin:
                        self.receiver.pin = ""
                        self.receiver.media.set_state("wait")
            try:
                peer, _ = self.att.accept()
            except socket.timeout:
                continue
            with peer:
                if not live or self.receiver.active:
                    continue
                emit("radio", "ble_connected")
                gatt = Attributes(self.identity.short_name)
                peer.settimeout(0.55)
                until = time.monotonic() + 9
                pending = False
                try:
                    while time.monotonic() < until:
                        if (
                            not (RUN / "passphrase").exists()
                            or self.receiver.active
                            or self.receiver.media.dst is None
                        ):
                            break
                        try:
                            request = peer.recv(518)
                        except socket.timeout:
                            continue
                        until = time.monotonic() + 9
                        if not request or len(request) > 517:
                            break
                        result = gatt.handle(request)
                        if result.response:
                            peer.send(result.response)
                        if result.client_info:
                            if not accepts_ap(result.client_info):
                                emit("radio", "failure", stage=42)
                                break
                            self.receiver.pairing()
                            pending = True
                        if pending:
                            value = self.hotspot.offer(self.identity.short_name)
                            if len(value) <= gatt.mtu - 3:
                                peer.send(gatt.indication(value))
                                emit("radio", "ble_info", mtu=gatt.mtu, tx=len(value), type=1002)
                                pending = False
                        if result.indication_confirmed:
                            emit("radio", "ble_info", ready=1)
                except (ValueError, OSError, TypeError, UnicodeError, OverflowError, RecursionError):
                    pass
                finally:
                    emit("radio", "disconnected")


def main():
    os.umask(0o077)
    stage = 43
    try:
        identity = Identity(**json.loads((STORE / "identity.json").read_text()))
        identity.validate()
        media = Media()
        receiver = Receiver(identity, media, LOCAL, STORE)
        _, channel = wireless()
        hotspot = AccessPoint(
            ssid="CarLink-Pi5",
            passphrase=(RUN / "passphrase").read_text().strip(),
            mac_address=Path("/sys/class/net/wlan0/address").read_text().strip().upper(),
            frequency=2407 + 5 * channel,
        )
        stage = 44
        radio = Radio(identity, receiver, hotspot)
        stage = 45
        radio.run()
    except Exception as exc:
        emit(
            "radio",
            "failure",
            stage=stage,
            errno=getattr(exc, "errno", 0) or 0,
            code=exc.__traceback__.tb_lineno,
        )
        raise


if __name__ == "__main__":
    main()
