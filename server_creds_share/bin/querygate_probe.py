#!/usr/bin/env python
"""Prove the QueryGate path works, reading only, before a single byte is written.

    .venv/bin/python bin/querygate_probe.py
    .venv/bin/python bin/querygate_probe.py --csp-code 48820001

**Why a probe and not a unit test.**  The three things that can be wrong here are all outside
this repo and none of them can be faked: the rack cannot reach the database, the agent's key is
rejected, or the key works but its *policy* is missing.  From the outside those look identical --
a failed call -- so this separates them and says which one you are looking at.

**Read-only by construction.**  It calls ``/api/v1/health`` and, given a CSP code, one SELECT.
There is no code path here that writes.  ``ALLOW_DEVELOPER_KEY_WRITE`` is irrelevant to it, which
is the point: the read path has to be provable while the write gate is still off.

**It prints edges, never a key.**  ``443a5…8622``, the same nine characters
``bin/developer_key_edges.py`` prints, for the same reason -- enough to answer "is that the right
key?" without putting a credential on a terminal or in a scrollback buffer.

Exit codes: 0 everything worked, 1 something did not, 2 the arguments were wrong.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from eko_provision.config import Config
from eko_provision.db.querygate import TABLE, QuerygateClient
from eko_provision.errors import ProvisionError
from eko_provision.pipeline import db_factory
from eko_provision.state import key_edges


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawTextHelpFormatter
    )
    parser.add_argument(
        "--csp-code",
        help=(
            "read this partner's stored Developer Key. Omit to check the connection only. "
            "The service_provider id is looked up the usual way, over the SSH tunnel, so this "
            "also confirms the two paths agree about who the partner is."
        ),
    )
    parser.add_argument("--env-file", default=".env", help="defaults to .env")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    cfg = Config.load(args.env_file)

    try:
        cfg.require_querygate()
    except ProvisionError as e:
        print(f"config: {e}", file=sys.stderr)
        return 1

    client = QuerygateClient(cfg.querygate)
    print(f"broker:   {cfg.querygate.base_url}")

    # 1. Is the broker there, and does it know this key?
    try:
        agent = client.health()
    except ProvisionError as e:
        print(f"health:   FAILED -- {e}", file=sys.stderr)
        print(
            "\nA refusal here is the key; a timeout is the network. As of 2026-09-17 the rack "
            "cannot reach 10.20.30.15:3306 at all, so a timeout is expected until a tunnel or "
            "a firewall route exists.",
            file=sys.stderr,
        )
        return 1
    print(f"agent:    {agent}")

    if not args.csp_code:
        print("\nConnection and key are good. Re-run with --csp-code to exercise the policy.")
        return 0

    # 2. Who is this partner?  Read over the existing read-only tunnel, deliberately: if the two
    #    paths disagree about service_provider, the write would land on the wrong row, and that is
    #    exactly the failure worth catching before the write exists.
    try:
        with db_factory(cfg) as mysql:
            record = mysql.fetch_csp_record(args.csp_code)
    except ProvisionError as e:
        print(f"lookup:   FAILED -- {e}", file=sys.stderr)
        return 1
    print(f"csp:      {args.csp_code}  ({record.display_name})")
    print(f"provider: {record.service_provider}")

    # 3. Can the agent read that row?  This is the step that proves the POLICY, not just the key.
    try:
        stored = client.read_developer_key(record.service_provider)
    except ProvisionError as e:
        print(f"read:     FAILED -- {e}", file=sys.stderr)
        if "No access policy" in str(e):
            print(
                f"\nThe key works but the agent has no policy for {TABLE}. Add one in the "
                "QueryGate admin UI -- SELECT only to begin with.",
                file=sys.stderr,
            )
        return 1

    if stored is None:
        print("stored:   (empty) -- this partner has no Developer Key saved yet")
    else:
        print(f"stored:   {key_edges(stored) or '(too short to edge)'}")

    print("\nRead path is proved: broker, key, policy and row all line up.")
    return 0


if __name__ == "__main__":  # pragma: no cover - thin CLI shell
    raise SystemExit(main())
