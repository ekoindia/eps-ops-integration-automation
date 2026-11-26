#!/usr/bin/env python3
"""Run the pipeline: read threads, diagnose, and send the replies that pass.

**Nothing is sent unless sending is armed** -- `SEND_REPLIES=1` in the
environment, or `--send` on this command line. Either one is enough. Without
one, the run does every other thing it would do, including running every send
gate and recording what it decided, and delivers nothing. Read a dry run's
`runs.log` before arming anything: the `decision` line says `SEND_ALLOWED` for
the mails that would have gone.

    python scripts/run_pipeline.py                     # Gmail, per .env
    python scripts/run_pipeline.py --send              # arm this one run
    python scripts/run_pipeline.py --inbox samples     # saved emails, no Gmail
    python scripts/run_pipeline.py --no-llm            # deterministic replies only
    python scripts/run_pipeline.py --health            # readiness check, no work
"""

from __future__ import annotations

import argparse
import logging
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.config.settings import Settings
from app.domain.errors import ConfigurationError, DocumentationError, ProviderError
from app.observability import health
from app.observability.logging import configure
from app.observability.runlog import RunLog
from app.pipeline import factory
from app.pipeline.locking import AlreadyRunning, single_instance


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--inbox", type=Path, help="read saved emails instead of Gmail")
    parser.add_argument("--query", help="override GMAIL_QUERY")
    parser.add_argument(
        "--thread",
        action="append",
        help="process only this thread id (repeatable); useful for handling one ticket",
    )
    parser.add_argument("--limit", type=int, help="override MAX_EMAILS_PER_RUN")
    parser.add_argument("--no-llm", action="store_true", help="deterministic replies only")
    parser.add_argument(
        "--send",
        action="store_true",
        help="arm sending for this run. Without it, and without SEND_REPLIES=1 in the "
        "environment, every gate still runs and no mail is delivered — which is how a "
        "run's send decisions are reviewed before any partner receives one",
    )
    parser.add_argument(
        "--no-send",
        action="store_true",
        help="force sending off for this run, whatever SEND_REPLIES says. The opposite of "
        "--send, and the flag a caller passes when it must be certain nothing is delivered: "
        "an operator reviewing an armed box, or the dashboard's dry-run button, which cannot "
        "reach --send at all",
    )
    parser.add_argument(
        "--no-probe",
        action="store_true",
        help="make no call to the EPS API this run, whatever EXECUTE_FREE_APIS says. "
        "There is no flag that arms API testing -- that is a setting on the box",
    )
    parser.add_argument(
        "--allow-our-end",
        action="store_true",
        help="reply even when a known problem is on our side; off by default, because "
        "such a reply implies work nobody did or a retry that will fail again",
    )
    parser.add_argument(
        "--no-state",
        action="store_true",
        help="ignore the idempotency store. This now also makes the run non-sending: "
        "without the store there is nothing to stop the next run mailing the same "
        "partner again, and there is no acceptable version of that for an "
        "irreversible act",
    )
    parser.add_argument("--health", action="store_true", help="check readiness and exit")
    parser.add_argument("--env", default=".env")
    parser.add_argument("--text-logs", action="store_true", help="human-readable logs")
    parser.add_argument(
        "--run-log",
        type=Path,
        help="where to append the operator log (default: alongside DB_PATH, in data/logs/)",
    )
    parser.add_argument(
        "--no-run-log", action="store_true", help="do not write the operator log"
    )
    args = parser.parse_args()

    if args.send and args.no_send:
        # Refused rather than resolved in either direction. Picking one would
        # make the safety of a command line depend on remembering which flag
        # wins, and the whole convention here is that arming is deliberate.
        parser.error("--send and --no-send contradict each other; pass one or neither")

    settings = Settings.load(args.env)
    configure(settings.log_level, json_output=not args.text_logs)

    if args.health:
        checks = health.run(settings)
        print(health.summarise(checks))
        return 0 if all(c.ok for c in checks) else 1

    # Under cron, an unhandled traceback is mailed to the operator and reads as
    # a crash. A missing token or an unreachable mailbox is neither -- it is a
    # condition with a known fix, so say what it is and exit with a code.
    run_log = None
    if not args.no_run_log:
        run_log = RunLog.open(args.run_log or settings.db_path.parent / "logs" / "runs.log")
        # The source has to be what was *actually* read. A header that prints
        # the configured Gmail query while the run took its mail from `--inbox`
        # is a log that lies about which mailbox a draft came from.
        if args.inbox:
            source = f"filesystem ({args.inbox})"
            selection = "every saved email in that directory"
        else:
            source = f"{settings.email_provider} ({settings.gmail_account})"
            selection = (
                f"threads={','.join(args.thread)}"
                if args.thread
                else f"query={args.query or settings.gmail_query!r} "
                f"limit={args.limit or settings.max_emails_per_run}"
            )
        run_log.header(
            provider=source,
            selection=selection,
            partners=(
                f"{settings.partner_db.database} (live)"
                if settings.partner_db.configured
                else str(settings.partner_store_path)
            ),
            ledger=str(settings.provisioning_db_path or "not configured"),
            devkeys=str(settings.developer_key_tool or "cache only"),
            drafting="llm" if not args.no_llm else "deterministic",
            our_end="ALLOWED (override)" if args.allow_our_end else "refused (default)",
            # The header states what the run can actually do, in the same
            # spirit as `provider` naming the mailbox actually read. A log that
            # does not say whether a run could send cannot be used to work out
            # whether a partner was mailed.
            sending=(
                "ARMED — replies are delivered to partners"
                if _send_flag(args) is True
                or (_send_flag(args) is None and settings.send_replies)
                else "not armed — gates run, nothing is delivered"
            )
            + (" (no state: sending is off regardless)" if args.no_state else ""),
            # Stated separately from `sending` because it is a separate
            # permission. An operator reading "ARMED" needs to know whether
            # that includes writing to partners whose ticket was *not*
            # diagnosed, and the two gates can be set independently.
            asking=(
                "ARMED — undiagnosable threads are asked for details"
                if settings.send_information_requests
                else "off — undiagnosable threads are left for a person"
            ),
        )

    try:
        return _execute(args, settings, run_log)
    finally:
        # The run log is buffered and appended once, so anything that escapes
        # before the footer used to take every block with it -- including the
        # blocks for threads this run had already SENT, which are the ones a
        # person most needs to find. Flushing twice is harmless: the buffer is
        # emptied by the first.
        if run_log is not None:
            run_log.flush()


