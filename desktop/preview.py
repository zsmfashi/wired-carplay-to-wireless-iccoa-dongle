# SPDX-License-Identifier: 0BSD
"""Local, in-memory bench display. The only transport is verified SSH stdio."""

import argparse
import json
import array
from connection import ssh_args
from pathlib import Path
import queue
import shutil
import struct
import subprocess
import sys
import threading
import time

import av

parser = argparse.ArgumentParser()
parser.add_argument(
    "--check",
    action="store_true",
    help="Decode 3 frames, request an IDR and check audio framing without opening a window",
)
parser.add_argument("--host", required=True, help="Configured OpenSSH alias or user@host")
parser.add_argument(
    "--wide",
    dest="wide",
    action="store_true",
    help="Use the Peugeot IVI 1920x640 screen and pixel touch reports",
)
parser.add_argument("--sound", action="store_true", help="Restore preview audio at low volume")
parser.add_argument(
    "--test-toggle",
    action="store_true",
    help="Bench only. Invoke the play/pause button four times after automatic reconnection and record packet counts.",
)
args = parser.parse_args()
if not args.check:
    import tkinter as tk
    from PIL import Image, ImageTk
target = (1920, 640) if args.wide else (1280, 720)
av.logging.set_level(av.logging.PANIC)
cmd = ssh_args(args.host) + ["sudo -n /usr/sbin/picarlink-preview" + (" --wide" if args.wide else "")]
flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
pipe = subprocess.Popen(
    cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, creationflags=flags
)
running = True
photo = None
latest = None
player = None
frames = audios = audible = ack = modes = peak = 0
pending = queue.Queue(36)
figures = (0, time.monotonic())
held = False
rect = (0, 0, 1, 1)


def send(kind=0, code=0, x=0, y=0):
    global running
    if not running:
        return
    try:
        pipe.stdin.write(struct.pack(">BBHH", kind, code, x, y))
        pipe.stdin.flush()
    except (OSError, ValueError):
        running = False


def receive():
    global latest, frames, audios, audible, ack, modes, peak, running
    decoder = None
    try:
        while running:
            header = pipe.stdout.read(5)
            if len(header) != 5:
                break
            kind, n = struct.unpack(">BI", header)
            if n > 4194304 or n == 0:
                break
            payload = pipe.stdout.read(n)
            if len(payload) != n:
                break
            if kind == 1:
                decoder = av.CodecContext.create("h264", "r")
                decoder.thread_count = 1
                decoder.extradata = payload
            elif kind == 2 and decoder:
                try:
                    for frame in decoder.decode(av.Packet(payload)):
                        latest = frame
                        frames += 1
                except av.error.InvalidDataError:
                    continue
            elif kind == 3 and n == 1408:
                audios += 1
                if any(payload):
                    audible += 1
                    v = array.array("h", payload)
                    if sys.byteorder == "little":
                        v.byteswap()
                    peak = max(peak, abs(min(v)), max(v))
                if player is not None:
                    try:
                        pending.put_nowait(payload)
                    except queue.Full:
                        pass
            elif kind == 4:
                modes = payload[0]
            elif kind == 5:
                ack += 1
    except (OSError, ValueError):
        pass
    finally:
        running = False


def output():
    while running:
        try:
            block = pending.get(timeout=0.3)
        except queue.Empty:
            continue
        dest = player
        if dest and dest.poll() is None:
            try:
                dest.stdin.write(block)
                dest.stdin.flush()
            except (OSError, ValueError):
                pass


def toggle_sound():
    global player
    if player is not None:
        dest, player = player, None
        if dest.poll() is None:
            dest.terminate()
        sound.config(text="开启声音")
        return
    try:
        player = subprocess.Popen(
            [
                shutil.which("ffplay") or "ffplay",
                "-nodisp",
                "-autoexit",
                "-loglevel",
                "error",
                "-volume",
                "22",
                "-analyzeduration",
                "0",
                "-probesize",
                "4096",
                "-f",
                "s16be",
                "-ar",
                "48000",
                "-ac",
                "2",
                "-i",
                "pipe:0",
            ],
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=flags,
        )
        sound.config(text="静音")
    except OSError:
        sound.config(text="找不到 ffplay")


