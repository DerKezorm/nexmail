"""The small pictures Immich makes, checked before they go on to the browser: by their first bytes a JPEG, WebP or PNG,
and by their header not larger than ``MAX_PIXELS`` (a small picture of Immich is 250 pixels wide; nothing is unpacked
here). Only the standard library."""

from __future__ import annotations

import struct

KINDS = {"jpeg": "image/jpeg", "webp": "image/webp", "png": "image/png"}
#: A small picture or a large one (``preview``, 1440 pixels by default) never has more.
MAX_PIXELS = 8192 * 8192


def sniff(data: bytes) -> str | None:
    """``jpeg``, ``webp``, ``png`` or None, by the first bytes."""
    if data[:3] == b"\xff\xd8\xff":
        return "jpeg"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "png"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    return None


def _png(data: bytes) -> tuple[int, int] | None:
    if len(data) < 24 or data[12:16] != b"IHDR":
        return None
    width, height = struct.unpack(">II", data[16:24])
    return width, height


def _webp(data: bytes) -> tuple[int, int] | None:
    chunk = data[12:16]
    if chunk == b"VP8X" and len(data) >= 30:
        width = 1 + int.from_bytes(data[24:27], "little")
        height = 1 + int.from_bytes(data[27:30], "little")
        return width, height
    if chunk == b"VP8 " and len(data) >= 30 and data[23:26] == b"\x9d\x01\x2a":
        width, height = struct.unpack("<HH", data[26:30])
        return width & 0x3FFF, height & 0x3FFF
    if chunk == b"VP8L" and len(data) >= 25 and data[20] == 0x2F:
        bits = int.from_bytes(data[21:25], "little")
        return (bits & 0x3FFF) + 1, ((bits >> 14) & 0x3FFF) + 1
    return None


def _jpeg(data: bytes) -> tuple[int, int] | None:
    at = 2
    while at + 4 <= len(data):
        if data[at] != 0xFF:
            return None
        marker = data[at + 1]
        if marker in (0xD8, 0x01) or 0xD0 <= marker <= 0xD7:
            at += 2
            continue
        length = int.from_bytes(data[at + 2:at + 4], "big")
        # The frame headers (SOF0 to SOF15 without DHT, JPG and DAC) carry height and width.
        if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):
            if at + 9 > len(data):
                return None
            height, width = struct.unpack(">HH", data[at + 5:at + 9])
            return width, height
        if length < 2:
            return None
        at += 2 + length
    return None


def size_of(data: bytes) -> tuple[int, int] | None:
    """Width and height by the header, or None when the header cannot be read."""
    kind = sniff(data)
    if kind == "png":
        return _png(data)
    if kind == "webp":
        return _webp(data)
    if kind == "jpeg":
        return _jpeg(data)
    return None


def checked(data: bytes) -> str | None:
    """The type of a picture the browser may get (``image/jpeg`` …), or None: not a picture of these kinds, a header
    that cannot be read, or more pixels than any small picture has."""
    kind = sniff(data)
    found = size_of(data)
    if kind is None or found is None:
        return None
    width, height = found
    if width <= 0 or height <= 0 or width * height > MAX_PIXELS:
        return None
    return KINDS[kind]
