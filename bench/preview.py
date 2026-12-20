# SPDX-License-Identifier: GPL-3.0-only
"""Run interactively over an SSH stdio channel, only on the bench."""

import fcntl
import os
from pathlib import Path
import select
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
from types import SimpleNamespace

sys.path[:0] = [str(Path(__file__).resolve().parents[i]) for i in (0, 1)]
from logbook import emit
from vehicle import sim, armed

os.umask(0o077)
if Path("/etc/picarlink/settings").is_file():
    for setting in Path("/etc/picarlink/settings").read_text().splitlines():
        if setting.startswith("PI_BOX_PROFILE="):
            os.environ["PI_BOX_PROFILE"] = setting.split("=", 1)[1]
run = Path("/run/picarlink")
lock = (run / "display.lock").open("a")
fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
state = Path("/sys/class/udc/1000480000.usb/state")
role = Path("/sys/class/usb_role/1000480000.usb-role-switch/role")
if state.read_text().strip() != "not attached" or role.read_text().strip() != "device":
    raise SystemExit("USB in use")
done = threading.Event()
outlock = threading.Lock()
wide = sys.argv[1:] == ["--wide"]
width, height = (1920, 640) if wide else (1280, 720)
profile = os.environ.get("PI_BOX_PROFILE", "peugeot-ivi")
pixels = (wide and profile == "peugeot-ivi") or profile == f"pixels-{width}x{height}"
last_check = 0


def publish(kind, payload):
    with outlock:
        if not done.is_set():
            sys.stdout.buffer.write(struct.pack(">BI", kind, len(payload)) + payload)
            sys.stdout.buffer.flush()


def video(self):
    try:
        self.sock.settimeout(6)
        conn, _ = self.sock.accept()
        with conn:
            conn.settimeout(8)
            while not done.is_set() and not self.stop.is_set():
                header = conn.recv(128, socket.MSG_WAITALL)
                while header and len(header) < 128:
                    part = conn.recv(128 - len(header))
                    if not part:
                        return
                    header += part
                if len(header) != 128:
                    return
                length = struct.unpack_from("<I", header)[0]
                if length > 4 * 1024 * 1024:
                    return
                payload = bytearray()
                while len(payload) < length:
                    part = conn.recv(length - len(payload))
                    if not part:
                        return
                    payload.extend(part)
                if header[4] == 1:
                    publish(1, payload)
                elif header[4] == 0:
                    publish(2, vehicle._test_stream.update(bytes(payload)))
    except OSError:
        pass
    finally:
        done.set()


def audio(self):
    try:
        while not done.is_set() and not self.stop.is_set():
            try:
                pkt = self.rx.recv(4096)
            except socket.timeout:
                continue
            if len(pkt) == 1420 and pkt[1] & 127 == 100:
                publish(3, pkt[12:])
    except OSError:
        done.set()


sim.ScreenChannel.run = video
sim.AudioStream._count = audio
with tempfile.TemporaryDirectory(prefix="preview-", dir=run) as tmp, socket.socket() as listen:
    listen.bind(("127.0.0.1", 0))
    listen.listen(1)
    listen.settimeout(9)
    env = dict(
        os.environ,
        PI_BOX_PREVIEW="1",
        RASCAR_HAP_STORE=tmp + "/identity",
        RASCAR_PHONE_RING="off",
        RASCAR_NOWPLAYING="off",
        RASCAR_CARPLAY_MIC="off",
        RASCAR_CARPLAY_AUDIO="on",
        TOKIO_WORKER_THREADS="2",
    )
    emit("bench", "preview_start")
    proc = subprocess.Popen(
        ["/usr/libexec/picarlink/sender", "--carplay-endpoint", "127.0.0.1:" + str(listen.getsockname()[1])],
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        conn, _ = listen.accept()
        vehicle = sim.Session(
            conn,
            SimpleNamespace(
                width=width,
                height=height,
                jaguar_audio_trap=True,
                audio_setup_delay=0,
                expect_handback=False,
                trap_teardown_secs=2,
                request_ui_after=0,
            ),
        )
        threading.Thread(target=vehicle.serve, daemon=True).start()
        if not armed.wait(8):
            raise SystemExit("HID setup failed")
        publish(4, b"\x03")
        pending = b""
        last_live = time.monotonic()
        while not done.is_set() and proc.poll() is None and not vehicle.dead:
            now = time.monotonic()
            if now - last_live > 12:
                break
            if now - last_check > 0.4:
                last_check = now
                if state.read_text().strip() != "not attached" or role.read_text().strip() != "device":
                    break
            if not select.select([0], [], [], 0.2)[0]:
                continue
            raw = os.read(0, 4096)
            if not raw:
                break
            pending += raw
            last_live = now
            while len(pending) >= 6:
                kind, code, x, y = struct.unpack(">BBHH", pending[:6])
                pending = pending[6:]
                if kind == 0:
                    continue
                if kind == 1 and code in (0, 1, 2) and max(x, y) <= 32767:
                    if pixels:
                        value = struct.pack("<BHH", int(code != 1), x * width // 32768, y * height // 32768)
                        vehicle.send_event_command({"type": "hidSendReport", "hidReport": value})
                    else:
                        value = struct.pack("<BBHH", 1, int(code != 1), x, y)
                        vehicle.send_event_command(
                            {"type": "hidSendReport", "uuid": "screen1", "hidReport": value}
                        )
                elif kind == 2 and code in (1, 2, 4, 8, 16, 32, 64):
                    uuid = "buttons" if code == 64 else 88
                    for b in (1 if code == 64 else code, 0):
                        vehicle.send_event_command(
                            {"type": "hidSendReport", "uuid": uuid, "hidReport": bytes([b])}
                        )
                elif kind == 3:
                    vehicle.send_event_command({"type": "forceKeyFrame"})
                else:
                    done.set()
                    break
                publish(5, bytes([kind, code]))
    finally:
        done.set()
        proc.terminate()
        try:
            proc.wait(3)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
        emit("bench", "preview_stop")
