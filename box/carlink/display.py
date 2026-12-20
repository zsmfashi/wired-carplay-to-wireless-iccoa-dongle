# SPDX-License-Identifier: 0BSD
"""Wi-Fi Display negotiation on the already connected RTSP socket."""

from dataclasses import dataclass
import re

MAX_HEAD = 16384
MAX_BODY = 65536


@dataclass
class Rtsp:
    start_line: str
    headers: dict[str, str]
    body: bytes

    @classmethod
    def read(cls, data):
        """Return (message, consumed) or None when more TCP data is needed."""
        end = data.find(b"\r\n\r\n")
        if end < 0:
            if len(data) > MAX_HEAD:
                raise ValueError("RTSP header too large")
            return None
        if end > MAX_HEAD:
            raise ValueError("RTSP header too large")
        first, *lines = data[:end].decode("ascii").split("\r\n")
        headers = {}
        for line in lines:
            key, sep, value = line.partition(":")
            key = key.strip().lower()
            if not key or not sep or key in headers or "\r" in value or "\n" in value:
                raise ValueError("Ambiguous RTSP header")
            headers[key] = value.strip()
        length = headers.get("content-length", "0")
        if not re.fullmatch(r"[0-9]{1,8}", length) or int(length) > MAX_BODY:
            raise ValueError("Bad RTSP length")
        pos = end + 4 + int(length)
        if len(data) < pos:
            return None
        return cls(first, headers, bytes(data[end + 4 : pos])), pos


def encode(first, sequence, headers=(), body=b""):
    lines = [first, f"CSeq: {sequence}", *headers]
    if body:
        lines.extend(("Content-Type: text/parameters", f"Content-Length: {len(body)}"))
    return ("\r\n".join(lines) + "\r\n\r\n").encode("ascii") + body


class Display:
    def __init__(self, width=1280, height=720, dpi=320, fps=30):
        self.capabilities = (
            f"wfd_car_display_mode: mode=0;display={width}:{height};dpi={dpi};fps={fps}\r\n"
            "wfd_video_formats: 28 00 01 01 FFFFFFFF FFFFFFFF FFFFFFFF 00 0000 0000 00 none none\r\n"
            "wfd_audio_codecs: AAC 0000000F 00\r\n"
            "wfd_client_rtp_ports: RTP/AVP/TCP;unicast 19000 0 mode=play\r\n"
            "wfd_uibc_capability: input_category_list=GENERIC;generic_cap_list=Keyboard, Mouse, SingleTouch;"
            "hidc_cap_list=none;port=none;uibc_encrypted=false\r\n"
            "ovm_control_capability: supported\r\n"
            "wfd_standby_resume_capability: supported\r\n"
        ).encode("ascii")
        self.url = "rtsp://127.0.0.1/wfd1.0/streamid=0"
        self.buffer = bytearray()
        self.session = ""
        self.pending = {}
        self.sequence = 0
        self.started = False
        self.ended = False

    def request(self, verb, extra=(), body=b""):
        self.sequence += 1
        url = "*" if verb == "OPTIONS" else self.url
        if verb != "SET_PARAMETER":
            if len(self.pending) >= 16:
                raise ValueError("No RTSP acknowledgements")
            self.pending[str(self.sequence)] = verb
        return encode(f"{verb} {url} RTSP/1.0", self.sequence, extra, body)

    def request_idr(self):
        if not self.session:
            raise ValueError("No active RTSP session")
        return self.request("SET_PARAMETER", [f"Session: {self.session}"], b"wfd_idr_request\r\n")

    def feed(self, block):
        self.buffer.extend(block)
        replies = []
        while parsed := Rtsp.read(self.buffer):
            message, size = parsed
            del self.buffer[:size]
            seq = message.headers.get("cseq", "")
            if not re.fullmatch(r"[0-9]{1,10}", seq):
                raise ValueError("Invalid RTSP CSeq")
            method, arg, *_ = message.start_line.split(" ")
            if method == "RTSP/1.0":
                prior = self.pending.pop(seq, None)
                if prior and arg != "200":
                    raise ValueError("RTSP negotiation rejected")
                if prior == "SETUP":
                    token = message.headers.get("session", "").split(";", 1)[0].strip()
                    if not re.fullmatch(r"[a-zA-Z0-9_.+~-]{1,128}", token):
                        raise ValueError("Invalid RTSP session")
                    self.session = token
                    replies.append(self.request("PLAY", [f"Session: {token}"]))
                elif prior == "PLAY":
                    self.started = True
                continue

            ok = "RTSP/1.0 200 OK"
            if method == "OPTIONS":
                replies.append(encode(ok, seq, ["Public: org.wfa.wfd1.0, GET_PARAMETER, SET_PARAMETER"]))
                replies.append(self.request("OPTIONS", ["Require: org.wfa.wfd1.0"]))
            elif method == "GET_PARAMETER":
                body = self.capabilities if message.body.strip() else b""
                replies.append(encode(ok, seq, body=body))
            elif method == "SET_PARAMETER":
                params = {}
                for line in message.body.decode("utf-8").splitlines():
                    key, sep, value = line.partition(":")
                    if sep:
                        params[key.strip().lower()] = value.strip()
                if "wfd_presentation_url" in params:
                    url = params["wfd_presentation_url"].split(" ", 1)[0]
                    if not re.fullmatch(r"rtsp://[!-~]{1,1024}", url):
                        raise ValueError("Invalid presentation URI")
                    # Only echoed on this socket. No connection is made to the URI.
                    self.url = url
                trigger = params.get("wfd_trigger_method", "").upper()
                if trigger == "SETUP":
                    replies.append(
                        self.request("SETUP", ["Transport: RTP/AVP/TCP;unicast;client_port=15550"])
                    )
                elif trigger in ("PLAY", "PAUSE", "TEARDOWN") and self.session:
                    replies.append(self.request(trigger, [f"Session: {self.session}"]))
                    self.ended = trigger == "TEARDOWN"
                replies.append(encode(ok, seq))
            elif method == "TEARDOWN":
                self.ended = True
                replies.append(encode(ok, seq))
            else:
                replies.append(encode("RTSP/1.0 405 Method Not Allowed", seq))
        return replies
