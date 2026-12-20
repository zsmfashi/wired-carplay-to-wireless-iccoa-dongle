# SPDX-License-Identifier: 0BSD
"""Single-peer ICCOA soft-AP receiver. Keep phone data on the projection interface."""

import ipaddress
import os
from pathlib import Path
import secrets
import socket
import threading
import time
import traceback
from logbook import emit
from carlink.display import Display
from carlink.pairing import Pairing, protect, open_message
from carlink.wire import Reader, configuration, heartbeat, CONTROL as CONTROL_TYPE
from viewport import negotiate

AUTH = 57209
CONTROL = 57219
RTSP = 7236
UIBC = 4321
RTP = (15550, 19000)
OPTIONAL = (57229, 57239, 57249)


class Receiver:
    def __init__(self, identity, media, local, storage):
        self.identity = identity
        self.media = media
        self.local = local
        self.storage = Path(storage)
        self.subnet = ipaddress.ip_network(local + "/24", strict=False)
        self.lock = threading.RLock()
        self.pair_until = 0
        self.active = False
        self.retry_display = None
        self.failed = 0
        self.pin = ""
        self.allowed = False
        self.listener = socket.socket()
        self.listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.listener.bind((local, AUTH))
        self.listener.listen(2)
        self.listener.settimeout(1)
        threading.Thread(target=self.serve, daemon=True).start()

    def pairing(self):
        with self.lock:
            if self.active:
                return
            self.allowed = True
            if self.pin and time.monotonic() < self.pair_until:
                return
            self.pin = f"{secrets.randbelow(1000000):06d}"
            self.pair_until = time.monotonic() + 150
            self.failed = 0
            self.media.set_state("pair", self.pin)
            emit("iccoa", "pairing")

    def serve(self):
        while True:
            try:
                conn, (peer, _) = self.listener.accept()
            except socket.timeout:
                with self.lock:
                    if self.pin and time.monotonic() > self.pair_until and not self.active:
                        self.pin = ""
                        self.allowed = False
                        self.media.set_state("wait")
                        emit("iccoa", "pairing_expired")
                continue
            with conn:
                with self.lock:
                    if (
                        ipaddress.ip_address(peer) not in self.subnet
                        or self.active
                        or not self.allowed
                        or time.monotonic() >= self.pair_until
                    ):
                        continue
                    self.active = True
                    pin = self.pin
                stage = 30
                end_details = {}
                try:
                    emit("iccoa", "connected", port=AUTH)
                    conn.settimeout(16)
                    auth = Pairing(self.storage / "peers", pin)
                    stream = Reader()
                    deadline = min(time.monotonic() + 25, self.pair_until)
                    while not auth.confirmed and time.monotonic() < deadline:
                        data = conn.recv(65536)
                        if not data:
                            break
                        for message in stream.feed(data):
                            if not self.allowed or time.monotonic() >= deadline:
                                raise TimeoutError("Pairing window closed")
                            response = auth.handle(message)
                            if response:
                                conn.sendall(response)
                            if auth.confirmed:
                                break
                    if not auth.confirmed or auth.session_key is None:
                        self.failed += 1
                        emit("iccoa", "failure", stage=30)
                        continue
                    # Only connect back to the authenticated peer, never an IP supplied in the body.
                    conn.close()
                    with self.lock:
                        if not self.allowed or self.media.dst is None:
                            continue
                        self.media.authenticated = True
                        self.media.set_state("connect")
                        self.pin = ""
                        self.allowed = False
                    self.failed = 0
                    stage = 31
                    emit("iccoa", "authenticated")
                    self.channels(peer, auth.session_key, end_details)
                except Exception as exc:
                    self.failed += 1
                    emit("iccoa", "failure", stage=stage, errno=getattr(exc, "errno", 0) or 0)
                    if os.getenv("PI_BOX_BENCH") == "1":
                        traceback.print_exc()
                finally:
                    with self.lock:
                        if self.media.authenticated:
                            self.media.reset()
                            emit("iccoa", "disconnected", **end_details)
                        self.active = False
                        if self.failed >= 3:
                            self.pin = ""
                            self.media.set_state("wait")
                            self.allowed = False

    def channels(self, peer, session_key, end_details):
        stop = threading.Event()
        links = []
        workers = []
        listeners = []
        epoch = self.media.session
        started = time.monotonic()
        gate = threading.Lock()
        streaming = threading.Event()
        missing_since = None
        first_deadline = started + 26
        stats_at = started + 10
        end_lock = threading.Lock()
        # Capture the same display for both channels before either one starts.
        # Phones can ask for RTSP capabilities before requesting UCar config.
        screen = self.media.dst
        display = negotiate(screen, self.retry_display)
        width, height = display["width"], display["height"]
        emit("iccoa", "display_request", **display)

        def finish(reason, port=0):
            # Preserve the first cause. Closing the other sockets in finally
            # will also produce EOFs which must not replace the original one.
            with end_lock:
                if not stop.is_set():
                    end_details.update(stage=34, type=reason, code=port)
                    stop.set()

        def receive_video(listener, port):
            try:
                while not stop.is_set() and time.monotonic() - started < 28:
                    try:
                        conn, (address, _) = listener.accept()
                    except socket.timeout:
                        continue
                    if address != peer or not gate.acquire(False):
                        conn.close()
                        continue
                    links.append(conn)
                    selected[0] = listener
                    streaming.set()
                    emit("iccoa", "connected", port=listener.getsockname()[1])
                    with conn:
                        reason = self.media.rtp(conn, epoch, stop)
                        if reason:
                            finish(reason, port)
                    return
            except (ValueError, OSError) as exc:
                if not stop.is_set():
                    emit("iccoa", "failure", stage=32, errno=getattr(exc, "errno", 0) or 0)
            finally:
                if not streaming.is_set() or listener is selected[0]:
                    finish(4, port)

        def channel(port):
            conn = None
            mandatory = port in (CONTROL, RTSP)
            try:
                attempts = 0
                while not stop.is_set():
                    try:
                        conn = socket.create_connection(
                            (peer, port), timeout=1, source_address=(self.local, 0)
                        )
                        break
                    except OSError:
                        attempts += 1
                        if attempts >= 15:
                            raise
                        stop.wait(0.25)
                if not conn or stop.is_set():
                    return
                links.append(conn)
                conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                conn.settimeout(0.5)
                emit("iccoa", "connected", port=port)
                if port == UIBC:
                    self.media.uibc = conn
                    emit("iccoa", "uibc_up")
                elif port == CONTROL:
                    stream = Reader()
                    heartbeat_at = None
                    seq = 1
                elif port == RTSP:
                    rtsp = Display(**display)
                    self.media.rtsp = conn
                    need_idr_at = 0
                while not stop.is_set():
                    now = time.monotonic()
                    if port == CONTROL and heartbeat_at is not None and now >= heartbeat_at:
                        conn.sendall(protect(session_key, heartbeat(seq)))
                        seq = (seq + 1) & 0xFFFFFFFF
                        heartbeat_at = now + 2
                    if (
                        port == RTSP
                        and (self.media.request_idr.is_set() or self.media.force.is_set())
                        and now >= need_idr_at
                        and rtsp.session
                    ):
                        conn.sendall(rtsp.request_idr())
                        emit("iccoa", "keyframe")
                        self.media.request_idr.clear()
                        need_idr_at = now + 1.5
                    try:
                        data = conn.recv(65536)
                    except socket.timeout:
                        continue
                    if not data:
                        if mandatory:
                            finish(2, port)
                        break
                    if port == CONTROL:
                        for msg in stream.feed(data):
                            if msg.channel != CONTROL_TYPE or not msg.body:
                                continue
                            msg = open_message(session_key, msg)
                            if msg.method == 7:
                                finish(1, port)
                                return
                            reply = configuration(msg, self.identity, **display)
                            if reply:
                                conn.sendall(protect(session_key, reply))
                                heartbeat_at = now
                                emit("iccoa", "control")
                    elif port == RTSP:
                        was_playing = rtsp.started
                        for reply in rtsp.feed(data):
                            conn.sendall(reply)
                        if rtsp.started and not was_playing:
                            emit("iccoa", "rtsp_play")
                        if rtsp.ended:
                            finish(1, port)
                            return
                    elif port == 57229:
                        if not getattr(self, "media_seen", False):
                            emit("iccoa", "media", port=port, bytes=len(data))
                            self.media_seen = True
            except Exception as exc:
                if not stop.is_set():
                    event = "service" if port in OPTIONAL and getattr(exc, "errno", 0) == 111 else "failure"
                    emit("iccoa", event, stage=33, port=port, errno=getattr(exc, "errno", 0) or 0)
                    if os.getenv("PI_BOX_BENCH") == "1" and mandatory:
                        traceback.print_exc()
            finally:
                if mandatory:
                    finish(4, port)
                if conn is not None:
                    if port == UIBC and self.media.uibc is conn:
                        self.media.uibc = None
                        emit("iccoa", "uibc_down")
                    conn.close()
                    emit("iccoa", "disconnected", port=port)

        selected = [None]
        self.media_seen = False
        try:
            for port in RTP:
                s = socket.socket()
                listeners.append(s)
                s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                s.bind((self.local, port))
                s.listen(1)
                s.settimeout(0.5)
                workers.append(threading.Thread(target=receive_video, args=(s, port), daemon=True))
            for port in (CONTROL, RTSP, UIBC, *OPTIONAL):
                workers.append(threading.Thread(target=channel, args=(port,), daemon=True))
            for thread in workers:
                thread.start()
            while not stop.wait(0.5):
                now = time.monotonic()
                if now >= stats_at:
                    self.media.log_stats()
                    stats_at = now + 10
                if self.media.dst is None:
                    missing_since = missing_since or time.monotonic()
                    if time.monotonic() - missing_since > 5:
                        finish(6)
                        emit("iccoa", "screen_stop")
                        break
                else:
                    missing_since = None
                # Require a first picture, then rely on transport errors/EOF,
                # RTSP and explicit disconnects instead of a no-motion timer.
                if not self.media.last and time.monotonic() >= first_deadline:
                    finish(7)
                    emit("iccoa", "media_timeout", stage=32, active=int(streaming.is_set()))
                    break
        finally:
            finish(4)
            for link in links + listeners:
                try:
                    link.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
                link.close()
            for thread in workers:
                if thread.is_alive():
                    thread.join(1.25)
            # One compatibility attempt on the next connection if the phone
            # never sent a native frame. Do not change modes during playback.
            if screen == self.retry_display:
                self.retry_display = None
            elif (
                (width, height) != (1280, 720)
                and not self.media.video_count
                and (
                    end_details.get("type") == 7
                    or (end_details.get("type") in (2, 4) and end_details.get("code") == RTSP)
                )
            ):
                self.retry_display = screen
                emit("iccoa", "retry", stage=32, width=1280, height=720)
            self.media.log_stats()
