# SPDX-License-Identifier: 0BSD
"""Use the same IPC input path as real CarPlay HID without touching a live device."""

from pathlib import Path
import json
import struct
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "box"))
import media


class MediaKeyTest(unittest.TestCase):
    def test_toggle_tracks_audio_and_pending_press(self):
        instance = media.Media.__new__(media.Media)
        instance.session = 1
        instance.screen_id = 1
        instance.authenticated = instance.phone = True
        instance.keys = instance.uibc_count = 0
        instance.dst = (1280, 720)
        sent = []
        instance.uibc = type(
            "UIBC", (), {"sendall": lambda _, payload: sent.append(json.loads(payload)["keycode"])}
        )()
        cases = iter(
            [
                (1.0, 85, None),  # silent -> play
                (1.3, 85, None),  # second press before the decoder starts -> pause
                (1.6, 85, 1.5),  # trailing audio from the previous press -> play
                (4.0, 85, 3.95),  # music -> pause
                (6.0, 85, None),  # paused for a while -> play
                (8.0, 85, 7.4),  # short gap in audio -> pause
                (9.0, 126, 8.9),  # direct controls are never remapped
                (9.1, 127, None),
                (9.2, 87, None),
                (9.3, 88, None),
                (9.4, 4, None),
                (9.5, 999, None),  # unknown key
                (10.0, 85, None),
                (10.2, 85, None),  # new session must not inherit the pending press
            ]
        )

        def receive(_sock, _size):
            now, code, sound = next(cases)
            if now == 10.2:
                instance.session += 1
            clock.return_value = now
            instance.last_sound = sound if sound is not None else float("-inf")
            return struct.pack(">BH", 2, code)

        instance.input_sock = type("IPC", (), {"recv": receive})()
        with patch.object(media, "emit") as log, patch.object(media.time, "monotonic") as clock:
            with self.assertRaises(StopIteration):
                instance.inputs()
        self.assertEqual(sent, [126, 127, 126, 127, 126, 127, 126, 127, 87, 88, 4, 126, 126])
        self.assertEqual(instance.keys, len(sent))
        self.assertEqual(log.call_args_list[0].kwargs, dict(type=85, code=126, tx=1))
