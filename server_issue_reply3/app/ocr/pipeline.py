"""Attachment bytes to evidence text, with caching."""

from __future__ import annotations

import logging

from app.attachments.detect import MIME_FOR_KIND, FileKind
from app.ocr.base import OCRProvider, OcrResult
from app.ocr.cache import OcrCache

logger = logging.getLogger(__name__)


def transcribe(
    data: bytes,
    kind: FileKind,
    digest: str,
    provider: OCRProvider,
    cache: OcrCache | None,
) -> OcrResult:
    """Read an image, using the cache first so nothing is transcribed twice."""
    if cache is not None:
        hit = cache.get(digest)
        if hit is not None:
            logger.debug("ocr cache hit for %s", digest[:12])
            return hit

    result = provider.read(data, MIME_FOR_KIND.get(kind, "image/png"))
    if cache is not None:
        cache.put(digest, result)
    return result
