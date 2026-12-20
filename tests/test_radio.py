# SPDX-License-Identifier: 0BSD
"""Pi Bluetooth advertising layout checks with no radio access."""

from pathlib import Path
import struct
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "box"))
from radio import Radio, Identity


class AdvertisingTest(unittest.TestCase):
    def setUp(self):
        self.device = Radio.__new__(Radio)
        self.device.identity = Identity("010203040506", short_name="Pi CarLink")
        self.device.serial = 77
        self.device.advertising = False
        self.cap = struct.pack("<IBBBB", 0x1F07F, 31, 31, 5, 0)
        self.expected = bytes.fromhex("0201060303fbfc12160100 01024d 010203040506 00000000 0000")
        self.scan = bytes.fromhex("13160200") + b"Pi CarLink".ljust(16, b"\0") + b"\x0a\x09PiCarLink"

    @patch("radio.emit")
    def test_pi5_legacy_100ms(self, emit):
        with patch.object(
            self.device, "command", side_effect=[self.cap, b"\x01\x7f\x1f\x1f", b"\x01"]
        ) as command:
            self.device.advertise()
        self.assertTrue(self.device.advertising)
        self.assertEqual(command.call_args_list[0].args, (0x3D,))
        self.assertEqual(
            command.call_args_list[1].args, (0x54, struct.pack("<BIHHIIb", 1, 0x4001, 0, 0, 160, 160, 127))
        )
        self.assertEqual(
            command.call_args_list[2].args, (0x55, bytes([1, 26, 31]) + self.expected + self.scan)
        )
        emit.assert_called_once_with("radio", "ble_adv", ms=100, tx=26, rx=31)

    @patch("radio.emit")
    def test_old_stack(self, emit):
        features = struct.pack("<IBBBB", 1, 31, 31, 1, 0)
        with patch.object(self.device, "command", side_effect=[features, b"\x01"]) as command:
            self.device.advertise()
        self.assertEqual(
            command.call_args.args,
            (0x3E, struct.pack("<BIHHBB", 1, 1, 0, 0, 26, 31) + self.expected + self.scan),
        )
        emit.assert_called_once_with("radio", "ble_adv", ms=0, tx=26, rx=31)

    @patch("radio.emit")
    def test_rejected_data_removes_pending_instance_before_retry(self, emit):
        present = struct.pack("<IBBBBB", 0x1F07F, 31, 31, 5, 1, 1)
        responses = [self.cap, b"\x01\x7f\x1f\x1f", OSError(), present, b"\x01", b"\x01"]
        with patch.object(self.device, "command", side_effect=responses) as command:
            self.device.advertise()
        self.assertEqual([c.args[0] for c in command.call_args_list], [0x3D, 0x54, 0x55, 0x3D, 0x3F, 0x3E])
        self.assertTrue(self.device.advertising)
        emit.assert_any_call("radio", "retry", stage=47)

    @patch("radio.emit")
    def test_no_fake_success_when_controller_rejects(self, emit):
        with patch.object(self.device, "command", side_effect=[bytes(8), b"\x02"]):
            with self.assertRaises(OSError):
                self.device.advertise()
        self.assertFalse(self.device.advertising)
        emit.assert_not_called()
