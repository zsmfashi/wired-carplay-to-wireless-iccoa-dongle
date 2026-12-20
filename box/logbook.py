# SPDX-License-Identifier: 0BSD
"""Power-loss tolerant per-boot history. All payload values must be numeric or enumerated."""

import fcntl
import json
import os
from pathlib import Path
import re
import signal
import socket
import subprocess
import time
import uuid

DIR = Path("/var/log/picarlink")
SOCKET = "/run/picarlink/events"
KEEP = 40
LIMIT = 2 * 1024 * 1024
BOOT = re.compile(r"^(\d{10})-([0-9a-f]{32})$")
EVENTS = set(
    """boot shutdown logger health power ready retry stopped start connected disconnected
ble_adv ble_connected ble_info ap_ready wifi_client pairing pairing_expired authenticated control
rtsp_play uibc_up uibc_down media media_timeout packet_loss first_video first_audio video_config
video_sent audio_sent audio_format screen_start screen_stop pin_screen waiting_screen phone_screen
role_ack usb_port usb_peer usb_bulk usb_wait usb_bus display_request input_drop input_layout input_report
touch key input_ack input_mode keyframe preview_start preview_stop enumeration discovery role_read role_stay usb_device usb_bound usb_switch usb_host usb_reset iap ncm carplay car_display
audio_setup microphone backpressure input_unmapped failure test service stats silence""".split()
)
SOURCES = set("os radio iccoa usb car video audio input bridge bench".split())
NUMBERS = set(
    """errno code count drops retries stage ms elapsed_ms port channel connected clients ready
temp_mc throttled mem_kb undervolt nvme boot_mode role online mtu seq rx tx lost bytes packets frames
idr fps_x100 pts width height fps rate channels samples nonzero peak underruns codec type action
active pressed touches keys missed xrun queued timeout seconds restarts invalid skipped sessions dpi
ma budget_ma usb_overcurrent mv speed state input_frames output_frames input_bytes output_bytes crc_errors gaps headers signals repeats
audio_packets audio_bytes video_packets video_bytes control_packets rtp_packets errors""".split()
)


def emit(source, event, **numbers):
    # Logging must never block media or print unsanitised exceptions.
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as sock:
            sock.setblocking(False)
            sock.sendto(json.dumps([source, event, numbers]).encode(), SOCKET)
    except (OSError, ValueError, TypeError):
        pass


class History:
    def __init__(self, base, boot, keep=KEEP, limit=LIMIT):
        self.limit = limit
        base.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.lock = (base / ".lock").open("a")
        fcntl.flock(self.lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        entries = sorted(
            p for p in base.iterdir() if BOOT.fullmatch(p.name) and not p.is_symlink() and p.is_dir()
        )
        ident = uuid.UUID(str(boot)).hex
        if entries and entries[-1].name[11:] == ident:
            self.path = entries[-1]
        else:
            number = int(entries[-1].name[:10]) + 1 if entries else 1
            self.path = base / f"{number:010}-{ident}"
            self.path.mkdir(mode=0o700)
            entries.append(self.path)
        for old in entries[:-keep]:
            for name in ["events.jsonl", "previous.jsonl", "start.jsonl"]:
                (old / name).unlink(missing_ok=True)
            try:
                old.rmdir()
            except OSError:
                pass  # Never recursively remove unexpected files.
        self.active = self.path / "events.jsonl"
        link = base / ".latest.tmp"
        link.unlink(missing_ok=True)
        link.symlink_to(self.path.name)
        link.replace(base / "latest")
        for folder in [base, self.path]:
            fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY)
            os.fsync(fd)
            os.close(fd)
        self.last = 0.0
        self.file = self.active.open("a+b", buffering=0)
        if self.file.tell():
            # A power cut can leave an incomplete final JSON line.
            self.file.seek(-1, 2)
            if self.file.read(1) != b"\n":
                self.file.seek(max(0, self.file.tell() - 4096))
                pos = self.file.tell()
                self.file.truncate(pos + self.file.read().rfind(b"\n") + 1)
                self.file.seek(0, 2)

    def write(self, source, event, fields):
        if (
            not isinstance(source, str)
            or source not in SOURCES
            or not isinstance(event, str)
            or event not in EVENTS
        ):
            return False
        if not isinstance(fields, dict) or len(fields) > 24:
            return False
        if any(k not in NUMBERS or type(v) is not int or abs(v) >= 2**63 for k, v in fields.items()):
            return False
        now = time.monotonic()
        row = dict(up_ms=round(now * 1000), source=source, event=event, **fields)
        line = (json.dumps(row, separators=(",", ":")) + "\n").encode()
        if self.file.tell() + len(line) > self.limit:
            self.file.close()
            self.active.replace(self.path / "previous.jsonl")
            self.file = self.active.open("a+b", buffering=0)
        self.file.write(line)
        if event == "boot" and not (self.path / "start.jsonl").exists():
            with (self.path / "start.jsonl").open("xb") as f:
                f.write(line)
                f.flush()
                os.fsync(f.fileno())
        if now - self.last >= 3 or event in {
            "boot",
            "failure",
            "shutdown",
            "power",
            "rtsp_play",
            "carplay",
            "phone_screen",
            "preview_start",
            "preview_stop",
            "input_mode",
            "authenticated",
            "usb_switch",
            "usb_host",
            "usb_peer",
            "usb_wait",
            "usb_bulk",
        }:
            os.fdatasync(self.file.fileno())
            self.last = now
        return True

    def close(self):
        self.file.close()
        self.lock.close()


