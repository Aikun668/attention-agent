"""Minimal server-side WebSocket (RFC 6455): handshake, text frames, ping/pong, close.

Enough for pushing JSON state to the island. No extensions, no fragmentation on
send; incoming fragmented messages are not supported (the island only sends
control frames and short commands).
"""
from __future__ import annotations

import base64
import hashlib
import struct
from typing import BinaryIO

GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
OP_TEXT, OP_CLOSE, OP_PING, OP_PONG = 0x1, 0x8, 0x9, 0xA
MAX_IN_PAYLOAD = 64 * 1024


class ProtocolError(Exception):
    pass


def accept_key(key: str) -> str:
    return base64.b64encode(hashlib.sha1((key + GUID).encode("ascii")).digest()).decode("ascii")


def encode(opcode: int, payload: bytes = b"") -> bytes:
    """One final, unmasked frame (server -> client)."""
    head = bytes([0x80 | opcode])
    n = len(payload)
    if n < 126:
        head += bytes([n])
    elif n < 1 << 16:
        head += bytes([126]) + struct.pack("!H", n)
    else:
        head += bytes([127]) + struct.pack("!Q", n)
    return head + payload


def text(data: str) -> bytes:
    return encode(OP_TEXT, data.encode("utf-8"))


def _read_exact(stream: BinaryIO, n: int) -> bytes:
    buf = b""
    while len(buf) < n:
        chunk = stream.read(n - len(buf))
        if not chunk:
            raise EOFError
        buf += chunk
    return buf


def read_frame(stream: BinaryIO) -> tuple[int, bytes]:
    """(opcode, payload) of one client frame. Client frames must be masked."""
    b0, b1 = _read_exact(stream, 2)
    opcode, masked, n = b0 & 0x0F, b1 & 0x80, b1 & 0x7F
    if not masked:
        raise ProtocolError("client frame not masked")
    if n == 126:
        n = struct.unpack("!H", _read_exact(stream, 2))[0]
    elif n == 127:
        n = struct.unpack("!Q", _read_exact(stream, 8))[0]
    if n > MAX_IN_PAYLOAD:
        raise ProtocolError("frame too large")
    mask = _read_exact(stream, 4)
    data = bytes(c ^ mask[i % 4] for i, c in enumerate(_read_exact(stream, n)))
    return opcode, data


def mask_frame(opcode: int, payload: bytes, mask: bytes = b"\x01\x02\x03\x04") -> bytes:
    """A masked client frame (tests and the dev tools only)."""
    n = len(payload)
    head = bytes([0x80 | opcode])
    if n < 126:
        head += bytes([0x80 | n])
    elif n < 1 << 16:
        head += bytes([0x80 | 126]) + struct.pack("!H", n)
    else:
        head += bytes([0x80 | 127]) + struct.pack("!Q", n)
    return head + mask + bytes(c ^ mask[i % 4] for i, c in enumerate(payload))
