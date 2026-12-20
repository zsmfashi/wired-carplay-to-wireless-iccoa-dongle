# SPDX-License-Identifier: 0BSD
"""UCar frames and the small, flat subset of protobuf used by this receiver."""

from dataclasses import dataclass, field
import struct
import time

PREFIX = struct.Struct(">IIIBBHH")
HEADER_SIZE = PREFIX.size + 2
MAX_SIZE = 1024 * 1024
CONTROL, AUTH = 1, 3
SEND, REQUEST, RESPONSE, EVENT = range(4)


def checksum(header):
    """CRC-16/ARC with initial value zero, big-endian on the UCar wire."""
    value = 0
    for octet in header:
        value ^= octet
        for _ in range(8):
            value = (value >> 1) ^ (0xA001 if value & 1 else 0)
    return value


@dataclass(frozen=True)
class Message:
    channel: int
    method: int
    seq: int
    body: bytes
    kind: int = SEND
    timestamp: int = field(default_factory=lambda: int(time.time()))
    source: int = 0
    reserved: int = 0

    def pack(self):
        size = HEADER_SIZE + len(self.body)
        if size > MAX_SIZE or self.kind not in range(4) or self.source not in (0, 1):
            raise ValueError("Invalid UCar envelope")
        flags = self.source | 2 | (self.kind << 3)
        prefix = PREFIX.pack(size, self.seq, self.timestamp, flags, self.channel, self.method, self.reserved)
        return prefix + checksum(prefix).to_bytes(2, "big") + self.body

    @classmethod
    def unpack(cls, frame):
        if not HEADER_SIZE <= len(frame) <= MAX_SIZE:
            raise ValueError("Invalid UCar frame size")
        length, seq, stamp, flags, channel, method, reserved = PREFIX.unpack_from(frame)
        if length != len(frame) or checksum(frame[:18]) != int.from_bytes(frame[18:20], "big"):
            raise ValueError("Corrupt UCar header")
        if flags & 0xE6 != 2:
            raise ValueError("Unknown UCar format")
        return cls(channel, method, seq, frame[20:], (flags >> 3) & 3, stamp, flags & 1, reserved)


class Reader:
    def __init__(self):
        self.buffer = bytearray()

    def feed(self, block):
        self.buffer.extend(block)
        cursor = 0
        messages = []
        while len(self.buffer) - cursor >= 4:
            length = struct.unpack_from(">I", self.buffer, cursor)[0]
            if not HEADER_SIZE <= length <= MAX_SIZE:
                raise ValueError("Invalid declared UCar length")
            end = cursor + length
            if end > len(self.buffer):
                break
            messages.append(Message.unpack(bytes(self.buffer[cursor:end])))
            cursor = end
        del self.buffer[:cursor]
        return messages


def varint(n):
    if not 0 <= n < (1 << 64):
        raise ValueError("Expected uint64")
    out = bytearray()
    while n >= 128:
        out.append(128 | n & 127)
        n >>= 7
    out.append(n)
    return bytes(out)


def fields(items):
    out = bytearray()
    for number, value in items.items():
        if not 0 < number < (1 << 29):
            raise ValueError("Bad protobuf field number")
        if isinstance(value, bytes):
            out.extend(varint(number * 8 + 2))
            out.extend(varint(len(value)))
            out.extend(value)
        elif isinstance(value, int):
            out.extend(varint(number * 8))
            out.extend(varint(value))
        else:
            raise TypeError("Expected bytes or an integer")
    return bytes(out)


def parse(data):
    """AUTH and CONTROL use scalar fields. Reject ambiguous duplicate values."""
    cursor = 0

    def integer():
        nonlocal cursor
        n = 0
        for shift in range(0, 70, 7):
            if cursor == len(data):
                raise ValueError("Truncated integer")
            b = data[cursor]
            cursor += 1
            if shift == 63 and b > 1:
                raise ValueError("Integer overflow")
            n |= (b & 127) << shift
            if b < 128:
                return n
        raise ValueError("Oversized integer")

    result = {}
    while cursor < len(data):
        number, kind = divmod(integer(), 8)
        if not 0 < number < 2**29 or number in result or len(result) >= 128:
            raise ValueError("Unexpected field")
        if kind == 0:
            result[number] = integer()
        elif kind in (1, 2, 5):
            length = integer() if kind == 2 else {1: 8, 5: 4}[kind]
            if cursor + length > len(data):
                raise ValueError("Truncated field")
            result[number] = data[cursor : cursor + length]
            cursor += length
        else:
            raise ValueError("Unsupported wire type")
    return result


def configuration(request, identity, width, height, dpi, fps):
    if (request.channel, request.method) != (CONTROL, 24):
        return None
    payload = fields(
        {
            1: bytes.fromhex(identity.car_id),
            2: width,
            3: height,
            4: dpi,
            5: width,
            6: height,
            7: fps,
            8: 1,
            11: 149,
            12: 1,
            13: 1,
            16: bytes.fromhex(identity.vendor_data),
            17: b"v1.2.12-202301290958-5a25c0f",  # Interoperability identifier on the wire
        }
    )
    return Message(CONTROL, 25, request.seq, payload, RESPONSE)


def heartbeat(seq):
    return Message(CONTROL, 1, seq, fields({1: time.time_ns() // 1_000_000}))