def finish():
    global running, latest, photo
    running = False
    if player is not None:
        toggle_sound()
    try:
        pipe.stdin.close()
        pipe.wait(3)
    except (subprocess.TimeoutExpired, OSError):
        pipe.terminate()
    latest = photo = None


threading.Thread(target=receive, daemon=True).start()
if args.check:
    start = time.monotonic()
    requested = False
    try:
        while running and time.monotonic() - start < 12:
            if frames and modes == 3 and not requested:
                send(3)
                requested = True
            if ack and frames >= 3 and audios >= 3 and time.monotonic() - start > 2.3:
                break
            time.sleep(0.05)
        print(
            dict(
                frames=frames,
                audio_packets=audios,
                hid_devices=modes,
                command_ack=ack,
                size=[latest.width, latest.height] if latest else None,
            )
        )
        if not (
            ack and frames >= 3 and audios >= 3 and modes == 3 and (latest.width, latest.height) == target
        ):
            raise SystemExit(1)
    finally:
        finish()
    raise SystemExit()

root = tk.Tk()
root.title("Pi CarLink  ·  标致 IVI 车机  1920×640" if args.wide else "Pi CarLink  ·  CarPlay 台架预览")
root.configure(bg="#0c1826")
w = min(
    1536 if args.wide else 1120,
    int(root.winfo_screenwidth() * 0.85),
    int((root.winfo_screenheight() - 230) * target[0] / target[1]),
)
w = max(640, w)
root.geometry(f"{w}x{w * target[1] // target[0] + 124}")
root.minsize(640, 340 if args.wide else 484)
font = ("Microsoft YaHei UI", 10)
header = tk.Frame(root, bg="#162b41")
header.pack(side="top", fill="x")
tk.Label(
    header, text="Pi CarLink   /   模拟车机", fg="#65e3ce", bg="#162b41", font=font, padx=16, pady=10
).pack(side="left")
info = tk.Label(header, text="正在连接树莓派", font=font, bg="#162b41", fg="#d5e4ef", padx=14)
info.pack(side="right")
bar = tk.Frame(root, bg="#162b41")
bar.pack(side="bottom", fill="x")
hint = tk.Label(
    root,
    text="解锁手机并打开蓝牙和 Wi-Fi，选择 Pi CarLink。无需手动连接热点。",
    font=font,
    fg="#c7d6e8",
    bg="#0c1826",
    pady=5,
)
hint.pack(side="bottom", fill="x")
screen = tk.Canvas(root, bg="#0c1826", highlightthickness=0)
screen.pack(fill="both", expand=True)
view = screen.create_image(0, 0, anchor="nw")
for text, code in [("返回", 64), ("上一首", 2), ("播放 / 暂停", 4), ("下一首", 1)]:
    button = tk.Button(
        bar,
        text=text,
        command=lambda k=code: send(2, k),
        font=font,
        relief="flat",
        fg="#eaf3ff",
        bg="#254360",
        activebackground="#65e3ce",
        padx=14,
    )
    button.pack(side="left", padx=5, pady=7)
    if code == 4:
        toggle_button = button
sound = tk.Button(
    bar, text="开启声音", command=toggle_sound, font=font, relief="flat", fg="#092e35", bg="#65e3ce", padx=14
)
sound.pack(side="right", padx=8, pady=7)
tk.Button(
    bar,
    text="刷新画面",
    command=lambda: send(3),
    font=font,
    relief="flat",
    fg="#eaf3ff",
    bg="#254360",
    padx=10,
).pack(side="right", padx=4, pady=7)
seen = -1
last_screen = (0, 0)
last_motion = 0
last_heartbeat = 0


