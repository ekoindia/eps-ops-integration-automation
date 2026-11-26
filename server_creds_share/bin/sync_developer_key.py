#!/usr/bin/env python
"""Make one partner's ekodb Developer Key match 3scale: save it if empty, replace it if different.

    .venv/bin/python bin/sync_developer_key.py --csp-code 49790001            # dry run
    .venv/bin/python bin/sync_developer_key.py --csp-code 49790001 --write    # the UPDATE

**Who calls it.**  The support-reply pipeline, when a production ticket answers HTTP 401 and the
partner is known (owner, 2026-10-07), and a person by hand.  It knows nothing about who asks; the
caller reads one JSON line off stdout.  The decision and its reasons are in
``eko_provision/developer_key_sync.py``.

**What it touches.**  3scale through ``find_sole_account`` and ``harvest_user_key`` -- both
read-only; nothing that creates an account, accepts an application or edits a filter is named in
this file.  ekodb through the read-only SSH path for ``service_provider``, and through QueryGate for
the one ``developer_key`` read and write.

**What it prints.**  Exactly one JSON line on stdout, always, with edges and never a key::

    {"result": "UPDATED", "csp_code": "...", "before": "443a5…8622", "after": "9f0c1…77ab", ...}

**It yields to the provisioning cron** (``.cron.lock``, non-blocking), which owns the shared 3scale
admin session.

Exit codes: 0 done (SAVED, UPDATED, UNCHANGED, WOULD_*), 1 refused or failed,
            2 not configured, 3 the provisioning cron holds the lock.
"""

from __future__ import annotations

import argparse
import fcntl
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from eko_provision.config import Config
from eko_provision.db.querygate import QuerygateClient
from eko_provision.developer_key_sync import (
    CHANGED,
    SyncReport,
    SyncResult,
    sync_developer_key,
)
from eko_provision.errors import ConfigError, ProvisionError
from eko_provision.pipeline import db_factory
from eko_provision.state import StateStore, key_edges, now_iso
from eko_provision.threescale.provision import open_provisioner

_EXIT = {
    SyncResult.REFUSED: 1,
    SyncResult.FAILED: 1,
    SyncResult.NOT_CONFIGURED: 2,
    SyncResult.BUSY: 3,
}


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawTextHelpFormatter
    )
    parser.add_argument("--csp-code", required=True, help="the partner to bring in line")
    parser.add_argument(
        "--expect-service-provider",
        default="",
        help="refuse unless ekocsp maps the CSP code to this service_provider",
    )
    parser.add_argument("--write", action="store_true", help="perform the UPDATE")
    parser.add_argument(
        "--reason", default="", help="recorded in the QueryGate audit log beside the write"
    )
    parser.add_argument("--env", default=".env")
    args = parser.parse_args()
    report = run(
        args.csp_code.strip(),
        expect_provider=args.expect_service_provider.strip(),
        write=args.write,
        reason=args.reason.strip(),
        env=args.env,
    )
    print(report.as_json())
    return _EXIT.get(report.result, 0)


def run(csp: str, *, expect_provider: str, write: bool, reason: str, env: str) -> SyncReport:
    try:
        cfg = Config.load(env)
        cfg.require_querygate()
        if write:
            cfg.require_developer_key_write()
    except ConfigError as exc:
        return SyncReport(SyncResult.NOT_CONFIGURED, csp, detail=str(exc))

    lock_path = Path(__file__).resolve().parent.parent / ".cron.lock"
    handle = os.open(lock_path, os.O_RDWR | os.O_CREAT, 0o644)
    try:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return SyncReport(
                SyncResult.BUSY, csp, detail="the provisioning pipeline is running"
            )
        return _sync(cfg, csp, expect_provider, write, reason)
    finally:
        fcntl.flock(handle, fcntl.LOCK_UN)
        os.close(handle)


def _sync(cfg: Config, csp: str, expect_provider: str, write: bool, reason: str) -> SyncReport:
    try:
        with db_factory(cfg) as mysql:
            provider = mysql.fetch_csp_record(csp).service_provider.strip()
    except (ConfigError, ProvisionError) as exc:
        return SyncReport(SyncResult.FAILED, csp, detail=f"ekocsp lookup failed: {exc}")
    if expect_provider and provider != expect_provider:
        return SyncReport(
            SyncResult.REFUSED,
            csp,
            detail=(
                f"ekocsp maps {csp} to service_provider {provider}, "
                f"not {expect_provider} as the caller expected"
            ),
        )

    store = StateStore(cfg.pipeline.state_db_path)
    row = store.get(csp)
    mailed = row.user_key_fingerprint if row is not None else None

    try:
        with open_provisioner(cfg) as provisioner:
            account, found = provisioner.find_sole_account(csp)
            if account is None:
                return SyncReport(
                    SyncResult.REFUSED,
                    csp,
                    detail=f"{found} 3scale accounts match {csp}; exactly one is required",
                )
            key = provisioner.harvest_user_key(account, csp_code=csp)
    except (ConfigError, ProvisionError) as exc:
        return SyncReport(SyncResult.FAILED, csp, detail=f"3scale lookup failed: {exc}")

    report = sync_developer_key(
        csp_code=csp,
        service_provider=provider,
        threescale_key=key,
        store=QuerygateClient(cfg.querygate),
        mailed_fingerprint=mailed,
        write=write,
        reason=reason or f"developer_key sync from 3scale for CSP {csp}",
    )
    if report.result in CHANGED and row is not None:
        # The ledger says the key reached ekodb, as the pipeline's own write would record it.
        store.record(csp, developer_key_saved_at=now_iso(), user_key_edges=key_edges(key))
    return report


if __name__ == "__main__":
    raise SystemExit(main())
