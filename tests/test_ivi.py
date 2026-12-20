# SPDX-License-Identifier: 0BSD
import json
from pathlib import Path
import struct
import sys
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "box"))
import media
from carlink.display import Display, Rtsp


class PeugeotTest(unittest.TestCase):
    def test_full_width_and_legacy_pillarbox(self):
        self.assertEqual(media.fit((1920, 640), (1920, 640)), (0, 0, 1920, 640))
        self.assertEqual(media.fit((1280, 720), (1920, 640)), (0, 0, 1920, 640))
        self.assertEqual(media.fit((1280, 720), (1200, 512)), (144, 0, 910, 512))

    def test_native_rtsp_and_720p_are_session_local(self):
        req = b"GET_PARAMETER * RTSP/1.0\r\nCSeq: 12\r\nContent-Length: 19\r\n\r\nwfd_video_formats\r\n"
        for handshake, expected in [
            (Display(1920, 640, 280, 30), b"display=1920:640;dpi=280;fps=30"),
            (Display(), b"display=1280:720;dpi=320;fps=30"),
        ]:
            self.assertFalse(handshake.feed(req[:-1]))
            response, _ = Rtsp.read(handshake.feed(req[-1:])[0])
            self.assertIn(expected, response.body)
            self.assertIn(b"SingleTouch", response.body)
            self.assertEqual(len(response.body), int(response.headers["content-length"]))

    def test_corner_center_drag_and_37_taps_with_both_source_sizes(self):
        for w, h in [(1920, 640), (1280, 720)]:
            with self.subTest(w=w, h=h), patch.object(media, "emit") as log:
                m = media.Media.__new__(media.Media)
                m.session = m.screen_id = 1
                m.authenticated = m.phone = True
                m.input_drops = m.uibc_count = m.touches = m.keys = 0
                m.dst = (1920, 640)
                m.src = w, h
                m.input_sock = Mock()
                m.uibc = Mock()
                taps = [(0, 0), (1919, 0), (1919, 639), (0, 639), (960, 320)] + [
                    ((j * 59) % 1920, (j * 89) % 640) for j in range(32)
                ]
                packets = []
                for x, y in taps:
                    packets.append(
                        struct.pack(">BBHH", 1, 0, (x * 32768 + 16384) // 1920, (y * 32768 + 16384) // 640)
                    )
                    packets.append(struct.pack(">BBHH", 1, 1, 0, 0))
                packets.extend(
                    struct.pack(">BBHH", 1, k, x, y)
                    for k, x, y in [(0, 0, 0), (2, 16384, 16384), (2, 32767, 32767), (1, 0, 0)]
                )
                m.input_sock.recv.side_effect = packets
                with self.assertRaises(StopIteration):
                    m.inputs()
                sent = [json.loads(c.args[0]) for c in m.uibc.sendall.call_args_list]
                self.assertEqual(len(sent), 78)
                self.assertEqual((m.touches, m.uibc_count, m.input_drops), (78, 78, 0))
                for i, (x, y) in enumerate(taps):
                    for action in (0, 1):
                        pt = sent[2 * i + action]
                        self.assertEqual((pt["width"], pt["height"], pt["action"]), (w, h, action))
                        self.assertAlmostEqual(pt["x0"], x * (w - 1) / 1919, delta=0.51)
                        self.assertAlmostEqual(pt["y0"], y * (h - 1) / 639, delta=0.51)
                self.assertEqual([item["action"] for item in sent[-4:]], [0, 2, 2, 1])
                self.assertEqual((sent[-1]["x0"], sent[-1]["y0"]), (w - 1, h - 1))
                for call in log.call_args_list:
                    self.assertNotIn("x0", call.kwargs)
                    self.assertNotIn("y0", call.kwargs)

    def test_disconnected_input_has_reason_without_location(self):
        m = media.Media.__new__(media.Media)
        m.session = m.screen_id = 1
        m.authenticated = m.phone = True
        m.input_drops = 0
        m.dst = (1920, 640)
        m.src = (1280, 720)
        m.uibc = None
        m.input_sock = Mock()
        m.input_sock.recv.side_effect = [struct.pack(">BBHH", 1, 0, 9182, 8173)]
        with patch.object(media, "emit") as log, self.assertRaises(StopIteration):
            m.inputs()
        log.assert_called_once_with(
            "input", "input_drop", type=1, count=1, ready=1, online=0, active=1, connected=1
        )
