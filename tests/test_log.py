# SPDX-License-Identifier: 0BSD
from pathlib import Path
from tempfile import TemporaryDirectory
import json
import sys
import uuid
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "box"))
import logbook
from logbook import History, usb_bus_events


class BootHistoryTest(unittest.TestCase):
    def test_usb_wait_after_controller_was_already_removed(self):
        # A queued timeout and return to device mode can precede the log reader.
        messages = iter(["usb_switch", "usb_host", "usb_wait", "usb_device"])
        hub = [Path("/sys/bus/platform/devices/1000480000.usb/usb7")]

        def receive(_):
            event = next(messages, None)
            if event == "usb_wait":
                hub.clear()
            if event is None:
                set_handler.call_args.args[1]()
                raise logbook.socket.timeout()
            return json.dumps(["usb", event, {}]).encode()

        def output(args, **_):
            if args[0] != "/usr/bin/journalctl":
                raise FileNotFoundError()
            self.assertIn("usb 7-1", args[-1])
            return json.dumps(
                {
                    "__MONOTONIC_TIMESTAMP": "10008000",
                    "MESSAGE": "usb 7-1: device descriptor read/64, error -71",
                }
            ).encode()

        with (
            TemporaryDirectory() as tmp,
            patch.object(logbook, "DIR", Path(tmp)),
            patch.object(logbook, "SOCKET", str(Path(tmp) / "events")),
            patch("logbook.signal.signal") as set_handler,
            patch("logbook.os.umask"),
            patch("logbook.os.chmod"),
            patch("logbook.os.getenv", return_value=None),
            patch("logbook.socket.socket") as sock,
            patch("logbook.time.monotonic", return_value=10),
            patch("logbook.subprocess.check_output", side_effect=output),
            patch.object(Path, "glob", lambda p, pattern: iter(hub if pattern == "usb[0-9]*" else [])),
            patch.object(Path, "read_text", lambda p: str(uuid.uuid4()) if p.name == "boot_id" else "0"),
        ):
            sock.return_value.recv.side_effect = receive
            logbook.main()
            rows = [json.loads(x) for x in (Path(tmp) / "latest/events.jsonl").read_bytes().splitlines()]
            self.assertEqual(
                [(x["type"], x["errno"], x["elapsed_ms"]) for x in rows if x["event"] == "usb_bus"],
                [(2, 71, 8)],
            )
            self.assertEqual(rows[-1]["invalid"], 0)

    def test_no_device_names_or_old_errors_in_host_timeout(self):
        lines = [
            (3, "usb 1-1: device descriptor read/64, error -71"),
            (15, "usb 2-1: device descriptor read/64, error -71"),
            (16, "usb 1-1: new high-speed USB device number 2 using dwc2"),
            (17, "usb 1-1: Product: private"),
            (18, "usb 1-1: device descriptor read/64, error -110"),
            (20, "usb usb1-port1: unable to enumerate USB device"),
        ]
        data = "\n".join(json.dumps({"__MONOTONIC_TIMESTAMP": str(t * 1000), "MESSAGE": m}) for t, m in lines)
        self.assertEqual(
            list(usb_bus_events(data, 1, 10)),
            [
                {"type": 1, "errno": 0, "elapsed_ms": 6},
                {"type": 2, "errno": 110, "elapsed_ms": 8},
                {"type": 4, "errno": 0, "elapsed_ms": 10},
            ],
        )

    def test_pi5_role_diagnostics_are_numeric_and_not_failures(self):
        with TemporaryDirectory() as tmp:
            log = History(Path(tmp), uuid.uuid4())
            for event, fields in [
                ("usb_bound", dict(active=0, ready=1, ms=1500)),
                ("iap", dict(stage=64, ms=1500)),
                ("iap", dict(stage=65, tx=1)),
                ("iap", dict(stage=66, active=1, count=4, ready=0, online=0)),
                ("role_ack", dict(code=2, ready=1, errno=0)),
                ("usb_host", dict(role=2, ready=1, speed=480, ms=90)),
                ("usb_port", dict(role=2, ready=1, connected=0)),
                ("usb_peer", dict(count=3, type=0, ready=1, online=1)),
                ("usb_bulk", dict(ready=1, channel=0, type=0, online=1)),
                ("usb_wait", dict(count=0, errors=0, ms=20000)),
            ]:
                self.assertTrue(log.write("usb", event, fields))
            self.assertFalse(log.write("usb", "usb_peer", {"serial": 42}))
            log.close()
            rows = [json.loads(line) for line in log.active.read_bytes().splitlines()]
            self.assertEqual(len(rows), 10)
            self.assertNotIn("failure", [r["event"] for r in rows])

    def test_rotation(self):
        with TemporaryDirectory() as tmp:
            base = Path(tmp)
            (base / "unrelated").mkdir()
            for n in range(57):
                boot = uuid.uuid4()
                log = History(base, boot, limit=500)
                log.write("os", "boot", {"count": n})
                self.assertFalse(log.write("iccoa", "pairing", {"pin": 123456}))
                self.assertFalse(log.write("iccoa", "pairing", {"count": "password"}))
                self.assertFalse(log.write("iccoa", "error with private data", {}))
                for _ in range(35):
                    log.write("iccoa", "stats", {"frames": 100})
                log.close()
                with log.active.open("ab") as f:
                    f.write(b'{"broken"')
                log = History(base, boot, limit=500)
                self.assertTrue(log.write("os", "logger", {"restarts": 1}))
                log.close()
            entries = sorted(base.glob("[0-9]*-*"))
            self.assertEqual(len(entries), 40)
            self.assertEqual(json.loads((entries[0] / "start.jsonl").read_text())["count"], 17)
            self.assertEqual((base / "latest").resolve(), entries[-1])
            self.assertTrue((base / "unrelated").exists())
            for folder in entries:
                for file in folder.glob("*.jsonl"):
                    self.assertLessEqual(file.stat().st_size, 500)
                    for row in file.read_text().splitlines():
                        self.assertIn(json.loads(row)["event"], {"boot", "logger", "stats"})


if __name__ == "__main__":
    unittest.main()
