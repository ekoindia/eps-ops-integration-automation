"""Write and read the pinned documentation snapshot."""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from app.apidocs.source import DocumentationSource


def bundle_sha256(bundle: Any) -> str:
    """A stable content hash of the bundle itself, envelope excluded.

    Taken over a canonical serialisation -- sorted keys, no whitespace -- so it
    answers *"is this the same knowledge?"* and not *"is this the same file?"*.
    Reformatting the snapshot, or writing it from a different Python version,
    must not look like the documentation changed.

    This is deliberately **our** hash rather than `meta.bundleVersion`. That one
    is computed upstream over `{topics, apis, recipes}` and we would be trusting
    the same document to vouch for itself; this one is computed here, over what
    we actually load, and is what catches a snapshot edited by hand.
    """
    canonical = json.dumps(bundle, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def write_snapshot(source: DocumentationSource, destination: Path | str) -> dict[str, Any]:
    bundle = source.fetch()
    path = Path(destination)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "fetched_at": datetime.now(UTC).isoformat(),
        "bundle_version": bundle.get("meta", {}).get("bundleVersion", "unknown"),
        "endpoint_count": len(bundle.get("apis", [])),
        "snapshot_sha256": bundle_sha256(bundle),
        "bundle": bundle,
    }
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    # The pin that `registry._verify_pin` checks, kept outside the envelope it guards.
    path.with_name(f"{path.stem}.sha256").write_text(payload["snapshot_sha256"] + "\n", encoding="utf-8")
    return {k: v for k, v in payload.items() if k != "bundle"}
