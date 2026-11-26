#!/usr/bin/env python3
"""Print the documentation answer a saved thread would receive. Sends nothing.

The review step for the answering path, and the only one there is before a
reply reaches a partner:

    .venv/bin/python scripts/answer_file.py samples/*.txt
    .venv/bin/python scripts/answer_file.py --summary /path/to/threads/*.txt

Read-only by construction -- it opens files, the pinned bundle and nothing
else. There is no flag that makes it send.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.apidocs.registry import EndpointRegistry
from app.config.settings import Settings
from app.curlgen.reference import build_reference_curl
from app.drafting.answer import build_answer
from app.drafting.outbound import validate as validate_outbound
from app.pipeline.question import resolve


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("paths", nargs="+", type=Path)
    parser.add_argument("--env", default=".env")
    parser.add_argument(
        "--summary", action="store_true", help="one line per thread, no bodies"
    )
    args = parser.parse_args()

    settings = Settings.load(args.env)
    registry = EndpointRegistry.load(settings.bundle_path)
    profile = settings.production_profile()

    answered = 0
    for path in args.paths:
        text = path.read_text(encoding="utf-8", errors="replace")
        subject = ""
        for line in text.splitlines():
            if line.startswith("SUBJECT "):
                subject = line[8:].strip()
                break

        resolution = resolve(text, registry, profile=profile)
        curl = (
            build_reference_curl(
                resolution.endpoint, profile, field_values=registry.field_values
            )
            if resolution.endpoint is not None
            else ""
        )
        answer = build_answer(resolution, subject=subject, curl=curl)

        if args.summary:
            verdict = "ANSWER " if answer.applies else "  --   "
            if answer.applies and answer.partial:
                verdict = "PARTIAL"
            endpoint = resolution.endpoint.slug if resolution.endpoint else "-"
            print(
                f"{verdict}  facts={len(answer.facts):<2} "
                f"open={len(answer.unanswered):<2} {endpoint:<24} {subject[:44]}"
            )
        elif answer.applies:
            checked = validate_outbound(answer.body)
            print("=" * 78)
            print(f"THREAD   {path.stem}")
            print(f"SUBJECT  {subject}")
            print(f"VALIDATE {'ok' if checked.ok else checked.summary}")
            print("=" * 78)
            print(answer.body)

        answered += 1 if answer.applies else 0

    print(f"\n{answered} of {len(args.paths)} thread(s) would receive an answer.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
