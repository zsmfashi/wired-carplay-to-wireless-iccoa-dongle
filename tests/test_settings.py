# SPDX-License-Identifier: 0BSD
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "hardware"))
from configure import settings


class BoardSettings(unittest.TestCase):
    def test_identifier_survives_display_changes(self):
        before = settings("GB", 1, "peugeot-ivi")
        after = settings("GB", 11, "generic", before)
        self.assertIn("PI_BOX_PROFILE=generic", after)
        self.assertRegex(before, r"PI_BOX_DEVICE_ID=[a-f0-9]{10}\n$")
        self.assertEqual(before.splitlines()[-1], after.splitlines()[-1])
        self.assertIn("pixels-1280x480", settings("GB", 6, "pixels-1280x480", after))

    def test_bounds_and_no_environment_injection(self):
        for values in [
            ("GB", 7, "generic"),
            ("abc", 1, "generic"),
            ("GB\nX", 6, "generic"),
            ("GB", 6, "pixels-801x600"),
            ("GB", 6, "pixels-1280x1200"),
            ("GB", 6, "peugeot-ivi\nINJECT=1"),
            ("GB", 1, "pixels-0x0"),
        ]:
            with self.subTest(values=values), self.assertRaises(ValueError):
                settings(*values)
        with self.assertRaises(ValueError):
            settings("GB", 6, "generic", "PI_BOX_DEVICE_ID=invalid\n")
