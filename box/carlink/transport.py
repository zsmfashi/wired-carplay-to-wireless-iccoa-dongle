# SPDX-License-Identifier: 0BSD
"""Length-prefixed RTP input and single-touch UIBC output."""

import json
import struct


class TransportStream:
    def __init__(self):
        self.data = bytearray()
        self.packet_count = self.gaps = 0
        self.next_seq = None

    def feed(self, chunk):
        self.data.extend(chunk)
        offset = 0
        output = bytearray()
        while len(self.data) - offset >= 2:
            count = struct.unpack_from(">H", self.data, offset)[0]
            end = offset + 2 + count
            if end > len(self.data):
                break
            packet = self.data[offset + 2 : end]
            offset = end
            if count < 12 or packet[0] >> 6 != 2 or packet[1] & 127 != 33:
                continue
            start = 12 + (packet[0] & 15) * 4
            if packet[0] & 16:
                if start + 4 > count:
                    continue
                start += 4 + 4 * struct.unpack_from(">H", packet, start + 2)[0]
            if packet[0] & 32:
                if not packet[-1]:
                    continue
                count -= packet[-1]
            if start >= count or (count - start) % 188:
                continue
            if any(packet[pos] != 0x47 for pos in range(start, count, 188)):
                continue
            seq = struct.unpack_from(">H", packet, 2)[0]
            if self.next_seq is not None and seq != self.next_seq:
                self.gaps += 1
            self.next_seq = (seq + 1) & 0xFFFF
            output.extend(packet[start:count])
            self.packet_count += 1
        del self.data[:offset]
        return bytes(output)


def touch(action, x, y, width, height):
    if action not in (0, 1, 2) or not (0 <= x < width and 0 <= y < height):
        raise ValueError("Out-of-bounds touch")
    return json.dumps(
        dict(type=1, action=action, width=width, height=height, count=1, trackID0=0, x0=x, y0=y),
        separators=(",", ":"),
    ).encode()


def key_press(code):
    return json.dumps(dict(type=2, action=2, keycode=code, metaState=0), separators=(",", ":")).encode()
