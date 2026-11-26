"""Attachment bytes to text, or an honest refusal.

Nothing here raises on bad input: an attachment that cannot be read becomes a
recorded skip with a reason, and the rest of the thread is still diagnosed.
"""

from __future__ import annotations

import codecs
import re
from dataclasses import dataclass

from app.attachments.detect import IMAGE_KINDS, TEXT_KINDS, FileKind, detect
from app.attachments.dimensions import read as read_dimensions
from app.attachments.hashing import content_hash
from app.domain.enums import EvidenceSource
from app.evidence.text import looks_textless


@dataclass(frozen=True, slots=True)
class ExtractionResult:
    kind: FileKind
    digest: str
    text: str | None = None
    source: EvidenceSource = EvidenceSource.ATTACHMENT_TEXT
    needs_ocr: bool = False
    skipped_reason: str | None = None

    @property
    def has_text(self) -> bool:
        """Whether extraction produced text worth reading.

        Shares :func:`looks_textless` with the OCR provider contract, so both
        halves of the attachment path answer "is there anything here?" the same
        way. This property was defined, referenced only by tests, and never
        consulted by anything in ``app/`` -- which is how a text attachment
        decoding to nothing reached the extractor, returned no candidates and
        degraded nothing (G1, the non-OCR half).
        """
        return not looks_textless(self.text)


def extract(data: bytes, *, max_bytes: int, filename: str = "") -> ExtractionResult:
    digest = content_hash(data)
    if len(data) > max_bytes:
        return ExtractionResult(
            kind=FileKind.UNKNOWN,
            digest=digest,
            skipped_reason=(
                f"{filename or 'attachment'} is {len(data) // 1024} KB, over the "
                f"{max_bytes // 1024} KB limit"
            ),
        )

    kind = detect(data)
    if kind in IMAGE_KINDS:
        too_small = _decorative(data)
        if too_small:
            return ExtractionResult(kind=kind, digest=digest, skipped_reason=too_small)
        return ExtractionResult(
            kind=kind, digest=digest, needs_ocr=True, source=EvidenceSource.ATTACHMENT_OCR
        )
    if kind in TEXT_KINDS:
        text = _decode(data)
        if looks_textless(text):
            # A recorded skip rather than an empty success. The PDF branch
            # below already worked this way; the text branch did not, so an
            # empty or undecodable attachment was silently indistinguishable
            # from one nobody sent.
            return ExtractionResult(
                kind=kind,
                digest=digest,
                skipped_reason=(
                    f"{filename or 'attachment'} decoded to no readable text"
                ),
            )
        return ExtractionResult(kind=kind, digest=digest, text=text)
    if kind is FileKind.PDF:
        text = extract_pdf_text(data)
        if text:
            return ExtractionResult(kind=kind, digest=digest, text=text)
        return ExtractionResult(
            kind=kind,
            digest=digest,
            skipped_reason=(
                f"{filename or 'PDF'} contains no extractable text "
                "(it is most likely a scan)"
            ),
        )
    return ExtractionResult(
        kind=kind,
        digest=digest,
        skipped_reason=f"{filename or 'attachment'} is not a supported file type",
    )


#: Below this, an image cannot be a readable screenshot of a request. A logo in
#: an email signature is typically 150x50; a cropped Postman window is not.
MIN_WIDTH = 320
MIN_HEIGHT = 160


def _decorative(data: bytes) -> str | None:
    """Why this image is not worth reading, if it is not.

    Every business email carries logos, social icons and tracking pixels. Once
    OCR actually worked, sending each of them to a vision model became the
    slowest and most expensive part of a run, and returned nothing.

    Dimensions that cannot be determined are treated as worth reading: one
    wasted call is cheaper than a missed screenshot.
    """
    size = read_dimensions(data)
    if size is None:
        return None
    width, height = size
    if width < MIN_WIDTH or height < MIN_HEIGHT:
        return (
            f"image is {width}x{height}, too small to be a screenshot of a request "
            "(most likely a logo or an icon)"
        )
    return None


def _decode(data: bytes) -> str:
    """UTF-16 only behind its BOM; otherwise UTF-8, then cp1252, then latin-1.

    `utf-16` came second unconditionally, and without a BOM it decodes almost
    any even-length byte string -- so a log that was ASCII for its first 4 KB
    (which is all `detect` samples) and carried one cp1252 byte later came out
    as CJK, and every field in it was lost. cp1252 before latin-1 because that
    is what a Windows tool writes, and the two differ exactly on the curly
    quotes and dashes `app/evidence/text.py` normalises.
    """
    if data.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        try:
            return data.decode("utf-16")
        except UnicodeError:
            pass
    for encoding in ("utf-8", "cp1252"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return data.decode("latin-1")


_PDF_STREAM = re.compile(rb"stream\r?\n(.*?)endstream", re.DOTALL)
_PDF_TEXT_OP = re.compile(rb"\((?:\\.|[^\\()])*\)")


def extract_pdf_text(data: bytes) -> str:
    """Pull text out of a PDF's uncompressed and Flate-compressed streams.

    A deliberately small extractor rather than a dependency: partners attach
    PDFs of a Postman run or an email printout, and the text operators in those
    are simple. Anything it cannot read is reported as a skip, never guessed at,
    and an image-only scan falls through to OCR-less "no text" rather than
    producing plausible nonsense.
    """
    import zlib

    chunks: list[str] = []
    for match in _PDF_STREAM.finditer(data):
        raw = match.group(1)
        try:
            raw = zlib.decompress(raw)
        except zlib.error:
            pass  # already uncompressed, or a compression we do not handle
        for token in _PDF_TEXT_OP.findall(raw):
            text = token[1:-1]
            try:
                decoded = text.decode("latin-1")
            except UnicodeDecodeError:
                continue
            decoded = (
                decoded.replace(r"\(", "(").replace(r"\)", ")").replace(r"\\", "\\")
            )
            if decoded.strip():
                chunks.append(decoded)
    return " ".join(chunks).strip()
