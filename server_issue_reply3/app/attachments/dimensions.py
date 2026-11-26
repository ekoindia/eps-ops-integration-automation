"""Read image dimensions from the header bytes, without a decoder.

Needed to tell a screenshot of an API request from a signature logo. Every
business email carries a handful of tiny images -- company logos, social icons,
"created with MySignature.io" badges, tracking pixels -- and sending each of
them to a vision model costs money and seconds and returns nothing useful.

Only the header is parsed, so this is cheap and cannot fail loudly: an
unrecognised format returns ``None``, which callers treat as "process it".
Being wrong in that direction costs one OCR call; being wrong the other way
loses evidence.
"""

from __future__ import annotations

import struct


def read(data: bytes) -> tuple[int, int] | None:
    """``(width, height)`` in pixels, or ``None`` if it cannot be determined."""
    for reader in (_png, _gif, _jpeg, _webp):
        try:
            size = reader(data)
        except (struct.error, IndexError, ValueError):
            continue
        if size:
            return size
    return None


def _png(data: bytes) -> tuple[int, int] | None:
    if not data.startswith(b"\x89PNG\r\n\x1a\n") or data[12:16] != b"IHDR":
        return None
    width, height = struct.unpack(">II", data[16:24])
    return width, height


def _gif(data: bytes) -> tuple[int, int] | None:
    if not data.startswith((b"GIF87a", b"GIF89a")):
        return None
    width, height = struct.unpack("<HH", data[6:10])
    return width, height


def _jpeg(data: bytes) -> tuple[int, int] | None:
    if not data.startswith(b"\xff\xd8"):
        return None
    index = 2
    while index < len(data) - 9:
        if data[index] != 0xFF:
            index += 1
            continue
        marker = data[index + 1]
        # SOF0-SOF15, excluding the non-frame markers DHT/JPG/DAC.
        if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):
            height, width = struct.unpack(">HH", data[index + 5 : index + 9])
            return width, height
        segment = struct.unpack(">H", data[index + 2 : index + 4])[0]
        index += 2 + segment
    return None


def _webp(data: bytes) -> tuple[int, int] | None:
    if data[:4] != b"RIFF" or data[8:12] != b"WEBP":
        return None
    chunk = data[12:16]
    if chunk == b"VP8X":
        width = int.from_bytes(data[24:27], "little") + 1
        height = int.from_bytes(data[27:30], "little") + 1
        return width, height
    if chunk == b"VP8 ":
        width = struct.unpack("<H", data[26:28])[0] & 0x3FFF
        height = struct.unpack("<H", data[28:30])[0] & 0x3FFF
        return width, height
    if chunk == b"VP8L":
        bits = int.from_bytes(data[21:25], "little")
        return (bits & 0x3FFF) + 1, ((bits >> 14) & 0x3FFF) + 1
    return None
