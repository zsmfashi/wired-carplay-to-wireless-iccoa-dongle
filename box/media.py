# SPDX-License-Identifier: 0BSD
"""ICCOA MPEG-TS to an in-memory CarPlay stream. No media files are created."""

import array
from fractions import Fraction
import os
from pathlib import Path
import queue
import re
import select
import socket
import struct
import sys
import threading
import time

import av
from PIL import Image, ImageDraw, ImageFont
from logbook import emit
from carlink.transport import touch, key_press, TransportStream
from viewport import fit

av.logging.set_level(av.logging.PANIC)
RUN = Path(os.environ.get("PI_BOX_RUN", "/run/picarlink"))
NALS = re.compile(b"\x00\x00(?:\x00)?\x01")
ALLOWED_KEYS = {4, 19, 20, 21, 22, 66, 85, 86, 87, 88, 126, 127, 8103}


def encoder(size, fps=30):
    c = av.CodecContext.create("libx264", "w")
    c.width, c.height = size
    c.pix_fmt = "yuv420p"
    c.time_base = Fraction(1, fps)
    c.framerate = Fraction(fps, 1)
    c.thread_count = 2
    c.options = {
        "preset": "ultrafast",
        "tune": "zerolatency",
        "profile": "baseline",
        "crf": "19",
        "x264-params": f"bframes=0:keyint={fps}:scenecut=0:repeat-headers=1:annexb=1:aud=1",
    }
    return c


def card_image(size, pin, stage):
    w, h = size
    s = min(w / 1000, h / 500)
    x, y = w // 2, h // 2
    img = Image.new("RGB", size, "#0c1826")
    draw = ImageDraw.Draw(img)
    face = "/usr/share/fonts/truetype/wqy/wqy-microhei.ttc"
    digits = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"
    draw.rounded_rectangle(
        (x - 385 * s, y - 182 * s, x + 385 * s, y + 182 * s), radius=int(30 * s), fill="#162b41"
    )
    draw.rounded_rectangle((x - 47 * s, y - 152 * s, x + 47 * s, y - 146 * s), radius=3, fill="#65e3ce")
    draw.text(
        (x, y - 95 * s),
        "ICCOA CarLink     /     Pi 5",
        font=ImageFont.truetype(digits, int(26 * s)),
        anchor="mm",
        fill="#65e3ce",
    )
    if stage == "pair":
        big, small, font, fs = pin[:3] + "  " + pin[3:], "在手机的车联配对窗口输入上方六位配对码", digits, 94
    elif stage == "connect":
        big, small, font, fs = "手机已连接", "正在等待手机送出画面", face, 63
    else:
        big, small, font, fs = "正在准备连接", "请开启手机蓝牙和无线局域网", face, 55
    draw.text(
        (x, y + 1 * s), big, font=ImageFont.truetype(font, max(12, int(fs * s))), anchor="mm", fill="#f6f9ff"
    )
    draw.text(
        (x, y + 106 * s),
        small,
        font=ImageFont.truetype(face, max(10, int(26 * s))),
        anchor="mm",
        fill="#c7d6e8",
    )
    return img


