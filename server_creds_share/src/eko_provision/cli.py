"""Command-line entry points.

    python -m eko_provision.cli dry-run --message-id <id>   # resolve everything, create nothing
    python -m eko_provision.cli dry-run --latest            # dry-run the newest approval mail
    python -m eko_provision.cli run-once                    # one poll cycle
    python -m eko_provision.cli watch --interval 300        # poll forever
    python -m eko_provision.cli replay --message-id <id>    # re-process one message
    python -m eko_provision.cli status [--csp-code X]       # inspect the state store

``dry-run`` opens no browser and creates nothing: it exercises INGEST, PARSE and DB_LOOKUP against
real data, renders both drafts, and prints them with every credential masked.  ``run-once``,
``replay`` and ``watch`` do open one, and are additionally gated by ALLOW_ACCOUNT_CREATION and
ALLOW_APPLICATION_ACCEPT -- with those off they will read the portal and then refuse at the click.
"""

from __future__ import annotations

import argparse
import datetime as dt
import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Final

from . import runlock
from .config import Config
from .db.querygate import QuerygateClient
from .errors import ProvisionError, QuarantineError, RunTimeLimitExceeded
from .gmail.parser import parse_approval
from .gmail.ports import GmailPort
from .gmail.reader import GmailReader
from .intake import IntakeLedger
from .logging_setup import get_logger, setup_logging
from .models import Stage
from .pipeline import Outcome, Pipeline, Result, db_factory
from .state import StateStore

log = get_logger(__name__)


def _build(cfg: Config, provisioner: object | None = None) -> Pipeline:
    """Wire the production pipeline.

    ``provisioner`` is passed in rather than constructed here because it owns a browser: the
    caller decides whether this run needs one.  ``dry-run`` must not open a window, and
    ``status`` must not even require 3scale credentials.
    """
    from .gmail.api import GmailApi
    from .gmail.auth import build_service

    cfg.require_gmail()
    # for_sending: turn an under-scoped token into an actionable error now, rather than a 403
    # after the account has been created and the application accepted.
    port = GmailApi(build_service(cfg.gmail, for_sending=cfg.email.allow_email_send))
    credentials_port, credentials_error = _credentials_port_or_reason(cfg)
    store = StateStore(cfg.pipeline.state_db_path, max_attempts=cfg.pipeline.max_attempts)
    return Pipeline(
        cfg,
        store,
        port,
        lambda: db_factory(cfg),
        provisioner=provisioner,  # type: ignore[arg-type]
        intake=IntakeLedger(cfg.pipeline.intake_db_path),
        querygate=_querygate_or_none(cfg),
        credentials_gmail=credentials_port,
        credentials_gmail_error=credentials_error,
    )


def _credentials_port_or_reason(cfg: Config) -> tuple[GmailPort | None, str | None]:
    """Open the credential mail's own mailbox, or say why it could not be opened.

    ``(None, None)`` when there is no separate mailbox -- the pipeline then uses the main port.
    A failure is NOT raised: ingest, the intake ledger, the whitelist path and every partner whose
    credential mail has already gone out must keep working while one token is broken. The pipeline
    refuses each new credential mail instead, as ``BLOCKED``, quoting the reason given here.
    """
    if not cfg.separate_credentials_mailbox:
        return None, None
    from .gmail.api import GmailApi
    from .gmail.auth import build_service

    try:
        service = build_service(
            cfg.credentials_gmail(), for_sending=cfg.email.allow_email_send
        )
    except ProvisionError as e:
        log.error(
            "the credential mailbox could not be opened; new credential mails will be blocked",
            extra={"event": "credentials_mailbox_unavailable", "reason": str(e)[:400]},
        )
        return None, str(e)
    return GmailApi(service), None


def _querygate_or_none(cfg: Config) -> QuerygateClient | None:
    """A broker client, or ``None`` when the broker is not configured.

    Absence is a valid configuration, not an error: an install with no ``QUERYGATE_BASE_URL``
    simply does not write the Developer Key back, and every other stage behaves as it always has.
    Raising here instead would make a partner's credentials depend on a service that had nothing
    to do with sending them.
    """
    if not cfg.querygate.base_url or cfg.querygate.api_key is None:
        return None
    return QuerygateClient(cfg.querygate)


