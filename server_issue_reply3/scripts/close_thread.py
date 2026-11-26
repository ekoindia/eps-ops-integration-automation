#!/usr/bin/env python3
"""Take a thread off the "waiting on a person" list, with a reason.

    scripts/close_thread.py --thread 1a0a9c5330d4589d --reason out-of-scope \
        --note "invoice request, forwarded to finance"
    scripts/close_thread.py --thread 1a0944d7302a2854 --reason answered-by-person \
        --note "Priya held a call with the partner on 2026-09-17"

For the threads the pipeline cannot close by itself. A run closes a thread when
a person's reply is the latest message, or when the relevance gate says it is
no API ticket -- but a partner's "yes, 12 PM works" after that reply reopens the
first, and a marketing mail that carries a `curl` line passes the second. A
person reading the mailbox is the only one who can tell those apart.

**It sends nothing and decides nothing.** It writes one row that is newer than
the thread's refusal or withhold, and only when that refusal or withhold is
still the latest row: a thread that has since been answered, or is already
closed, is left alone and reported. A partner writing again produces a new
diagnosis row, so a closed thread that needs a person again comes back on its
own.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from app.config.settings import Settings
from app.storage.state import CLOSED_ANSWERED_BY_PERSON, CLOSED_OUT_OF_SCOPE, StateStore

REASONS = {
    "answered-by-person": CLOSED_ANSWERED_BY_PERSON,
    "out-of-scope": CLOSED_OUT_OF_SCOPE,
}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--thread", action="append", required=True, help="repeatable")
    parser.add_argument("--reason", choices=sorted(REASONS), required=True)
    parser.add_argument(
        "--note", required=True, help="what a person found; stored as the row's detail"
    )
    parser.add_argument("--env", default=".env")
    args = parser.parse_args(argv)

    note = args.note.strip()
    if not note:
        raise SystemExit("--note is empty: say what you found, it is the only record of why")

    settings = Settings.load(args.env)
    # A close is a statement about a thread this box has already decided on, so
    # there is nothing to close in a store that does not exist -- and creating
    # one here would be a write with no decision behind it.
    if not settings.db_path.exists():
        raise SystemExit(f"no state database at {settings.db_path}")
    store = StateStore(settings.db_path)

    outcome = REASONS[args.reason]
    left = 0
    for thread_id in args.thread:
        if store.close_if_waiting(thread_id, outcome, f"closed by an operator: {note}"):
            print(f"{thread_id}  {outcome}")
        else:
            left += 1
            latest = store.history(thread_id)
            state = latest[-1].outcome if latest else "never recorded"
            print(f"{thread_id}  left alone: latest row is {state}, not a refusal or withhold")
    return 1 if left else 0


if __name__ == "__main__":
    raise SystemExit(main())
