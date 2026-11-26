"""The OCR provider contract.

OCR is transcription, never judgement. A provider is asked for the text in an
image; it is never asked whether the request in that image is correct. Anything
it returns is evidence at the lowest trust level, which the rule engine then
judges like any other evidence.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass

from app.evidence.text import looks_textless


@dataclass(frozen=True, slots=True)
class OcrResult:
    text: str
    provider: str
    cached: bool = False
    failed_reason: str | None = None

    @property
    def ok(self) -> bool:
        return self.failed_reason is None

    @property
    def has_text(self) -> bool:
        """Whether this result carries text worth reading.

        Not ``bool(self.text.strip())``, which is what this used to be and what
        made G1 invisible: a model told to answer with "an empty string"
        answered with the two quote characters, and a truthy blank was cached
        forever and logged as a success. Anything that cannot hold a URL, a
        header or a credential is textless here, whatever its length in bytes.
        """
        return not looks_textless(self.text)


class OCRProvider(ABC):
    name: str = "ocr"

    @abstractmethod
    def read(self, data: bytes, mime_type: str) -> OcrResult:
        """Transcribe an image. Never raises -- a failure is a returned result."""


class NullOCRProvider(OCRProvider):
    """Used when OCR is disabled or unconfigured, and by the test suite."""

    name = "null"

    def read(self, data: bytes, mime_type: str) -> OcrResult:
        return OcrResult(text="", provider=self.name, failed_reason="OCR is not configured")