@contextmanager
def _with_browser(cfg: Config) -> Iterator[Pipeline]:
    """A pipeline whose 3scale stage is live, for the duration of the browser session."""
    from .threescale.provision import open_provisioner

    with open_provisioner(cfg) as provisioner:
        yield _build(cfg, provisioner)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="eko-provision", description=__doc__)
    parser.add_argument("--env-file", default=".env")
    sub = parser.add_subparsers(dest="command", required=True)

    dry = sub.add_parser("dry-run", help="resolve everything, create nothing")
    group = dry.add_mutually_exclusive_group(required=True)
    group.add_argument("--message-id", help="a Gmail message id")
    group.add_argument("--latest", action="store_true", help="the newest matching approval mail")

    sub.add_parser("run-once", help="process one poll cycle")

    watch = sub.add_parser("watch", help="poll on an interval, forever")
    watch.add_argument("--interval", type=int, default=None, help="seconds between polls")

    replay = sub.add_parser("replay", help="re-process one message")
    replay.add_argument("--message-id", required=True)

    reconcile = sub.add_parser(
        "reconcile",
        help="record a request whose mails were sent outside this pipeline",
    )
    reconcile.add_argument("--csp-code", required=True)
    reconcile.add_argument(
        "--write", action="store_true", help="record them (default: report and stop)"
    )
    reconcile.add_argument(
        "--sent-window",
        default="7d",
        help="how far back to sweep Sent mail for the reply-all (Gmail newer_than syntax)",
    )

    revive = sub.add_parser(
        "revive", help="move a PARKED request back to FAILED so a run will retry it"
    )
    revive.add_argument("--csp-code", required=True, help="one code; there is no bulk revive")

    status = sub.add_parser("status", help="inspect the state store")
    status.add_argument("--csp-code", help="show one request in detail")
    # choices rather than a free string: Stage("NONSENSE") raises a bare ValueError that main()
    # does not catch, so a typo produced a traceback instead of a usage message.
    # type= runs before choices=, so `--stage parsed` still works.
    status.add_argument(
        "--stage", type=str.upper, choices=[s.value for s in Stage], help="filter by stage"
    )

    intake_resolve = sub.add_parser(
        "intake-resolve",
        help="mark an unreadable approval mail as handled by hand",
    )
    intake_resolve.add_argument("message_id", help="the Gmail message id shown by `status`")
    intake_resolve.add_argument("--note", help="what was done, kept on the row")

    args = parser.parse_args(argv)

    # Inside the try: a missing or incomplete .env is the single most likely first-run failure,
    # and it must read as a one-line message naming the variable -- not as a traceback.
    try:
        cfg = Config.load(env_file=args.env_file)
        setup_logging(cfg.logging)
    except ProvisionError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1

    try:
        if args.command == "status":
            return _status(cfg, args)
        if args.command == "dry-run":
            return _dry_run(cfg, args)
        if args.command == "run-once":
            return _run_once(cfg)
        if args.command == "replay":
            with _with_browser(cfg) as pipeline:
                return _report([pipeline.process(args.message_id)])
        if args.command == "watch":
            return _watch(cfg, args)
        if args.command == "revive":
            return _revive(cfg, args)
        if args.command == "reconcile":
            return _reconcile(cfg, args)
        if args.command == "intake-resolve":
            return _intake_resolve(cfg, args)
    except ProvisionError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        # Caught here rather than only around the watch loop's sleep: Ctrl-C during a poll cycle,
        # a browser step, or an SSH handshake would otherwise print a stack trace at an operator
        # who did exactly what they meant to.
        print("\ninterrupted", file=sys.stderr)
        return 130
    return 2


def _dry_run(cfg: Config, args: argparse.Namespace) -> int:
    pipeline = _build(cfg)

    message_id = args.message_id
    if args.latest:
        candidates = pipeline.poll()
        if not candidates:
            print(
                f"no mail from {cfg.gmail.approval_sender} in the last "
                f"{cfg.gmail.search_window}"
            )
            return 1
        message_id = candidates[0]
        print(f"newest candidate: {message_id}\n")

    outcome = pipeline.process(message_id, dry_run=True)

    if outcome.plan is not None:
        print(outcome.plan.render())
        return 0
    print(f"{outcome.result.value}: {outcome.detail}")
    return 0 if outcome.result is Result.IGNORED else 1


