#!/usr/bin/python3 -I
# SPDX-License-Identifier: 0BSD
"""Read-only preflight by default. --write creates only the local application settings."""

import argparse
import os
from pathlib import Path
import platform
import re
import secrets
import shutil
import subprocess
import tempfile

CONFIG = Path("/etc/picarlink/settings")
BASE = Path("/usr/libexec/picarlink")
CONTROLLER = "1000480000.usb"


def settings(country, channel, profile, previous=""):
    if not re.fullmatch("[A-Z]{2}", country) or channel not in (1, 6, 11):
        raise ValueError("Select a valid local country code and channel")
    if profile not in ("generic", "peugeot-ivi"):
        match = re.fullmatch(r"pixels-([1-9][0-9]{2,3})x([1-9][0-9]{2,3})", profile)
        if not match:
            raise ValueError("Choose generic, peugeot-ivi or pixels-WxH")
        w, h = map(int, match.groups())
        if not (640 <= w <= 1920 and 360 <= h <= 1080 and w % 2 == h % 2 == 0):
            raise ValueError("Pixel profiles require even dimensions from 640x360 through 1920x1080")
    saved = re.search("^PI_BOX_DEVICE_ID=([0-9a-f]{10})$", previous, re.MULTILINE)
    if previous and not saved:
        raise ValueError("Existing settings have an invalid identifier. Restore them before continuing.")
    device = saved[1] if saved else secrets.token_hex(5)
    return (
        f"PI_BOX_COUNTRY={country}\nPI_BOX_CHANNEL={channel}\n"
        f"PI_BOX_PROFILE={profile}\nPI_BOX_DEVICE_ID={device}\n"
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--check", action="store_true", help="Only check hardware and services")
    action.add_argument(
        "--write", action="store_true", help="Write settings after checks. No services started."
    )
    parser.add_argument("--country", help="Current two-letter Wi-Fi regulatory country")
    parser.add_argument("--channel", type=int, choices=[1, 6, 11], default=6)
    parser.add_argument("--profile", help="generic, peugeot-ivi or pixels-WxH")
    args = parser.parse_args()
    os.umask(0o077)
    if os.geteuid() != 0:
        parser.error("Run as root on the idle Pi, with a separate Ethernet connection.")
    if args.write and (not args.country or not args.profile):
        parser.error("--write needs --country and --profile")
    if CONFIG.is_symlink() or CONFIG.parent.is_symlink():
        parser.error("Unexpected configuration path")
    current = CONFIG.read_text("ascii") if CONFIG.exists() else ""
    try:
        payload = settings(args.country, args.channel, args.profile, current) if args.write else None
    except ValueError as exc:
        parser.error(str(exc))

    problems = []
    if platform.machine() != "aarch64":
        problems.append("Use the 64-bit OS on a Raspberry Pi 5.")
    expected = {
        "/proc/device-tree/model": "Raspberry Pi 5 Model B",
        "/proc/device-tree/axi/usb@480000/dr_mode": "otg",
        "/proc/device-tree/axi/usb@480000/role-switch-default-mode": "peripheral",
        f"/sys/class/usb_role/{CONTROLLER}-role-switch/role": "device",
        f"/sys/class/udc/{CONTROLLER}/state": "not attached",
        "/sys/class/net/eth0/carrier": "1",
    }
    for name, wanted in expected.items():
        try:
            value = Path(name).read_text().strip("\x00\n")
            if value == wanted or (name.endswith("/model") and value.startswith(wanted)):
                continue
        except OSError:
            pass
        problems.append(f"Check {name} (expected {wanted}).")
    if Path(f"/sys/bus/platform/devices/{CONTROLLER}/of_node").resolve() != Path(
        "/sys/firmware/devicetree/base/axi/usb@480000"
    ):
        problems.append("DWC2 controller does not match the Pi 5 device tree.")
    for resource in [
        "/sys/class/net/wlan0",
        "/sys/kernel/config/device-tree/overlays",
        "/sys/bus/platform/drivers/dwc2/bind",
        "/sys/bus/platform/drivers/dwc2/unbind",
        "/usr/share/fonts/truetype/wqy/wqy-microhei.ttc",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        BASE / "sender",
    ]:
        if not Path(resource).exists():
            problems.append(f"Missing {resource}")
    for utility in (
        "hostapd",
        "hostapd_cli",
        "dnsmasq",
        "nft",
        "ip",
        "iw",
        "nmcli",
        "avahi-browse",
        "modprobe",
        "vcgencmd",
        "systemctl",
        "rfkill",
    ):
        if not shutil.which(utility):
            problems.append(f"Missing {utility}")
    if shutil.which("systemctl"):
        for unit in (
            "bluetooth",
            "hostapd",
            "dnsmasq",
            "pi-box-car",
            "pi-box-radio",
            "picarlink-car",
            "picarlink-ap",
            "picarlink-radio",
            "picarlink-log",
        ):
            if subprocess.run(["systemctl", "is-active", "--quiet", unit]).returncode == 0:
                problems.append(f"Stop {unit}.service while configuring the dedicated board.")
        state = subprocess.run(
            ["systemctl", "is-enabled", "bluetooth.service"], capture_output=True, text=True
        )
        if state.stdout.strip() not in ("masked", "not-found") and state.returncode != 4:
            problems.append("Reserve the onboard Bluetooth adapter. See the installation guide.")
    if shutil.which("nmcli"):
        state = subprocess.run(
            ["nmcli", "-g", "GENERAL.STATE", "device", "show", "wlan0"], capture_output=True, text=True
        )
        if state.returncode or state.stdout.split()[:1] != ["10"]:
            problems.append("NetworkManager must leave wlan0 unmanaged.")
    if shutil.which("iw") and args.write:
        domain = subprocess.run(["iw", "reg", "get"], text=True, capture_output=True)
        if f"country {args.country}:" not in domain.stdout:
            problems.append(
                "Wi-Fi country differs from the system setting. Check raspi-config and iw reg get."
            )
    if shutil.which("nft") and subprocess.run(["nft", "--check", "-f", str(BASE / "wlan.nft")]).returncode:
        problems.append("The application firewall does not validate.")
    for path in Path("/sys/kernel/config/usb_gadget").glob("*/UDC"):
        if path.read_text().strip() == CONTROLLER:
            problems.append("Another USB gadget is bound to the Pi 5 controller.")
    lock = Path("/run/picarlink/display.lock")
    if lock.is_file():
        import fcntl

        try:
            with lock.open("rb") as handle:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            problems.append("Stop the bench preview first.")
    if problems:
        raise SystemExit("\n".join(problems))
    if payload is not None:
        CONFIG.parent.mkdir(mode=0o700, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=CONFIG.parent, delete=False, mode="w", encoding="ascii") as f:
            f.write(payload)
            f.flush()
            os.fsync(f.fileno())
        Path(f.name).replace(CONFIG)
        print("Settings written. Start picarlink.target when ready.")
    else:
        print("Board preflight passed. No settings changed.")


if __name__ == "__main__":
    main()