def usb_bus_events(data, bus, start_ms):
    # Only USB core's fixed status strings on this DWC2 port. Do not retain
    # descriptors, serial numbers or the unfiltered journal.
    for raw in data.splitlines():
        try:
            item = json.loads(raw)
            when = int(item["__MONOTONIC_TIMESTAMP"]) // 1000
            message = item["MESSAGE"]
        except (KeyError, TypeError, ValueError):
            continue
        if when < start_ms or not isinstance(message, str):
            continue
        prefix = next(
            (
                p
                for p in (f"usb {bus}-1: ", f"usb usb{bus}-port1: ", f"usb{bus}-port1: ")
                if message.startswith(p)
            ),
            None,
        )
        if not prefix:
            continue
        detail = message[len(prefix) :]
        for kind, pattern in enumerate(
            (
                "new ",
                "device descriptor read",
                "device not accepting address",
                "unable to enumerate",
                "Cannot enable",
                "USB disconnect",
                "reset ",
                "attempt power cycle",
                "over-current",
            ),
            1,
        ):
            if detail.startswith(pattern):
                error = re.search(r"error (-?[0-9]{1,4})\b", detail)
                yield {
                    "type": kind,
                    "errno": abs(int(error[1])) if error else 0,
                    "elapsed_ms": when - start_ms,
                }
                break