def _execute(args, settings, run_log) -> int:
    """Everything after the run log is opened. Split out so `main` can flush it."""
    try:
        with single_instance(settings.db_path.parent / ".pipeline.lock"):
            orchestrator = factory.build(
                settings,
                inbox=args.inbox,
                use_llm=not args.no_llm,
                use_state=not args.no_state,
                allow_our_end_replies=args.allow_our_end,
                # Three-valued, and the absent case is the point: `--send`
                # arms one run and `--no-send` disarms one run, while passing
                # neither means "whatever is configured". Defaulting to `False`
                # when no flag is present would make the command line silently
                # override a deliberately armed deployment.
                send=_send_flag(args),
                probe=not args.no_probe,
            )
            try:
                if args.thread:
                    outcomes = _timed(orchestrator._process_isolated, args.thread, run_log)
                else:
                    outcomes = _timed_run(
                        orchestrator,
                        args.query or settings.gmail_query,
                        args.limit or settings.max_emails_per_run,
                        run_log,
                    )
                # Staff notices for every partner this run did not answer,
                # then the day's digest when it is due. Never raises, and never
                # for a dry run over saved mail or without state: there is no
                # real partner to tell anybody about.
                if args.inbox is None and not args.no_state:
                    notices = orchestrator.escalate(
                        outcomes, run_id=run_log.run_id if run_log is not None else ""
                    )
                    # Partners unanswered for a day: one "we have your email"
                    # each. Never raises; unarmed, it only lists who would get it.
                    holding = orchestrator.holding_replies() if not args.thread else []
                else:
                    notices = []
                    holding = []
            finally:
                # Releases the SSH tunnel if one was opened. A no-op for every
                # other store, and it must run even when a thread raised --
                # under cron, a leaked pair of SSH sessions per run is a slow
                # way to exhaust the bastion's connection limit.
                orchestrator.partners.close()
    except AlreadyRunning as exc:
        # Exit 0, but recorded. A run that skipped because the previous one is
        # still going is healthy; a run that skips every time for a day is a
        # wedged lock, and that is only visible if each skip leaves a line.
        _finish(run_log, "another run holds the lock", 0)
        print(f"skipping: {exc}", file=sys.stderr)
        return 0
    except ConfigurationError as exc:
        _finish(run_log, f"not configured: {exc}", 2)
        print(f"not configured: {exc}", file=sys.stderr)
        return 2
    except (DocumentationError, ProviderError) as exc:
        _finish(run_log, f"cannot run: {exc}", 3)
        print(f"cannot run: {exc}", file=sys.stderr)
        return 3
    except Exception as exc:
        # Still raised, so cron mails the traceback and the exit code is not a
        # quiet zero -- but a block says the run died, rather than the log
        # reading like a run that never happened.
        _finish(run_log, f"unexpected {type(exc).__name__} — see pipeline.log", 1)
        raise

    for outcome in outcomes:
        issues = len(outcome.diagnosis.issues) if outcome.diagnosis else 0
        print(f"{outcome.thread_id:<28} {outcome.outcome:<20} {issues} issue(s) {outcome.detail}")
        for note in outcome.degradations:
            print(f"    degraded: {note}")

    sent = sum(1 for o in outcomes if o.outcome == "sent")
    authorised = sum(1 for o in outcomes if o.send_decision == "SEND_ALLOWED")
    if _armed(args, settings):
        print(f"\n{sent} repl{'y' if sent == 1 else 'ies'} sent to partners.")
        unknown = [o for o in outcomes if o.outcome == "send_result_unknown"]
        if unknown:
            # Loud, and not merely counted. An unconfirmed send is the one
            # state a person has to resolve by looking in the mailbox, and it
            # is never retried automatically.
            print(
                f"{len(unknown)} send(s) could not be confirmed and will NOT be retried — "
                "check the mailbox: " + ", ".join(o.thread_id for o in unknown)
            )
    else:
        print(
            f"\nNothing was sent: sending is not armed. {authorised} repl"
            f"{'y' if authorised == 1 else 'ies'} passed every gate and would have gone "
            "(SEND_REPLIES=1, or --send, to deliver them)."
        )
    if holding:
        print("\nHolding replies (no answer for a day):")
        for line in holding:
            print(f"  {line}")
    if notices:
        print("\nStaff notices (partners who got no reply):")
        for line in notices:
            print(f"  {line}")
    waiting = _waiting_on_a_human(settings)
    if waiting:
        # On stdout as well as in the run log: stdout is what the cron mail
        # and `data/logs/cron.log` carry, and this is the one line that says a
        # partner is waiting on a person rather than on the next run.
        print(
            f"\n{len(waiting)} thread(s) got no reply and need a person "
            "(see 'waiting on a human' in the run log)."
        )
    if run_log is not None:
        run_log.footer(outcomes, exit_code=0)
        run_log.waiting_on_a_human(waiting)
        run_log.flush()
        print(f"run log: {run_log.path}  (id={run_log.run_id})")
    return 0


