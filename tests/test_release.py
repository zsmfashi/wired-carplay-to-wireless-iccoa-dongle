# SPDX-License-Identifier: 0BSD
"""Check public source boundaries with made-up in-memory data."""

from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from audit import REQUIRED, review


class SourceChecks(unittest.TestCase):
    def setUp(self):
        self.files = {name: b"" for name in REQUIRED}

    def test_private_content_rejected_without_repeating_it(self):
        for item in [
            b"-----BEGIN " + b"PRIVATE KEY-----",
            b"ssh-ed25519 " + b"a" * 32,
            b"192." + b"0.2.18",
            bytes.fromhex("025500000042").hex(":").encode(),
            b"dummy" + b"@example.org",
            b"C:/Users" + b"/Example/notes",
        ]:
            with self.subTest(kind=item[:3]):
                issues = review({**self.files, "sample.md": item})
                self.assertTrue(issues)
                self.assertNotIn(item.decode("ascii"), str(issues))

    def test_reject_private_or_ambiguous_files(self):
        for name in ("reports/data.json", "box/identity.json", "test.key", "../outside.md", "readme.md"):
            self.assertTrue(review({**self.files, name: b"example"}))

    def test_source_links_and_required_files(self):
        self.files["README.md"] = b"[agent](agent.md) [docs](docs/) [install](docs/install.md)"
        self.assertTrue(review(self.files))
        self.files["docs/install.md"] = b"[home](../README.md)"
        self.assertFalse(review(self.files))
        del self.files["units/picarlink.target"]
        self.assertTrue(review(self.files))
