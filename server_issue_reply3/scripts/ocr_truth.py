#!/usr/bin/env python3
"""Transcribe one screenshot and write a ground-truth case for it.

The only part of `tests/ocr_truth/` that needs an image or a network, which is
why it is a script and no test invokes it.

    python scripts/ocr_truth.py shot.png --name a_mangled_prefix
    python scripts/ocr_truth.py shot.png --name x --abstains developer_key
    python scripts/ocr_truth.py shot.png --name x --print   # transcribe only

It writes the `read` half -- what OCR actually returned -- and leaves `truth`
**empty for a person to hand-type from the image**. That is not a convenience
gap: a ground truth generated from the same read it is meant to check is not a
ground truth, and the whole harness would then only ever confirm that the
pipeline agrees with itself.

Two things it refuses to do. It never overwrites an existing case (a case whose
`truth` somebody typed is unrecoverable work), and it refuses to run at all
under `CI`, matching `GOLDEN_REGENERATE`'s guard -- a committed case is a
reviewed artefact, not a build product.

**Read the case file before committing it.** A real screenshot of a real
partner's Postman window carries their credentials and their customer's data.
Nothing here redacts anything: the transcription is written verbatim, because a
redacted `read` would measure a different string from the one the pipeline sees.
Type a synthetic `truth` and replace the credentials in `read` with the
fixture values, or do not commit the case.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.attachments.detect import detect
from app.attachments.hashing import content_hash
from app.config.settings import Settings
from app.ocr.cache import OcrCache
from app.ocr.pipeline import transcribe
from app.pipeline.factory import ocr_provider

CASE_DIR = Path(__file__).resolve().parents[1] / "tests" / "ocr_truth" / "cases"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("image", type=Path, help="a screenshot to transcribe")
    parser.add_argument("--name", default="", help="the case name (file stem)")
    parser.add_argument(
        "--abstains",
        action="append",
        default=[],
        metavar="CREDENTIAL",
        help="a credential this read is expected to soften to an abstention",
    )
    parser.add_argument(
        "--print",
        dest="print_only",
        action="store_true",
        help="print the transcription and write nothing",
    )
    parser.add_argument("--env", default=".env")
    args = parser.parse_args()

    if os.environ.get("CI"):
        print("refusing to write a ground-truth case in CI", file=sys.stderr)
        return 2
    if not args.image.exists():
        print(f"no such image: {args.image}", file=sys.stderr)
        return 1
    if not args.print_only and not args.name:
        print("--name is required unless --print is given", file=sys.stderr)
        return 1

    data = args.image.read_bytes()
    settings = Settings.load(args.env)
    # `ocr_provider` returns `NullOCRProvider` rather than `None` when Groq is
    # unconfigured, and that provider's own `failed_reason` says so -- so the
    # `result.ok` check below reports it, and there is no second place here that
    # has to know what "configured" means.
    provider = ocr_provider(settings)

    # Through the same cache the pipeline uses, so a screenshot already
    # transcribed on a real run costs nothing to add a case for -- and so the
    # `read` here is byte-identical to the one the pipeline saw.
    result = transcribe(
        data,
        detect(data),
        content_hash(data),
        provider,
        OcrCache(settings.ocr_cache_dir),
    )
    if not result.ok:
        print(f"OCR failed: {result.failed_reason}", file=sys.stderr)
        return 1
    if not result.has_text:
        print("OCR returned no readable text -- there is no case to write", file=sys.stderr)
        return 1

    if args.print_only:
        print(result.text)
        return 0

    path = CASE_DIR / f"{args.name}.json"
    if path.exists():
        print(f"{path.name} already exists -- refusing to overwrite", file=sys.stderr)
        return 1

    path.write_text(
        json.dumps(
            {
                "name": args.name,
                # Left empty on purpose. Type it from the image, character for
                # character, before committing.
                "truth": "",
                "read": result.text,
                "expect_abstentions": args.abstains,
                "known_limits": [],
                "notes": "",
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    print(f"wrote {path}")
    print()
    print("Now, by hand:")
    print("  1. type `truth` from the image, character for character")
    print("  2. replace any real credential in `read` with the fixture values")
    print("  3. write `notes` saying what this case is for")
    print("  4. read the whole file before committing it")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
