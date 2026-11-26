#!/usr/bin/env python
"""Read a partner's Developer Key from 3scale and print only its visible ends.

    .venv/bin/python bin/developer_key_edges.py --csp-code 48820001
    .venv/bin/python bin/developer_key_edges.py --csp-code 48820001 --record

**Why edges and not the key.**  Partners routinely paste a *redacted* key into
support mail::

    --header 'developer_key: 443a5**************8622'

Answering "is that the right key?" is the question the edges exist for, and a
fingerprint cannot answer it -- there is no whole value to hash.  3scale is the
only place the key itself lives, so this is where the answer has to come from.

**Why the tool is here.**  The Page Objects and the captured DOM fixtures they
were written from live in this repo.  A second implementation of the login, the
listing search and the application page would be two places to fix when 3scale's
DOM moves, against a portal whose selectors this repo's CLAUDE.md records as
having cost the most to learn.  This repo therefore owns the reading and knows
nothing about who asks -- the dependency runs one way, as it does everywhere
else here: a caller invokes this and reads nine characters off stdout.

**It prints edges, never a key.**  ``443a5…8622``.  The whole value never leaves
this process, never reaches stdout, and is never written anywhere.  9 of 32 hex
characters leaves 92 bits unknown, which is not a credential.

**Read-only, and creating an account is unsayable rather than merely refused.**
It reaches 3scale through ``find_account`` -- which searches and returns ``None``
rather than creating -- and ``harvest_user_key``, documented read-only in
``threescale/ports.py``.  ``provision`` and ``accept_application`` are not named
in this file.  It additionally refuses to start while either write gate is on,
so it cannot be the thing that was running when an account appeared.

**It yields to the pipeline.**  A browser session against the shared 3scale admin
account is the one resource this and the hourly cron genuinely contend for, so
this takes ``.cron.lock`` non-blocking and exits rather than opening a second
session beside a live provisioning run.  Phase 1 wins, as everywhere else.

Exit codes: 0 printed edges, 1 no account or no key, 2 not configured,
            3 the pipeline holds the lock.
"""

from __future__ import annotations

import argparse
import fcntl
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from eko_provision.config import Config
from eko_provision.errors import ConfigError, ProvisionError
from eko_provision.state import StateStore, key_edges
from eko_provision.threescale.provision import open_provisioner


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--csp-code", required=True, help="the partner to look up")
    parser.add_argument(
        "--record",
        action="store_true",
        help="also write the edges to this partner's ledger row, if it has one",
    )
    parser.add_argument("--env", default=".env")
    args = parser.parse_args()

    try:
        cfg = Config.load(args.env)
    except ConfigError as exc:
        print(f"not configured: {exc}", file=sys.stderr)
        return 2

    # Belt and braces. Neither gate is consulted by anything this script calls,
    # so this cannot change behaviour -- it exists so that a run of this tool is
    # never a candidate explanation for an account that appeared.
    if cfg.threescale.allow_account_creation or cfg.threescale.allow_application_accept:
        print(
            "refusing to run with a write gate on; this tool is read-only and should "
            "never be the process that had them enabled",
            file=sys.stderr,
        )
        return 2

    lock_path = Path(__file__).resolve().parent.parent / ".cron.lock"
    handle = os.open(lock_path, os.O_RDWR | os.O_CREAT, 0o644)
    try:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            print("the provisioning pipeline is running; not opening a second 3scale "
                  "session", file=sys.stderr)
            return 3

        try:
            with open_provisioner(cfg) as provisioner:
                account = provisioner.find_account(args.csp_code)
                if account is None:
                    print(f"no 3scale account for {args.csp_code}", file=sys.stderr)
                    return 1
                key = provisioner.harvest_user_key(account, csp_code=args.csp_code)
        except (ConfigError, ProvisionError) as exc:
            print(f"could not read the developer key: {exc}", file=sys.stderr)
            return 1

        edges = key_edges(key)
        if not edges:
            # `key_edges` fails closed on anything too short to edge safely. A
            # User Key is 32 characters, so this means the page gave us
            # something that is not one.
            print("the harvested value is not shaped like a User Key", file=sys.stderr)
            return 1

        if args.record:
            _record(cfg, args.csp_code, edges)

        # The only thing on stdout, so a caller can read it without parsing.
        print(edges)
        return 0
    finally:
        fcntl.flock(handle, fcntl.LOCK_UN)
        os.close(handle)


def _record(cfg: Config, csp_code: str, edges: str) -> None:
    """Write the edges to an existing ledger row. Never creates one.

    ``requests`` is keyed on ``csp_code`` and that key **is** INV-2 -- the
    guarantee that one partner is provisioned exactly once, forever. Inserting a
    row here for a partner this pipeline never provisioned would burn a slot in
    that keyspace on behalf of a support ticket, and could make a later, genuine
    approval mail read as already handled. So: update where a row exists, say so
    where it does not, and let the caller cache it on its own side.
    """
    store = StateStore(cfg.pipeline.state_db_path)
    if store.get(csp_code) is None:
        print(
            f"no ledger row for {csp_code}; edges not recorded here "
            "(a row is only ever created by a real approval mail)",
            file=sys.stderr,
        )
        return
    store.record(csp_code, user_key_edges=edges)
    print(f"recorded on the ledger row for {csp_code}", file=sys.stderr)


if __name__ == "__main__":
    raise SystemExit(main())
