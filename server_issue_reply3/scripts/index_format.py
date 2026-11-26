#!/usr/bin/env python3
"""Learn the shape of our replies from sent mail.

Stores greeting, sign-off and structure only. No reply body is retained, and
none is ever shown to a model.

    python scripts/index_format.py
    python scripts/index_format.py --inbox samples
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.config.settings import Settings
from app.historical.format_profile import derive
from app.pipeline.factory import PROFILE_PATH, email_provider


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--inbox", type=Path, help="read saved emails instead of Gmail")
    parser.add_argument("--limit", type=int, default=100)
    parser.add_argument("--env", default=".env")
    args = parser.parse_args()

    settings = Settings.load(args.env)
    provider = email_provider(settings, inbox=args.inbox)
    query = f"in:sent newer_than:{settings.history_lookback_days}d"

    messages = []
    for thread_id in provider.list_thread_ids(query, args.limit):
        messages.extend(provider.get_messages(thread_id))

    profile = derive(messages)
    profile.save(PROFILE_PATH)
    print(f"format profile written to {PROFILE_PATH} from {profile.sample_size} sent replies")
    print(f"  greeting   : {profile.greeting!r}")
    print(f"  sign-off   : {profile.sign_off!r}")
    print(f"  issue style: {profile.issue_style}")
    print("No reply content was stored.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
