# SPDX-License-Identifier: GPL-3.0-only
"""End-to-end transport test on loopback only, no real device data or pairing state."""

import argparse
import hashlib
import hmac
import json
import os
from pathlib import Path
import plistlib
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import traceback
from types import SimpleNamespace
import av
import numpy as np
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

parser = argparse.ArgumentParser()
parser.add_argument("--width", type=int, default=1280)
parser.add_argument("--height", type=int, default=720)
parser.add_argument("--seconds", type=int, default=7)
parser.add_argument("--binary", required=True)
parser.add_argument("--clip", required=True)
parser.add_argument("--delay", type=float, default=0)
parser.add_argument("--fps", type=int, default=30)
parser.add_argument(
    "--pixel-hid", action="store_true", help="Replay Peugeot IVI display pixels with no report UUID"
)
parser.add_argument(
    "--tap-grid", action="store_true", help="Test 37 full-width contacts via the simulated car event channel"
)
parser.add_argument(
    "--refuse-wide",
    choices=("rtsp", "timeout"),
    help="Reject the native mode once and check 720p negotiation on reconnect",
)
parser.add_argument(
    "--two-hid", action="store_true", help="Emulate two devices without replies to hidSetInputMode"
)
parser.add_argument("--still", default="")
parser.add_argument("--hold", type=int, default=0, help="Keep the last video picture for N seconds")
parser.add_argument("--pause-all", action="store_true", help="Pause audio and video together during --hold")
parser.add_argument("--burst-ms", type=int, default=0, help="Group the simulated phone transport into bursts")
parser.add_argument("--end", choices=("phone", "control", "media"), default="control")
args = parser.parse_args()
if (args.refuse_wide or args.two_hid or args.tap_grid) and not args.pixel_hid:
    parser.error("these scenarios require --pixel-hid")
if args.refuse_wide and (args.width, args.height) != (1920, 640):
    parser.error("--refuse-wide requires --width 1920 --height 640")
# ffmpeg reads in real time even while this test withholds all RTP packets.
# A short clip would close the media socket and look like an idle disconnect.
with av.open(args.clip) as source:
    needed = args.seconds + args.hold + 3
    if source.duration is not None and source.duration / av.time_base < needed - 0.1:
        parser.error(
            f"clip lasts {source.duration / av.time_base:.1f}s, need at least {needed}s including --hold"
        )
base = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(base / "box"), str(base / "bench"), str(base / "build/orangecar/tools/bench")]
import carplay_receiver_sim as sim

tmp = tempfile.TemporaryDirectory(prefix="box-test-", dir="/tmp")
run = Path(tmp.name)
os.environ["PI_BOX_RUN"] = str(run)
os.environ["PI_BOX_BENCH"] = "1"
os.environ["RASCAR_HAP_STORE"] = str(run / "test-identity")
os.environ["RASCAR_CARPLAY_MIC"] = "off"
os.environ["RASCAR_NOWPLAYING"] = "off"
os.environ["RASCAR_CARPLAY_AUDIO"] = "on"
os.environ["RASCAR_PHONE_RING"] = "off"
import logbook

logbook.SOCKET = str(run / "events")
from iccoa import Receiver, CONTROL, UIBC, RTSP, RTP, AUTH, OPTIONAL
from media import Media, card_image, fit
from carlink.discovery import Identity, accepts_ap, AccessPoint
from carlink import pairing as auth, wire as uc
from carlink.display import Rtsp
from carlink.att import Attributes

sim.log = lambda *_: None
flags = {
    "pin": False,
    "control": False,
    "play": False,
    "caps": False,
    "audio_seq_errors": 0,
    "source": 0,
    "video": 0,
    "phone": 0,
    "config": 0,
    "silent": 0,
    "rate": 0,
    "samples": 0,
    "audio": 0,
    "return": False,
}
errors = []
reports = []
samples = []
outgoing = []
local = "127.0.0.1"
phoneip = "127.0.0.2"
stopping = threading.Event()
draining = threading.Event()
drained = threading.Event()
release_source = threading.Event()
events = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
events.bind(logbook.SOCKET)
events.settimeout(0.25)
audio_stats = []
started = time.monotonic()
size = (args.width, args.height)
profile = os.environ.get("PI_BOX_PROFILE", "peugeot-ivi")
use_ivi = size == (1920, 640) and profile == "peugeot-ivi"
requested = (1280, 720) if args.refuse_wide else size
from vehicle import armed, capabilities

