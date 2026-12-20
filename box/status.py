#!/usr/bin/python3
# SPDX-License-Identifier: 0BSD
import argparse
import json
from pathlib import Path
import subprocess

parser = argparse.ArgumentParser(description="Pi 5 CarLink diagnostics")
parser.add_argument("-b", "--boot", type=int, default=0, help="0 current, -1 previous, -2 two boots back")
parser.add_argument("--list", action="store_true")
parser.add_argument("--all", action="store_true")
parser.add_argument("--raw", action="store_true")
args = parser.parse_args()
root = Path("/var/log/picarlink")
paths = sorted(p for p in root.glob("[0-9]*-*") if p.is_dir())
if not paths:
    raise SystemExit("No history")
if not args.all and not args.list:
    if args.boot > 0 or args.boot <= -len(paths):
        raise SystemExit("Boot not available")
    paths = [paths[args.boot - 1]]
if not args.raw and not args.list:
    for unit in ("picarlink-log", "picarlink-car", "picarlink-ap", "picarlink-radio"):
        output = subprocess.run(
            ["systemctl", "show", unit, "-p", "ActiveState", "-p", "NRestarts"],
            capture_output=True,
            text=True,
        )
        print(unit, " ".join(output.stdout.splitlines()))
    print("root", subprocess.check_output(["findmnt", "-n", "-o", "SOURCE", "/"], text=True).strip())
    for pattern in ("/sys/class/usb_role/*/role", "/sys/class/udc/*/state"):
        for p in Path("/").glob(pattern[1:]):
            try:
                print("usb", p.name, p.read_text().strip())
            except FileNotFoundError:
                pass  # DWC2 was reprobed between glob and read.
    print(subprocess.check_output(["vcgencmd", "get_throttled"], text=True).strip())
for idx, path in enumerate(paths):
    rows = []
    for name in ["start.jsonl", "previous.jsonl", "events.jsonl"]:
        file = path / name
        if not file.exists():
            continue
        for line in file.read_bytes().splitlines():
            try:
                row = json.loads(line)
            except (ValueError, UnicodeError):
                continue
            # Only start.jsonl may duplicate the boot row. Simultaneous HID
            # acknowledgements can share the same monotonic millisecond.
            if rows and row.get("event") == "boot" and rows[0] == row:
                continue
            rows.append(row)
    if args.list:
        if not rows:
            continue
        print(
            path.name[:10],
            f"{rows[-1]['up_ms'] / 1000:.1f}s",
            "clean"
            if rows[-1]["event"] == "shutdown"
            else "active"
            if path == (root / "latest").resolve()
            else "no shutdown marker",
            "errors",
            sum(r["event"] == "failure" for r in rows),
            "throttled",
            max(r.get("throttled", 0) for r in rows),
            "video",
            max(r.get("output_frames", 0) for r in rows),
        )
        continue
    if not args.raw:
        print(f"\nBoot {path.name[:10]}")
    for r in rows:
        if args.raw:
            r.pop("utc", None)
            print(json.dumps(dict(boot=int(path.name[:10]), **r), separators=(",", ":")))
        else:
            print(
                "%9.3f  %-8s  %-18s" % (r["up_ms"] / 1000, r["source"], r["event"]),
                " ".join(f"{k}={v}" for k, v in r.items() if k not in {"source", "event", "utc", "up_ms"}),
            )
