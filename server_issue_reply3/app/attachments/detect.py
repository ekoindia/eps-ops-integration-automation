"""File type detection from the bytes themselves.

The declared MIME type and the filename extension are both supplied by the
sender's mail client and are routinely wrong -- a screenshot arrives as
``application/octet-stream``, a PDF as ``.png``. Sniffing the magic bytes is the
only reliable signal, and getting it wrong means either skipping real evidence
or sending an image to a text parser.
"""

from __future__ import annotations

from enum import StrEnum


class FileKind(StrEnum):
    PNG = "PNG"
    JPEG = "JPEG"
    WEBP = "WEBP"
    GIF = "GIF"
    PDF = "PDF"
    JSON = "JSON"
    TEXT = "TEXT"
    UNKNOWN = "UNKNOWN"


IMAGE_KINDS = frozenset({FileKind.PNG, FileKind.JPEG, FileKind.WEBP, FileKind.GIF})
TEXT_KINDS = frozenset({FileKind.TEXT, FileKind.JSON})

_MAGIC: tuple[tuple[bytes, FileKind], ...] = (
    (b"\x89PNG\r\n\x1a\n", FileKind.PNG),
    (b"\xff\xd8\xff", FileKind.JPEG),
    (b"GIF87a", FileKind.GIF),
    (b"GIF89a", FileKind.GIF),
    (b"%PDF-", FileKind.PDF),
)

#: Media types an image OCR provider can read.
MIME_FOR_KIND = {
    FileKind.PNG: "image/png",
    FileKind.JPEG: "image/jpeg",
    FileKind.WEBP: "image/webp",
    FileKind.GIF: "image/gif",
}


def detect(data: bytes) -> FileKind:
    if not data:
        return FileKind.UNKNOWN
    for magic, kind in _MAGIC:
        if data.startswith(magic):
            return kind
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return FileKind.WEBP
    return _detect_text(data)


_SNIFF_BYTES = 4096


def _detect_text(data: bytes) -> FileKind:
    sample = data[:_SNIFF_BYTES]
    if b"\x00" in sample:
        return FileKind.UNKNOWN
    try:
        text = sample.decode("utf-8")
    except UnicodeDecodeError as error:
        # The cut at 4096 is ours, not the file's: a multi-byte character
        # straddling it made a perfectly valid UTF-8 log (any Hindi or rupee
        # sign near that offset) read as unsupported and skipped. Only a
        # sequence left *incomplete by the cut* is forgiven -- at most three
        # bytes, at the very end, and only when the file goes on past it.
        truncated = len(data) > _SNIFF_BYTES and error.start >= len(sample) - 3
        if not (truncated and error.reason == "unexpected end of data"):
            return FileKind.UNKNOWN
        text = sample[: error.start].decode("utf-8")
    stripped = text.lstrip()
    if stripped.startswith(("{", "[")):
        return FileKind.JSON
    # Printable-enough to be worth reading as text.
    printable = sum(1 for ch in text if ch.isprintable() or ch in "\r\n\t")
    return FileKind.TEXT if printable / max(len(text), 1) > 0.9 else FileKind.UNKNOWN
