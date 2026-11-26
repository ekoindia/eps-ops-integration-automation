#!/usr/bin/env python
"""Store one already-provisioned partner's Developer Key in ekodb, by hand.

    .venv/bin/python bin/store_developer_key.py --csp-code 55200001           # dry run
    .venv/bin/python bin/store_developer_key.py --csp-code 55200001 --write   # the UPDATE

**Why this exists.**  The pipeline stores the key itself, right after the credential mail goes
out -- but only when QueryGate is configured, and until 2026-10-01 the rack's ``.env`` had no
``QUERYGATE_*`` at all.  Every partner completed before then has a NULL ``developer_key``.  This
settles them one at a time, with the same broker call the pipeline makes.

**The key comes from 3scale, and is checked against what was mailed.**  The ledger never holds a
key, only its fingerprint and edges, recorded the moment it was harvested.  So the key is read
again from 3scale (``find_account`` + ``harvest_user_key``, both read-only -- ``provision`` and
``accept_application`` are not named in this file) and must match **both** before anything is
written.  A key that was regenerated since, or an account that resolved to the wrong partner,
stops here instead of landing in ekodb.

**Refusals, in order:** no ledger row; the credential mail has not gone out; the ledger already
says the key was saved; the 3scale key does not match the ledger; ekodb already holds a
Developer Key for this partner (this never overwrites one -- that is a decision for a human).

**It prints edges, never a key.**  ``443a5…8622``, for the reason ``developer_key_edges.py`` gives.

**It yields to the pipeline.**  It takes ``.cron.lock`` non-blocking, because a browser session
against the shared 3scale admin account is the one resource it contends for.

Exit codes: 0 done (or the dry run passed every check), 1 a check or a call failed,
            2 not configured, 3 the pipeline holds the lock.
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
from eko_provision.errors import ConfigError, ProvisionError
from eko_provision.pipeline import db_factory
from eko_provision.state import StateStore, fingerprint, key_edges, now_iso
from eko_provision.threescale.provision import open_provisioner


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawTextHelpFormatter
    )
    parser.add_argument("--csp-code", required=True, help="the partner to settle")
    parser.add_argument(
        "--write", action="store_true", help="perform the UPDATE; without it, check only"
    )
    parser.add_argument("--env", default=".env")
    args = parser.parse_args()
    csp = args.csp_code.strip()

    try:
        cfg = Config.load(args.env)
        cfg.require_querygate()
        if args.write:
            cfg.require_developer_key_write()
    except ConfigError as exc:
        print(f"not configured: {exc}", file=sys.stderr)
        return 2

    store = StateStore(cfg.pipeline.state_db_path)
    row = store.get(csp)
    if row is None:
        print(f"no ledger row for {csp}; this pipeline never provisioned it", file=sys.stderr)
        return 1
    if not (row.credentials_message_id or row.credentials_draft_gone_at):
        print(f"{csp}: the credential mail has not gone out; refusing", file=sys.stderr)
        return 1
    if row.developer_key_saved_at:
        print(f"{csp}: already saved at {row.developer_key_saved_at}; nothing to do")
        return 0
    if not (row.user_key_fingerprint and row.user_key_edges):
        print(f"{csp}: the ledger has no record of the mailed key to check against", file=sys.stderr)
        return 1

    lock_path = Path(__file__).resolve().parent.parent / ".cron.lock"
    handle = os.open(lock_path, os.O_RDWR | os.O_CREAT, 0o644)
    try:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            print("the provisioning pipeline is running; try again after it", file=sys.stderr)
            return 3
        return _settle(cfg, store, csp, row.user_key_fingerprint, row.user_key_edges, args.write)
    finally:
        fcntl.flock(handle, fcntl.LOCK_UN)
        os.close(handle)


def _settle(
    cfg: Config, store: StateStore, csp: str, mailed_fp: str, mailed_edges: str, write: bool
) -> int:
    try:
        with db_factory(cfg) as mysql:
            record = mysql.fetch_csp_record(csp)
        provider = record.service_provider
        print(f"csp:      {csp}  ({record.display_name})")
        print(f"provider: {provider}")

        with open_provisioner(cfg) as provisioner:
            account = provisioner.find_account(csp)
            if account is None:
                print(f"no 3scale account for {csp}", file=sys.stderr)
                return 1
            key = provisioner.harvest_user_key(account, csp_code=csp)
    except (ConfigError, ProvisionError) as exc:
        print(f"lookup failed: {exc}", file=sys.stderr)
        return 1

    print(f"3scale:   {key_edges(key) or '(not a User Key)'}   mailed: {mailed_edges}")
    if fingerprint(key) != mailed_fp or key_edges(key) != mailed_edges:
        print("the 3scale key is not the one that was mailed; refusing", file=sys.stderr)
        return 1

    client = QuerygateClient(cfg.querygate)
    try:
        stored = client.read_developer_key(provider)
    except ProvisionError as exc:
        print(f"read failed: {exc}", file=sys.stderr)
        return 1
    if stored:
        if stored == key:
            print("ekodb:    already holds this key; recording it in the ledger")
            if write:
                store.record(csp, developer_key_saved_at=now_iso())
            return 0
        print(
            f"ekodb:    holds a DIFFERENT key ({key_edges(stored)}); not overwriting",
            file=sys.stderr,
        )
        return 1
    print("ekodb:    (empty)")

    if not write:
        print("\nEvery check passed. Re-run with --write to store it.")
        return 0

    try:
        result = client.set_developer_key(
            provider, key, csp_code=csp, reason=f"backfill: credentials mailed for CSP {csp}"
        )
        after = client.read_developer_key(provider)
    except ProvisionError as exc:
        print(f"write failed: {exc}", file=sys.stderr)
        return 1
    print(f"written:  {result.affected_rows} row, before {result.before_edges} "
          f"after {result.after_edges}")
    if after != key:
        print("read-back does not match the key just written", file=sys.stderr)
        return 1
    store.record(csp, developer_key_saved_at=now_iso())
    print("read-back matches; ledger updated")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
