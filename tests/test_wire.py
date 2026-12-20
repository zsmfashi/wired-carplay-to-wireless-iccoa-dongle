# SPDX-License-Identifier: 0BSD
"""Portable checks for the public phone protocol. Only synthetic traffic."""

import os
from pathlib import Path
import struct
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "box"))
from carlink import wire
from carlink.att import Attributes, CLIENT, SHARE
from carlink.discovery import AccessPoint, Identity, accepts_ap
from carlink.display import Display, Rtsp
from carlink.transport import TransportStream, touch
from viewport import fit, negotiate, wireless


class Frames(unittest.TestCase):
    def test_fragmentation_and_wrap(self):
        self.assertEqual(wire.checksum(b"123456789"), 0xBB3D)
        fixed = bytes.fromhex("00000016 0000002d 11111111 0a01 0018 0000 ceea 0801")
        self.assertEqual(wire.Message(1, 24, 45, b"\x08\x01", wire.REQUEST, 0x11111111).pack(), fixed)
        first = wire.Message(1, 24, 0xFFFFFFFF, b"\x08\x01", wire.REQUEST, 0, source=1)
        second = wire.Message(1, 1, 0, b"")
        data = first.pack() + second.pack()
        for cut in range(len(data) + 1):
            parser = wire.Reader()
            self.assertEqual(parser.feed(data[:cut]) + parser.feed(data[cut:]), [first, second])

    def test_invalid_length_header_and_field(self):
        frame = wire.Message(3, 1, 0, b"").pack()
        for bad in [b"\0" * 4, b"\xff" * 4, frame[:12] + b"\x00" + frame[13:]]:
            with self.assertRaises(ValueError):
                wire.Reader().feed(bad)
        for body in (
            b"\0\0",
            b"\x08\x80",
            b"\x08" + b"\xff" * 10,
            b"\x0a\x08x",
            b"\x08\1\x08\2",
            b"\x0b",
            b"\x0d\x01",
        ):
            with self.assertRaises(ValueError):
                wire.parse(body)

    def test_configuration(self):
        vals = {1: b"a" * 128, 2: 0, 9: (1 << 64) - 1, 40: b""}
        self.assertEqual(wire.parse(wire.fields(vals)), vals)
        phone = wire.Message(1, 24, 87, b"\x08\x01", wire.REQUEST)
        answer = wire.configuration(phone, Identity("030405060708"), **negotiate((1920, 640), None))
        self.assertEqual((answer.seq, answer.kind, answer.method), (87, 2, 25))
        cfg = wire.parse(answer.body)
        self.assertEqual([cfg[i] for i in range(2, 8)], [1920, 640, 280, 1920, 640, 30])
        self.assertIsNone(wire.configuration(wire.heartbeat(5), None, 0, 0, 0, 0))

    def test_mpegts_framing(self):
        ts = b"G" + bytes(187)
        stream = TransportStream()
        packets = bytearray()
        for seq in (65535, 0, 2):
            # One CSRC, extension header plus a word, padding, and a marked PT=33.
            header = struct.pack(">BBH", 0xB1, 0xA1, seq) + bytes(12) + b"\x00\x00\x00\x01" + bytes(4)
            packet = header + ts + b"\0\2"
            packets.extend(struct.pack(">H", len(packet)) + packet)
        actual = b"".join(stream.feed(bytes([b])) for b in packets)
        self.assertEqual(actual, ts * 3)
        self.assertEqual((stream.packet_count, stream.gaps), (3, 1))
        self.assertEqual(stream.feed(bytes(2) + b"\0\x0c" + bytes(12)), b"")


