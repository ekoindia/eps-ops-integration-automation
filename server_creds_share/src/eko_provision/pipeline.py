"""Stage orchestration: one approval mail in, two drafts out, resumably.

The shape of this module is dictated by three of the invariants rather than by taste.

**INV-5 (atomic completion).**  Each stage persists its transition before the next begins, so a
crash leaves the state row naming exactly what has happened.  ``COMPLETED`` is written only after
both draft ids exist, and ``state.LEGAL`` makes any other route to it impossible.

**INV-2 (exactly once).**  A resume enters at the stage the row records, and the transition table
makes the account-creation stages unreachable once passed.  ``KEY_HARVESTED`` is the one stage a
resume re-runs, because the User Key is deliberately not persisted (INV-3) and re-reading it from
3scale is read-only.

**INV-4 (fail closed).**  ``QuarantineError`` is caught separately from every other failure: it
parks the request for a human and never retries, because retrying an ambiguity means guessing at a
credential.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Final, cast

from pydantic import ValidationError

from .compose import render_credentials, render_reply
from .config import Config
from .crypto.authenticator import decode_authenticator
from .db.mysql_client import MysqlClient
from .db.querygate import QuerygateClient
from .errors import ConfigError, ProvisionError, QuarantineError, RunTimeLimitExceeded
from .gmail.drafts import DraftBuilder, require_credentials_mailbox
from .gmail.parser import parse_approval, parse_whitelist_request
from .gmail.ports import GmailPort
from .gmail.reader import GmailReader
from .gmail.reply import build_reply_plan
from .intake import IntakeLedger
from .intake import Outcome as IntakeOutcome
from .logging_setup import get_logger, request_context, set_stage
from .models import (
    ApprovalRequest,
    CredentialBundle,
    DerivedIdentity,
    IncomingMessage,
    ProvisionedAccount,
    Stage,
    WhitelistRequest,
    account_org_name,
)
from .state import StateStore, fingerprint, key_edges, last_successful_stage, now_iso, rank
from .threescale.ports import ProvisioningPort, WhitelistPort
from .verify import assert_ready_to_send, verify_rendered_credentials

log = get_logger(__name__)

#: Stands in for the harvested User Key in a dry run.  Chosen to be obviously not a credential:
#: it must never look like something a partner could try to use.
DRY_RUN_USER_KEY_PLACEHOLDER = "<USER-KEY-WOULD-BE-HARVESTED-FROM-3SCALE>"


class Result(str, Enum):
    COMPLETED = "COMPLETED"
    ALREADY_PROCESSED = "ALREADY_PROCESSED"
    IGNORED = "IGNORED"
    QUARANTINED = "QUARANTINED"
    FAILED = "FAILED"
    #: A gate refused: routine, expected, waiting for a human. Distinct from FAILED so a scheduled
    #: run's summary can separate "needs a decision" from "something is wrong".
    BLOCKED = "BLOCKED"
    #: Attempts exhausted. Abnormal.
    PARKED = "PARKED"
    #: An IP from a standalone whitelist request was added, or was already there. Its own result
    #: rather than COMPLETED: nothing was provisioned, no credential went out, and a run summary
    #: that conflated the two would report a partner as onboarded when one filter was added.
    WHITELISTED = "WHITELISTED"
    DRY_RUN = "DRY_RUN"


@dataclass(frozen=True)
class Outcome:
    """What happened to one message.  Carries no secret, so it is safe to log or serve."""

    result: Result
    message_id: str
    csp_code: str | None = None
    detail: str = ""
    plan: DryRunPlan | None = None


@dataclass(frozen=True)
class DryRunPlan:
    """A fully-resolved, redacted account of what a real run would do."""

    csp_code: str
    username: str
    org_name: str
    initiator_id_masked: str
    authenticator_masked: str
    credential_email: str
    credentials_subject: str
    indian_ips: tuple[str, ...]
    reply_to: tuple[str, ...]
    reply_cc: tuple[str, ...]
    reply_subject: str
    account_action: str
    #: ``org_name`` with the CSP code in brackets -- exactly the string the account form receives.
    account_org_name: str = ""
    credentials_preview: tuple[str, ...] = field(default_factory=tuple)
    reply_preview: tuple[str, ...] = field(default_factory=tuple)
    #: The two mails no longer share a sender: the credential mail goes out from
    #: ``CREDENTIALS_SENDER``, the reply-all from the mailbox itself.
    credentials_from: str = ""
    reply_from: str = ""

    def render(self) -> str:
        lines = [
            f"CSP code            {self.csp_code}",
            f"3scale username     {self.username}",
            # The bracketed form is what actually gets typed into the portal, so that is what a
            # dry run must show. Printing the plain name here would hide the one field an operator
            # checks against the account listing.
            f"Organisation name   {self.org_name}",
            f"  as typed in 3scale  {self.account_org_name}",
            f"Initiator ID        {self.initiator_id_masked}",
            f"Authenticator Key   {self.authenticator_masked}",
            f"Account action      {self.account_action}",
            f"Indian IPs          {', '.join(self.indian_ips) or '(none in the mail)'}",
            "",
            f"Draft 1  from: {self.credentials_from}",
            f"         to: {self.credential_email}",
            f"         subject: {self.credentials_subject}",
        ]
        lines += [f"         | {line}" for line in self.credentials_preview]
        lines += [
            "",
            f"Draft 2  from: {self.reply_from}",
            f"         to: {', '.join(self.reply_to)}",
            f"         cc: {', '.join(self.reply_cc) or '(none)'}",
            f"         subject: {self.reply_subject}",
        ]
        lines += [f"         | {line}" for line in self.reply_preview]
        lines += ["", "Nothing was created. No account, no draft, no email."]
        return "\n".join(lines)


#: A factory yielding a ready MysqlClient.  Injected so tests never open an SSH tunnel.
DbFactory = Callable[[], "Any"]


class Pipeline:
    """Runs the stages for one message, or for a poll cycle's worth."""

    def __init__(
        self,
        cfg: Config,
        store: StateStore,
        gmail: GmailPort,
        db_factory: DbFactory,
        provisioner: ProvisioningPort | None = None,
        intake: IntakeLedger | None = None,
        querygate: QuerygateClient | None = None,
        credentials_gmail: GmailPort | None = None,
        credentials_gmail_error: str | None = None,
    ) -> None:
        self._cfg = cfg
        self._store = store
        self._gmail = gmail
        # The credential mail's own mailbox (CREDENTIALS_SENDER), when it is not GMAIL_ACCOUNT.
        # `None` with a separate mailbox configured means `cli` could not open it -- a missing or
        # revoked token -- and `credentials_gmail_error` says why. That is refused per request, as
        # BLOCKED, rather than by killing the run: the dashboard shows a blocked partner, while a
        # run that dies at startup shows nothing but a line in cron.log.
        self._credentials_gmail = credentials_gmail
        self._credentials_gmail_error = credentials_gmail_error
        self._db_factory = db_factory
        self._provisioner = provisioner
        self._reader = GmailReader(gmail)
        # Optional for the same reason the ledger is: every test that builds a Pipeline by hand
        # gets None and never touches the broker, and a broker that is down or unconfigured cannot
        # be the thing that stops a partner's credentials going out.  `cli` passes one when
        # QUERYGATE_BASE_URL and QUERYGATE_API_KEY are both set.
        self._querygate = querygate
        # Optional so the many tests that build a Pipeline by hand need no ledger, and so a ledger
        # failure can never be the thing that stops credentials going out. `cli` always passes one.
        self._intake = intake

    # -- entry points --------------------------------------------------------------------------

    def poll(self) -> list[str]:
        return self._reader.find_candidates(
            self._cfg.gmail.approval_sender,
            self._cfg.gmail.search_window,
            only_after=self._cfg.gmail.process_only_after,
        )

    def unprocessed(self, candidates: list[str]) -> list[str]:
        """Drop message ids this pipeline has already finished.  Local SQLite only, no network.

        This is what makes a scheduled run cheap. Dedupe by CSP code lives inside ``process()``,
        which is too late: reaching it means the browser is already open and logged into the shared
        3scale account. An approval mail stays inside ``GMAIL_SEARCH_WINDOW`` for days after it
        completes, so without this every run for a week launches Chromium to conclude
        ``ALREADY_PROCESSED``.

        ``processed_messages`` has been written on completion since the beginning and read by
        nothing -- ``is_message_processed`` had no callers at all. Dead code shaped like a safety net
        is worse than no net, because the next reader assumes coverage.

        Message-id level, UNDERNEATH the CSP-code guarantee rather than replacing it: two mails can
        carry the same CSP code, and INV-2 is what handles that.
        """
        fresh = [
            m
            for m in candidates
            if not self._store.is_message_processed(m)
            # A whitelist mail is never in `processed_messages` -- that table is the approval
            # path's, keyed to a completion -- so without this a handled one stayed a candidate
            # for the whole window and opened the browser on every tick. Only a *settled* outcome
            # counts; `blocked` and `failed` stay live so an opened gate still reaches them.
            and not self._store.is_whitelist_request_settled(m)
        ]
        skipped = len(candidates) - len(fresh)
        if skipped:
            log.info(
                "skipped already-processed mail before opening a browser",
                extra={"event": "poll_skipped_done", "skipped": skipped, "fresh": len(fresh)},
            )
        return fresh

    def run_once(
        self, *, dry_run: bool | None = None, candidates: list[str] | None = None
    ) -> list[Outcome]:
        """Process every candidate in one poll cycle.

        One message's failure never stops the cycle: a malformed mail from a single partner must
        not block every other partner's credentials.

        ``candidates`` lets the caller poll BEFORE opening a browser and pass the result in. Most
        scheduled runs find nothing, and ``cli`` used to open headless Chromium and log into the
        shared 3scale account before discovering that -- eleven times a day, to do nothing.
        """
        outcomes: list[Outcome] = []
        queue = self.poll() if candidates is None else candidates
        # MAX_SENDS_PER_RUN, enforced here because this is where the loop is. It was loaded,
        # published to the dashboard as `max_sends_per_run: 1`, and read by nothing until
        # 2026-09-22 -- an operator was shown a cap that did not exist. The scenario it is for: a
        # lost or recreated state store while N approvals sit inside the poll window, which
        # without a cap mails live credentials to all N partners in one unattended run.
        #
        # What counts is a credential mail that went out IN THIS RUN: a row whose
        # `credentials_message_id` was absent when the run started and is set now. A resume that
        # completes an already-mailed partner is not a send, and a dry or gate-off run sends
        # nothing, so neither is ever capped. The remainder is simply not processed: those mails
        # are still candidates and drain on the next tick, as the setting's docstring describes.
        cap = self._cfg.pipeline.max_sends_per_run
        already_sent = {r.csp_code for r in self._store.list_requests() if r.credentials_message_id}
        sent = 0
        for index, message_id in enumerate(queue):
            if sent >= cap:
                log.warning(
                    "send cap reached; the rest wait for the next run",
                    extra={
                        "event": "run_send_cap_reached",
                        "max_sends_per_run": cap,
                        "deferred": len(queue) - index,
                    },
                )
                break
            try:
                outcome = self.process(message_id, dry_run=dry_run)
                outcomes.append(outcome)
                if outcome.csp_code and outcome.csp_code not in already_sent:
                    row = self._store.get(outcome.csp_code)
                    if row is not None and row.credentials_message_id:
                        already_sent.add(outcome.csp_code)
                        sent += 1
            except RunTimeLimitExceeded:
                raise
            # Deliberately total, and the second of two nets. `process()` already turns every
            # per-request failure into an Outcome; what reaches here is a failure *inside* a
            # handler -- a busy SQLite under `fail()`, say. The docstring's promise is that one
            # mail cannot stop every other partner's credentials, and until 2026-09-24 a single
            # Playwright timeout broke it: not a ProvisionError, so it escaped process(), this
            # loop and main(), and the rest of the queue never ran. KeyboardInterrupt and
            # SystemExit are BaseException and still propagate; the run's time box re-raises above.
            except Exception as e:
                log.error(
                    "processing a message failed outside every handler; continuing with the rest",
                    extra={
                        "event": "process_escaped",
                        "gmail_message_id": message_id,
                        "error_type": type(e).__name__,
                        "reason": str(e)[:400],
                    },
                )
                outcomes.append(
                    Outcome(
                        Result.FAILED,
                        message_id,
                        detail=f"unexpected {type(e).__name__}: {str(e)[:300]}",
                    )
                )
        return outcomes

    def _record_intake(
        self,
        message: IncomingMessage,
        outcome: IntakeOutcome,
        *,
        reason: str | None = None,
        csp_code: str | None = None,
    ) -> None:
        """Write one intake row.  Never raises -- see below.

        The ledger exists to stop mail going missing.  If a ledger write could abort ``process()``,
        a corrupt or unwritable ``intake.sqlite3`` would stop every partner's credentials, which is
        a far worse failure than the one being prevented.  So this swallows everything and says so
        loudly instead.  The mail is still in Gmail either way, and still inside the poll window.
        """
        if self._intake is None:
            return
        try:
            self._intake.record(
                message.message_id,
                outcome=outcome,
                thread_id=message.thread_id or None,
                sender=message.from_addr or None,
                subject=message.subject or None,
                internal_date=message.date_header,
                reason=reason,
                csp_code=csp_code,
            )
        # Deliberately total; see the docstring. A ledger write must never be the reason a
        # partner's credentials do not go out.
        except Exception as e:
            log.error(
                "intake ledger write failed; the mail is recorded in this log only",
                extra={
                    "event": "intake_write_failed",
                    "gmail_message_id": message.message_id,
                    "intended_outcome": outcome.value,
                    "error": str(e)[:400],
                },
            )
            return
        if outcome in {IntakeOutcome.UNPARSED, IntakeOutcome.QUARANTINED}:
            # The alert. An approval-shaped mail nobody can read is the condition this whole
            # module exists for, so it gets its own line with a flag that is greppable and
            # alertable, rather than being inferred from the absence of a completion.
            log.warning(
                "approval-shaped mail could not be turned into a request -- a human must look",
                extra={
                    "event": "intake_needs_human",
                    "needs_human": True,
                    "gmail_message_id": message.message_id,
                    "subject": (message.subject or "")[:200],
                    "reason": reason,
                },
            )

    def process(self, message_id: str, *, dry_run: bool | None = None) -> Outcome:
        """Run one message through the pipeline, catching failures per-stage."""
        is_dry = self._cfg.pipeline.dry_run if dry_run is None else dry_run

        try:
            message, html = self._reader.fetch(message_id)
        except RunTimeLimitExceeded:
            raise
        # Every failure, not only this project's: the two that took the whole poll cycle down were
        # a pydantic ValidationError (an address the message model refused) and a Gmail 503, and
        # the fetch sat outside every handler, so either one ended every run for as long as the
        # mail stayed in the 7-day window. Per message now, and on the ledger, because a mail we
        # could not even read is exactly the silent loss the ledger exists to end.
        except Exception as e:
            return self._fetch_failed(message_id, e)
        reasons: list[str] = []
        try:
            request = parse_approval(
                message,
                expected_sender=self._cfg.gmail.approval_sender,
                body_html=html,
                reasons=reasons,
            )
        except QuarantineError as e:
            # parse_approval RAISES for an ambiguity it cannot resolve (a CSP code that disagrees
            # between subject and body, say). This handler exists because that exception used to
            # escape process() entirely -- and run_once has no handler either, so ONE mismatched
            # mail aborted the whole poll cycle and every later partner was silently skipped. Under
            # cron that is a daily outage triggered by a single malformed mail.
            #
            # No state row can exist yet: the ambiguity is *which partner this is*, so there is no
            # trustworthy CSP code to key one on (audit A4). Recorded in the log only.
            log.error(
                "quarantined at parse; no state row is possible without a trusted CSP code",
                extra={
                    "event": "quarantined",
                    "stage": Stage.PARSED.value,
                    "gmail_message_id": message_id,
                    "reason": str(e)[:400],
                },
            )
            # The state store cannot hold this (no trusted CSP code to key on), which is exactly
            # the gap the ledger fills. Recorded even in a dry run: the ledger is an observation
            # log, not provisioning state, and nothing reads it to decide what to provision -- so
            # writing it cannot violate "a dry run leaves state as it found it" in any way that
            # matters, while NOT writing it would hide a stuck mail from the one command an
            # operator runs to look for stuck mail.
            self._record_intake(message, IntakeOutcome.QUARANTINED, reason=str(e)[:400])
            return Outcome(Result.QUARANTINED, message_id, detail=str(e))
        if request is None:
            # Not an approval. Before writing it off, ask whether it is the *other* kind of mail
            # this pipeline can act on: a partner who had no IP at onboarding sending one in later.
            # Those are refused above as `no_credential_email`, which is correct -- they are not
            # approvals -- and until this branch existed they reached nobody.
            whitelist_reasons: list[str] = []
            whitelist = parse_whitelist_request(
                message,
                expected_sender=self._cfg.gmail.approval_sender,
                body_html=html,
                reasons=whitelist_reasons,
            )
            if whitelist is not None:
                self._record_intake(message, IntakeOutcome.PARSED, csp_code=whitelist.csp_code)
                with request_context(whitelist.csp_code):
                    return self._process_whitelist(whitelist, dry_run=is_dry)
            if "csp_code_mismatch" in whitelist_reasons:
                # A whitelist request naming two different partners: the same ambiguity a parse-time
                # approval quarantine is (`ApprovalRequest._codes_agree`), recorded the same way,
                # because a human has to say whose allowlist the IP belongs on. The approval
                # parser's reason (`no_credential_email`) would be true and useless here.
                self._record_intake(
                    message, IntakeOutcome.QUARANTINED, reason="whitelist_csp_code_mismatch"
                )
                return Outcome(
                    Result.QUARANTINED,
                    message_id,
                    detail="whitelist request names two different CSP codes; refused",
                )

            # Two very different things land here. `sender_mismatch` and `structure_mismatch` are
            # ordinary noise -- most mail from that address is not an approval -- and recording
            # them as a problem would bury the real signal. Everything else means the mail DID
            # look like an approval and we still could not read it, which is the silent loss this
            # ledger exists to end.
            reason = reasons[0] if reasons else "unknown"
            noise = reason in {"sender_mismatch", "structure_mismatch"}
            self._record_intake(
                message,
                IntakeOutcome.IGNORED if noise else IntakeOutcome.UNPARSED,
                reason=reason,
            )
            return Outcome(Result.IGNORED, message_id, detail="not an approval mail")

        self._record_intake(message, IntakeOutcome.PARSED, csp_code=request.csp_code)

        with request_context(request.csp_code):
            try:
                return self._process_parsed(request, message, dry_run=is_dry)
            except QuarantineError as e:
                # INV-4: park for a human, never retry.
                set_stage(Stage.QUARANTINED.value)
                log.error(
                    "quarantined", extra={"event": "quarantined", "reason": str(e)[:400]}
                )
                # NOT in a dry run. A dry run must leave state exactly as it found it -- these
                # handlers previously wrote regardless, so a dry run against a broken config
                # knocked a COMPLETED request back to FAILED and bumped its attempt count.
                if not is_dry:
                    # begin() first, because quarantine needs a row to write to. The old guard
                    # skipped the write when no row existed, so the SAME mail re-quarantined on
                    # every run, forever -- cheap (it fails before the browser) but permanently
                    # noisy, and it would fire a "new quarantine" alert 11 times a day under cron.
                    self._store.begin(request.csp_code, message)
                    self._store.quarantine(request.csp_code, str(e))
                return Outcome(
                    Result.QUARANTINED, message_id, request.csp_code, detail=str(e)
                )
            except ConfigError as e:
                # A gate refused. Terminal on the FIRST occurrence, and no attempt is spent: the
                # error is permanently non-retryable, so three runs of it would be three identical
                # refusals and a wasted alert. BLOCKED is a work queue, not an alarm.
                set_stage(Stage.BLOCKED.value)
                log.warning(
                    "blocked by a gate",
                    extra={"event": "blocked", "reason": str(e)[:400]},
                )
                if not is_dry and self._store.get(request.csp_code) is not None:
                    self._store.block(request.csp_code, str(e))
                return Outcome(Result.BLOCKED, message_id, request.csp_code, detail=str(e))
            except ProvisionError as e:
                log.error(
                    "stage failed",
                    extra={"event": "failed", "retryable": e.retryable, "reason": str(e)[:400]},
                )
                if not is_dry and self._store.get(request.csp_code) is not None:
                    self._store.fail(request.csp_code, str(e), retryable=e.retryable)
                return Outcome(Result.FAILED, message_id, request.csp_code, detail=str(e))
            except RunTimeLimitExceeded:
                # The run's time box, not this request's failure: spending an attempt on it and
                # moving to the next mail would defeat the box. `cli` reports it; the row stays
                # resumable because every stage persisted its transition before the next began.
                raise
            except Exception as e:
                # The last resort, and the reason an attempt is always counted. Everything above
                # catches this project's error types, and `state._connect` translates sqlite for
                # exactly that reason -- but a browser step can raise anything Playwright raises,
                # and playwright's TimeoutError is not builtins.TimeoutError. One of those escaped
                # this method with the row untouched: no attempt spent, so the cap never parked it,
                # and every tick logged into the shared 3scale account again, forever -- the A14
                # lock-out the cap exists to prevent. `threescale.provision` now maps Playwright
                # errors to TransientError at the boundary; this is for whatever that misses.
                log.error(
                    "stage failed with an unexpected error",
                    extra={
                        "event": "failed",
                        "retryable": False,
                        "error_type": type(e).__name__,
                        "reason": str(e)[:400],
                    },
                )
                detail = f"unexpected {type(e).__name__}: {str(e)[:300]}"
                if not is_dry and self._store.get(request.csp_code) is not None:
                    self._store.fail(request.csp_code, detail, retryable=False)
                return Outcome(Result.FAILED, message_id, request.csp_code, detail=detail)

    def _fetch_failed(self, message_id: str, error: Exception) -> Outcome:
        """A candidate that could not be turned into an ``IncomingMessage`` at all.

        Recorded as ``unparsed`` with a reason saying which way it failed, and never raised, for
        the reason ``_record_intake`` gives: the ledger is what keeps a mail visible, and this mail
        has no ``IncomingMessage`` to hand it -- so the row carries the id alone, which is still
        enough for ``messages().get`` to reach it after it leaves the poll window.

        ``message_invalid`` is the model refusing a header this pipeline will not guess past --
        ``From``, above all, which is the trust boundary; To/Cc entries it would refuse are dropped
        by the reader instead, since no reply-all loses an address nobody could deliver to.
        ``fetch_failed`` is everything else, a Gmail 503 included: the next tick re-fetches and
        overwrites this row, so a transient one clears itself.
        """
        reason = "message_invalid" if isinstance(error, ValidationError) else "fetch_failed"
        detail = f"{reason}: {type(error).__name__}: {str(error)[:300]}"
        log.error(
            "could not read a candidate message; skipping it, not the run",
            extra={
                "event": "ingest_fetch_failed",
                "gmail_message_id": message_id,
                "reason": reason,
                "error_type": type(error).__name__,
                # A refused header will refuse again next tick; a 503 will not.
                "needs_human": reason == "message_invalid",
            },
        )
        if self._intake is not None:
            try:
                self._intake.record(message_id, outcome=IntakeOutcome.UNPARSED, reason=detail)
            # Same rule as `_record_intake`: a ledger write must never become a new way to fail.
            except Exception as e:
                log.error(
                    "intake ledger write failed; the mail is recorded in this log only",
                    extra={
                        "event": "intake_write_failed",
                        "gmail_message_id": message_id,
                        "intended_outcome": IntakeOutcome.UNPARSED.value,
                        "error": str(e)[:400],
                    },
                )
        return Outcome(Result.FAILED, message_id, detail=detail)

    # -- the standalone whitelist path -----------------------------------------------------------

    def _process_whitelist(self, request: WhitelistRequest, *, dry_run: bool) -> Outcome:
        """Add IPs to an account that is already live.  Never creates one.

        **Deliberately not a stage.** It writes to ``whitelist_requests`` keyed on the message id
        and never touches ``requests``, whose ``csp_code`` primary key exists to enforce INV-2 --
        one account per partner, forever. Whitelisting is once per request mail and the same
        partner may send several, so sharing that table would force INV-2's rule onto a guarantee
        that is not INV-2, and would need ``COMPLETED`` rows re-opened against INV-5.

        The provisioner is reached through ``WhitelistPort``, which declares ``find_account`` and
        ``whitelist_on_request`` and nothing else. Creating an account is therefore not refused on
        this path, it is unsayable -- the same device INV-9 uses for sending.
        """
        csp = request.csp_code
        ips = tuple(str(ip) for ip in request.ips)
        message_id = request.message.message_id
        def record(
            outcome: str,
            *,
            ips_added: tuple[str, ...] = (),
            application_id: str | None = None,
            detail: str = "",
        ) -> None:
            """Write the ledger row -- never in a dry run, which must leave state as it found it."""
            if dry_run:
                return
            self._store.record_whitelist_request(
                gmail_message_id=message_id,
                csp_code=csp,
                ips_requested=ips,
                ips_added=ips_added,
                outcome=outcome,
                application_id=application_id,
                detail=detail,
            )

        log.info(
            "whitelist request",
            extra={"event": "whitelist_request", "csp_code": csp, "ips": len(ips)},
        )
        if self._store.is_whitelist_request_settled(message_id):
            # Already answered by an earlier run. `unprocessed()` normally drops these before a
            # browser opens; this is the check for callers that come straight here (`replay`, the
            # legacy `/run?message_id=`), so none of them re-logs into 3scale to learn nothing.
            settled = self._store.whitelist_request(message_id) or {}
            return Outcome(
                Result.ALREADY_PROCESSED,
                message_id,
                csp,
                detail=f"whitelist request already {settled.get('outcome', 'settled')}",
            )
        if self._provisioner is None or dry_run:
            return Outcome(
                Result.DRY_RUN if dry_run else Result.FAILED,
                message_id,
                csp,
                detail=f"would whitelist {', '.join(ips)} for {csp}",
            )

        # One object, two roles. `ThreescaleProvisioner` satisfies `ProvisioningPort` and
        # `WhitelistPort` structurally; the narrowing is in what this method is allowed to ask of
        # it, not in the object -- the same arrangement `bin/corpus_reply.py` uses for the two Gmail
        # roles. Naming `WhitelistPort` here is what makes `provision()` unreachable from this
        # method by type, and `test_invariants` asserts it is unreachable by name too.
        port = cast(WhitelistPort, self._provisioner)
        try:
            account = port.find_account(csp)
            if account is None:
                # Not an error and not something to fix by creating one: this partner has no
                # account, so the request names the wrong code or the onboarding never happened.
                record("no_account", detail="no 3scale account for this CSP code")
                log.warning(
                    "whitelist request for a CSP code with no 3scale account -- a human must look",
                    extra={"event": "whitelist_no_account", "needs_human": True, "csp_code": csp},
                )
                return Outcome(
                    Result.IGNORED, message_id, csp, detail="no 3scale account for this CSP code"
                )

            added = port.whitelist_on_request(account, ips, csp_code=csp)
            record(
                "added" if added else "already_present",
                ips_added=added,
                application_id=account.application_id,
            )
            return Outcome(
                Result.WHITELISTED,
                message_id,
                csp,
                detail=(
                    f"added {', '.join(added)}"
                    if added
                    else f"already present: {', '.join(ips)}"
                ),
            )
        except ConfigError as e:
            # The gate. Routine and expected, exactly like BLOCKED on the provisioning path: it
            # means somebody has to decide, not that anything is broken.
            record("blocked", detail=str(e))
            log.info("whitelist blocked by the gate", extra={"event": "whitelist_blocked"})
            return Outcome(Result.BLOCKED, message_id, csp, detail=str(e))
        except (ProvisionError, QuarantineError) as e:
            record("failed", detail=str(e))
            log.error(
                "whitelist request failed",
                extra={"event": "whitelist_failed", "reason": str(e)[:400]},
            )
            return Outcome(Result.FAILED, message_id, csp, detail=str(e))
        except RunTimeLimitExceeded:
            raise
        except Exception as e:
            # Same last resort as `process()`, for the same Playwright reason: an exception from a
            # browser step must end as a recorded `failed`, not escape and abort the poll cycle.
            detail = f"unexpected {type(e).__name__}: {str(e)[:300]}"
            record("failed", detail=detail)
            log.error(
                "whitelist request failed with an unexpected error",
                extra={"event": "whitelist_failed", "reason": detail[:400]},
            )
            return Outcome(Result.FAILED, message_id, csp, detail=detail)

    # -- the stages ----------------------------------------------------------------------------

    def _process_parsed(
        self, request: ApprovalRequest, message: IncomingMessage, *, dry_run: bool
    ) -> Outcome:
        csp = request.csp_code

        if not dry_run and self._provisioner is None:
            # Refused before anything is written. This used to be discovered *after* begin(), the
            # resume and DB_LOOKUP, and raised as a ProvisionError -- which `process()` answers
            # with `fail()`, spending an attempt. The one caller that builds a pipeline with no
            # provisioner is the legacy in-process `POST /run`, so three presses of it parked
            # every pending approval in the window without a browser ever being opened. Missing
            # wiring is a fact about this process, not about the partner's request.
            existing = self._store.get(csp)
            if existing is not None and existing.stage is Stage.COMPLETED:
                return Outcome(Result.ALREADY_PROCESSED, message.message_id, csp)
            return Outcome(
                Result.FAILED,
                message.message_id,
                csp,
                detail=(
                    "the 3scale provisioning stage is not wired in this process -- nothing was "
                    "written and no attempt was spent; run `cli run-once` or use dry-run"
                ),
            )

        if not dry_run:
            row = self._store.begin(csp, message)
            if row.stage is Stage.COMPLETED:
                log.info("already processed", extra={"event": "already_processed"})
                return Outcome(Result.ALREADY_PROCESSED, message.message_id, csp)
            if row.stage is Stage.QUARANTINED:
                return Outcome(
                    Result.QUARANTINED, message.message_id, csp, detail="previously quarantined"
                )
            if row.stage is Stage.PARKED:
                return Outcome(
                    Result.PARKED,
                    message.message_id,
                    csp,
                    detail="attempts exhausted; revive it deliberately with `cli revive`",
                )
            # BLOCKED resumes exactly like FAILED. It used to return early here, which meant the
            # documented remedy for a gate refusal -- "change .env and re-run" -- could never work:
            # the early return fired before any gate was read, so the row was unreachable whatever
            # .env said. The gate is re-evaluated naturally by walking the pipeline again; if it is
            # still shut, `store.block()` counts the re-block and parks at the cap.
            if row.stage in {Stage.FAILED, Stage.BLOCKED}:
                row = self._resume_from_failed(csp)
            if rank(row.stage) < rank(Stage.PARSED):
                self._store.advance(csp, Stage.PARSED, note="approval parsed")

        # -- DB_LOOKUP ------------------------------------------------------------------------
        set_stage(Stage.DB_RESOLVED.value)
        identity = self._resolve_identity(request)
        if not dry_run and self._rank_of(csp) < rank(Stage.DB_RESOLVED):
            self._store.advance(csp, Stage.DB_RESOLVED, note="db resolved")

        if dry_run:
            return Outcome(
                Result.DRY_RUN,
                message.message_id,
                csp,
                plan=self._build_plan(request, message, identity),
            )

        # -- PROVISION / WHITELIST / HARVEST ---------------------------------------------------
        # Unreachable while the guard at the top stands; kept so the type narrows here, and so
        # removing that guard fails loudly rather than walking into `_provision` with None.
        if self._provisioner is None:  # pragma: no cover
            raise ProvisionError(
                "the 3scale provisioning stage is not wired in this process",
                stage=Stage.DB_RESOLVED.value,
                csp_code=csp,
            )

        # -- the credential mail's mailbox, checked before any 3scale work --------------------
        # The same refusal `create_credentials_draft` makes, made early: without it a missing or
        # wrong token would surface only after the account was created and the application
        # accepted, leaving a half-provisioned partner. Skipped once the credential draft exists,
        # because then there is nothing left to build -- `_deliver` checks where that draft lives.
        row_now = self._store.get(csp)
        if row_now is not None and not row_now.credentials_draft_id:
            port = self._credentials_port(csp)
            require_credentials_mailbox(
                port.get_profile_address(), self._cfg.email.credentials_sender, csp_code=csp
            )

        account = self._provision(identity, request, csp)
        bundle = self._harvest(account, identity, csp)

        # -- COMPOSE + VERIFY + the two drafts -------------------------------------------------
        return self._create_drafts(
            request, message, bundle, csp, identity=identity, account=account
        )

    def _resolve_identity(self, request: ApprovalRequest) -> DerivedIdentity:
        """DB_LOOKUP: the two queries plus the local derivations."""
        with self._db_factory() as client:
            record = client.fetch_csp_record(request.csp_code)
            blob = client.fetch_authenticator(record.service_provider, csp_code=request.csp_code)
        key = decode_authenticator(blob, csp_code=request.csp_code)
        return DerivedIdentity.from_sources(
            record,
            key,
            partner_name=request.partner_name_from_subject,
            org_name=request.org_name_from_mail,
            csp_code=request.csp_code,
            allow_single_token=(
                request.csp_code in self._cfg.pipeline.single_token_username_csps
            ),
        )

    def _provision(
        self, identity: DerivedIdentity, request: ApprovalRequest, csp: str
    ) -> ProvisionedAccount:
        assert self._provisioner is not None
        already_provisioned = self._rank_of(csp) >= rank(Stage.ACCOUNT_CREATED)

        set_stage(Stage.ACCOUNT_CREATED.value)
        account = self._provisioner.provision(
            identity, self._partner_email(request), csp_code=csp
        )

        if not already_provisioned:
            self._store.advance(
                csp,
                Stage.ACCOUNT_CREATED if account.created else Stage.ACCOUNT_REUSED,
                note="created" if account.created else "reused an existing account",
                threescale_account_id=account.account_id,
                threescale_application_id=account.application_id,
                account_path="created" if account.created else "reused",
                password_fingerprint=account.password_fingerprint,
            )

        if self._rank_of(csp) < rank(Stage.APP_ACCEPTED):
            set_stage(Stage.APP_ACCEPTED.value)
            self._provisioner.accept_application(account, csp_code=csp)
            self._store.advance(csp, Stage.APP_ACCEPTED, note="application accepted")

        if self._rank_of(csp) < rank(Stage.WHITELISTED):
            set_stage(Stage.WHITELISTED.value)
            ips = tuple(str(ip) for ip in request.indian_ips)
            self._provisioner.whitelist_ips(account, ips, csp_code=csp)
            self._store.advance(
                csp,
                Stage.WHITELISTED,
                note=f"whitelisted {len(ips)} ip(s)" if ips else "no IPs in the approval mail",
            )
        return account

    def _harvest(
        self, account: ProvisionedAccount, identity: DerivedIdentity, csp: str
    ) -> CredentialBundle:
        """HARVEST.  Re-runnable: the User Key is never persisted, so a resume re-reads it."""
        assert self._provisioner is not None
        set_stage(Stage.KEY_HARVESTED.value)
        user_key = self._provisioner.harvest_user_key(account, csp_code=csp)
        bundle = CredentialBundle(
            user_key=user_key,  # type: ignore[arg-type]
            initiator_id=identity.initiator_id,
            authenticator_key=str(identity.authenticator_key),  # type: ignore[arg-type]
        )
        if self._rank_of(csp) <= rank(Stage.KEY_HARVESTED):
            self._store.advance(
                csp,
                Stage.KEY_HARVESTED,
                note="user key read",
                user_key_fingerprint=fingerprint(user_key),
                # Written here and nowhere else, for the same reason as the
                # fingerprint: this is the one moment the key is in memory. The
                # diagnosis project reads it to judge a partner's *redacted*
                # key, which the hash beside it cannot do.
                user_key_edges=key_edges(user_key),
            )
        return bundle

    def _verified_credentials(
        self,
        bundle: CredentialBundle,
        identity: DerivedIdentity,
        account: ProvisionedAccount,
        csp: str,
        *,
        recipient: str,
    ) -> tuple[str, str, CredentialBundle]:
        """Render, verify, and return ``(text, html, bundle)`` -- or quarantine.

        ``bundle`` is the one the returned mail was rendered from, and the caller must use it for
        anything that follows the send. Until 2026-09-24 this returned only the text, so after a
        repair the partner was mailed the NEW User Key while ``_store_developer_key`` wrote the OLD
        one to ekodb from the caller's stale bundle, and ``user_key_fingerprint``/``user_key_edges``
        went on describing a key nobody had been sent -- so the sibling diagnosis service would
        have judged the partner's working key wrong.

        The one repair this is allowed to attempt is re-reading the User Key. It is the only
        credential that can legitimately change under us (3scale rotation between HARVEST and
        COMPOSE) and the only one whose re-read is idempotent. Anything else that fails to verify
        is an ambiguity, and INV-4 says park it rather than guess.

        Exactly one repair attempt, deliberately. A loop here would retry the irreversible act's
        immediate predecessor indefinitely; one attempt distinguishes "the key rotated" from
        "something is structurally wrong" and then stops.

        The fresh read happens once and is reused by the repair, so verifying costs exactly one
        extra 3scale page load whether or not a repair follows.
        """
        expected_recipient = recipient
        assert self._provisioner is not None

        # Read the authority, not the copy. HARVEST's value is a stage old by now, and 3scale is the
        # only thing that can say what the User Key currently is.
        current_user_key = self._provisioner.harvest_user_key(account, csp_code=csp)

        text, html = render_credentials(bundle, self._cfg.email, csp_code=csp)
        result = verify_rendered_credentials(
            bundle,
            identity,
            text,
            html,
            csp_code=csp,
            recipient=recipient,
            expected_recipient=expected_recipient,
            authoritative_user_key=current_user_key,
        )
        if result.ok:
            log.info(
                "credential mail verified against its sources",
                extra={"event": "credentials_verified", "repaired": False},
            )
            return text, html, bundle

        if not result.repairable:
            raise QuarantineError(
                f"the rendered credential mail failed verification: {result.summary()}",
                stage=Stage.KEY_HARVESTED.value,
                csp_code=csp,
            )

        # WARNING, not INFO: a credential that did not match its source is worth a human's
        # attention even when the repair succeeds.
        log.warning(
            "credential mail failed verification; re-reading the User Key once",
            extra={
                "event": "credentials_repair_attempt",
                "fields": sorted(result.fields),
                "reason": result.summary()[:400],
            },
        )
        # Rebuild from the value 3scale just gave us, not from another read: a second read could
        # differ again, and re-rendering against a value we have not verified defeats the point.
        repaired = CredentialBundle(
            user_key=current_user_key,  # type: ignore[arg-type]
            initiator_id=identity.initiator_id,
            authenticator_key=str(identity.authenticator_key),  # type: ignore[arg-type]
        )
        text, html = render_credentials(repaired, self._cfg.email, csp_code=csp)
        assert_ready_to_send(
            repaired,
            identity,
            text,
            html,
            csp_code=csp,
            recipient=recipient,
            expected_recipient=expected_recipient,
            authoritative_user_key=current_user_key,
        )
        # Re-recorded here because this is now the key the partner is about to receive, and the
        # ledger's two key columns exist to describe that key -- HARVEST wrote them for the one
        # 3scale has since rotated away. `record()`, not `advance()`: the stage does not move.
        self._store.record(
            csp,
            user_key_fingerprint=fingerprint(current_user_key),
            user_key_edges=key_edges(current_user_key),
        )
        log.info(
            "credential mail verified after repair",
            extra={
                "event": "credentials_verified",
                "repaired": True,
                "user_key_fingerprint": fingerprint(repaired.user_key.get_secret_value()),
            },
        )
        return text, html, repaired

    def _create_drafts(
        self,
        request: ApprovalRequest,
        message: IncomingMessage,
        bundle: CredentialBundle,
        csp: str,
        *,
        identity: DerivedIdentity,
        account: ProvisionedAccount,
    ) -> Outcome:
        self_address = self._gmail.get_profile_address()
        builder = DraftBuilder(self._gmail, self_address, self._cfg)
        # The credential mail's builder is bound to its own mailbox when there is one; the reply-all
        # keeps `builder`, bound to GMAIL_ACCOUNT, so it stays on the onboarding thread. Opened only
        # while the credential mail still has work to do: once it has gone out, a broken token for
        # that mailbox must not stand between the partner's onboarding team and its reply-all.
        before = self._store.get(csp)
        creds_pending = before is not None and not (
            before.credentials_message_id or before.credentials_draft_gone_at
        )
        creds_port = self._credentials_port(csp) if creds_pending else self._gmail
        creds_builder = (
            builder
            if creds_port is self._gmail
            else DraftBuilder(creds_port, creds_port.get_profile_address(), self._cfg)
        )

        # -- the credential mail ---------------------------------------------------------------
        # Gated on the stored draft id, not on the stage. "Have we already created this draft?"
        # is answered by whether we recorded its id -- a stage can be walked back by a resume,
        # a recorded draft id cannot, and re-creating would leave a duplicate in the mailbox.
        row = self._store.get(csp)
        if row is not None and not row.credentials_draft_id:
            recipient = self._recipient_for(request)
            # Rebinding `bundle` is the point: after a repair it holds the key the mail carries,
            # and the Developer Key stored below must be that key, not HARVEST's stale one.
            text, html, bundle = self._verified_credentials(
                bundle, identity, account, csp, recipient=recipient
            )
            draft_id = creds_builder.create_credentials_draft(
                recipient,
                self._cfg.email.credentials_subject,
                text,
                html,
                csp_code=csp,
            )
            # Recorded BEFORE the send, and unconditionally. A crash between here and the send
            # leaves a findable unsent draft; a crash before this line would lose the id and the
            # next run would build a second draft.
            self._store.advance(
                csp,
                Stage.CREDS_SENT,
                note="credential mail created",
                credentials_draft_id=draft_id,
                credentials_mailbox=creds_builder.mailbox,
            )
        # A resume skips the block above -- the draft id is recorded -- but still has to reach
        # CREDS_SENT, because `_resume_from_failed` re-enters at KEY_HARVESTED and KEY_HARVESTED ->
        # COMPLETED is illegal. Until 2026-09-22 this advance lived only inside the block, so every
        # resume past the credential mail failed at the COMPLETED advance below, stayed a live
        # candidate, re-opened Chromium against the shared 3scale account on each tick, and parked
        # a partner who already had their credentials. Rank-conditional, not draft-id-conditional:
        # the question is where the row is, and the mails' own ids decide what is left to send.
        if self._rank_of(csp) < rank(Stage.CREDS_SENT):
            self._store.advance(csp, Stage.CREDS_SENT, note="credential mail already built")

        self._deliver(csp, kind="credentials", builder=creds_builder)

        # -- the Developer Key goes back to ekodb ------------------------------------------------
        # Deliberately *after* the send and not before it.  Storing a key the partner never
        # received would leave ekodb asserting a credential that is not in anybody's inbox, and
        # this pipeline's whole no-double-send design exists because that mail is the hard part.
        # The mail is the fact; the row is the record of it.
        self._store_developer_key(csp, bundle, identity=identity)

        # -- the reply-all ---------------------------------------------------------------------
        # Same rule. This was originally unconditional, so a re-run created a SECOND reply on the
        # same thread while the credential draft was correctly skipped.
        row = self._store.get(csp)
        if row is not None and not row.reply_draft_id:
            plan = build_reply_plan(message, self_address)
            reply_draft_id = builder.create_reply_all_draft(plan, render_reply())
            # Recorded on its own, not folded into the COMPLETED advance below. The old shape
            # recorded it only when rank < COMPLETED, so a row already at COMPLETED created a
            # reply and then never stored its id at all -- which under direct send means the next
            # run cannot tell the mail went out.
            self._store.record(csp, reply_draft_id=reply_draft_id)

        self._deliver(csp, kind="reply_all", builder=builder)

        if self._rank_of(csp) < rank(Stage.COMPLETED):
            self._store.advance(csp, Stage.COMPLETED, note=self._completion_note(builder))
        self._store.mark_message_processed(message.message_id, csp)
        log.info("completed", extra={"event": "completed"})
        return Outcome(Result.COMPLETED, message.message_id, csp)

    def _store_developer_key(
        self, csp: str, bundle: CredentialBundle, *, identity: DerivedIdentity
    ) -> None:
        """Write the Developer Key back to ekodb through the broker.  Never fails the run.

        **Three questions this answers, in this order, and the order is the design.**

        *Has the mail actually gone out?*  A recorded ``credentials_message_id`` -- or a
        ``credentials_draft_gone_at``, which means it left by a route this pipeline did not drive
        -- is the only proof.  Without one, nothing is stored: a resume arriving here with an
        unsent draft must not put a key in ekodb that no partner has.

        *Have we already stored it?*  ``developer_key_saved_at`` answers that, and it is the same
        device ``_deliver`` uses for the mails.  A resume walks a ``COMPLETED`` row back to
        ``KEY_HARVESTED`` and comes through here again; the broker's row limit would let a second
        identical write through, because writing the same value twice is not something MySQL has
        any reason to refuse.  The store is what makes it idempotent.

        *Did it work?*  Only an accepted write with exactly one row affected is recorded.

        **A failure here is logged, never raised.**  By this point the partner already has their
        credentials, and the run must reach ``COMPLETED``: raising would mark the row ``FAILED``,
        and the resume from ``FAILED`` walks back to ``KEY_HARVESTED`` -- straight back to
        ``_deliver`` with a draft id and, for a mail sent outside this pipeline, no message id.
        That is the exact shape that mails a partner their live credentials twice.  **A missing
        database row is worth far less than a duplicate credential mail is worth avoiding.**  The
        failure is visible as a WARNING and as a NULL in the column, and
        ``bin/querygate_probe.py --csp-code`` settles any row by hand.
        """
        row = self._store.get(csp)
        if row is None or row.developer_key_saved_at:
            return
        if not (row.credentials_message_id or row.credentials_draft_gone_at):
            log.info(
                "not storing the Developer Key: the credential mail has not gone out",
                extra={"event": "developer_key_not_stored", "reason": "mail_not_sent"},
            )
            return

        if self._querygate is None:
            # Still not an error -- see `cli._querygate_or_none` -- but no longer silent. Until
            # 2026-10-01 this returned without a word, and the rack completed 110 partners with no
            # QUERYGATE_* in its .env and not one Developer Key in ekodb, unnoticed.
            log.warning(
                "not storing the Developer Key: QueryGate is not configured "
                "(QUERYGATE_BASE_URL / QUERYGATE_API_KEY)",
                extra={
                    "event": "developer_key_not_stored",
                    "reason": "querygate_not_configured",
                    "csp_code": csp,
                },
            )
            return

        try:
            result = self._querygate.set_developer_key(
                identity.service_provider,
                bundle.user_key.get_secret_value(),
                csp_code=csp,
                reason=f"credentials mailed for CSP {csp}",
            )
        except ProvisionError as e:
            # Includes the gate being off, which is the normal state on a developer's machine --
            # INFO would hide a real refusal, so it is one level for both and the message says which.
            log.warning(
                "could not store the Developer Key in ekodb; the partner still has their mail",
                extra={
                    "event": "developer_key_store_failed",
                    "csp_code": csp,
                    "detail": str(e),
                },
            )
            return

        self._store.record(csp, developer_key_saved_at=now_iso())
        log.info(
            "Developer Key stored in ekodb",
            extra={
                "event": "developer_key_stored",
                "csp_code": csp,
                "service_provider": identity.service_provider,
                # Edges, never the key -- the same nine characters `user_key_edges` holds.
                "before": result.before_edges,
                "after": result.after_edges,
            },
        )

    #: For each mail: the column holding "we built it", the one holding "it went out", and the one
    #: holding "the draft is no longer in the mailbox, so it went out without us".
    _MAIL_COLUMNS: Final = {
        "credentials": (
            "credentials_draft_id",
            "credentials_message_id",
            "credentials_draft_gone_at",
        ),
        "reply_all": ("reply_draft_id", "reply_message_id", "reply_draft_gone_at"),
    }

    def _deliver(self, csp: str, *, kind: str, builder: DraftBuilder) -> None:
        """Send one already-created draft, if sending is on and it has not gone out already.

        Every decision here reads from the store rather than from local variables, because the
        question "has this specific mail already gone out?" must survive a process that died
        mid-run.  A recorded message id is the only proof of send; the draft id is not, since a
        draft exists whether or not it was ever sent.

        With ``ALLOW_EMAIL_SEND`` off this is a no-op and the run ends with two unsent drafts,
        byte-for-byte the pre-2026-08-05 behaviour.
        """
        if not builder.sending:
            return
        draft_column, message_column, gone_column = self._MAIL_COLUMNS[kind]
        row = self._store.get(csp)
        if row is None:
            return
        draft_id = getattr(row, draft_column)
        if not draft_id or getattr(row, message_column) or getattr(row, gone_column):
            # Nothing built yet, or it has already reached the partner by one route or the other.
            # Re-sending is how a partner receives live production credentials twice.
            return
        if kind == "credentials":
            self._require_draft_in(builder, row.credentials_mailbox, draft_id, csp)
        if self._unsent_draft(draft_id, csp, kind=kind, port=builder.drafts_port) is None:
            self._store.record(csp, **{gone_column: now_iso()})
            return
        message_id = builder.send_created_draft(draft_id, kind=kind, csp_code=csp)
        self._store.record(csp, **{message_column: message_id})

    def _require_draft_in(
        self, builder: DraftBuilder, recorded: str | None, draft_id: str, csp: str
    ) -> None:
        """Refuse to act on a credential draft that lives in a different mailbox from ``builder``.

        A draft id resolves only in the mailbox that created it. Asking any other mailbox answers
        404, and ``_unsent_draft`` reads 404 as "already sent" -- so a draft built in eps.support
        before the credential mail got its own mailbox would be silently retired, unsent, and the
        partner would never get it. ``NULL`` is ``GMAIL_ACCOUNT``: every such row predates
        2026-10-12. Refused as ``ConfigError``, so the row goes ``BLOCKED`` with the draft untouched
        and a person sends or discards it by hand (then ``scripts/reconcile_sent.py``). Nothing is
        rebuilt: draft creation is gated on the recorded id, and a second credential draft is a
        second chance to mail the partner.
        """
        where = (recorded or str(self._cfg.gmail.account)).lower()
        if where != builder.mailbox.lower():
            raise ConfigError(
                f"refusing to send credential draft {draft_id}: it is in the {where} mailbox, "
                f"but the credential mail now goes out from {builder.mailbox}. Nothing was sent; "
                "send or discard that draft by hand, then record the outcome with "
                "scripts/reconcile_sent.py.",
                stage=Stage.CREDS_SENT.value,
                csp_code=csp,
            )

    def _credentials_port(self, csp: str | None = None) -> GmailPort:
        """The port for the credential mail's mailbox -- or a refusal naming why there is none."""
        if not self._cfg.separate_credentials_mailbox:
            return self._gmail
        if self._credentials_gmail is None:
            raise ConfigError(
                f"the credential mailbox {self._cfg.email.credentials_sender} is not available: "
                f"{self._credentials_gmail_error or 'no Gmail connection for it was opened'}. "
                "Nothing was created or sent.",
                csp_code=csp,
            )
        return self._credentials_gmail

    def _unsent_draft(
        self, draft_id: str, csp: str, *, kind: str, port: GmailPort
    ) -> dict[str, Any] | None:
        """The draft we recorded if it is still sitting there waiting, else ``None``.

        **A null message id is not the same as "not sent yet", and reading it as one is how a
        partner receives their credentials twice.**  For most of this service's life
        ``ALLOW_EMAIL_SEND`` was off, so a completed run left two unsent drafts and a human pressed
        Send in Gmail -- which records nothing in this store.  Ten CSP codes were in exactly that
        shape when direct send was turned on.  ``COMPLETED`` early-returns protect them on the
        normal path, but a resume walks a row back to ``KEY_HARVESTED`` and arrives here with a
        draft id, no message id, and a mail the partner already has.

        Gmail can answer it, because ``drafts.send`` **consumes** the draft: an id that no longer
        resolves is a mail that went out.  A trashed draft answers it too, in the other direction --
        somebody threw the mail away deliberately, and re-sending would overrule that.  Both mean
        *do not send*, which is why one ``None`` covers them.

        Any other Gmail failure propagates rather than being read as either answer.  A 503 read as
        "still waiting" would send a duplicate; one read as "gone" would silently retire
        a mail nobody ever received.  Letting it raise fails the request, and the next run retries.
        """
        draft = port.get_draft(draft_id)
        if draft is None:
            log.warning(
                "the draft is gone from the mailbox -- it was sent outside this pipeline, so "
                "nothing will be sent for it now",
                extra={
                    "event": "draft_already_gone",
                    "kind": kind,
                    "draft_id": draft_id,
                    "csp_code": csp,
                    "reason": "not_found",
                },
            )
            return None
        # A trashed draft still resolves by id, so "the fetch succeeded" is not evidence the draft
        # is healthy -- the 22930001 recovery is where that was learnt.
        labels = draft.get("message", {}).get("labelIds") or []
        if "TRASH" in labels:
            log.warning(
                "the draft is in Trash -- somebody discarded it, so nothing will be sent for it",
                extra={
                    "event": "draft_already_gone",
                    "kind": kind,
                    "draft_id": draft_id,
                    "csp_code": csp,
                    "reason": "trashed",
                },
            )
            return None
        return draft

    def _completion_note(self, builder: DraftBuilder) -> str:
        return "both mails sent" if builder.sending else "both drafts created"

    def _rank_of(self, csp: str) -> int:
        """Where this request currently sits on the happy path."""
        row = self._store.get(csp)
        return rank(row.stage) if row is not None else -1

    def _resume_from_failed(self, csp: str) -> Any:
        """Move a FAILED or BLOCKED row back to the furthest stage it actually reached.

        Without this a re-run of a failed request matched none of the stage gates, so it skipped
        Accept, the whitelist and the credential draft -- then tried FAILED -> COMPLETED and was
        refused by the transition table. The history in ``transitions`` is what survives a failure.

        BLOCKED reads the same way: ``last_successful_stage`` ranks off-path stages at ``-1``, so a
        ``... -> BLOCKED`` entry is skipped and the furthest *happy-path* stage is what comes back.
        """
        before = self._store.get(csp)
        target = last_successful_stage(self._store.transitions(csp))
        if target is Stage.ACCOUNT_CREATED:
            # The account exists, so resuming is a reuse; ACCOUNT_CREATED is deliberately not a
            # legal target from FAILED.
            target = Stage.ACCOUNT_REUSED
        if target in (Stage.COMPLETED, Stage.CREDS_SENT):
            # The request had reached the mail stage and something later knocked it into FAILED.
            # Neither COMPLETED nor CREDS_SENT is reachable from FAILED -- CREDS_SENT deliberately
            # so, because a FAILED row walking back onto the send stage could re-send a mail that
            # already went out. Re-enter at KEY_HARVESTED instead: re-reading the User Key from
            # 3scale is read-only and idempotent, and from there the recorded draft and message
            # ids decide what is left to do. A mail with a message id is not sent again.
            target = Stage.KEY_HARVESTED
        if target is Stage.NEW:
            target = Stage.PARSED
        log.info(
            "resuming a failed request",
            extra={"event": "resume", "resuming_at": target.value},
        )
        blocked = before is not None and before.stage is Stage.BLOCKED
        note = "resumed after a gate block" if blocked else "resumed after failure"
        return self._store.advance(csp, target, note=note)

    def _partner_email(self, request: ApprovalRequest) -> str:
        """Who the partner IS -- the address for both the 3scale account and the credential mail.

        Normally the "Mail ID for Credential" parsed from the approval mail.
        ``CREDENTIAL_EMAIL_OVERRIDES`` replaces it for one named CSP code, which is a different
        claim from ``CREDENTIAL_RECIPIENT_OVERRIDE`` below and deliberately reaches further: that
        one says "post this draft somewhere else while testing", so it must never touch the
        account (see ``test_the_override_never_reaches_account_creation`` -- an account was once
        created with a tester's address by hand and had to be fixed in the portal). This one says
        the approval mail names the WRONG PARTNER, so the account is exactly what needs correcting.

        CSP 52450001 is why it exists: its approval mail gave ``rakesh@brightpath.in``, already the
        administrator of BRIGHTPATH ADVISORY SERVICES (24480001). 3scale requires the address to be
        unique per tenant, so the account could not be created at all -- and had it been, that
        partner would have received another partner's production credentials.
        """
        replacement = self._cfg.email.credential_email_overrides.get(request.csp_code)
        if replacement is None:
            return str(request.credential_email)
        log.warning(
            "partner address REPLACED by CREDENTIAL_EMAIL_OVERRIDES -- this sets the 3scale "
            "account administrator AND the credential mail's To",
            extra={
                "event": "credential_email_overridden",
                "csp_code": request.csp_code,
                "parsed": str(request.credential_email),
                "used": str(replacement),
            },
        )
        return str(replacement)

    def _recipient_for(self, request: ApprovalRequest) -> str:
        """The credential draft's To address.

        WARNING level when overridden, not INFO: silently redirecting a partner's credentials is
        exactly the kind of thing that must be impossible to miss in a log.
        """
        override = self._cfg.email.recipient_override
        if override is None:
            return self._partner_email(request)
        log.warning(
            "credential recipient OVERRIDDEN -- the partner will not receive this draft",
            extra={
                "event": "recipient_overridden",
                "parsed": str(request.credential_email),
                "sent_to": str(override),
            },
        )
        return str(override)

    # -- dry run -------------------------------------------------------------------------------

    def _build_plan(
        self, request: ApprovalRequest, message: IncomingMessage, identity: DerivedIdentity
    ) -> DryRunPlan:
        """Render everything a real run would, with credentials masked.

        The User Key is a placeholder rather than a masked real value: harvesting it would mean
        driving the portal, and a dry run must not.
        """
        bundle = CredentialBundle(
            user_key=DRY_RUN_USER_KEY_PLACEHOLDER,  # type: ignore[arg-type]
            initiator_id=identity.initiator_id,
            authenticator_key=str(identity.authenticator_key),  # type: ignore[arg-type]
        )
        text, _html = render_credentials(bundle, self._cfg.email, csp_code=request.csp_code)
        reply_plan = build_reply_plan(message, self._cfg.gmail.account)

        existing = self._store.get(request.csp_code)
        action = (
            f"would reuse (state already at {existing.stage.value})"
            if existing is not None and existing.stage not in {Stage.NEW, Stage.PARSED}
            else "would search the listing, then create only if absent"
        )

        return DryRunPlan(
            csp_code=request.csp_code,
            username=identity.username,
            org_name=identity.org_name,
            account_org_name=account_org_name(identity.org_name, request.csp_code),
            initiator_id_masked=_mask(identity.initiator_id),
            authenticator_masked=_mask(str(identity.authenticator_key)),
            credential_email=self._recipient_for(request),
            credentials_subject=self._cfg.email.credentials_subject,
            indian_ips=tuple(str(ip) for ip in request.indian_ips),
            reply_to=reply_plan.to,
            reply_cc=reply_plan.cc,
            reply_subject=reply_plan.subject,
            account_action=action,
            # The placeholder is deliberately NOT masked: it is not a credential, and leaving it
            # legible is what tells the reader the key would be harvested rather than invented.
            credentials_preview=tuple(
                _mask_body(text, (identity.initiator_id, str(identity.authenticator_key)))
            ),
            reply_preview=tuple(render_reply().rstrip("\n").split("\n")),
            credentials_from=str(self._cfg.email.credentials_sender),
            reply_from=str(self._cfg.gmail.account),
        )


@contextmanager
def db_factory(cfg: Config) -> Iterator[MysqlClient]:
    """The production ``DbFactory``: open the double-hop tunnel and yield a client."""
    from .db.transport import open_executor

    with open_executor(cfg) as executor:
        yield MysqlClient(executor, read_only=cfg.mysql.read_only)


def _mask(value: str) -> str:
    """Show enough to recognise a value, never enough to use it."""
    if not value:
        return "(empty)"
    if len(value) <= 4:
        return "*" * len(value)
    return f"{'*' * (len(value) - 4)}{value[-4:]}"


def _mask_body(text: str, values: tuple[str, ...]) -> list[str]:
    """Mask every occurrence of each value, wherever it appears in the body.

    Masking by *value* rather than by labelled line, because a credential appears more than once:
    the Initiator ID is in the credentials block AND inside the example URL
    (``mobile_number:<id>/balance``).  A line-based masker leaves the second one exposed, which is
    exactly the leak this preview exists to avoid.

    Longest first, so a value containing another cannot be left partly visible.
    """
    for value in sorted((v for v in values if v), key=len, reverse=True):
        text = text.replace(value, _mask(value))
    return text.rstrip("\n").split("\n")