class Media:
    def __init__(self):
        self.dst = None
        self.src = (1280, 720)
        self.frames = queue.Queue(6)
        self.screen_id = 0
        self.session = 0
        self.pin = ""
        self.authenticated = False
        self.state = "wait"
        self.uibc = None
        self.phone = False
        self.last = 0
        self.last_sound = float("-inf")
        self.started = 0
        self.keyframe_needed = True
        self.force = threading.Event()
        self.request_idr = threading.Event()
        self.drops = 0
        self.stalls = 0
        self.high_water = 0
        self.video_count = 0
        self.audio_count = 0
        self.nonzero = 0
        self.output_count = 0
        self.uibc_count = 0
        self.input_drops = 0
        self.touches = 0
        self.keys = 0
        self.rtsp = None
        self.audio_sock = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        self.audio_sock.setblocking(False)
        self.audio_sent = 0
        self.audio_drops = 0
        self.preview = RUN / "pairing-code"
        self.video_sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.input_sock = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        for name, sock in [("video.sock", self.video_sock), ("input.sock", self.input_sock)]:
            path = RUN / name
            path.unlink(missing_ok=True)
            sock.bind(str(path))
            os.chmod(path, 0o600)
        self.video_sock.listen(2)
        threading.Thread(target=self.inputs, daemon=True).start()
        threading.Thread(target=self.accept, daemon=True).start()

    def set_state(self, state, pin=""):
        self.pin = pin
        self.state = state
        if state == "pair" and len(pin) == 6:
            path = self.preview.with_suffix(".tmp")
            path.write_text(pin, encoding="ascii")
            os.chmod(path, 0o600)
            path.replace(self.preview)
        else:
            self.preview.unlink(missing_ok=True)
        self.force.set()

    def reset(self):
        self.session += 1
        self.authenticated = False
        self.phone = False
        self.uibc = None
        self.src = (1280, 720)
        self.video_count = self.output_count = self.audio_count = self.nonzero = 0
        self.audio_sent = self.audio_drops = self.drops = self.stalls = self.high_water = 0
        self.uibc_count = self.touches = self.keys = 0
        self.input_drops = 0
        self.rtsp = None
        self.last = 0
        self.last_sound = float("-inf")
        self.keyframe_needed = True
        self.request_idr.clear()
        while True:
            try:
                self.frames.get_nowait()
            except queue.Empty:
                break
        try:
            self.audio_sock.sendto(b"\0", str(RUN / "audio.sock"))
        except OSError:
            pass
        self.set_state("wait")

    def accept(self):
        while True:
            sock, _ = self.video_sock.accept()
            try:
                sock.settimeout(2)
                msg = b""
                while len(msg) < 8:
                    block = sock.recv(8 - len(msg))
                    if not block:
                        raise ValueError("incomplete display request")
                    msg += block
                w, h = struct.unpack(">II", msg)
                if not (320 <= w <= 2560 and 200 <= h <= 1440 and w % 2 == h % 2 == 0):
                    raise ValueError()
                self.screen_id += 1
                self.dst = (w, h)
                self.phone = False
                self.keyframe_needed = True
                self.force.set()
                emit("bridge", "screen_start", width=w, height=h)
                threading.Thread(target=self.screen, args=(sock, (w, h), self.screen_id), daemon=True).start()
            except (OSError, ValueError, struct.error):
                sock.close()
                emit("bridge", "failure", stage=20)

    def screen(self, sock, size, idx):
        current = None
        card = None
        try:
            while idx == self.screen_id:
                try:
                    epoch, generation, data, keyframe = self.frames.get(timeout=0.15)
                    if epoch != self.session or generation != idx or not self.authenticated:
                        continue
                    if self.keyframe_needed and not keyframe:
                        self.drops += 1
                        continue
                    self.keyframe_needed = False
                    if not self.phone:
                        emit("bridge", "phone_screen", width=size[0], height=size[1])
                    self.phone = True
                    current = None
                    self.output_count += 1
                except queue.Empty:
                    # A stationary phone screen may produce no more H.264 at all.
                    # The car retains its last picture and UIBC stays available.
                    # Detect actual EOF even while there is nothing to write.
                    if self.phone and self.authenticated:
                        if select.select([sock], [], [], 0)[0]:
                            break
                        continue
                    identity = (self.state, self.pin)
                    if current != identity or not card:
                        current = identity
                        img = card_image(size, identity[1], identity[0])
                        frame = av.VideoFrame.from_image(img)
                        frame.pts = 0
                        enc = encoder(size, 5)
                        card = b"".join(bytes(p) for p in enc.encode(frame))
                        if not card:
                            raise ValueError("empty pairing image")
                        emit(
                            "bridge",
                            "pin_screen" if identity[0] == "pair" else "waiting_screen",
                            width=size[0],
                            height=size[1],
                        )
                        del enc, img, frame
                    data = card
                if idx != self.screen_id:
                    break
                sock.sendall(struct.pack(">I", len(data)) + data)
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception as exc:
            emit("bridge", "failure", stage=21, errno=getattr(exc, "errno", 0) or 0)
        finally:
            sock.close()
            if idx == self.screen_id:
                self.dst = None
                self.phone = False
            emit("bridge", "screen_stop")

    def inputs(self):
        held = False
        generation = (-1, -1)
        last = (0, 0)
        while True:
            try:
                data = self.input_sock.recv(32)
                if data == b"\x03":
                    self.request_idr.set()
                    self.force.set()
                    continue
                channel = self.uibc
                size = self.dst
                if generation != (self.session, self.screen_id):
                    generation = (self.session, self.screen_id)
                    held = False
                    pending_until = 0.0
                    pending_play = False
                if channel is None or not self.authenticated or not size or not self.phone:
                    self.input_drops += 1
                    if self.input_drops <= 4 or self.input_drops % 100 == 0:
                        emit(
                            "input",
                            "input_drop",
                            type=1,
                            count=self.input_drops,
                            online=int(channel is not None),
                            ready=int(self.authenticated),
                            connected=int(size is not None),
                            active=int(self.phone),
                        )
                    continue
                if len(data) == 3 and data[0] == 2:
                    key = int.from_bytes(data[1:], "big")
                    if key not in ALLOWED_KEYS:
                        emit("input", "input_drop", type=2)
                        continue
                    # One projection app ignores Android PLAY_PAUSE (85)
                    # but honours PLAY and PAUSE. A rapid second press must see
                    # the first command even before the audio stream reacts.
                    requested = key
                    now = time.monotonic()
                    if key == 85:
                        playing = pending_play if now < pending_until else now - self.last_sound < 0.75
                        key = 127 if playing else 126
                    channel.sendall(key_press(key))
                    if key in (126, 127, 86):
                        pending_until = now + 0.85
                        pending_play = key == 126
                    elif key in (87, 88):
                        pending_until = 0.0
                    self.keys += 1
                    emit("input", "key", type=requested, code=key, tx=1)
                elif len(data) == 6 and data[0] == 1:
                    _, action, rx, ry = struct.unpack(">BBHH", data)
                    if action > 2 or max(rx, ry) > 32767 or (action != 0 and not held):
                        self.input_drops += 1
                        if self.input_drops <= 4 or self.input_drops % 100 == 0:
                            emit("input", "input_drop", type=3, count=self.input_drops, action=action)
                        continue
                    w, h = self.src
                    x, y, ow, oh = fit(self.src, size)
                    px = rx * size[0] // 32768 - x
                    py = ry * size[1] // 32768 - y
                    if action == 0 and not (0 <= px < ow and 0 <= py < oh):
                        self.input_drops += 1
                        emit("input", "input_drop", type=4, count=self.input_drops)
                        continue
                    if action == 1:
                        ax, ay = last
                    else:
                        ax = min(w - 1, max(0, round(px * (w - 1) / (ow - 1))))
                        ay = min(h - 1, max(0, round(py * (h - 1) / (oh - 1))))
                    payload = touch(action, ax, ay, width=w, height=h)
                    channel.sendall(payload)
                    held = action != 1
                    last = (ax, ay)
                    self.touches += 1
                    if action != 2:
                        emit("input", "touch", action=action, tx=1)
                else:
                    continue
                self.uibc_count += 1
            except (ValueError, OSError, struct.error) as exc:
                emit("input", "failure", stage=22, errno=getattr(exc, "errno", 0) or 0)
                held = False

    def log_stats(self):
        last = self.last
        emit(
            "bridge",
            "stats",
            input_frames=self.video_count,
            output_frames=self.output_count,
            audio_packets=self.audio_count,
            nonzero=self.nonzero,
            drops=self.drops,
            touches=self.touches,
            keys=self.keys,
            skipped=self.input_drops,
            tx=self.audio_sent,
            missed=self.audio_drops,
            queued=self.high_water,
            elapsed_ms=round((time.monotonic() - last) * 1000) if last else 0,
        )

    def demux(self, fd, epoch):
        # libavformat reads a bounded pipe. A source restart closes it before changing epoch.
        resampler = av.AudioResampler(format="s16", layout="stereo", rate=48000)
        codec = graph = None
        target = None
        params = {}
        vin = ain = 0
        try:
            with (
                os.fdopen(fd, "rb", buffering=0) as f,
                av.open(
                    f,
                    format="mpegts",
                    mode="r",
                    options={"analyzeduration": "120000", "probesize": "65536", "max_delay": "0"},
                    buffer_size=4096,
                ) as container,
            ):
                for stream in container.streams:
                    if stream.type == "video":
                        stream.codec_context.thread_count = 2
                        stream.codec_context.thread_type = "SLICE"
                for packet in container.demux():
                    if epoch != self.session or not self.authenticated:
                        break
                    if not packet.size:
                        continue
                    if packet.stream.type == "audio":
                        try:
                            decoded_frames = packet.decode()
                        except av.error.InvalidDataError:
                            emit("audio", "packet_loss", stage=24)
                            continue
                        for decoded in decoded_frames:
                            if not ain:
                                emit(
                                    "iccoa",
                                    "first_audio",
                                    rate=decoded.sample_rate or 0,
                                    codec=int(packet.stream.codec_context.name == "aac"),
                                )
                            for frame in resampler.resample(decoded):
                                pcm = array.array("h")
                                pcm.frombytes(bytes(frame.planes[0])[: frame.samples * 4])
                                ain += 1
                                self.audio_count += 1
                                if epoch != self.session:
                                    return
                                if any(pcm):
                                    self.last_sound = time.monotonic()
                                    self.nonzero += 1
                                if sys.byteorder == "little":
                                    pcm.byteswap()
                                try:
                                    self.audio_sock.sendto(pcm.tobytes(), str(RUN / "audio.sock"))
                                    self.audio_sent += 1
                                except (FileNotFoundError, ConnectionRefusedError, BlockingIOError):
                                    self.audio_drops += 1
                    elif packet.stream.type == "video":
                        if packet.stream.codec_context.name != "h264":
                            emit("iccoa", "failure", stage=23)
                            break
                        size = (packet.stream.width, packet.stream.height)
                        if min(size) <= 0 or max(size) > 4096:
                            continue
                        if not vin:
                            emit("iccoa", "first_video", width=size[0], height=size[1])
                        vin += 1
                        self.video_count += 1
                        self.last = time.monotonic()
                        self.src = size
                        dst = self.dst
                        gen = self.screen_id
                        if not dst:
                            continue
                        context = (size, dst, gen)
                        if context != target:
                            if not packet.is_keyframe:
                                self.force.set()
                                continue
                            target = context
                            codec = graph = None
                            self.keyframe_needed = True
                            transform = 0
                            if size != dst:
                                stretched = size[0] * dst[1] != size[1] * dst[0] and fit(size, dst)[2:] == dst
                                transform = 2 if stretched else 1
                            emit(
                                "video",
                                "video_config",
                                width=dst[0],
                                height=dst[1],
                                type=transform,
                            )
                        if size == dst:
                            # Access units are already aligned by libavformat. Reuse their SPS/PPS on IDR.
                            raw = bytes(packet)
                            key = packet.is_keyframe
                            if key:
                                parts = NALS.split(raw)
                                present = set()
                                for part in parts:
                                    if part and (part[0] & 31) in (7, 8):
                                        params[part[0] & 31] = part
                                        present.add(part[0] & 31)
                                if not present.issuperset({7, 8}) and len(params) == 2:
                                    raw = b"".join(b"\0\0\0\1" + params[k] for k in (7, 8)) + raw
                                self.force.clear()
                            packets = [(raw, key)]
                        else:
                            packets = []
                            try:
                                decoded_frames = packet.decode()
                            except av.error.InvalidDataError:
                                emit("video", "packet_loss", stage=25)
                                self.force.set()
                                continue
                            for frame in decoded_frames:
                                if graph is None:
                                    x, y, w, h = fit(size, dst)
                                    graph = av.filter.Graph()
                                    source = graph.add_buffer(template=frame)
                                    scale = graph.add("scale", f"{w}:{h}:flags=fast_bilinear")
                                    pad = graph.add("pad", f"{dst[0]}:{dst[1]}:{x}:{y}:black")
                                    sink = graph.add("buffersink")
                                    source.link_to(scale)
                                    scale.link_to(pad)
                                    pad.link_to(sink)
                                    graph.configure()
                                    codec = encoder(dst)
                                graph.push(frame)
                                scaled = graph.pull()
                                scaled.pts = vin
                                scaled.time_base = Fraction(1, 30)
                                scaled.pict_type = (
                                    av.video.frame.PictureType.I
                                    if self.force.is_set()
                                    else av.video.frame.PictureType.NONE
                                )
                                self.force.clear()
                                packets.extend((bytes(p), p.is_keyframe) for p in codec.encode(scaled))
                        for data, key in packets:
                            # A short scheduling delay must not cost the rest of the GOP.
                            # Cap backpressure at one 30 Hz frame even if the car stalls.
                            try:
                                self.frames.put((epoch, gen, data, key), timeout=0.032)
                                self.high_water = max(self.high_water, self.frames.qsize())
                            except queue.Full:
                                self.stalls += 1
                                self.keyframe_needed = True
                                self.force.set()
                                self.request_idr.set()
                                skipped = 0
                                while True:
                                    try:
                                        self.frames.get_nowait()
                                        skipped += 1
                                    except queue.Empty:
                                        break
                                if key:
                                    self.frames.put_nowait((epoch, gen, data, key))
                                else:
                                    skipped += 1
                                self.drops += skipped
                                emit("video", "backpressure", skipped=skipped, count=self.stalls)
        except Exception as exc:
            if epoch == self.session:
                emit(
                    "bridge",
                    "failure",
                    stage=24,
                    errno=getattr(exc, "errno", 0) or 0,
                    code=sys.exc_info()[2].tb_lineno,
                )
                if os.getenv("PI_BOX_BENCH") == "1":
                    import traceback

                    traceback.print_exc()

    def rtp(self, conn, epoch, stop):
        unpack = TransportStream()
        readfd, writefd = os.pipe()
        thread = threading.Thread(target=self.demux, args=(readfd, epoch), daemon=True)
        thread.start()
        # After the first picture, measure link liveness with TCP keepalive,
        # not frame cadence. Both video and music can legitimately be paused.
        conn.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
        conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_KEEPIDLE, 8)
        conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_KEEPINTVL, 3)
        conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_KEEPCNT, 3)
        last_stat = time.monotonic()
        conn.settimeout(1)
        try:
            with os.fdopen(writefd, "wb", buffering=0) as pipe:
                while epoch == self.session and not stop.is_set():
                    try:
                        data = conn.recv(65536)
                    except socket.timeout:
                        if not thread.is_alive():
                            return 5
                        continue
                    if not data:
                        return 3
                    payload = unpack.feed(data)
                    if payload:
                        rest = memoryview(payload)
                        while rest:
                            count = pipe.write(rest)
                            if not count:
                                raise BrokenPipeError()
                            rest = rest[count:]
                    if time.monotonic() - last_stat > 10:
                        emit("iccoa", "media", rtp_packets=unpack.packet_count, gaps=unpack.gaps)
                        last_stat = time.monotonic()
        finally:
            emit("iccoa", "media", rtp_packets=unpack.packet_count, gaps=unpack.gaps)
            thread.join(1)
