# SPDX-License-Identifier: 0BSD
"""Per-connection attribute table for the Linux ATT fixed channel."""

from dataclasses import dataclass
import struct
from uuid import UUID

U16 = struct.Struct("<H")
RANGE = struct.Struct("<HH")
PRIMARY, DECLARATION, SUBSCRIPTION = (U16.pack(n) for n in (0x2800, 0x2803, 0x2902))
NAME = U16.pack(0x2A00)
APPEARANCE = U16.pack(0x2A01)
SHARE, CLIENT, SERVER = (UUID(f"2abcc850-9935-4f8a-ba84-12345678910{i}").bytes[::-1] for i in range(3))
GROUP_END = {1: 5, 6: 6, 7: 12}
MAX_MTU = 247


@dataclass(frozen=True, repr=False)
class Result:
    response: bytes = b""
    client_info: bytes = b""
    indication_confirmed: bool = False


class Attributes:
    def __init__(self, name):
        self.mtu = 23
        self.fragments = bytearray()
        self.table = {
            1: (PRIMARY, U16.pack(0x1800)),
            2: (DECLARATION, b"\x02" + U16.pack(3) + NAME),
            3: (NAME, name.encode()),
            4: (DECLARATION, b"\x02" + U16.pack(5) + APPEARANCE),
            5: (APPEARANCE, bytes(2)),
            6: (PRIMARY, U16.pack(0x1801)),
            7: (PRIMARY, SHARE),
            8: (DECLARATION, b"\x08" + U16.pack(9) + CLIENT),
            9: (CLIENT, None),
            # The interoperable profile advertises Notify but sends an indication.
            10: (DECLARATION, b"\x10" + U16.pack(11) + SERVER),
            11: (SERVER, None),
            12: (SUBSCRIPTION, bytes(2)),
        }

    def indication(self, offer):
        if len(offer) > self.mtu - 3:
            raise ValueError("Server information exceeds the negotiated MTU")
        return b"\x1d" + U16.pack(11) + offer

    def handle(self, pdu):
        if not pdu:
            raise ValueError("Empty ATT message")
        op, data = pdu[0], pdu[1:]

        def error(code, handle=0):
            if op & 0x40:
                return Result()
            return Result(struct.pack("<BBHB", 1, op, handle, code))

        if len(pdu) > self.mtu:
            return error(4)
        if op == 2 and len(data) == 2:
            self.mtu = min(MAX_MTU, max(23, U16.unpack(data)[0]))
            return Result(b"\x03" + U16.pack(MAX_MTU))
        if op == 0x1E and not data:
            return Result(indication_confirmed=True)
        if op in (4, 6, 8, 16):
            if len(data) < 4:
                return error(4)
            start, end = RANGE.unpack_from(data)
            if start == 0 or start > end:
                return error(1, start)
            query = data[4:]
            if op == 16 and query != PRIMARY:
                return error(16, start)
            answer = bytearray()
            row_size = None
            for handle, (kind, value) in self.table.items():
                if not start <= handle <= end:
                    continue
                if op == 4:
                    row = U16.pack(handle) + kind
                    code = 1 if len(kind) == 2 else 2
                elif op == 6:
                    if kind != query[:2] or value != query[2:]:
                        continue
                    row = RANGE.pack(handle, GROUP_END.get(handle, handle))
                    code = None
                elif kind != query:
                    continue
                elif value is None:
                    return error(2, handle)
                else:
                    row = (U16.pack(handle) if op == 8 else RANGE.pack(handle, GROUP_END[handle])) + value
                    row = row[: self.mtu - 2]
                    code = len(row)
                if not answer:
                    answer.append(op + 1)
                    if code is not None:
                        answer.append(code)
                    row_size = len(row)
                if row_size != len(row) or len(answer) + len(row) > self.mtu:
                    break
                answer.extend(row)
            return Result(bytes(answer)) if answer else error(10, start)
        if op == 0x18:
            pending = bytes(self.fragments)
            self.fragments.clear()
            if data not in (b"\x00", b"\x01"):
                return error(4)
            return Result(b"\x19", pending if data == b"\x01" else b"")
        if op not in (10, 12, 18, 22, 82):
            return error(6)
        if len(data) < 2:
            return error(4)
        handle = U16.unpack_from(data)[0]
        if handle not in self.table:
            return error(1, handle)
        if op in (10, 12):
            if len(data) != (2 if op == 10 else 4):
                return error(4, handle)
            value = self.table[handle][1]
            if value is None:
                return error(2, handle)
            offset = 0 if op == 10 else U16.unpack_from(data, 2)[0]
            if offset > len(value):
                return error(7, handle)
            return Result(bytes([op + 1]) + value[offset : offset + self.mtu - 1])
        if op == 22:
            if handle != 9:
                return error(3, handle)
            if len(data) < 4 or U16.unpack_from(data, 2)[0] != len(self.fragments):
                self.fragments.clear()
                return error(7, handle)
            if len(self.fragments) + len(data) - 4 > 512:
                self.fragments.clear()
                return error(13, handle)
            self.fragments.extend(data[4:])
            return Result(b"\x17" + data)
        reply = b"\x13" if op == 18 else b""
        if handle == 9:
            self.fragments.clear()
            return Result(reply, data[2:])
        if handle == 12 and data[2:] in (b"\0\0", b"\1\0", b"\2\0", b"\3\0"):
            self.table[12] = (SUBSCRIPTION, data[2:])
            return Result(reply)
        return error(3, handle)
