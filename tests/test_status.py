# SPDX-License-Identifier: 0BSD
from pathlib import Path
import json
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
import contextlib
import io


class StatusTest(unittest.TestCase):
    def test_three_identical_responses_within_one_ms(self):
        with TemporaryDirectory() as tmp:
            folder = Path(tmp) / ("0000000003-" + "1" * 32)
            folder.mkdir()
            boot = {"up_ms": 10, "source": "os", "event": "boot"}
            ack = {"up_ms": 35, "source": "car", "event": "input_ack", "code": 200}
            (folder / "start.jsonl").write_text(json.dumps(boot) + "\n")
            (folder / "events.jsonl").write_text(
                "".join(json.dumps(x) + "\n" for x in (boot, ack, ack, ack)) + '{"truncated"'
            )
            code = (Path(__file__).resolve().parents[1] / "box/status.py").read_text()
            code = code.replace('Path("/var/log/picarlink")', f"Path({tmp!r})")
            sink = io.StringIO()
            with patch("sys.argv", ["picarlink-status", "--all", "--raw"]), contextlib.redirect_stdout(sink):
                exec(compile(code, "status.py", "exec"), {})
            rows = [json.loads(x) for x in sink.getvalue().splitlines()]
            self.assertEqual([x["event"] for x in rows], ["boot", "input_ack", "input_ack", "input_ack"])
            self.assertTrue(all(x["boot"] == 3 for x in rows))