def _waiting_on_a_human(settings) -> list:
    """The withheld backlog, or an empty list if it cannot be read.

    Never raises: this is a report at the end of a completed run, and a run
    that did its work and then died printing a summary would be reported as a
    failed run.
    """
    from app.storage.state import StateStore

    if not settings.db_path.exists():
        return []
    try:
        return StateStore(settings.db_path).withholds_needing_a_human()
    except Exception:  # a summary reports, never raises
        logging.getLogger(__name__).warning(
            "the withheld backlog could not be read", exc_info=True
        )
        return []


def _send_flag(args) -> bool | None:
    """What the command line says about arming, three-valued.

    ``True`` arms this run, ``False`` disarms it whatever the configuration
    holds, and ``None`` -- neither flag -- defers to ``SEND_REPLIES``.
    """
    if args.send:
        return True
    if args.no_send:
        return False
    return None


def _armed(args, settings) -> bool:
    """Whether this run could actually deliver a reply."""
    flag = _send_flag(args)
    return settings.send_replies if flag is None else flag


def _timed(process, thread_ids, run_log):
    """Process named threads, timing each one for the operator log."""
    outcomes = []
    for thread_id in thread_ids:
        started = time.monotonic()
        outcome = process(thread_id)
        outcomes.append(outcome)
        if run_log is not None:
            run_log.thread(
                outcome, total=len(thread_ids), elapsed=time.monotonic() - started
            )
    return outcomes


def _timed_run(orchestrator, query, limit, run_log):
    """The batch path, with per-thread timing.

    The listing and the per-thread loop are split here rather than inside the
    orchestrator: timing and formatting are an operator concern, and threading
    a log writer through the pipeline would put presentation inside the thing
    that makes decisions.
    """
    if run_log is None:
        return orchestrator.run(query, limit)
    # `start_run`, as `Orchestrator.run` uses: the budgets, the per-run thread
    # memory and the recently-active listing all live there, so this path
    # cannot fall behind the other one again.
    thread_ids = orchestrator.start_run(query, limit)
    # `_process_isolated`, never `process`: this is the cron path, and one
    # ticket raising something unanticipated aborted the whole run here while
    # `Orchestrator.run` -- the path without a run log -- carried on. One
    # ticket's failure costs one ticket on both.
    return _timed(orchestrator._process_isolated, thread_ids, run_log)


def _finish(run_log, reason: str, exit_code: int) -> None:
    if run_log is not None:
        run_log.aborted(reason, exit_code=exit_code)
        run_log.flush()


if __name__ == "__main__":
    raise SystemExit(main())
