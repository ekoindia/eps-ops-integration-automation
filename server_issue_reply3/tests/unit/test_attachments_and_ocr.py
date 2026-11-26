"""Attachment handling and OCR, including the cache that makes it affordable."""

from __future__ import annotations

import io
import json
import urllib.error

from app.attachments.detect import FileKind, detect
from app.attachments.extract import extract
from app.attachments.hashing import content_hash
from app.ocr.base import NullOCRProvider, OcrResult
from app.ocr.cache import OcrCache
from app.ocr.groq import GroqOCRProvider
from app.ocr.pipeline import transcribe

PNG = b"\x89PNG\r\n\x1a\n" + b"x" * 64
JPEG = b"\xff\xd8\xff\xe0" + b"x" * 64
PDF = b"%PDF-1.4\n" + b"x" * 64
MB = 1024 * 1024


# -- detection --------------------------------------------------------------
def test_detects_types_from_the_bytes():
    assert detect(PNG) is FileKind.PNG
    assert detect(JPEG) is FileKind.JPEG
    assert detect(PDF) is FileKind.PDF
    assert detect(b'{"a": 1}') is FileKind.JSON
    assert detect(b"plain text here") is FileKind.TEXT
    assert detect(b"RIFF\x00\x00\x00\x00WEBPxx") is FileKind.WEBP
    assert detect(b"") is FileKind.UNKNOWN
    assert detect(b"\x00\x01\x02binary") is FileKind.UNKNOWN


def test_a_mislabelled_extension_is_detected_correctly():
    """Mail clients routinely mislabel; only the bytes are trustworthy."""
    result = extract(PNG, max_bytes=MB, filename="invoice.pdf")
    assert result.kind is FileKind.PNG
    assert result.needs_ocr


# -- extraction -------------------------------------------------------------
def test_identical_bytes_hash_identically():
    assert content_hash(PNG) == content_hash(bytes(PNG))
    assert content_hash(PNG) != content_hash(JPEG)


def test_text_and_json_are_read_directly_without_ocr():
    result = extract(b'{"user_code": "12345678"}', max_bytes=MB)
    assert result.has_text
    assert not result.needs_ocr


def test_images_are_routed_to_ocr():
    assert extract(PNG, max_bytes=MB).needs_ocr


def test_an_oversized_attachment_is_skipped_not_raised():
    result = extract(b"x" * 2048, max_bytes=1024, filename="big.txt")
    assert result.skipped_reason and "over the" in result.skipped_reason
    assert not result.has_text


def test_an_unsupported_type_is_skipped_with_a_reason():
    result = extract(b"\x00\x01\x02\x03binary junk", max_bytes=MB, filename="x.bin")
    assert result.skipped_reason


def test_a_scanned_pdf_with_no_text_is_reported_not_guessed():
    result = extract(PDF, max_bytes=MB, filename="scan.pdf")
    assert result.skipped_reason and "no extractable text" in result.skipped_reason


def test_a_pdf_with_text_operators_is_extracted():
    pdf = b"%PDF-1.4\nstream\n(user_code: 12345678) Tj\nendstream\n"
    result = extract(pdf, max_bytes=MB, filename="run.pdf")
    assert result.has_text
    assert "12345678" in result.text


# -- cache ------------------------------------------------------------------
def test_a_cache_hit_performs_no_api_call(tmp_path):
    cache = OcrCache(tmp_path)
    digest = content_hash(PNG)
    cache.put(digest, OcrResult("cached text", "groq"))

    class Exploding(NullOCRProvider):
        def read(self, data, mime_type):
            raise AssertionError("the provider must not be called on a cache hit")

    result = transcribe(PNG, FileKind.PNG, digest, Exploding(), cache)
    assert result.text == "cached text"
    assert result.cached


def test_a_miss_calls_the_provider_then_caches(tmp_path):
    cache = OcrCache(tmp_path)
    calls = []

    class Counting(NullOCRProvider):
        def read(self, data, mime_type):
            calls.append(mime_type)
            return OcrResult("fresh text", "fake")

    digest = content_hash(PNG)
    assert transcribe(PNG, FileKind.PNG, digest, Counting(), cache).text == "fresh text"
    assert transcribe(PNG, FileKind.PNG, digest, Counting(), cache).cached
    assert len(calls) == 1
    assert calls[0] == "image/png"


