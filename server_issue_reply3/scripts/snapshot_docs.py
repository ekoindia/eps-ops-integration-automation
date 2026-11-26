#!/usr/bin/env python3
"""Refresh the local documentation snapshot.

This is the only command in the project that touches the network. Diagnosis
never does.

    python scripts/snapshot_docs.py
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.apidocs.snapshot import write_snapshot
from app.apidocs.source import EpsNpmBundleSource
from app.config.settings import Settings


def main() -> int:
    settings = Settings.load(".env")
    source = EpsNpmBundleSource(settings.bundle_package, settings.bundle_version)
    info = write_snapshot(source, settings.bundle_path)
    print(
        f"snapshot written to {settings.bundle_path}: "
        f"{info['endpoint_count']} endpoints, bundle_version={info['bundle_version']}, "
        f"fetched_at={info['fetched_at']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