if args.two_hid:
    # This is one possible two-device layout, not a captured Peugeot IVI descriptor.
    def two_devices(w, h):
        info = capabilities(w, h)
        info["hidDevices"] = info["hidDevices"][:2]
        info["hidDevices"][1]["hidDescriptor"] = bytes.fromhex(
            "050c0901a101150025017501950709b509b609cd09b009b109b70a24028102750195018103c0"
        )
        return info

    def silent_input_mode(self):
        try:
            self.event_conn.settimeout(4)
            with self.event_conn.makefile("rb") as stream:
                modes = set()
                for _ in range(2):
                    assert stream.readline().startswith(b"POST /command RTSP")
                    headers = {}
                    while True:
                        line = stream.readline()
                        if line == b"\r\n":
                            break
                        name, value = line.split(b": ", 1)
                        headers[name.lower()] = value.strip()
                    cmd = plistlib.loads(stream.read(int(headers[b"content-length"])))
                    assert cmd["type"] == "hidSetInputMode" and cmd["params"]["hidInputMode"] == 0
                    modes.add(cmd["params"]["uuid"])
                assert modes == {"screen1", "88"}
            armed.set()
        except Exception:
            errors.append(traceback.format_exc())

    sim.info_plist = two_devices
    sim.Session._car_borrows_audio = silent_input_mode


def read_events():
    while True:
        try:
            source, event, fields = json.loads(events.recv(2048))
        except socket.timeout:
            continue
        except OSError:
            return
        if source == "audio" and event == "audio_sent":
            audio_stats.append(fields)
        if source == "video" and event == "video_config":
            flags["video_mode"] = fields["type"]
        if event == "display_request":
            flags.setdefault("display_requests", []).append([fields["width"], fields["height"]])
        if event == "input_ack":
            flags["mode_acks"] = flags.get("mode_acks", 0) + 1
        if source == "iccoa" and event == "disconnected" and "stage" in fields:
            if args.refuse_wide and "refused_reason" not in flags:
                flags["refused_reason"] = fields["type"]
                continue
            flags["end_reason"] = fields["type"]
            flags["end_port"] = fields["code"]


