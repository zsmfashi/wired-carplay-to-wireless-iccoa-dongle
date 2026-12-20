# SPDX-License-Identifier: 0BSD
"""ICCOA legacy advertisements, receiver identity and SoftAP discovery."""

from dataclasses import dataclass
import json
import re
import secrets


@dataclass
class Identity:
    car_id: str
    model_id: str = "00000000"
    short_name: str = "Pi CarLink"
    protocol_version: str = "1.2"
    vendor_data: str = "0000"

    @classmethod
    def create(cls):
        return cls(secrets.token_hex(6))

    def validate(self):
        for value, size in ((self.car_id, 12), (self.model_id, 8), (self.vendor_data, 4)):
            if len(value) != size or not re.fullmatch("[0-9a-fA-F]+", value):
                raise ValueError("Malformed receiver identity")
        if self.protocol_version != "1.2" or not self.short_name or "\0" in self.short_name:
            raise ValueError("Unsupported identity")

    def advertise(self, serial):
        self.validate()
        info = bytes([1, 2, serial]) + bytes.fromhex(self.car_id + self.model_id + self.vendor_data)
        name = self.short_name.encode("utf-8")[:16].decode("utf-8", "ignore").encode("utf-8")
        return info, name.ljust(16, b"\0")


@dataclass(frozen=True, repr=False)
class AccessPoint:
    ssid: str
    passphrase: str
    mac_address: str
    frequency: int

    def offer(self, name):
        return json.dumps(
            dict(
                name=name,
                ssid=self.ssid,
                psk=self.passphrase,
                mac=self.mac_address,
                freq=self.frequency,
                port=0,
                type=1002,
            ),
            separators=(",", ":"),
        ).encode()


def accepts_ap(request):
    if not 0 < len(request) <= 512:
        return False
    data = json.loads(request.decode("utf-8"))
    return isinstance(data, dict) and bool(data) and data.get("type", 1002) in (1002, 1003)
