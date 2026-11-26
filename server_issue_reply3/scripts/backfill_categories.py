#!/usr/bin/env python3
"""Categorise this month's inbox for the dashboard's topic and email counts.

    scripts/backfill_categories.py                     # print the table, write nothing
    scripts/backfill_categories.py --write             # store it
    scripts/backfill_categories.py --since 2026-09-01  # a different start (IST date)

Every run now stores what each thread is about, but only from the day that code
was deployed, so the "What partners write about" screen would start empty. This
reads the inbox threads active since ``--since`` (default: the 1st of this
month, IST) and categorises each with the pipeline's own logic
(`Orchestrator.category_of`). The dry run prints one line per thread -- group,
topic, why, subject -- which is the table to read by hand before ``--write``:
it is how `config/issue_keywords.json` gets tuned.

**It sends nothing and decides nothing.** Mailbox reads only. ``--write`` adds
`inbox_thread`, `inbox_message` and `thread_category` rows and touches no
decision, send or ask. No OCR is run, so a screenshot-only thread falls to the
keyword pass.
"""

from __future__ import annotations

import argparse
import sys
from collections import Counter
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from app.config.masking import redact
from app.config.settings import Settings
from app.domain.errors import ProviderError
from app.pipeline import factory

IST = timezone(timedelta(hours=5, minutes=30))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--write", action="store_true", help="store the rows")
    parser.add_argument("--since", help="IST date, YYYY-MM-DD (default: the 1st of this month)")
    parser.add_argument("--limit", type=int, default=500, help="most threads to read")
    parser.add_argument("--env", default=".env")
    args = parser.parse_args(argv)

    settings = Settings.load(args.env)
    today = datetime.now(IST).date()
    since = date.fromisoformat(args.since) if args.since else today.replace(day=1)
    # Gmail's `after:` is a day boundary in the mailbox's own zone; one day of
    # slack, because the counts filter on the exact first-message time anyway.
    query = f"{settings.gmail_query} after:{(since - timedelta(days=1)):%Y/%m/%d}"

    # send=False, no LLM, no probe: this object only reads and categorises.
    orchestrator = factory.build(settings, use_llm=False, send=False, probe=False)
    thread_ids = orchestrator.provider.list_thread_ids(query, args.limit)
    print(f"{len(thread_ids)} thread(s) for {query!r}")

    tally: Counter[str] = Counter()
    failed = 0
    for thread_id in thread_ids:
        try:
            thread = orchestrator.provider.get_thread(thread_id)
        except (ProviderError, FileNotFoundError, OSError) as exc:
            failed += 1
            print(f"  {thread_id}  could not read: {type(exc).__name__}")
            continue
        category = orchestrator.category_of(thread)
        if category is None:
            continue  # one of our own staff notices: not mail that came in
        tally[category.group_label] += 1
        subject = redact(thread.subject or "")[:70]
        print(
            f"  {thread_id}  {category.group:<12} {category.topic[:34]:<34} "
            f"{category.basis:<8} {subject}"
        )
        if args.write:
            orchestrator.store_backfill(thread, category)

    print("\nby group:")
    for label, count in tally.most_common():
        print(f"  {count:>4}  {label}")
    if not args.write:
        print("\ndry run: read the table, then pass --write to store it")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
