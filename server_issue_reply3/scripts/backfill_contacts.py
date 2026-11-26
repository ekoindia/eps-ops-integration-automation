#!/usr/bin/env python3
"""Fill in the subject and partner address for threads decided before they were stored.

    scripts/backfill_contacts.py            # list what would be filled, write nothing
    scripts/backfill_contacts.py --write    # read each thread from Gmail and store it

Every run stores the pair for the threads it reads, but a run reads only the
newest threads in the inbox, so an older thread on the "waiting on a person"
list would otherwise never get one. This reads each such thread once.

**It sends nothing and decides nothing.** Mailbox reads only, and one
`thread_contact` row per thread; no decision row is touched.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from app.config.settings import Settings
from app.domain.errors import ProviderError
from app.pipeline.contact import contact_of
from app.pipeline.factory import email_provider
from app.storage.state import StateStore


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--write", action="store_true", help="read Gmail and store the rows")
    parser.add_argument("--env", default=".env")
    args = parser.parse_args(argv)

    settings = Settings.load(args.env)
    # Same reasoning as close_thread.py: a backfill is about threads this box
    # has already decided on, so a missing store means there is nothing to do.
    if not settings.db_path.exists():
        raise SystemExit(f"no state database at {settings.db_path}")
    store = StateStore(settings.db_path)

    missing = store.threads_without_contact()
    print(f"{len(missing)} thread(s) without a stored subject and address")
    if not args.write:
        for thread_id in missing:
            print(f"  {thread_id}")
        if missing:
            print("dry run: pass --write to read them from the mailbox and store them")
        return 0

    provider = email_provider(settings)
    failed = 0
    for thread_id in missing:
        try:
            thread = provider.get_thread(thread_id)
        except (ProviderError, FileNotFoundError, OSError) as exc:
            failed += 1
            print(f"  {thread_id}  could not read: {type(exc).__name__}")
            continue
        subject, email = contact_of(thread)
        store.record_contact(thread_id, subject, email)
        print(f"  {thread_id}  stored")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