def _watch(cfg: Config, args: argparse.Namespace) -> int:
    interval = args.interval or cfg.gmail.poll_interval_seconds
    print(f"watching {cfg.gmail.approval_sender} every {interval}s — Ctrl-C to stop")
    while True:
        try:
            # A fresh browser per cycle: a long-lived session drifts out of authentication, and a
            # crashed browser must not take the watch down with it.
            with _with_browser(cfg) as pipeline:
                _report(pipeline.run_once())
        except ProvisionError as e:
            # A poll cycle that fails wholesale must not end the watch: the next cycle may work.
            log.error("poll cycle failed", extra={"event": "poll_failed", "reason": str(e)[:300]})
        # KeyboardInterrupt propagates to main(), which reports it cleanly and exits 130.
        time.sleep(interval)


#: Name of the in-process run lock, kept beside the state store it protects.
#:
#: Re-exported rather than defined here since the HTTP API needed the same path -- a dashboard has
#: to be able to say "a run is already going" -- and two spellings of a lock file name is two
#: processes that think they are excluding each other and are not.
RUN_LOCK_NAME: Final = runlock.RUN_LOCK_NAME


@contextmanager
def _run_lock(cfg: Config) -> Iterator[bool]:
    """Hold an exclusive, non-blocking lock for one run.  Yields False if another run holds it.

    Two layers protect a scheduled run, and this is the inner one. The crontab's ``flock`` knows
    nothing about someone SSH'd into the box running ``run-once`` by hand, or about ``watch``; this
    does. Without it a collision surfaces as SQLite ``OperationalError`` -> ``TransientError``, which
    reads as a flaky database rather than as two runs fighting.

    ``flock`` rather than a pidfile: the kernel releases it when the process dies, so there is no
    stale-lock recovery path to get wrong. The taking itself is ``runlock.hold_run_lock``, shared
    with the legacy in-process ``POST /run`` so there is exactly one implementation of it.
    """
    with runlock.hold_run_lock(Path(cfg.pipeline.state_db_path)) as acquired:
        yield acquired


@contextmanager
def _time_limit(seconds: int) -> Iterator[None]:
    """Abort the run after ``seconds``.  A wedged browser must not hold the lock all day.

    ``SIGALRM`` rather than a watchdog thread: it interrupts the main thread wherever it is blocked,
    including inside a Playwright wait or an SSH handshake, and the exception unwinds normally so the
    lock is released and the state row stays resumable.
    """
    import signal

    def _expired(signum: int, frame: object) -> None:
        # Its own TimeoutError subclass, so the pipeline's last-resort handlers can tell the run's
        # time box from a timeout inside one request and re-raise only this -- see the class.
        raise RunTimeLimitExceeded(f"run exceeded RUN_TIMEOUT_SECONDS ({seconds}s)")

    previous = signal.signal(signal.SIGALRM, _expired)
    signal.alarm(seconds)
    try:
        yield
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, previous)


def _run_once(cfg: Config) -> int:
    """One poll cycle, for a scheduled run: locked, time-boxed, and cheap when there is nothing.

    **Polls before opening the browser.** Most scheduled runs find nothing, and the previous shape
    opened headless Chromium and logged into the shared 3scale account first -- eleven times a day,
    to discover there was no work.
    """
    with _run_lock(cfg) as acquired:
        if not acquired:
            log.warning(
                "another run holds the lock; exiting without doing anything",
                extra={"event": "lock_held"},
            )
            print("another run is in progress — nothing to do")
            return 0

        # Stamped on every exit past the lock, the empty poll included: that is the run a
        # dashboard most needs to see, because it leaves no transition behind. `ok` means the run
        # reached its end, not that every request in it succeeded -- those are in the log.
        finished = False
        try:
            with _time_limit(cfg.pipeline.run_timeout_seconds):
                # No browser yet: one Gmail call, then a local SQLite check. An approval mail
                # stays in the search window for days after it completes, so filtering out finished
                # ones here is what keeps most scheduled runs from launching Chromium at all.
                pipeline = _build(cfg)
                found = pipeline.poll()
                candidates = pipeline.unprocessed(found)
                if not candidates:
                    log.info(
                        "poll cycle complete; nothing new",
                        extra={
                            "event": "run_summary",
                            "found": len(found),
                            "skipped_already_done": len(found),
                            "processed": 0,
                        },
                    )
                    print(
                        f"nothing new to process ({len(found)} candidate(s), all already done)"
                        if found
                        else "no approval mail to process"
                    )
                    finished = True
                    return 0

                with _with_browser(cfg) as live:
                    outcomes = live.run_once(candidates=candidates)
                _log_run_summary(outcomes)
                code = _report(outcomes)
                finished = True
                return code
        except TimeoutError as e:
            # Not a ProvisionError, so it would otherwise escape as a traceback. State is resumable:
            # every stage persists its transition before the next begins (INV-5).
            log.error("run timed out", extra={"event": "run_timeout", "reason": str(e)})
            print(f"error: {e}", file=sys.stderr)
            return 1
        finally:
            runlock.write_heartbeat(
                Path(cfg.pipeline.state_db_path),
                finished_at=dt.datetime.now(dt.UTC).isoformat(),
                ok=finished,
            )


