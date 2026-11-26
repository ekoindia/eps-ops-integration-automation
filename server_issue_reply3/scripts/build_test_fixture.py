#!/usr/bin/env python3
"""Regenerate the committed documentation fixture used by the test suite.

Tests must not depend on the downloaded 816 KB bundle, so a three-endpoint
subset plus the error-code table is committed instead.

Documented *example* values are neutralised on the way in. The published
`initiator_id` example happens to be the same value as our configured staging
credential, and a credential value should not sit in a committed file even when
its source is public documentation. No rule reads `example`, so replacing them
costs nothing.

    python scripts/build_test_fixture.py
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "knowledge" / "eps_bundle.json"
TARGET = ROOT / "tests" / "fixtures" / "endpoints_fixture.json"
KEEP = {"pan-advanced", "pan-lite", "pan-bulk-status"}

_TEN_DIGITS = re.compile(r"^\d{10}$")


def _neutralise(value: Any) -> Any:
    """Replace anything that looks like a real mobile number or key."""
    if isinstance(value, str) and _TEN_DIGITS.match(value):
        return "9000000000"
    if isinstance(value, dict):
        return {k: _neutralise(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_neutralise(v) for v in value]
    return value


def main() -> int:
    if not SOURCE.exists():
        print(f"{SOURCE} not found; run scripts/snapshot_docs.py first", file=sys.stderr)
        return 1

    raw = json.loads(SOURCE.read_text(encoding="utf-8"))["bundle"]
    subset = {
        "meta": {
            "org": raw["meta"]["org"],
            "apiVersion": raw["meta"]["apiVersion"],
            # A fixed marker, so a real bundle refresh cannot silently change
            # the docs_version recorded in every golden file.
            "bundleVersion": "test-fixture-1",
        },
        "topics": {"errors": raw["topics"]["errors"]},
        "apis": [_neutralise(a) for a in raw["apis"] if a["slug"] in KEEP],
    }
    TARGET.write_text(
        json.dumps(subset, indent=1, ensure_ascii=False, sort_keys=True), encoding="utf-8"
    )
    print(f"wrote {TARGET.relative_to(ROOT)}: {[a['slug'] for a in subset['apis']]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