class Discovery(unittest.TestCase):
    def test_identity_and_advertising(self):
        device = Identity.create()
        device.short_name = "车机测试车机"
        info, name = device.advertise(5)
        self.assertEqual(info[:3], b"\x01\x02\x05")
        self.assertEqual((len(info), len(name)), (15, 16))
        self.assertEqual(name.rstrip(b"\0").decode(), "车机测试车")
        with self.assertRaises(ValueError):
            Identity("xyz").validate()

    def test_group_tables_and_handle_limits(self):
        server = Attributes("Unit")
        self.assertEqual(
            server.handle(bytes.fromhex("100700ffff0028")).response, bytes.fromhex("111407000c00") + SHARE
        )
        self.assertEqual(
            server.handle(bytes.fromhex("040900ffff")).response, bytes.fromhex("05020900") + CLIENT
        )
        self.assertEqual(server.handle(bytes.fromhex("0c03000200")).response, b"\x0dit")
        self.assertEqual(server.handle(b"\x0a\x09\x00").response[-1], 2)
        self.assertEqual(server.handle(b"\x0a\xff\x00").response[-1], 1)
        self.assertEqual(server.handle(b"\x12\x0c\0\2\0").response, b"\x13")
        self.assertEqual(server.handle(b"\x0a\x0c\0").response, b"\x0b\2\0")
        self.assertTrue(server.handle(b"\x1e").indication_confirmed)

    def test_long_and_cancelled_writes(self):
        server = Attributes("Unit")
        head = b"\x16\x09\x00"
        self.assertEqual(server.handle(head + b'\x00\x00{"type":').response[0], 23)
        server.handle(head + b"\x08\x001002}")
        self.assertTrue(accepts_ap(server.handle(b"\x18\1").client_info))
        server.handle(head + b"\0\0pending")
        server.handle(b"\x18\0")
        self.assertFalse(server.handle(b"\x18\1").client_info)
        self.assertEqual(server.handle(head + b"\1\0x").response[-1], 7)
        self.assertFalse(accepts_ap(b'{"type":1001}'))

    def test_mtu_and_offer(self):
        server = Attributes("Unit")
        ap = AccessPoint("unit", "test-network", "02:00:00:00:00:01", 2437)
        self.assertNotIn("test-network", repr(ap))
        offer = ap.offer("Unit")
        with self.assertRaises(ValueError):
            server.indication(offer)
        server.handle(b"\2\xff\xff")
        self.assertEqual(server.mtu, 247)
        self.assertEqual(server.indication(offer), b"\x1d\x0b\0" + offer)

    def test_regulatory_settings(self):
        with patch.dict(os.environ, PI_BOX_COUNTRY="GB", PI_BOX_CHANNEL="6"):
            self.assertEqual(wireless(), ("GB", 6))
            os.environ["PI_BOX_COUNTRY"] = "XX\ninvalid"
            with self.assertRaises(ValueError):
                wireless()


class Screen(unittest.TestCase):
    def test_profile_boundaries(self):
        with patch.dict(os.environ, PI_BOX_PROFILE="generic"):
            self.assertEqual(fit((1280, 720), (1920, 640)), (392, 0, 1136, 640))
        with patch.dict(os.environ, PI_BOX_PROFILE="peugeot-ivi"):
            self.assertEqual(fit((1280, 720), (1920, 640)), (0, 0, 1920, 640))
        for size in (None, (0, 10), (1001, 600), (2048, 640)):
            self.assertEqual(negotiate(size, None)["height"], 720)
        self.assertEqual(negotiate((1280, 480), None)["height"], 480)
        self.assertEqual(negotiate((1280, 480), (1280, 480))["height"], 720)
        with self.assertRaises(ValueError):
            touch(0, 800, 0, 800, 480)

    def test_rtsp_coalescing_and_play(self):
        sink = Display()
        trigger = b"wfd_trigger_method: SETUP\r\n"
        packet = b"SET_PARAMETER * RTSP/1.0\r\nCSeq: 12\r\nContent-Length: 27\r\n\r\n" + trigger
        self.assertFalse(sink.feed(packet[:23]))
        setup, ack = sink.feed(packet[23:])
        self.assertIn(b"client_port=15550", setup)
        self.assertEqual(Rtsp.read(ack)[0].headers["cseq"], "12")
        play, keepalive = sink.feed(
            b"RTSP/1.0 200 OK\r\nCSeq: 1\r\nSession: a1;timeout=60\r\n\r\n"
            b"GET_PARAMETER * RTSP/1.0\r\nCSeq: 13\r\n\r\n"
        )
        self.assertTrue(play.startswith(b"PLAY "))
        self.assertIn(b"Session: a1\r\n", play)
        self.assertNotIn(b"wfd_", keepalive)
        sink.feed(b"RTSP/1.0 200 OK\r\nCSeq: 2\r\n\r\n")
        self.assertTrue(sink.started)
        self.assertIn(b"wfd_idr_request", sink.request_idr())

    def test_rtsp_bounds(self):
        for bad in (
            b"x" * 16385,
            b"x\r\nContent-Length: -1\r\n\r\n",
            b"x\r\nCSeq: 1\r\nCSeq: 2\r\n\r\n",
            b"x\r\nContent-Length: 65537\r\n\r\n",
        ):
            with self.assertRaises(ValueError):
                Rtsp.read(bad)
