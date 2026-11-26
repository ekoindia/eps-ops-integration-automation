"""Groq vision OCR.

Uses ``urllib`` rather than an SDK so the whole project stays dependency-free
and deployable by copying a directory.

Two failure modes are handled explicitly because both have bitten before:

* a **text-only model** returns prose instead of failing. Configuration rejects
  the known text-only models at startup (``TEXT_ONLY_GROQ_MODELS``);
* **a blank read reported as a success.** The prompt used to end "If the
  image contains no text, reply with an empty string", and the model complied
  literally -- with the two quote characters, as text. That is truthy, so it
  was cached and logged ``ok: true``, and the blank was reused on every later
  run (G1). The model is now asked for :data:`NO_TEXT_FOUND`, which becomes a
  ``failed_reason``: a read that found nothing is a *failure*, not an empty
  success;
* **reasoning breaks JSON mode.** The vision models emit ``<think>`` blocks
  before their answer, which makes the completion invalid under
  ``response_format: json_object`` -- and Groq rejects it server-side, so there
  is no text to strip client-side. ``reasoning_effort: "none"`` is sent whenever
  JSON is requested.
"""

from __future__ import annotations

import base64
import json
import logging
import re
import time
import urllib.error
import urllib.request

from app.net import headers as net_headers
from app.ocr.base import OCRProvider, OcrResult

logger = logging.getLogger(__name__)

_ENDPOINT = "https://api.groq.com/openai/v1/chat/completions"

#: The sentinel the model is asked for when an image holds no text. A distinct
#: token rather than an empty answer, so "found nothing" and "returned nothing"
#: are two different results rather than one indistinguishable one.
NO_TEXT_FOUND = "NO_TEXT_FOUND"

#: Transcription only. The model is never asked to interpret or judge.
_PROMPT = (
    "Transcribe every character of text visible in this image, exactly as it appears. "
    "Preserve URLs, HTTP headers, JSON, and punctuation character for character. "
    "Do not summarise, correct, explain, or add anything. "
    f"If the image contains no text at all, reply with exactly {NO_TEXT_FOUND}."
)


_RETRY_HINT = re.compile(r"try again in ([0-9.]+)s", re.IGNORECASE)


def _retry_after(exc: urllib.error.HTTPError, body: str) -> float | None:
    """How long the server asked us to wait, from the header or the message."""
    header = exc.headers.get("retry-after") if exc.headers else None
    if header:
        try:
            return float(header)
        except ValueError:
            pass
    match = _RETRY_HINT.search(body)
    return float(match.group(1)) if match else None


class GroqOCRProvider(OCRProvider):
    name = "groq"

    def __init__(
        self,
        api_key: str,
        model: str,
        *,
        timeout: int = 60,
        max_retries: int = 2,
        max_backoff_seconds: int = 30,
        opener=None,
    ) -> None:
        self.api_key = api_key
        self.model = model
        self.timeout = timeout
        self.max_retries = max_retries
        #: Never sleep longer than this, however long the server asks for.
        self.max_backoff_seconds = max_backoff_seconds
        #: Injectable so the whole provider is testable without a network.
        self._opener = opener or urllib.request.urlopen

    def read(self, data: bytes, mime_type: str) -> OcrResult:
        if not self.api_key:
            return OcrResult("", self.name, failed_reason="GROQ_API_KEY is not set")
        if not self.model:
            return OcrResult("", self.name, failed_reason="GROQ_MODEL is not set")

        payload = self._payload(data, mime_type)
        last_error = "unknown error"
        for attempt in range(self.max_retries + 1):
            try:
                text = self._call(payload)
                if text.strip() == NO_TEXT_FOUND:
                    return OcrResult(
                        "", self.name, failed_reason="the image contains no readable text"
                    )
                return OcrResult(text=text, provider=self.name)
            except urllib.error.HTTPError as exc:
                body = exc.read().decode("utf-8", errors="replace")[:300]
                last_error = f"HTTP {exc.code}: {body}"
                if exc.code not in (408, 429, 500, 502, 503, 504):
                    break  # a 4xx we caused will not fix itself on retry
                wait = _retry_after(exc, body)
                if wait is not None and attempt < self.max_retries:
                    # Groq states how long to wait. Exponential backoff ignores
                    # it and retries far too early -- against an 8000 TPM limit
                    # and ~2400 tokens an image, that just burns the quota and
                    # stalls the run.
                    time.sleep(min(wait, self.max_backoff_seconds))
                    continue
            except (urllib.error.URLError, TimeoutError, OSError) as exc:
                last_error = f"{type(exc).__name__}: {exc}"
            except (KeyError, IndexError, ValueError) as exc:
                last_error = f"unexpected response shape: {type(exc).__name__}: {exc}"
                break
            if attempt < self.max_retries:
                time.sleep(2**attempt)

        logger.warning("groq OCR failed: %s", last_error)
        return OcrResult("", self.name, failed_reason=last_error)

    def _payload(self, data: bytes, mime_type: str) -> bytes:
        encoded = base64.b64encode(data).decode("ascii")
        body = {
            "model": self.model,
            # Vision models reason by default; that output is not wanted here
            # and breaks structured responses.
            "reasoning_effort": "none",
            "temperature": 0,
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": _PROMPT},
                        {
                            "type": "image_url",
                            "image_url": {"url": f"data:{mime_type};base64,{encoded}"},
                        },
                    ],
                }
            ],
        }
        return json.dumps(body).encode("utf-8")

    def _call(self, payload: bytes) -> str:
        request = urllib.request.Request(
            _ENDPOINT,
            data=payload,
            headers=net_headers(
                Authorization=f"Bearer {self.api_key}",
                **{"Content-Type": "application/json"},
            ),
            method="POST",
        )
        with self._opener(request, timeout=self.timeout) as response:
            decoded = json.loads(response.read().decode("utf-8"))
        return decoded["choices"][0]["message"]["content"] or ""
