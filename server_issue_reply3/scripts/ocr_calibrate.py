#!/usr/bin/env python3
"""Replay the OCR cache through the extractor and report what repair would do.

Read-only, offline, and it writes nothing: no Gmail, no Groq, no state store,
and the cache is read as **files** rather than through `OcrCache`, which is the
only way to see them at all now that `CACHE_VERSION` treats every version-1
entry as a miss.

    python scripts/ocr_calibrate.py
    python scripts/ocr_calibrate.py --detail       # one line per entry
    python scripts/ocr_calibrate.py --cache data/ocr_cache

This is Step 0 of the OCR accuracy work and it exists to be run *before* a
threshold is changed. Each real transcription is wrapped as an
`ATTACHMENT_OCR` attachment on a synthetic one-message thread, normalised
exactly as the pipeline normalises it, and then reported on four axes:

* **blank reads** -- an entry that transcribed to nothing usable, which used to
  be cached forever and logged `ok: true` (G1);
* **path prefixes** -- what `repair.snap_path_prefix` would snap, what it would
  abstain on, and what it would leave alone (G2);
* **credentials** -- which values a screenshot supplied that are not even
  shaped like the credential they sit under, and would therefore now be
  abstained on rather than accused at CONFIRMED (G3);
* **blanked fields** -- a field OCR read as empty is dropped by `_emit`, so it
  is indistinguishable from "never sent" and the reply asks for something the
  partner did send. Counted here because it is bounded but real.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.config.environments import CREDENTIALS
from app.domain.enums import EvidenceSource
from app.domain.models import Attachment, Message
from app.evidence.normalizer import normalize_messages
from app.evidence.repair import snap_path_prefix
from app.evidence.text import looks_textless


def known_prefixes(env_path: str = ".env") -> tuple[str, ...]:
    """The API-name segment of each environment's version prefix.

    Read out of the settings rather than written down here, so this script
    cannot disagree with the pipeline about what a known prefix is -- the
    duplication `scope.PRODUCTION_PATH_MARKERS` already is.
    """
    from app.config.settings import Settings

    settings = Settings.load(env_path) if Path(env_path).exists() else Settings.load(None)
    names = []
    for prefix in (settings.staging_version_prefix, settings.production_version_prefix):
        parts = [p for p in prefix.split("/") if p]
        if parts:
            names.append(parts[0])
    return tuple(dict.fromkeys(names))


def entries(cache: Path) -> list[tuple[str, str]]:
    """Every cached transcription, as ``(digest, text)``, oldest path first."""
    found = []
    for path in sorted(cache.rglob("*.json")):
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        found.append((path.stem[:12], payload.get("text", "")))
    return found


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cache", type=Path, default=Path("data/ocr_cache"))
    parser.add_argument("--env", default=".env")
    parser.add_argument("--detail", action="store_true", help="one line per entry")
    args = parser.parse_args()

    if not args.cache.exists():
        print(f"no cache at {args.cache}")
        return 1

    prefixes = known_prefixes(args.env)
    cached = entries(args.cache)
    specs = {spec.canonical: spec for spec in CREDENTIALS}

    blank: list[str] = []
    snapped: list[tuple[str, str]] = []
    abstained: list[tuple[str, str]] = []
    untouched = 0
    no_url = 0
    malformed: list[tuple[str, str, str]] = []
    blanked: list[tuple[str, str]] = []

    for digest, text in cached:
        if looks_textless(text):
            blank.append(digest)
            continue

        message = Message(
            message_id=digest,
            body="",
            attachments=(
                Attachment(
                    attachment_id=digest,
                    filename=f"{digest}.png",
                    text=text,
                    source=EvidenceSource.ATTACHMENT_OCR,
                ),
            ),
        )
        request, _response = normalize_messages([message])

        if request.url:
            # No corroboration is available here by construction: a cache entry
            # is one image with no thread around it. That is the conservative
            # direction -- it can only make a snap *less* likely than in the
            # pipeline, never more.
            repaired, note = snap_path_prefix(request.url, prefixes)
            if note is None:
                untouched += 1
            elif repaired != request.url:
                snapped.append((digest, note))
            else:
                abstained.append((digest, note))
        else:
            no_url += 1

        for canonical, spec in specs.items():
            evidence = request.evidence.get(canonical)
            if evidence is None or not evidence.ocr_only:
                continue
            if spec.well_formed(evidence.value) is False:
                malformed.append((digest, canonical, evidence.value or ""))

        for canonical in specs:
            if f"{canonical}:" in text.lower() and request.evidence.get(canonical) is None:
                blanked.append((digest, canonical))

        if args.detail:
            print(f"{digest}  url={request.url or '-'}")

    total = len(cached)
    readable = total - len(blank)
    print()
    print(f"cache               {args.cache}  ({total} entries)")
    print(f"known prefixes      {', '.join(prefixes) or '(none)'}")
    print()
    print(f"G1  blank reads     {len(blank):3d} of {total}"
          f"  ({', '.join(blank) or 'none'})")
    print(f"    readable        {readable:3d}")
    print()
    print(f"G2  no url          {no_url:3d} of {readable}")
    print(f"    left alone      {untouched:3d}   (already a known prefix, or nothing close)")
    print(f"    would snap      {len(snapped):3d}")
    for digest, note in snapped:
        print(f"      {digest}  {note}")
    print(f"    would abstain   {len(abstained):3d}")
    for digest, note in abstained:
        print(f"      {digest}  {note}")
    print()
    print(f"G3  malformed creds {len(malformed):3d}   (would abstain, not accuse)")
    for digest, canonical, value in malformed:
        print(f"      {digest}  {canonical}: {len(value)} chars")
    print()
    print(f"--  blanked fields  {len(blanked):3d}   (labelled in the image, no candidate)")
    for digest, canonical in blanked:
        print(f"      {digest}  {canonical}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