def decode_screen(self):
    try:
        conn, _ = self.sock.accept()
        conn.settimeout(1)
        buf = b""
        decoder = None
        with conn:
            while not self.stop.is_set():
                try:
                    chunk = conn.recv(65536)
                except socket.timeout:
                    continue
                if not chunk:
                    self.closed_by_sender.set()
                    return
                buf += chunk
                while len(buf) >= 128:
                    length = struct.unpack_from("<I", buf)[0]
                    if len(buf) < 128 + length:
                        break
                    header, data, buf = buf[:128], buf[128 : 128 + length], buf[128 + length :]
                    if header[4] == 1:
                        assert tuple(map(int, struct.unpack_from("<ff", header, 16))) == size
                        decoder = av.CodecContext.create("h264", "r")
                        decoder.thread_count = 1
                        decoder.extradata = data

                        flags["config"] += 1
                    elif header[4] == 0:
                        assert decoder is not None
                        data = vehicle._test_stream.update(data)
                        for frame in decoder.decode(av.Packet(data)):
                            assert (frame.width, frame.height) == size
                            flags["video"] += 1
                            if not flags["pin"]:
                                a = np.asarray(frame.to_image().convert("L"), dtype=np.int16)
                                b = np.asarray(
                                    card_image(size, display_pin, "pair").convert("L"), dtype=np.int16
                                )
                                x, y = size[0] // 2, size[1] // 2
                                k = min(x // 2, y)
                                region = (slice(y - k // 4, y + k // 4), slice(x - k, x + k))
                                same = (a[region] > 170) == (b[region] > 170)
                                flags["pin_match_pct"] = round(100 * float(same.mean()), 2)
                                flags["pin"] = bool(same.mean() > 0.99 and (a[region] > 170).sum() > 100)
                                if flags["pin"] and args.still:
                                    frame.to_image().save(args.still)
                            elif flags["play"] and not stopping.is_set():
                                # The generated phone clip has a green rectangle in the middle.
                                raw = frame.to_ndarray(format="yuv420p")
                                w, h = size
                                mean = float(raw[h // 2 - 8 : h // 2 + 8, w // 2 - 8 : w // 2 + 8].mean())
                                if 130 < mean < 165:
                                    flags["phone"] += 1
                                    if flags["phone"] == 2:
                                        flags["first_ms"] = round(1000 * (time.monotonic() - media.started))
                                        flags["phone_size"] = media.src
                                        x, y, _, _ = fit(media.src, size)
                                        if use_ivi:
                                            # Test the decoded raster independently of fit().
                                            left = float(raw[50 : h - 50, 4:34].mean())
                                            right = float(raw[50 : h - 50, w - 34 : w - 4].mean())
                                            flags["edge_luma"] = [round(left), round(right)]
                                            assert left > 26 and right > 26, (left, right)
                                            if media.src == size:
                                                assert 140 < left < 195 and 195 < right < 235, (left, right)
                                        if x > 4:
                                            assert float(raw[h // 2, 1 : x - 2].mean()) < 24
                                        if y > 4:
                                            assert float(raw[1 : y - 2, w // 2].mean()) < 24
    except Exception:
        errors.append(traceback.format_exc())


def audio_count(self):
    seq = timestamp = None
    flags["silent_after_start"] = 0
    flags["longest_silence_packets"] = 0
    consecutive = 0
    while not self.stop.is_set():
        try:
            pkt, _ = self.rx.recvfrom(8192)
        except OSError:
            continue
        if len(pkt) != 1420 or pkt[1] & 127 != 100:
            errors.append("unexpected audio packet")
            return
        received, pts = struct.unpack_from(">HI", pkt, 2)
        if seq is not None and ((received - seq) & 0xFFFF != 1 or (pts - timestamp) & 0xFFFFFFFF != 352):
            flags["audio_seq_errors"] += 1
        seq, timestamp = received, pts
        flags["audio"] += 1
        if any(pkt[12:]):
            consecutive = 0
            samples.append(pkt[12:])
        else:
            flags["silent"] += 1
            if samples and not flags.get("paused") and not draining.is_set():
                consecutive += 1
                flags["longest_silence_packets"] = max(consecutive, flags["longest_silence_packets"])
                flags["silent_after_start"] += 1


def wait_for(test, seconds, label):
    deadline = time.monotonic() + seconds
    while not test():
        if errors or process.poll() is not None or time.monotonic() > deadline:
            raise RuntimeError("wait failed " + label)
        time.sleep(0.025)


def connect(port):
    return socket.create_connection((local, port), timeout=5, source_address=(phoneip, 0))


def wire(body, method, category=3):
    return uc.Message(category, method, 42, body, uc.REQUEST, source=1).pack()


def read_uc(conn):
    n = conn.recv(4, socket.MSG_WAITALL)
    assert len(n) == 4
    return n + conn.recv(int.from_bytes(n, "big") - 4, socket.MSG_WAITALL)


def pair():
    a = ec.generate_private_key(ec.SECP256R1())
    b = ec.generate_private_key(ec.SECP256R1())
    raw = auth.point(a.public_key())
    pub = auth.point(b.public_key())
    nonce = os.urandom(32)
    pin = display_pin.encode()
    mac = hmac.digest(hashlib.sha256(nonce + pin).digest(), raw, "sha256")
    sig = a.sign(pub + nonce, ec.ECDSA(hashes.SHA256()))
    body = uc.fields({1: 1, 2: raw, 3: mac, 4: pub, 5: sig, 6: nonce, 7: b"synthetic-phone", 8: b"test"})
    with connect(AUTH) as s:
        s.sendall(wire(body, 1))
        answer = uc.parse(uc.Message.unpack(read_uc(s)).body)
        car, proof, server, signature, salt = [answer[k] for k in range(2, 7)]
        assert hmac.compare_digest(
            proof, hmac.digest(hashlib.sha256(salt + nonce + pin).digest(), car + raw, "sha256")
        )
        auth.public(car).verify(signature, server + pub + salt + nonce, ec.ECDSA(hashes.SHA256()))
        shared = b.exchange(ec.ECDH(), auth.public(server))
        key = HKDF(
            algorithm=hashes.SHA256(),
            length=16,
            salt=hashlib.sha256(nonce + salt).digest(),
            info=b"session_key",
        ).derive(shared)
        s.sendall(wire(uc.fields({1: auth.seal(key, phoneip.encode() + b":57219")}), 3))
    return key


def control():
    try:
        request = uc.Message(1, 24, 42, uc.fields({1: 1}), uc.REQUEST, source=1)
        cl[CONTROL].sendall(auth.protect(session_key, request))
        response = auth.open_message(session_key, uc.Message.unpack(read_uc(cl[CONTROL])))
        assert response.method == 25
        cfg = uc.parse(response.body)
        assert (cfg[2], cfg[3]) == requested == (cfg[5], cfg[6])
        assert cfg[4] == max(160, min(400, round(requested[1] * 320 / 720 / 20) * 20)) and cfg[7] == 30
        flags["config_size"] = [cfg[2], cfg[3]]
        flags["control"] = True
        while not stopping.is_set():
            if not cl[CONTROL].recv(4096):
                return
    except Exception:
        if not stopping.is_set():
            errors.append(traceback.format_exc())


def rtsp():
    try:
        s = cl[RTSP]
        s.settimeout(args.seconds + args.hold + 8)
        data = b""
        s.sendall(b"OPTIONS * RTSP/1.0\r\nCSeq: 71\r\n\r\n")
        while not stopping.is_set():
            part = s.recv(65536)
            if not part:
                return
            data += part
            while data:
                parsed = Rtsp.read(data)
                if not parsed:
                    break
                msg, used = parsed
                data = data[used:]
                n = msg.headers.get("cseq", "")
                ok = f"RTSP/1.0 200 OK\r\nCSeq: {n}\r\nSession: example\r\n\r\n".encode()
                if msg.start_line.startswith("OPTIONS "):
                    q = b"wfd_video_formats\r\n"
                    s.sendall(
                        ok
                        + f"GET_PARAMETER * RTSP/1.0\r\nCSeq: 72\r\nContent-Length: {len(q)}\r\n\r\n".encode()
                        + q
                    )
                elif n == "72" and msg.start_line.startswith("RTSP/"):
                    assert (
                        b"wfd_car_display_mode" in msg.body
                        and b"AAC" in msg.body
                        and b"SingleTouch" in msg.body
                    )
                    assert f"display={requested[0]}:{requested[1]};dpi=".encode() in msg.body
                    flags["rtsp_size"] = list(requested)
                    flags["caps"] = True
                    body = b"wfd_presentation_URL: rtsp://127.0.0.2/wfd1.0/streamid=0 none\r\nwfd_trigger_method: SETUP\r\n"
                    s.sendall(
                        f"SET_PARAMETER * RTSP/1.0\r\nCSeq: 73\r\nContent-Length: {len(body)}\r\n\r\n".encode()
                        + body
                    )
                elif not msg.start_line.startswith("RTSP/"):
                    if msg.start_line.startswith("SET_PARAMETER ") and b"wfd_idr_request" in msg.body:
                        flags["idr_request"] = True
                    s.sendall(ok)
                    if msg.start_line.startswith("PLAY "):
                        flags["play"] = True
    except socket.timeout:
        if not flags["play"]:
            errors.append("RTSP deadline")
    except Exception:
        if not stopping.is_set():
            errors.append(traceback.format_exc())


def video():
    try:
        with connect(RTP[0]) as s:
            s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            # A finite test clip, read once at real-time speed.
            ff = subprocess.Popen(
                [
                    "ffmpeg",
                    "-nostdin",
                    "-v",
                    "error",
                    "-re",
                    "-readrate_initial_burst",
                    "0",
                    "-i",
                    args.clip,
                    "-t",
                    str(args.seconds + args.hold + 3),
                    "-map",
                    "0:v",
                    "-map",
                    "0:a",
                    "-c",
                    "copy",
                    "-muxdelay",
                    "0",
                    "-streamid",
                    "0:256",
                    "-streamid",
                    "1:257",
                    "-f",
                    "mpegts",
                    "pipe:1",
                ],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
            )
            try:
                seq = 65530
                block = bytearray()
                due = time.monotonic() + args.burst_ms / 1000
                while not stopping.is_set():
                    chunk = ff.stdout.read(7 * 188)
                    if not chunk:
                        break
                    if draining.is_set():
                        if block:
                            s.sendall(block)
                        drained.set()
                        release_source.wait(5)
                        break
                    if flags.get("still_active"):
                        if args.pause_all:
                            continue
                        chunk = b"".join(
                            chunk[k : k + 188]
                            for k in range(0, len(chunk), 188)
                            if ((chunk[k + 1] & 31) << 8 | chunk[k + 2]) != 256
                        )
                        if not chunk:
                            continue
                    packet = (
                        struct.pack(">BBHII", 128, 33, seq, round((time.monotonic() - started) * 90000), 5)
                        + chunk
                    )
                    seq = (seq + 1) & 65535
                    block.extend(struct.pack(">H", len(packet)) + packet)
                    if not args.burst_ms or time.monotonic() >= due:
                        s.sendall(block)
                        block.clear()
                        due = time.monotonic() + args.burst_ms / 1000
                    flags["source"] += 1
            finally:
                ff.stdout.close()
                if ff.poll() is None:
                    ff.terminate()
                try:
                    ff.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    ff.kill()
                    ff.wait()
    except Exception:
        if not stopping.is_set():
            errors.append(traceback.format_exc())


def test_input():
    def send(uuid, raw):
        vehicle.send_event_command({"type": "hidSendReport", "uuid": uuid, "hidReport": raw})

    if fit(media.src, size)[0] > 0 and not args.pixel_hid:
        send("screen1", struct.pack("<BBHH", 1, 1, 0, 16000))
        send("screen1", struct.pack("<BBHH", 1, 0, 0, 16000))
    if args.pixel_hid:
        assert use_ivi or profile == f"pixels-{size[0]}x{size[1]}"
        # The five-byte format is in pixels. The release clears its axes.
        for p, x, y in (
            (1, size[0] // 2, size[1] // 2),
            (1, size[0] * 9 // 16, size[1] * 9 // 16),
            (0, 0, 0),
        ):
            vehicle.send_event_command({"type": "hidSendReport", "hidReport": struct.pack("<BHH", p, x, y)})
    else:
        for p, x, y in ((1, 16384, 16384), (1, 18432, 18432), (0, 0, 0)):
            send("screen1", struct.pack("<BBHH", 1, p, x, y))
    for val in [1, 2, 4, 8, 16, 32, 64] if args.two_hid else [1, 2, 4, 8, 16, 32]:
        for raw in (bytes([val]), bytes([val]), b"\0"):
            if args.two_hid:
                vehicle.send_event_command({"type": "hidSendReport", "hidReport": raw})
            else:
                send(88, raw)
    if not args.two_hid:
        send("buttons", b"\1")
        send("buttons", b"\0")
    cl[UIBC].settimeout(1)
    decoder = json.JSONDecoder()
    data = ""
    while len(reports) < 10:
        z = cl[UIBC].recv(65536)
        if not z:
            break
        data += z.decode()
        while data:
            try:
                value, n = decoder.raw_decode(data)
            except ValueError:
                break
            reports.append(value)
            data = data[n:]
    assert [e["action"] for e in reports if e["type"] == 1] == [0, 2, 1], reports
    sw, sh = media.src
    assert abs(reports[0]["x0"] - sw // 2) <= 3 and abs(reports[0]["y0"] - sh // 2) <= 3
    assert all((e["width"], e["height"]) == media.src for e in reports[:3])
    assert reports[1]["x0"] > reports[0]["x0"] and reports[1]["y0"] > reports[0]["y0"]
    assert all(reports[1][k] == reports[2][k] for k in ("x0", "y0"))
    flags["pixel_hid"] = args.pixel_hid
    if use_ivi:
        assert abs(reports[1]["x0"] - sw * 9 / 16) <= 2 and abs(reports[1]["y0"] - sh * 9 / 16) <= 2
        assert media.input_drops == 0
    expected_toggle = 126 if flags.get("paused") else 127
    assert [e["keycode"] for e in reports if e["type"] == 2] == [87, 88, expected_toggle, 126, 127, 86, 4], (
        reports
    )
    flags.setdefault("toggle_codes", []).append(expected_toggle)
    flags["return"] = True
    if args.tap_grid:
        assert args.pixel_hid
        # Use synthetic coordinates only. Include the two previously black
        # margins, 4 screen corners, both sidebars and a staggered grid.
        left, top, width, height = fit(media.src, size)
        points = [
            (0, 0),
            (width - 1, 0),
            (width - 1, height - 1),
            (0, height - 1),
            (width // 2, height // 2),
        ] + [((j * 59) % width, (j * 89) % height) for j in range(32)]
        for k, (x, y) in enumerate(points):
            for tip in (1, 0):
                raw = struct.pack("<BHH", tip, (left + x) * tip, (top + y) * tip)
                if k % 2:
                    send("screen1", b"\1" + raw)
                else:
                    vehicle.send_event_command({"type": "hidSendReport", "hidReport": raw})
                while True:
                    try:
                        item, n = decoder.raw_decode(data)
                        data = data[n:]
                        break
                    except ValueError:
                        chunk = cl[UIBC].recv(4096)
                        assert chunk, "unexpected UIBC close"
                        data += chunk.decode()
                assert item["type"] == 1 and item["action"] == 1 - tip
                assert abs(item["x0"] - x * (sw - 1) / (width - 1)) <= 0.51
                assert abs(item["y0"] - y * (sh - 1) / (height - 1)) <= 0.51
            time.sleep(0.012)
        flags["grid_contacts"] = len(points)
        assert media.input_drops == 0


threading.Thread(target=read_events, daemon=True).start()
sim.ScreenChannel.run = decode_screen
sim.AudioStream._count = audio_count
listener = socket.socket()
listener.bind((local, 0))
listener.listen(1)
listener.settimeout(10)
media = Media()
identity = Identity.create()
receiver = Receiver(identity, media, local, run)
gatt = Attributes(identity.short_name)
gatt.handle(b"\x02\xf7\0")
ble = gatt.handle(b'\x12\x09\x00{"type":1002,"channel":11,"id":"test"}')
assert accepts_ap(ble.client_info)
hotspot = AccessPoint("test", "local-example", "00:00:00:00:00:00", 2462)
response = gatt.indication(hotspot.offer(identity.short_name))
assert json.loads(response[3:])["freq"] == 2462
receiver.pairing()
display_pin = receiver.pin
phone_listeners = {}
cl = {}
for port in (CONTROL, RTSP, UIBC, *OPTIONAL):
    sock = socket.socket()
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind((phoneip, port))
    sock.listen(1)
    sock.settimeout(5)
    phone_listeners[port] = sock
process = subprocess.Popen(
    [args.binary, "--carplay-endpoint", f"127.0.0.1:{listener.getsockname()[1]}"],
    stdin=subprocess.DEVNULL,
    stdout=subprocess.DEVNULL,
    stderr=subprocess.DEVNULL,
)
try:
    conn, _ = listener.accept()
    vehicle = sim.Session(
        conn,
        SimpleNamespace(
            width=args.width,
            height=args.height,
            jaguar_audio_trap=True,
            audio_setup_delay=args.delay,
            expect_handback=False,
            trap_teardown_secs=2,
            request_ui_after=0,
        ),
    )
    threading.Thread(target=vehicle.serve, daemon=True).start()
    wait_for(lambda: flags["pin"], 6, "PIN card")
    assert media.preview.exists() and (media.preview.stat().st_mode & 0o077) == 0
    session_key = pair()
    for port, server in phone_listeners.items():
        cl[port] = server.accept()[0]
    if args.refuse_wide:
        assert size == (1920, 640)
        # The first session requests native geometry. Mimic an RTSP peer
        # closing immediately, or a peer that stays connected without video.
        cl[RTSP].settimeout(2)
        cl[RTSP].sendall(
            b"GET_PARAMETER * RTSP/1.0\r\nCSeq: 91\r\nContent-Length: 19\r\n\r\nwfd_video_formats\r\n"
        )
        with cl[RTSP].makefile("rb") as stream:
            assert stream.readline().startswith(b"RTSP/1.0 200")
            headers = {}
            while True:
                line = stream.readline()
                if line == b"\r\n":
                    break
                name, value = line.split(b": ", 1)
                headers[name.lower()] = value.strip()
            assert b"display=1920:640;dpi=280" in stream.read(int(headers[b"content-length"]))
        if args.refuse_wide == "rtsp":
            cl[RTSP].shutdown(socket.SHUT_RDWR)
        wait_for(lambda: not receiver.active and "refused_reason" in flags, 31, "native rejection")
        assert flags["refused_reason"] == (2 if args.refuse_wide == "rtsp" else 7)
        assert receiver.retry_display == size and not media.authenticated
        for conn in cl.values():
            conn.close()
        receiver.pairing()
        display_pin = receiver.pin
        session_key = pair()
        for port, server in phone_listeners.items():
            cl[port] = server.accept()[0]
    assert not media.preview.exists()
    for fn in [control, rtsp]:
        threading.Thread(target=fn, daemon=True).start()
    wait_for(lambda: flags["play"] and flags["control"], 4, "protocol")
    media.started = time.monotonic()
    threading.Thread(target=video, daemon=True).start()
    wait_for(lambda: flags["phone"] >= 4, 5, "decoded phone clip")
    wait_for(lambda: armed.is_set(), 2, "enable HID devices")
    flags["input_mode"] = 2 if args.two_hid else 3
    if args.two_hid:
        assert flags.setdefault("mode_acks", 0) == 0
    wait_for(lambda: media.nonzero > 0, 3, "first nonzero source audio")
    test_input()
    flags.pop("idr_request", None)
    pre_config = flags["config"]
    vehicle.send_event_command({"type": "forceKeyFrame"})
    wait_for(lambda: flags.get("idr_request"), 3, "keyframe request")
    wait_for(lambda: flags["config"] > pre_config, 3, "repeat SPS/PPS on next IDR")
    wait_for(lambda: time.monotonic() - media.started > args.seconds, args.seconds + 2, "playback")
    assert process.poll() is None
    if errors:
        raise RuntimeError(errors[0])
    assert samples, "no nonzero PCM"
    audio = np.frombuffer(b"".join(samples), dtype=">i2").reshape(-1, 2).astype(np.float32)
    flags["samples"] = len(audio)
    for ch, hz in enumerate([997, 1511]):
        x = audio[: min(48000, len(audio)), ch]
        mag = np.abs(np.fft.rfft(x * np.hanning(len(x))))
        measured = round(float(mag.argmax() * 48000 / len(x)), 1)
        flags[f"hz_{ch}"] = measured
        assert abs(measured - hz) < 4, (ch, measured)
    assert flags["audio_seq_errors"] == 0
    assert flags["phone"] > max(12, (args.seconds - 2) * args.fps * 0.83)
    assert flags["samples"] > max(24000, (args.seconds - args.delay - 2) * 38000)
    assert flags["return"] and flags["caps"] and flags["pin"]
    assert flags["video_mode"] == (
        0 if media.src == size else 2 if use_ivi and media.src[0] * size[1] != media.src[1] * size[0] else 1
    )
    flags["rate"] = round(flags["phone"] / (time.monotonic() - media.started), 2)
    flags["source_loop"] = False
    flags["burst_ms"] = args.burst_ms
    if args.hold:
        flags.update(still_active=True, paused=args.pause_all)
        held_at = time.monotonic()
        wait_for(lambda: time.monotonic() - held_at > 1, 3, "drain")
        before = media.video_count
        before_audio = media.audio_count
        wait_for(lambda: time.monotonic() - held_at > args.hold, args.hold + 3, "static phone")
        assert media.video_count == before and media.phone and receiver.active and media.authenticated
        flags["still_seconds"] = args.hold
        flags["still_audio_frames"] = media.audio_count - before_audio
        if args.pause_all:
            assert flags["still_audio_frames"] == 0
        else:
            assert flags["still_audio_frames"] > 30 * (args.hold - 2)
        reports.clear()
        test_input()
        assert media.touches == (154 if args.tap_grid else 6) and media.keys == 14
        flags.pop("idr_request", None)
        vehicle.send_event_command({"type": "forceKeyFrame"})
        wait_for(lambda: flags.get("idr_request"), 3, "IDR while idle")
        flags["still_input"] = True
    # Stop the synthetic source before counting at the far decoder. Otherwise
    # a frame in flight during teardown is indistinguishable from a dropped one.
    draining.set()
    wait_for(drained.is_set, 2, "pause source")
    time.sleep(0.12)
    wait_for(lambda: flags["phone"] == media.output_count == media.video_count, 1, "drain video")
    flags.update(
        input_frames=media.video_count,
        output_frames=media.output_count,
        audio_frames=media.audio_count,
        nonzero=media.nonzero,
        drops=media.drops,
        touches=media.touches,
        keys=media.keys,
        high_water=media.high_water,
        stalls=media.stalls,
    )
    flags.update(
        queue_drops=audio_stats[-1]["drops"],
        queue_empty=audio_stats[-1]["underruns"],
        queue_peak_ms=max(r["peak"] for r in audio_stats),
        queue_snapshots=len(audio_stats),
        last_queue_packet=audio_stats[-1]["packets"],
    )
    stopping.set()
    if args.end == "phone":
        cl[CONTROL].sendall(
            auth.protect(session_key, uc.Message(1, 7, 147, uc.fields({1: 1}), uc.EVENT, source=1))
        )
    elif args.end == "control":
        cl[CONTROL].shutdown(socket.SHUT_RDWR)
    else:
        release_source.set()
    wait_for(lambda: not receiver.active, 4, "disconnect")
    assert receiver.retry_display is None
    release_source.set()
    wait_for(lambda: "end_port" in flags, 1, "disconnection diagnostic")
    assert flags["end_reason"] == {"phone": 1, "control": 2, "media": 3}[args.end]
    assert flags["end_port"] == (RTP[0] if args.end == "media" else CONTROL)
    assert not media.authenticated and not media.phone and media.uibc is None
    assert media.video_count == media.output_count == media.nonzero == media.touches == media.keys == 0
    assert media.last_sound == float("-inf")
    assert not media.preview.exists()
    receiver.pairing()
    assert media.preview.read_text() == receiver.pin and len(receiver.pin) == 6
    for port in list(cl):
        cl[port].close()
    display_pin = receiver.pin
    assert pair() != session_key
    for port, server in phone_listeners.items():
        cl[port] = server.accept()[0]
    assert not media.preview.exists() and media.authenticated
    if args.refuse_wide:
        wait_for(lambda: len(flags.get("display_requests", [])) >= 3, 1, "restore native preference")
        assert flags["display_requests"] == [[1920, 640], [1280, 720], [1920, 640]]
    flags["repaired_session"] = True
    assert not errors, errors
    flags["ok"] = True
finally:
    stopping.set()
    release_source.set()
    events.close()
    flags.update(
        profile=profile,
        size=list(size),
        errors=len(errors),
        seconds=args.seconds,
        fps=args.fps,
        audio_delay=args.delay,
    )
    print(json.dumps(flags, sort_keys=True), flush=True)
    if errors:
        print(errors[0], flush=True)
    if reports and not flags["return"]:
        print("UIBC synthetic reports", reports)
    process.terminate()
    process.wait(timeout=5)
    for s in list(cl.values()) + list(phone_listeners.values()):
        s.close()
    time.sleep(0.3)
    tmp.cleanup()