def test_failures_are_never_cached(tmp_path):
    cache = OcrCache(tmp_path)
    digest = content_hash(PNG)
    cache.put(digest, OcrResult("", "groq", failed_reason="rate limited"))
    assert cache.get(digest) is None  # the next run must retry


def test_a_corrupt_cache_entry_is_a_miss_not_an_error(tmp_path):
    cache = OcrCache(tmp_path)
    digest = content_hash(PNG)
    path = tmp_path / digest[:2] / f"{digest}.json"
    path.parent.mkdir(parents=True)
    path.write_text("{not json", encoding="utf-8")
    assert cache.get(digest) is None


# -- groq provider ----------------------------------------------------------
def groq(opener, **kwargs) -> GroqOCRProvider:
    return GroqOCRProvider(api_key="k", model="qwen/qwen3.8-27b", opener=opener, **kwargs)


class FakeResponse(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def test_groq_reads_the_transcription():
    def opener(request, timeout=None):
        body = json.loads(request.data)
        # Reasoning must be off: the vision models emit <think> blocks that
        # break structured responses, and Groq rejects them server-side.
        assert body["reasoning_effort"] == "none"
        assert body["temperature"] == 0
        prompt = body["messages"][0]["content"][0]["text"].lower()
        assert "transcribe" in prompt
        assert "summarise" not in prompt or "do not summarise" in prompt
        return FakeResponse(
            json.dumps({"choices": [{"message": {"content": "user_code: 12345678"}}]}).encode()
        )

    result = groq(opener).read(PNG, "image/png")
    assert result.ok
    assert result.text == "user_code: 12345678"


def test_groq_never_raises_on_a_server_error():
    def opener(request, timeout=None):
        raise urllib.error.HTTPError(
            "u", 500, "boom", {}, io.BytesIO(b'{"error": "internal"}')
        )

    result = groq(opener, max_retries=0).read(PNG, "image/png")
    assert not result.ok
    assert "500" in result.failed_reason


def test_groq_does_not_retry_a_client_error():
    attempts = []

    def opener(request, timeout=None):
        attempts.append(1)
        raise urllib.error.HTTPError("u", 400, "bad", {}, io.BytesIO(b"{}"))

    groq(opener, max_retries=3).read(PNG, "image/png")
    assert len(attempts) == 1  # a 400 will not fix itself


def test_groq_reports_missing_configuration_clearly():
    provider = GroqOCRProvider(api_key="", model="m")
    assert "GROQ_API_KEY" in provider.read(PNG, "image/png").failed_reason
    provider = GroqOCRProvider(api_key="k", model="")
    assert "GROQ_MODEL" in provider.read(PNG, "image/png").failed_reason


def test_the_null_provider_degrades_cleanly():
    result = NullOCRProvider().read(PNG, "image/png")
    assert not result.ok
    assert not result.has_text


# -- text sniffing and decoding, 2026-09-24 ---------------------------------
def test_a_utf8_character_straddling_the_sniff_window_is_still_text():
    """The 4096-byte cut is ours: `₹` split across it read a valid log as
    unsupported."""
    from app.attachments.detect import FileKind, detect

    data = b"a" * 4095 + "₹ 500 debited".encode() + b"\nstatus: 461\n"
    assert detect(data) is FileKind.TEXT


def test_invalid_utf8_inside_the_window_is_still_refused():
    from app.attachments.detect import FileKind, detect

    assert detect(b"ok \xff\xfe broken" + b"a" * 5000) is FileKind.UNKNOWN


def test_a_cp1252_byte_past_the_window_does_not_become_cjk():
    """ASCII for the first 4 KB, one cp1252 quote later, even length: `utf-16`
    used to take it and every field in the log was lost."""
    from app.attachments.extract import extract

    data = b"x" * 4097 + b"\ninitiator_id: 9999999999 \x93quoted\x94\n"
    assert len(data) % 2 == 0, "premise: even length is what utf-16 accepted"
    result = extract(data, max_bytes=1_000_000)
    assert "initiator_id: 9999999999" in result.text
    assert "“quoted”" in result.text


def test_utf16_is_decoded_only_behind_its_bom():
    from app.attachments.extract import _decode

    text = "status: 461"
    assert _decode(text.encode("utf-16")) == text
    assert _decode(b"ab\xe9cd") == "abécd"
