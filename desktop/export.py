# SPDX-License-Identifier: 0BSD
"""Export the Pi's numeric event history over verified SSH, without raw journals or pairing files."""

from collections import Counter
import argparse
import datetime as dt
import json
from connection import ssh_args
from pathlib import Path
import subprocess
from vehicle_log import vehicle_report

parser = argparse.ArgumentParser()
parser.add_argument("--host", required=True, help="Configured OpenSSH alias or user@host")
args = parser.parse_args()
cmd = ssh_args(args.host)
out = Path(__file__).resolve().parents[1] / "reports" / dt.datetime.now().strftime("boots-%Y%m%d-%H%M%S")
summary = subprocess.check_output(cmd + ["sudo -n /usr/sbin/picarlink-status --list"], timeout=90).decode(
    "utf-8"
)
out.mkdir(mode=0o700, exist_ok=False, parents=True)
(out / "status.txt").write_text(summary, encoding="utf-8")
print(summary)
results = []
boot = None
preview = False
proc = subprocess.Popen(cmd + ["sudo -n /usr/sbin/picarlink-status --all --raw"], stdout=subprocess.PIPE)
with (out / "events.jsonl").open("wb") as dest:
    for line in proc.stdout:
        row = json.loads(line)
        if row["boot"] != boot:
            boot = row["boot"]
            preview = False
            count = Counter()
            results.append(
                {"boot": boot, "counts": count, "usb_budget_ma": [], "failures": [], "min_mv": None}
            )
        src, event = row["source"], row["event"]
        if src == "bench":
            if event in ("preview_start", "preview_stop"):
                preview = event == "preview_start"
        if src == "os" and "budget_ma" in row:
            results[-1]["boot_budget_ma"] = row["budget_ma"]
        if src == "os" and event == "power" and row.get("mv"):
            results[-1]["min_mv"] = min(results[-1]["min_mv"] or row["mv"], row["mv"])
        if src == "usb" and "ma" in row:
            results[-1]["usb_budget_ma"].append(row["ma"])
        name = src + "." + event
        if src == "bench" or preview and src in ("input", "bridge", "iccoa", "radio", "audio", "video"):
            name = "preview/" + name
        count[name] += 1
        if event in ("failure", "media_timeout", "backpressure") and len(results[-1]["failures"]) < 50:
            results[-1]["failures"].append(row)
        dest.write(line)
if proc.wait() != 0:
    raise SystemExit("Incomplete export, please retry.")
(out / "summary.json").write_text(json.dumps(results, indent=2), encoding="utf-8")
with (out / "events.jsonl").open("rb") as records:
    (out / "vehicle.txt").write_text(vehicle_report(map(json.loads, records)), encoding="utf-8-sig")
print(out)
print("USB / CarPlay: vehicle.txt")
