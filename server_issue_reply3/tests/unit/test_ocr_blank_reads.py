"""G1 -- a blank OCR read must not be cached, and must not read as a success.

Measured against the real cache: 3 of 39 images transcribed to nothing usable
while every one of 2,256 ``attachment.ocr`` events said ``ok: true``. Two of the
three held ``'""'`` -- the two quote characters, as text, from a model told to
answer with "an empty string" and complying literally -- which is *truthy*, so
every emptiness check in the project passed on them.

Four separate defects had to line up for that, and each has its own test here:
the prompt, ``has_text``, the cache write gate, and the orchestrator branch.
"""

from __future__ import annotations

import io
import json

from app.attachments.detect import FileKind
from app.attachments.extract import extract
from app.attachments.hashing import content_hash
from app.evidence.text import looks_textless
from app.ocr.base import NullOCRProvider, OcrResult
from app.ocr.cache import CACHE_VERSION, OcrCache
from app.ocr.groq import NO_TEXT_FOUND, GroqOCRProvider
from app.ocr.pipeline import transcribe

PNG = b"\x89PNG\r\n\x1a\n" + b"x" * 64
MB = 1024 * 1024

#: The exact payloads found on disk. `'f'` was the only one `bool(text.strip())`
#: would have caught, which is why gating on emptiness alone fixed one case in
#: three.
POISONED = ('""', "''", "f")


class FakeResponse(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def groq(opener) -> GroqOCRProvider:
    return GroqOCRProvider(api_key="k", model="qwen/qwen3.8-27b", opener=opener)


# -- the predicate ----------------------------------------------------------
def test_the_degenerate_literals_read_as_textless():
    for text in POISONED:
        assert looks_textless(text), text
    assert looks_textless("")
    assert looks_textless(None)
    assert looks_textless("   \n ")


def test_real_transcriptions_are_not_textless():
    assert not looks_textless("GET /ekoicici/v3/tools/kyc/pan-advanced")
    assert not looks_textless("404")


def test_ocr_result_has_text_agrees_with_the_predicate():
    """`has_text` was defined, tested, and never called by anything in `app/`."""
    for text in POISONED:
        assert not OcrResult(text, "groq").has_text, text
    assert OcrResult("user_code: 12345678", "groq").has_text


# -- the prompt -------------------------------------------------------------
def test_the_prompt_asks_for_a_sentinel_not_an_empty_string():
    seen = {}

    def opener(request, timeout=None):
        seen["prompt"] = json.loads(request.data)["messages"][0]["content"][0]["text"]
        return FakeResponse(
            json.dumps({"choices": [{"message": {"content": "text"}}]}).encode()
        )

    groq(opener).read(PNG, "image/png")
    assert NO_TEXT_FOUND in seen["prompt"]
    assert "empty string" not in seen["prompt"]


def test_the_sentinel_becomes_a_failure_not_an_empty_success():
    def opener(request, timeout=None):
        return FakeResponse(
            json.dumps({"choices": [{"message": {"content": NO_TEXT_FOUND}}]}).encode()
        )

    result = groq(opener).read(PNG, "image/png")
    assert not result.ok
    assert result.failed_reason and "no readable text" in result.failed_reason


# -- the cache --------------------------------------------------------------
def test_an_ok_but_textless_read_is_never_cached(tmp_path):
    cache = OcrCache(tmp_path)
    for text in POISONED:
        digest = content_hash(text.encode() + PNG)
        cache.put(digest, OcrResult(text, "groq"))
        assert cache.get(digest) is None, text


def test_a_textless_read_is_retried_rather_than_reused(tmp_path):
    """The consequence the write gate exists for: a second chance at the image."""
    cache = OcrCache(tmp_path)
    digest = content_hash(PNG)
    reads = ['""', "the real transcription"]

    class Improving(NullOCRProvider):
        def read(self, data, mime_type):
            return OcrResult(reads.pop(0), "fake")

    assert transcribe(PNG, FileKind.PNG, digest, Improving(), cache).text == '""'
    assert transcribe(PNG, FileKind.PNG, digest, Improving(), cache).text == "the real transcription"


def test_an_entry_from_an_older_contract_is_a_miss(tmp_path):
    """How the three poisoned files on disk self-invalidate.

    The cache key is the image bytes alone, so without a version marker a
    prompt fix is inert on every image already transcribed. Version-1 entries
    carried no marker at all, which is why the check is on presence.
    """
    cache = OcrCache(tmp_path)
    digest = content_hash(PNG)
    path = tmp_path / digest[:2] / f"{digest}.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"text": '""', "provider": "groq"}), encoding="utf-8")
    assert cache.get(digest) is None


def test_a_fresh_write_carries_the_version_and_reads_back(tmp_path):
    cache = OcrCache(tmp_path)
    digest = content_hash(PNG)
    cache.put(digest, OcrResult("a real transcription", "groq"))
    path = tmp_path / digest[:2] / f"{digest}.json"
    assert json.loads(path.read_text(encoding="utf-8"))["v"] == CACHE_VERSION
    hit = cache.get(digest)
    assert hit is not None and hit.text == "a real transcription" and hit.cached


# -- the non-OCR half ------------------------------------------------------
def test_a_text_attachment_that_decodes_to_nothing_is_a_recorded_skip():
    result = extract(b"   \n  ", max_bytes=MB, filename="request.txt")
    assert result.skipped_reason and "no readable text" in result.skipped_reason
    assert not result.has_text


def test_a_text_attachment_with_content_is_still_read():
    result = extract(b'{"user_code": "12345678"}', max_bytes=MB, filename="request.json")
    assert result.skipped_reason is None
    assert result.has_text


# -- the orchestrator ------------------------------------------------------
def test_a_textless_read_is_recorded_as_a_degradation(tmp_path, profile, registry):
    """The failure this whole section exists for.

    Nothing failed -- the provider answered, and the answer was blank -- so the
    `read.ok` branch above cannot see it. Unrecorded, the thread was diagnosed
    as though the screenshot had never been attached.
    """
    import base64

    from app.emailing.filesystem import FilesystemProvider
    from app.llm.base import NullLLMProvider
    from app.pipeline.orchestrator import Orchestrator

    class Blank(NullOCRProvider):
        name = "blank"

        def read(self, data, mime_type):
            return OcrResult('""', self.name)

    raw = (
        b"From: partner@example.com\nSubject: failing\n"
        b"Content-Type: multipart/mixed; boundary=B\n\n--B\nContent-Type: text/plain\n\n"
        b"URL: https://staging.eko.in:25004/ekoapi/v3/tools/kyc/pan-advanced\n"
        b"HTTP Method: POST\n"
        b"\n--B\nContent-Type: image/png\n"
        b'Content-Disposition: attachment; filename="shot.png"\n'
        b"Content-Transfer-Encoding: base64\n\n"
        + base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"y" * 40)
        + b"\n--B--\n"
    )
    inbox = tmp_path / "in"
    inbox.mkdir()
    (inbox / "TB.eml").write_bytes(raw)

    outcome = Orchestrator(
        provider=FilesystemProvider(inbox, sent=tmp_path / "sent"),
        registry=registry,
        profile=profile,
        llm=NullLLMProvider(),
        ocr=Blank(),
        ocr_cache=OcrCache(tmp_path / "ocr"),
    ).process("TB")

    assert any("no readable text" in note for note in outcome.degradations), (
        outcome.degradations
    )