def pointer(event, action):
    global held, last_motion
    x, y, w, h = rect
    if action == 0:
        if not (x <= event.x < x + w and y <= event.y < y + h):
            return
        held = True
    elif not held:
        return
    if action == 2:
        if time.monotonic() - last_motion < 0.018:
            return
        last_motion = time.monotonic()
    elif action == 1:
        held = False
    send(
        1,
        action,
        min(32767, max(0, (event.x - x) * 32768 // w)),
        min(32767, max(0, (event.y - y) * 32768 // h)),
    )


def redraw():
    global photo, rect, seen, figures, last_screen, peak, last_heartbeat
    if not running:
        screen.itemconfigure(view, image="")
        photo = None
        info.config(text="连接已结束")
        hint.config(text="请确认树莓派网线已接好、USB 未连接车机，关闭本窗口后重试。")
        return
    now = time.monotonic()
    if now - last_heartbeat >= 2:
        last_heartbeat = now
        send()
    dims = screen.winfo_width(), screen.winfo_height()
    current = latest
    if current and dims[0] > 12 and dims[1] > 12 and (seen != frames or last_screen != dims):
        seen = frames
        last_screen = dims
        ratio = min(dims[0] / current.width, dims[1] / current.height)
        iw, ih = round(current.width * ratio), round(current.height * ratio)
        x, y = (dims[0] - iw) // 2, (dims[1] - ih) // 2
        rect = x, y, iw, ih
        photo = ImageTk.PhotoImage(current.to_image().resize((iw, ih), Image.Resampling.BILINEAR))
        screen.coords(view, x, y)
        screen.itemconfigure(view, image=photo)
    if now - figures[1] >= 1:
        fps = (frames - figures[0]) / (now - figures[1])
        figures = frames, now
        info.config(
            text=f"{fps:.0f} 帧/秒     音频峰值 {min(100, round(peak * 100 / 32768))}%     HID {modes}     应答 {ack}"
        )
        if testing:
            hint.config(text="正在验证播放与暂停，音乐会短暂响起。测试完成后可继续操作。")
        elif fps > 10 or audible:
            note = "静止画面可以是 0 帧/秒。" if fps < 1 else "点击或拖动画面可操作手机。"
            hint.config(text=note + "下方按钮模拟车机按键。" + ("已开启声音。" if player else "预览已静音。"))
        if player and player.poll() is not None:
            toggle_sound()
            sound.config(text="声音不可用")
        peak = 0
    root.after(16, redraw)


screen.bind("<ButtonPress-1>", lambda e: pointer(e, 0))
screen.bind("<B1-Motion>", lambda e: pointer(e, 2))
screen.bind("<ButtonRelease-1>", lambda e: pointer(e, 1))
threading.Thread(target=output, daemon=True).start()
testing = args.test_toggle
if testing:
    samples = []

    def probe():
        global testing
        if not running:
            testing = False
            return
        if not samples and (modes != 3 or frames < 85 or audios < 900):
            testing = False
            return
        toggle_button.invoke()

        def measure():
            start = (audios, audible, ack)

            def result():
                global testing
                samples.append(
                    dict(
                        packets=audios - start[0],
                        nonzero=audible - start[1],
                        video_total=frames,
                        acks_total=ack,
                    )
                )
                if len(samples) < 4 and running:
                    root.after(250, probe)
                    return
                testing = False
                states = [s["nonzero"] >= 280 for s in samples]
                passed = states in ([True, False, True, False], [False, True, False, True]) and all(
                    s["packets"] >= 430 and (s["nonzero"] >= 280 or s["nonzero"] <= 2) for s in samples
                )
                out = Path(__file__).resolve().parents[1] / "reports"
                out.mkdir(exist_ok=True)
                (out / "toggle.json").write_text(
                    json.dumps(
                        dict(ok=passed, settle_ms=2000, measure_ms=4000, observations=samples), indent=2
                    )
                    + "\n",
                    encoding="utf-8",
                )

            root.after(4000, result)

        root.after(2000, measure)

    root.after(12500, probe)
root.after(20, redraw)
if args.sound:
    root.after(500, toggle_sound)
try:
    root.mainloop()
finally:
    finish()
