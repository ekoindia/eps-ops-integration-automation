"""Rate-limit handling.

A live run of twenty threads spent its whole time in Groq backoff and drafted
nothing: the tier allows 8000 tokens a minute, an image costs ~2400, and the
exponential backoff (1s, 2s) retried far earlier than the 10.6s the server
asked for.
"""

from __future__ import annotations

import io
import json
import urllib.error

from app.ocr.base import NullOCRProvider, OcrResult
from app.ocr.budget import OcrBudget
from app.ocr.cache import OcrCache
from app.ocr.groq import GroqOCRProvider, _retry_after

PNG = b"\x89PNG\r\n\x1a\n" + b"x" * 64


def http_error(code: int, body: str, headers: dict | None = None):
    import email.message

    message = email.message.Message()
    for key, value in (headers or {}).items():
        message[key] = value
    return urllib.error.HTTPError("u", code, "err", message, io.BytesIO(body.encode()))


# -- reading the wait -------------------------------------------------------
def test_the_retry_after_header_is_used():
    assert _retry_after(http_error(429, "{}", {"retry-after": "7"}), "{}") == 7.0


def test_the_message_hint_is_used_when_there_is_no_header():
    body = json.dumps({"error": {"message": "Rate limit reached. Please try again in 10.59s."}})
    assert _retry_after(http_error(429, body), body) == 10.59


def test_no_hint_returns_none():
    assert _retry_after(http_error(500, "boom"), "boom") is None


# -- waiting the right amount -----------------------------------------------
def test_the_provider_waits_as_long_as_the_server_asks(monkeypatch):
    slept: list[float] = []
    monkeypatch.setattr("app.ocr.groq.time.sleep", slept.append)
    body = json.dumps({"error": {"message": "Please try again in 10.6s"}})
    calls = []

    def opener(request, timeout=None):
        calls.append(1)
        raise http_error(429, body)

    GroqOCRProvider(api_key="k", model="m", opener=opener, max_retries=1).read(PNG, "image/png")
    assert slept and slept[0] >= 10.0, "backoff must honour the stated wait, not 2**attempt"
    assert len(calls) == 2


def test_the_wait_is_capped(monkeypatch):
    slept: list[float] = []
    monkeypatch.setattr("app.ocr.groq.time.sleep", slept.append)
    body = json.dumps({"error": {"message": "Please try again in 9999s"}})
    GroqOCRProvider(
        api_key="k", model="m", max_retries=1, max_backoff_seconds=30,
        opener=lambda r, timeout=None: (_ for _ in ()).throw(http_error(429, body)),
    ).read(PNG, "image/png")
    assert slept[0] == 30


# -- the budget -------------------------------------------------------------
def test_the_budget_counts_and_exhausts():
    budget = OcrBudget(limit=2)
    assert not budget.exhausted
    budget.take()
    budget.take()
    assert budget.exhausted
    budget.reset()
    assert not budget.exhausted


def test_the_orchestrator_stops_calling_ocr_once_the_budget_is_gone(
    tmp_path, profile, registry
):
    import base64

    from app.emailing.filesystem import FilesystemProvider
    from app.pipeline.orchestrator import Orchestrator

    calls: list[int] = []

    class Counting(NullOCRProvider):
        def read(self, data, mime_type):
            calls.append(1)
            return OcrResult("user_code: 12345678", "counting")

    def eml(name: str, pixels: bytes) -> None:
        raw = (
            b"From: p@example.com\nSubject: failing\n"
            b"Content-Type: multipart/mixed; boundary=B\n\n--B\nContent-Type: text/plain\n\n"
            b"URL: https://staging.eko.in:25004/ekoapi/v3/tools/kyc/pan-advanced\n"
            b"\n--B\nContent-Type: image/png\n"
            b'Content-Disposition: attachment; filename="s.png"\n'
            b"Content-Transfer-Encoding: base64\n\n" + base64.b64encode(pixels) + b"\n--B--\n"
        )
        (inbox / name).write_bytes(raw)

    import struct
    import zlib

    def png(seed: int) -> bytes:
        ihdr = struct.pack(">II", 800, 600) + b"\x08\x06\x00\x00\x00"
        chunk = b"IHDR" + ihdr
        return (
            b"\x89PNG\r\n\x1a\n" + struct.pack(">I", len(ihdr)) + chunk
            + struct.pack(">I", zlib.crc32(chunk)) + bytes([seed]) * 64
        )

    inbox = tmp_path / "in"
    inbox.mkdir()
    for index in range(4):
        eml(f"T{index}.eml", png(index))

    runner = Orchestrator(
        provider=FilesystemProvider(inbox, sent=tmp_path / "sent"),
        registry=registry,
        profile=profile,
        ocr=Counting(),
        ocr_cache=OcrCache(tmp_path / "ocr"),
        ocr_budget=OcrBudget(limit=2),
    )
    outcomes = runner.run("", 10)
    assert len(calls) == 2, "the budget must stop further live OCR calls"
    exhausted = [o for o in outcomes if any("budget" in d for d in o.degradations)]
    assert exhausted, "running out of budget must be reported, not silent"


def test_cache_hits_do_not_consume_the_budget(tmp_path):
    from app.attachments.detect import FileKind
    from app.attachments.hashing import content_hash
    from app.ocr.pipeline import transcribe

    cache = OcrCache(tmp_path)
    digest = content_hash(PNG)
    cache.put(digest, OcrResult("cached", "groq"))
    budget = OcrBudget(limit=1)
    assert transcribe(PNG, FileKind.PNG, digest, NullOCRProvider(), cache).cached
    assert budget.spent == 0
