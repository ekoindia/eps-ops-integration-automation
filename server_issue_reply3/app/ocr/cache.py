"""Content-addressed OCR cache.

Keyed on the image bytes, so the same screenshot re-sent in a later message, or
attached to a different thread, is transcribed once ever. This is the single
biggest lever on cost and latency in the pipeline.

The key is the image alone -- :func:`app.attachments.hashing.content_hash` --
and carries no prompt or model component, so a prompt change is otherwise inert
on every image already on disk. :data:`CACHE_VERSION` is what makes it not
inert: an entry written by an older version reads as a **miss**, exactly as a
corrupt one does, so the three blank entries G1 poisoned self-invalidate and
nothing has to be evicted by hand.
"""

from __future__ import annotations

import json
from pathlib import Path

from app.ocr.base import OcrResult

#: Bump this whenever the prompt, the provider contract or the payload shape
#: changes in a way that makes an existing transcription untrustworthy. Version
#: 2 is the `NO_TEXT_FOUND` prompt and the `has_text` write gate (G1); version 1
#: entries carried no marker at all, which is why the check is on *presence*.
CACHE_VERSION = 2


class OcrCache:
    def __init__(self, directory: Path | str) -> None:
        self.directory = Path(directory)

    def _path(self, digest: str) -> Path:
        # Shard by the first two characters: a flat directory of tens of
        # thousands of files gets slow to stat on some filesystems.
        return self.directory / digest[:2] / f"{digest}.json"

    def get(self, digest: str) -> OcrResult | None:
        path = self._path(digest)
        if not path.exists():
            return None
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None  # a corrupt entry is a miss, never an error
        if payload.get("v") != CACHE_VERSION:
            return None  # written under an older contract: re-read it
        return OcrResult(
            text=payload.get("text", ""),
            provider=payload.get("provider", "unknown"),
            cached=True,
        )

    def put(self, digest: str, result: OcrResult) -> None:
        if not result.ok:
            return  # never cache a failure: the next run should retry
        if not result.has_text:
            # An ok-but-textless read. Caching it made a blank permanent: the
            # entry became a hit on every later run, so the screenshot was
            # never re-read and nothing recorded that it had been lost (G1).
            # Not cached, so a fixed prompt or a better model gets another go.
            return
        path = self._path(digest)
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(
                json.dumps(
                    {
                        "v": CACHE_VERSION,
                        "text": result.text,
                        "provider": result.provider,
                    }
                ),
                encoding="utf-8",
            )
        except OSError:
            pass  # an uncacheable result is a performance problem, not a failure