def _log_run_summary(outcomes: list[Outcome]) -> None:
    """One structured line per run, including empty ones.  Silence must mean broken, not idle."""
    counts: dict[str, int] = {}
    for outcome in outcomes:
        counts[outcome.result.value.lower()] = counts.get(outcome.result.value.lower(), 0) + 1
    log.info(
        "poll cycle complete",
        extra={"event": "run_summary", "found": len(outcomes), **counts},
    )


def _reconcile(cfg: Config, args: argparse.Namespace) -> int:
    """Seed a request whose two mails already went out, with the real ids read from Sent.

    Three shapes need this, all of them real:

    - **No row at all.** The rack's store was created fresh while eleven approval mails sat in the
      poll window. A single run would have re-sent live credentials to ten partners, because
      proof-of-send lives in a row that did not exist. INV-7 is sound; it had nothing to read.
    - **A row that lies.** 24450001 sat in ``FAILED`` despite having completed.
    - **Sent by hand.** 42200001, where the owner pressed Send in Gmail.

    Read-only against Gmail. The only writes are to the local state store, and every transition it
    walks is a legal one -- ``FAILED -> COMPLETED`` stays illegal, as designed.
    """
    csp = args.csp_code
    cfg.require_gmail()

    from .gmail.api import GmailApi
    from .gmail.auth import build_service

    port = GmailApi(build_service(cfg.gmail))
    reader = GmailReader(port)
    store = StateStore(cfg.pipeline.state_db_path, max_attempts=cfg.pipeline.max_attempts)

    row = store.get(csp)
    print(f"{csp}: {row.stage.value if row else 'NO ROW'}")

    # Find the approval mail by parsing candidates, rather than by searching the subject: the CSP
    # code sits after an underscore in real subjects ("..._ROHIT KUMAR MEHTA_42200001") and Gmail
    # does not tokenise across it, so `subject:<code>` finds nothing.
    message = None
    for message_id in reader.find_candidates(
        cfg.gmail.approval_sender,
        args.sent_window,
        only_after=None,  # a floor would hide exactly the old mail we are reconciling
    ):
        candidate, html = reader.fetch(message_id)
        try:
            parsed = parse_approval(
                candidate, expected_sender=cfg.gmail.approval_sender, body_html=html
            )
        except QuarantineError:
            continue
        if parsed is not None and parsed.csp_code == csp:
            message = candidate
            break

    if message is None:
        print(f"  no approval mail for {csp} in the last {args.sent_window} — cannot reconcile")
        return 1
    print(f"  approval mail   {message.message_id} (thread {message.thread_id})")

    creds = _one_sent(port, query=f'in:sent "cspid: {csp}"', exclude_thread=message.thread_id)
    reply = _one_sent(
        port, query=f"in:sent newer_than:{args.sent_window}", require_thread=message.thread_id
    )
    print(f"  credential mail {creds or 'NOT FOUND'}")
    print(f"  reply-all       {reply or 'NOT FOUND'}")

    if not creds or not reply:
        print("\n  Refusing to seed without both ids. A COMPLETED row with no proof of send is")
        print("  exactly the falsehood this command exists to correct.")
        return 1

    if not args.write:
        print("\nReport only. Nothing was written. Re-run with --write.")
        return 0

    result = store.seed_completed(
        csp,
        message,
        credentials_message_id=creds,
        reply_message_id=reply,
        note="seeded from Sent mail; this pipeline did not run it",
    )
    print(f"\n  -> {result.stage.value}, creds={result.credentials_message_id}, "
          f"reply={result.reply_message_id}")
    return 0


