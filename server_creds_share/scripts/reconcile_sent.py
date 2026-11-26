#!/usr/bin/env python3
"""Record that a request's two mails were sent, when something outside the pipeline sent them.

    python scripts/reconcile_sent.py --csp-code 42200001            # report only, write nothing
    python scripts/reconcile_sent.py --csp-code 42200001 --write    # record the ids

**Why this exists.**  CSP 42200001 completed while ``ALLOW_EMAIL_SEND`` was off, so the run left two
unsent drafts and recorded their draft ids.  The owner then pressed Send in Gmail by hand.  That
leaves the state row saying something that is no longer true: both ``*_message_id`` columns are
``NULL``, and a null message id is exactly what the no-double-send design reads as *"built, but not
sent -- safe to send"*.  Nothing would act on it today (the row is ``COMPLETED``, so ``process()``
early-returns ``ALREADY_PROCESSED``), but a false record is a bad thing to leave in a store whose
whole job is to answer "what has already happened".

Sending also *consumes* a draft -- ``drafts.send`` deletes it -- so the stored draft ids are now dead
handles.  They are deliberately left in place: they are the audit trail of what was built, and the
message ids are what record delivery.

**Read-only against Gmail.**  The only write is one ``UPDATE`` on the local state store, through
``StateStore.record()``, which writes columns without moving the stage.  Nothing here touches 3scale.

Not folded into the CLI on purpose: this reconciles a one-off human intervention.  If sending by hand
ever becomes routine, that is the signal to make it a real ``reconcile`` subcommand instead.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Any

_ROOT = Path(__file__).resolve().parent.parent
_SRC = _ROOT / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from eko_provision.config import Config  # noqa: E402
from eko_provision.errors import ProvisionError  # noqa: E402
from eko_provision.state import StateStore  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--csp-code", required=True)
    parser.add_argument("--env-file", default=".env")
    parser.add_argument(
        "--sent-window",
        default="7d",
        help="how far back to sweep Sent mail for the reply-all (Gmail newer_than syntax)",
    )
    parser.add_argument(
        "--write",
        action="store_true",
        help="record the ids (default: report what would be recorded, and stop)",
    )
    args = parser.parse_args()

    try:
        cfg = Config.load(env_file=args.env_file)
        cfg.require_gmail()
    except ProvisionError as e:
        print(f"cannot start: {e}")
        return 1

    store = StateStore(cfg.pipeline.state_db_path)
    row = store.get(args.csp_code)
    if row is None:
        print(f"no state row for CSP code {args.csp_code}")
        return 1

    print(f"csp code            {row.csp_code}")
    print(f"stage               {row.stage.value}")
    print(f"approval thread     {row.gmail_thread_id}")
    print(f"credentials draft   {row.credentials_draft_id or '(none)'}")
    print(f"credentials sent    {row.credentials_message_id or 'NOT RECORDED'}")
    print(f"reply draft         {row.reply_draft_id or '(none)'}")
    print(f"reply sent          {row.reply_message_id or 'NOT RECORDED'}")
    print()

    if row.credentials_message_id and row.reply_message_id:
        print("both mails are already recorded as sent — nothing to reconcile.")
        return 0

    from eko_provision.gmail.api import GmailApi
    from eko_provision.gmail.auth import build_service

    # for_sending stays False: this script never sends, so it must not demand the send scope.
    port = GmailApi(build_service(cfg.gmail))

    updates: dict[str, str] = {}

    if not row.credentials_message_id:
        # The credential mail is in the Sent folder of the mailbox that created it -- since
        # 2026-10-12 that can be CREDENTIALS_SENDER's own mailbox. NULL means GMAIL_ACCOUNT.
        mailbox = (row.credentials_mailbox or str(cfg.gmail.account)).lower()
        creds_port = port
        if mailbox != str(cfg.gmail.account).lower():
            if mailbox != str(cfg.email.credentials_sender).lower():
                print(f"the credential draft is in {mailbox}, which no configured token opens")
                return 1
            creds_port = GmailApi(build_service(cfg.credentials_gmail()))
        print(f"credential mailbox  {mailbox}")
        # The credential body carries "test it for the cspid: <code>", which no other mail does.
        found = _one(
            creds_port,
            query=f'in:sent "cspid: {args.csp_code}"',
            label="credential mail",
            exclude_thread=row.gmail_thread_id,
        )
        if found:
            updates["credentials_message_id"] = found

    if not row.reply_message_id:
        # The reply-all is identified by its THREAD, not by its subject. `subject:42200001` looks
        # like it should work and does not: the real subject ends "..._ROHIT KUMAR MEHTA_42200001"
        # and Gmail does not tokenise across the underscore, so the code is not a searchable term.
        #
        # There is no `thread:` operator in the API query syntax either, so this sweeps recent Sent
        # mail and filters on threadId. Bounded by --sent-window to keep it to one page of results;
        # a reconcile is always run soon after the hand-send it is reconciling.
        found = _one(
            port,
            query=f"in:sent newer_than:{args.sent_window}",
            label="reply-all",
            require_thread=row.gmail_thread_id,
        )
        if found:
            updates["reply_message_id"] = found

    if not updates:
        print("\nfound nothing to record. Left the row untouched.")
        return 1

    print()
    for column, message_id in updates.items():
        print(f"would record  {column} = {message_id}")

    if not args.write:
        print("\nReport only. Nothing was written. Re-run with --write to record these.")
        return 0

    store.record(args.csp_code, **updates)
    print(f"\nrecorded {len(updates)} id(s) on {args.csp_code}")
    print("verify with:  .venv/bin/python -m eko_provision.cli status --csp-code " + args.csp_code)
    return 0


def _one(
    port: Any,
    *,
    query: str,
    label: str,
    require_thread: str | None = None,
    exclude_thread: str | None = None,
    max_results: int = 100,
) -> str | None:
    """Return the single sent message matching ``query``, or ``None`` with a reason printed.

    Insists on exactly one match rather than taking the first.  Recording the wrong id would put a
    plausible-looking lie in the one place that answers "did this partner receive their credentials",
    and a wrong id is harder to notice later than a missing one.
    """
    print(f"searching for the {label}:")
    print(f"    {query}")
    candidates = port.list_messages(query, max_results=max_results)
    if not candidates:
        print(f"    no match — cannot record the {label}")
        return None

    matched: list[str] = []
    for message_id in candidates:
        thread_id = str(port.get_message(message_id).get("threadId") or "")
        if require_thread and thread_id != require_thread:
            continue
        if exclude_thread and thread_id == exclude_thread:
            continue
        matched.append(message_id)

    if not matched:
        detail = f"on thread {require_thread}" if require_thread else "off the approval thread"
        print(f"    {len(candidates)} match(es), none {detail} — cannot record the {label}")
        return None
    if len(matched) > 1:
        print(f"    ambiguous: {len(matched)} matches ({', '.join(matched)}) — refusing to guess")
        return None

    print(f"    found {matched[0]}")
    return matched[0]


if __name__ == "__main__":
    raise SystemExit(main())