def main():
    os.umask(0o077)
    history = History(DIR, Path("/proc/sys/kernel/random/boot_id").read_text().strip())
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
    Path(SOCKET).unlink(missing_ok=True)
    sock.bind(SOCKET)
    os.chmod(SOCKET, 0o660)
    notify = os.getenv("NOTIFY_SOCKET")
    if notify:
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as out:
            out.sendto(b"READY=1", notify.replace("@", "\0", 1) if notify.startswith("@") else notify)
    done = False

    def stop(*_):
        nonlocal done
        done = True

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    try:
        mode = int.from_bytes(Path("/proc/device-tree/chosen/bootloader/boot-mode").read_bytes(), "big")
    except OSError:
        mode = 0
    supply = {}
    for name, field in [("max_current", "budget_ma"), ("usb_over_current_detected", "usb_overcurrent")]:
        try:
            raw = (Path("/proc/device-tree/chosen/power") / name).read_bytes()
            if len(raw) == 4:
                supply[field] = int.from_bytes(raw, "big")
        except OSError:
            pass
    history.write(
        "os",
        "logger" if (history.path / "start.jsonl").exists() else "boot",
        {
            **supply,
            "boot_mode": mode,
            "nvme": int(
                Path(
                    "/sys/dev/block/"
                    + str(os.major(os.stat("/").st_dev))
                    + ":"
                    + str(os.minor(os.stat("/").st_dev))
                )
                .resolve()
                .name.startswith("nvme")
            ),
        },
    )
    due = 0
    invalid = 0
    sock.settimeout(0.5)
    power_due = usb_due = 0
    power_old = usb_old = None
    host_since = host_bus = None
    alarm = next(Path("/sys/class/hwmon").glob("hwmon*/in0_lcrit_alarm"), None)
    role = Path("/sys/class/usb_role/1000480000.usb-role-switch/role")
    udc = Path("/sys/class/udc/1000480000.usb")
    usb_states = [
        "not attached",
        "attached",
        "powered",
        "reconnecting",
        "unauthenticated",
        "default",
        "addressed",
        "configured",
        "suspended",
    ]
    while not done:
        now = time.monotonic()
        usb_changed = False
        if now >= usb_due:
            usb_due = now + 0.45
            try:
                mode = role.read_text().strip()
                if mode == "host" and not udc.exists():
                    # Host-only DWC2 has no UDC. Observe its root port directly.
                    root = Path("/sys/bus/platform/devices/1000480000.usb")
                    port = next(root.glob("usb[0-9]*/[0-9]*-0:1.0/usb*-port1"), None)
                    if port is None:
                        raise FileNotFoundError()
                    s = (port / "state").read_text().strip()
                    host_bus = int(port.name[3:].split("-")[0])
                    peer = port.parents[1] / f"{host_bus}-1" / "speed"
                    speed = int(float(peer.read_text())) if peer.exists() else 0
                else:
                    s = (udc / "state").read_text().strip()
                    speed = {"full-speed": 12, "high-speed": 480}.get(
                        (udc / "current_speed").read_text().strip(), 0
                    )
                usb = (
                    usb_states.index(s) if s in usb_states else 9,
                    speed,
                    {"host": 2, "device": 1}.get(mode, 0),
                )
                if usb != usb_old:
                    history.write("usb", "service", dict(state=usb[0], speed=usb[1], role=usb[2]))
                    usb_changed = True
                    usb_old = usb
            except (OSError, ValueError, OverflowError):
                pass
        if now >= power_due or usb_changed:
            power_due = now + 2.5
            try:
                alarmed = int(alarm.read_text().strip()) if alarm else -1
                value = subprocess.check_output(
                    ["/usr/bin/vcgencmd", "get_throttled"], timeout=1, stderr=subprocess.DEVNULL
                )
                flags = int(value.split(b"=")[1], 0)
                bad = (alarmed, flags)
                if usb_changed or bad != power_old or now >= due:
                    voltage = subprocess.check_output(
                        ["/usr/bin/vcgencmd", "pmic_read_adc"], timeout=1, stderr=subprocess.DEVNULL
                    )
                    match = re.search(rb"EXT5V_V[^=]+=([\d.]+)V", voltage)
                    history.write(
                        "os",
                        "power",
                        dict(
                            mv=round(float(match.group(1)) * 1000) if match else 0,
                            undervolt=alarmed,
                            throttled=flags,
                        ),
                    )
                    power_old = bad
            except (OSError, subprocess.SubprocessError, IndexError, ValueError):
                pass
        if time.monotonic() >= due:
            stats = {"invalid": invalid}
            try:
                stats["temp_mc"] = int(Path("/sys/class/thermal/thermal_zone0/temp").read_text())
                stats["mem_kb"] = int(Path("/proc/meminfo").read_text().split("MemAvailable:")[1].split()[0])
                result = subprocess.check_output(
                    ["/usr/bin/vcgencmd", "get_throttled"], timeout=1, stderr=subprocess.DEVNULL
                ).strip()
                stats["throttled"] = int(result.split(b"=")[1], 0)
            except (OSError, subprocess.SubprocessError, IndexError, ValueError):
                stats["errors"] = 1
            history.write("os", "health", stats)
            due = time.monotonic() + 60
        try:
            source, event, fields = json.loads(sock.recv(2048))
            if not history.write(source, event, fields):
                invalid += 1
            elif source == "usb" and event == "usb_host":
                # The controller may already be back in device mode by the
                # time usb_wait is processed. Remember the bus while it exists.
                try:
                    root = Path("/sys/bus/platform/devices/1000480000.usb")
                    hub = next(root.glob("usb[0-9]*"), None)
                    if hub is not None:
                        host_bus = int(hub.name[3:])
                except (OSError, ValueError):
                    pass
            elif source == "usb" and event == "usb_device":
                host_since = host_bus = None
            elif source == "usb" and event == "usb_wait" and host_since is not None and host_bus is not None:
                # On a timeout, include even transient enumeration errors which
                # never lasted long enough to show up as a USB device in sysfs.
                try:
                    bus = host_bus
                    messages = subprocess.check_output(
                        [
                            "/usr/bin/journalctl",
                            "-k",
                            "-b",
                            "0",
                            "-n",
                            "32",
                            "--quiet",
                            "--no-pager",
                            "--output=json",
                            "--output-fields=MESSAGE",
                            "--grep",
                            f"^(usb {bus}-1|usb usb{bus}-port1|usb{bus}-port1): (new |device descriptor read|device not accepting address|unable to enumerate|Cannot enable|USB disconnect|reset |attempt power cycle|over-current)",
                        ],
                        timeout=1,
                        stderr=subprocess.DEVNULL,
                    )
                    for record in usb_bus_events(messages, bus, host_since):
                        history.write("usb", "usb_bus", record)
                except (OSError, subprocess.SubprocessError, ValueError):
                    pass
            elif event in {"failure", "usb_switch", "usb_bound", "disconnected", "media_timeout"}:
                if source == "usb" and event == "usb_switch":
                    host_since = round(time.monotonic() * 1000)
                    host_bus = None
                power_old = None
                power_due = 0
        except socket.timeout:
            pass
        except (ValueError, TypeError, RecursionError, UnicodeError):
            invalid += 1
    history.write("os", "shutdown", {"invalid": invalid})
    history.close()
    sock.close()


if __name__ == "__main__":
    main()