def _one_sent(
    port: Any,
    *,
    query: str,
    require_thread: str | None = None,
    exclude_thread: str | None = None,
) -> str | None:
    """The single sent message matching ``query``, or ``None``.

    Insists on exactly one. Recording the wrong id puts a plausible lie in the one column that
    answers "did this partner receive their credentials", and a wrong id is harder to notice later
    than a missing one.
    """
    matched = []
    for message_id in port.list_messages(query, max_results=100):
        thread_id = str(port.get_message(message_id).get("threadId") or "")
        if require_thread and thread_id != require_thread:
            continue
        if exclude_thread and thread_id == exclude_thread:
            continue
        matched.append(message_id)
    return matched[0] if len(matched) == 1 else None


def _revive(cfg: Config, args: argparse.Namespace) -> int:
    """Un-park one request.  Deliberately manual, deliberately single-code.

    A parked row means attempts were exhausted, so something kept failing that was expected to work.
    Reviving without looking is how that becomes an infinite loop with extra steps -- hence no bulk
    form and no ``--all``. Reset of ``attempts`` is the substance of the command: without it the row
    re-parks on its first failure.
    """
    path = cfg.pipeline.state_db_path
    if not Path(path).exists():
        print(f"no state store at {path}")
        return 1
    store = StateStore(path, max_attempts=cfg.pipeline.max_attempts)
    row = store.get(args.csp_code)
    if row is None:
        print(f"no request for CSP code {args.csp_code}")
        return 1
    print(f"{args.csp_code} is {row.stage.value}, attempts={row.attempts}")
    if row.last_error:
        print(f"  last error: {row.last_error[:200]}")
    revived = store.revive(args.csp_code)
    print(f"  -> {revived.stage.value}, attempts={revived.attempts}")
    print("The next run will resume it from the furthest stage it reached.")
    return 0


def _print_unresolved_intake(cfg: Config) -> int:
    """Print approval-shaped mail nobody could read.  Returns how many there were.

    Printed BEFORE the request table, and printed even when there are no requests at all, because
    this is the case that used to be invisible: no state row means the old ``status`` output was
    identical to a genuinely quiet week.  Oldest first -- the mail nearest to falling out of
    ``GMAIL_SEARCH_WINDOW`` is the urgent one.
    """
    path = cfg.pipeline.intake_db_path
    if not Path(path).exists():
        return 0
    rows = IntakeLedger(path).unresolved()
    if not rows:
        return 0
    print(f"!! {len(rows)} mail nobody could read — these have NO request row and are not queued")
    print(f"   {'MESSAGE ID':<20} {'REASON':<28} {'FIRST SEEN':<22} SUBJECT")
    for row in rows:
        # first_seen_at, not the mail's own Date: header -- the header is RFC 2822 and would sort
        # alphabetically. It is on the row for `--csp-code`-style detail, not for the queue.
        print(
            f"   {row.gmail_message_id:<20} {(row.reason or '-')[:28]:<28} "
            f"{row.first_seen_at[:19]:<22} {(row.subject or '')[:44]}"
        )
    print("   Fix the parser, or handle by hand and run `cli intake-resolve <message-id>`.\n")
    return len(rows)


def _status(cfg: Config, args: argparse.Namespace) -> int:
    unresolved = 0 if args.csp_code else _print_unresolved_intake(cfg)

    path = cfg.pipeline.state_db_path
    if not Path(path).exists():
        print(f"no state store at {path} yet — nothing has been processed")
        # Not 0 when mail is stuck: "nothing has been processed" plus exit 0 is precisely the
        # reassuring-but-wrong answer this change exists to stop.
        return 1 if unresolved else 0
    store = StateStore(path, max_attempts=cfg.pipeline.max_attempts)

    if args.csp_code:
        row = store.get(args.csp_code)
        if row is None:
            print(f"no request for CSP code {args.csp_code}")
            return 1
        for key, value in row.model_dump().items():
            # Fingerprints are reduced to set/absent, matching what the API exposes. They are not
            # reversible, but printing one lets a reader confirm a guess -- and this output is
            # exactly what gets pasted into a ticket. Whether it is set is the useful signal.
            if key.endswith("_fingerprint"):
                print(f"  {key:26s} {'set' if value else '-'}")
            else:
                print(f"  {key:26s} {value}")
        print("\n  transitions:")
        for t in store.transitions(args.csp_code):
            print(f"    {t['at']}  {t['from_stage'] or '-':<20} -> {t['to_stage']:<20} {t['note'] or ''}")
        return 0

    stage = Stage(args.stage.upper()) if args.stage else None
    rows = store.list_requests(stage)
    if not rows:
        print("no requests recorded")
        return 1 if unresolved else 0
    print(f"{'CSP CODE':<12} {'STAGE':<22} {'ATTEMPTS':<9} UPDATED")
    for row in rows:
        print(f"{row.csp_code:<12} {row.stage.value:<22} {row.attempts:<9} {row.updated_at}")
    return 1 if unresolved else 0


def _intake_resolve(cfg: Config, args: argparse.Namespace) -> int:
    """Mark an unreadable mail as handled by hand, so it stops holding ``/health`` unhealthy.

    Deliberately per-message and deliberately not ``--all``: the whole point of the ledger is that
    somebody looked at each one.  A bulk clear would turn it back into the silence it replaced.
    """
    path = cfg.pipeline.intake_db_path
    if not Path(path).exists():
        print(f"no intake ledger at {path}")
        return 1
    ledger = IntakeLedger(path)
    row = ledger.get(args.message_id)
    if row is None:
        print(f"no intake row for message {args.message_id}")
        return 1
    if row.resolved_at is not None:
        print(f"{args.message_id} was already resolved at {row.resolved_at}")
        return 0
    print(f"{args.message_id}  {row.outcome.value}  {row.reason or '-'}")
    print(f"  subject: {row.subject or '-'}")
    resolved = ledger.resolve(args.message_id, note=args.note)
    print(f"  -> resolved at {resolved.resolved_at}")
    return 0


#: One marker per ``Result``.  Kept exhaustive by ``test_every_result_has_a_marker``.
_MARKERS: dict[Result, str] = {
    Result.COMPLETED: "ok",
    # Distinct from "ok": one Referrer Filter was added, nothing was provisioned and no
    # credential went out. A run summary that showed both as "ok" would read as an onboarding.
    Result.WHITELISTED: "ip",
    Result.ALREADY_PROCESSED: "--",
    Result.IGNORED: "..",
    Result.DRY_RUN: "dry",
    Result.QUARANTINED: "!!",
    Result.FAILED: "!!",
    Result.BLOCKED: "gate",
    Result.PARKED: "!!",
}

#: Results that make the run exit non-zero.  BLOCKED is deliberately absent: a gate refusing is
#: routine and expected while the provisioning gates are off, and an hourly cron that exits 1 on
#: every run trains whoever watches it to ignore the exit code.  PARKED is abnormal -- attempts
#: exhausted -- so it counts.
_NEEDS_ATTENTION: frozenset[Result] = frozenset(
    {Result.QUARANTINED, Result.FAILED, Result.PARKED}
)


def _report(outcomes: list[Outcome]) -> int:
    """Print one line per message.  Exit non-zero if anything needs a human."""
    if not outcomes:
        print("no candidate messages")
        return 0
    needs_attention = 0
    for outcome in outcomes:
        # Every Result member must appear here.  A missing key used to raise KeyError *after* the
        # pipeline had already done its work, so a scheduled run lost its summary and exited on a
        # traceback -- BLOCKED and PARKED both reached production before they were added.
        marker = _MARKERS.get(outcome.result, "??")
        csp = outcome.csp_code or "-"
        print(f"[{marker:>3}] {csp:<12} {outcome.result.value:<18} {outcome.detail[:90]}")
        if outcome.result in _NEEDS_ATTENTION:
            needs_attention += 1
    return 1 if needs_attention else 0


if __name__ == "__main__":
    raise SystemExit(main())
