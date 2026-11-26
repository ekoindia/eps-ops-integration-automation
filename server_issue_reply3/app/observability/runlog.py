"""The operator's log: one readable block per ticket, saying what happened and why.

Separate from ``pipeline.log``, which is a JSON event stream meant for machines
and for reconstructing a specific incident. This one answers the question an
operator actually asks each morning -- *twenty mails came in, three got replies,
why not the other seventeen?* -- and it must answer it without a Gmail lookup,
a grep, or a codebook. Since sending became direct it answers a second, sharper
question: *which partners did this thing actually mail, and on whose
authority?* Every block carries the send decision and the idempotency
fingerprint for exactly that.

**Every unsent thread states its reason in words.** The outcome code is
there too, because a code is what you grep and alert on, but a log whose reasons
are all `refused_environment_unknown` needs a second document to read, and a log
that needs a second document is one nobody reads. Both, every time.

**Rotation is not optional for a cron job.** This runs every fifteen minutes
forever; an unrotated file is a disk-full incident with a date on it. Size-based
rather than time-based, because the thing that fills a log here is one bad
morning, not the passage of time.

**Secrets go through the same redactor as everything else.** A subject line is
partner-written text and a detail string is assembled from rule output, so
neither is trusted to be clean.

What is deliberately *not* here:

* **no reply body.** The sent message is in Gmail, under the id this log does
  record. Copying the text here would put our answer to a partner in a file
  that rotates out, and would double the log's size for a thing already stored
  somewhere durable. It matters more since sending became direct, not less: the
  log is now the record of a mail that *went*, and it is read by more people
  and kept longer than the mailbox is searched;
* **no credential values, masked or otherwise.** Not even the hint a reply is
  allowed to print. A log is read by more people, kept longer, and copied into
  more tickets than a reply is;
* **no partner email addresses.** The thread id resolves to the mail in one
  click for anyone who needs the person; the log needs the *decision*.
"""

from __future__ import annotations

import logging
import os
import time
from collections import Counter
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from app.config.masking import redact

logger = logging.getLogger(__name__)

#: Rotate at this size, keeping this many old files. 5 MB x 5 is roughly a
#: fortnight of fifteen-minute runs at observed volume, which is long enough to
#: still have the log when somebody notices a bad reply the following week.
MAX_BYTES = 5 * 1024 * 1024
BACKUP_COUNT = 5

RULE = "─" * 78
HEAVY = "═" * 78

#: Outcome code -> what it means, in words. The log prints both. Kept here
#: rather than in the pipeline because these are operator-facing sentences, and
#: an operator-facing sentence changing must not be able to change a decision.
MEANINGS: dict[str, str] = {
    "sent": "the reply was sent to the partner",
    #: Historical: 62 of 109 rows on the live box, and the largest bucket in the
    #: store. Written before `b0e5cb5` (2026-09-09) made sending direct, so the
    #: pipeline can no longer produce it -- but `/meta` served no sentence for
    #: it at all, which left the majority of a real store's decisions rendering
    #: as "no description recorded for this outcome".
    "drafted": (
        "a reply was written into the mailbox as a draft for a person to send "
        "— the historical behaviour, from before sending became direct"
    ),
    "information_requested": "we could not diagnose this, so we asked the partner for the "
    "details we need — no findings were sent",
    "information_request_not_armed": "an information request was composed and not sent "
    "(SEND_INFORMATION_REQUESTS=0, or sending is not armed)",
    "information_request_failed": "the information request was refused by the provider and "
    "will not be re-attempted",
    "information_request_result_unknown": "the provider neither confirmed nor denied the "
    "information request — a person must check the mailbox",
    "skipped_information_already_requested": "we have already asked this partner for details "
    "on this thread",
    "answered_from_docs": "the thread asked a question rather than reporting a broken call, "
    "and the documentation answered all of it",
    "answered_from_docs_partial": "the documentation answered part of this thread; the rest "
    "was named to the partner as needing a person",
    "answer_not_armed": "a documentation answer was composed and not sent "
    "(SEND_DOC_ANSWERS=0, or sending is not armed)",
    "answer_failed": "the documentation answer was refused by the provider and will not be "
    "re-attempted",
    "answer_result_unknown": "the provider neither confirmed nor denied the documentation "
    "answer — a person must check the mailbox",
    "skipped_question_already_answered": "this question has already been answered on this "
    "thread",
    "skipped_no_documented_answer": "the thread carries no request to diagnose and nothing in "
    "it resolved to a documented fact",
    "withheld_not_armed": "the reply passed every send gate and was not sent, because sending "
    "is not armed on this run — set SEND_REPLIES=1 or pass --send",
    "withheld_no_idempotency_store": "sending needs the idempotency store to prevent a second "
    "delivery, and this run was started without one (--no-state)",
    "withheld_unknown_env": "could not tell staging from production, so the reply would be a "
    "partial answer to a partner who may be live",
    "withheld_partner_unresolved": "the request is on production and we could not establish "
    "whose it is, so the credential half of the reply was never checked",
    "withheld_multiple_partners": "more than one partner record matched, so any credential "
    "comparison would be against the wrong one",
    "withheld_credential_lookup_unavailable": "the partner credential lookup was unreachable, "
    "so the reply rests on checks that never ran",
    "withheld_ambiguous_diagnosis": "the reply corrects a field for which the thread carries "
    "more than one value, so the correction names one of two candidates",
    "withheld_recipient_unresolved": "no address to answer, or no Message-ID to answer it "
    "under — the recipient comes from envelope metadata and this thread has none",
    "withheld_ambiguous_recipient": "the recipient could not be established with confidence — "
    "two addresses, a malformed one, or an address that exists to refuse mail",
    "withheld_ambiguous_thread": "the thread that was read is not the thread that was asked "
    "for, so the reply could land on the wrong conversation",
    "withheld_secret_containment": "the reply would have contained a value that must not leave "
    "this system",
    "withheld_reply_validation": "the generated reply failed validation — internal detail, "
    "debug output or model scaffolding in partner-facing text",
    "withheld_fact_guard": "the model altered a fact on this ticket, so the reply violates the "
    "evidence constraints even though the deterministic text was used",
    "withheld_internal_error": "something failed while producing this reply, so the send was "
    "not authorised over incomplete inputs",
    "withheld_endpoint_unplaced": "the partner's path matches no documented endpoint (or the "
    "reply is about a different endpoint than their URL), so nothing endpoint-specific could "
    "be checked — a person must answer",
    "withheld_nothing_to_correct": "the reply holds no proven fault the partner can fix, only "
    "things not shown or not verifiable — sending it would answer nothing",
    "withheld_repeat_reply": "the reply repeats one we already sent, on this thread or another "
    "— a second copy helps nobody",
    "withheld_no_new_evidence": "we already replied and the partner's latest message has no "
    "new request or response — it is a question or follow-up for a person",
    "withheld_already_sent": "this exact reply to this exact message has already been sent",
    "withheld_send_in_progress": "another run holds the send claim for this reply, or one died "
    "holding it — either way this run must not send",
    "withheld_prior_send_ambiguous": "an earlier attempt could not be confirmed as delivered, "
    "so retrying risks a second copy — a human must check the mailbox",
    "withheld_send_attempts_exhausted": "the provider refused this send more than once; "
    "re-attempting automatically would find the same cause",
    "send_failed": "the provider explicitly refused the send, so nothing was delivered",
    "send_result_unknown": "the provider neither confirmed nor denied delivery — NOT retried, "
    "because the partner may already have it. Check the mailbox",
    "skipped_already_answered": "somebody has already replied to the partner on this thread",
    "closed_answered_by_person": "refused or withheld earlier, and a person has since replied "
    "to the partner, so the thread no longer waits on anyone here",
    "closed_out_of_scope": "refused or withheld earlier, and the thread is not an API "
    "integration ticket (account, billing, onboarding or marketing mail) — it belongs to the "
    "team that owns that, not to this service",
    "composed_not_armed": "Claude composed an answer from the eps MCP and it passed every "
    "check, but sending composed answers is not armed (SEND_COMPOSED_ANSWERS=0, or sending "
    "is not armed) — a dry run",
    "withheld_composed_ungrounded": "Claude composed an answer, but a fact in it could not be "
    "found in the documentation (or Claude judged the issue ours / not an API question), so "
    "it was not sent",
    "withheld_composed_off_topic": "Claude's answer quoted the documentation correctly, but "
    "for a different API than the one the partner wrote about, so it was not sent",
    "skipped_ops_request": "an account or operations request (IP whitelisting, live keys, "
    "activation, statements, account changes) — not in the documentation, so the partner gets "
    "no reply and staff are told",
    "skipped_not_actionable": "not an integration ticket — no request details and nothing "
    "identifying the Eko API",
    "skipped_approval_mail": (
        "an onboarding approval mail -- Phase 1 (server_creds_share) shares the "
        "credentials for it, so it is not diagnosed and nobody is notified about it"
    ),
    "skipped_internal_notice": (
        "one of our own staff notices, or a colleague replying to one -- never a "
        "partner ticket, so it is not diagnosed and nobody is notified about it"
    ),
    "skipped_duplicate": "an identical diagnosis was already handled on this thread",
    "skipped_no_request_evidence": "the thread names the Eko API but carries nothing to "
    "diagnose — neither a request nor a response",
    "refused_environment_unknown": "could not tell staging from production, and nothing in the "
    "request is provably wrong independently of it",
    # Reachable whenever the detected environment and the loaded profile
    # disagree -- `ENGINE.ENVIRONMENT_SCOPE`. The code long predates this entry;
    # without it the operator log printed "no description recorded for this
    # outcome" for a live refusal path, and the runlog test only asserted the
    # three codes that happened to be here.
    "refused_production": "the request is against a different environment than the profile it was "
    "checked with — a human must judge it",
    "refused_credentials_not_issued": "the partner states we never issued them production "
    "credentials, so every credential finding is a correction they cannot make — the fix is "
    "ours, not theirs",
    "refused_our_end": "the problem or the fix is on our side — replying would promise work "
    "nobody has done",
    "refused_secret_containment": "the reply would have contained a value that must not leave "
    "this system",
    "refused_foreign_credential": "more than one partner's developer key is in this thread, so "
    "answering it automatically could confirm or disclose a key that is not theirs",
    "refused_multiple_calls": "the thread describes several different API calls and a diagnosis "
    "covers one, so answering it would correct a request nobody asked about",
    "refused_unexplained_response": "the request checks out and no rule explains the response "
    "they reported, so the only reply available would say nothing about their actual problem",
    "failed": "the run could not complete this thread — see the detail",
}


def meaning(outcome: str) -> str:
    return MEANINGS.get(outcome, "no description recorded for this outcome")


@dataclass
class RunLog:
    """Append-only, rotating, one file. Never raises at a call site.

    A logging failure must not be able to fail a run: the replies are the work,
    and losing the record of them is worse than losing nothing but is not worth
    losing the replies over. Every write is guarded and reports itself once.
    """

    path: Path
    run_id: str
    _lines: list[str] = field(default_factory=list)
    _started: float = field(default_factory=time.monotonic)
    _index: int = 0

    @classmethod
    def open(cls, path: Path | str, run_id: str | None = None) -> RunLog:
        return cls(Path(path), run_id or _run_id())

    # -- sections ----------------------------------------------------------
    def header(self, **context: Any) -> None:
        self._lines.append("")
        self._lines.append(HEAVY)
        self._lines.append(f"RUN {_stamp()}  id={self.run_id}  pid={os.getpid()}")
        width = max((len(k) for k in context), default=0)
        for key, value in context.items():
            self._lines.append(f"  {key:<{width}}  {redact(str(value))}")
        self._lines.append(RULE)

    def thread(self, outcome: Any, *, total: int, elapsed: float) -> None:
        """One block per ticket. The `why` line is the point of the whole file."""
        self._index += 1
        code = outcome.outcome
        label = (
            code.upper()
            .replace("SKIPPED_", "SKIPPED ")
            .replace("REFUSED_", "REFUSED ")
            .replace("WITHHELD_", "WITHHELD ")
        )
        self._lines.append(
            f"[{self._index}/{total}] {outcome.thread_id}  {elapsed:5.2f}s  {label}"
        )
        self._field("subject", outcome.subject)
        if outcome.environment:
            partner = f"   partner={outcome.partner}" if outcome.partner else ""
            self._field("context", f"{outcome.environment}{partner}")

        self._field("why", meaning(code))
        if outcome.detail:
            self._field("detail", outcome.detail)

        diagnosis = outcome.diagnosis
        if diagnosis is not None:
            rules = sorted({i.rule_id for i in diagnosis.issues})
            self._field("issues", f"{len(diagnosis.issues)}  " + (", ".join(rules) or "none"))
            # The checks that *passed* are the other half of the record: without
            # them "no credential issue" cannot be told from "nobody looked".
            passed = [c.label for c in diagnosis.checks_passing()]
            if passed:
                self._field("verified", ", ".join(sorted(passed)))
            # Our own call to the API, when testing is armed: which endpoint,
            # its billing class, whether we called it and why -- and, when we
            # did, what came back and whether the reply uses it.
            self._field("probe", probe_line(getattr(diagnosis, "probe", None)))
        # The send audit, on every block including the ones that did not send.
        #
        # `getattr`, not attribute access: this method's parameter is `Any` on
        # purpose and a logging failure must never fail a run, which is the
        # rule the whole module is written to. An outcome shape without these
        # fields loses the audit lines and keeps the block.
        decision = getattr(outcome, "send_decision", "")
        if decision:
            # Printed even when it agrees with the outcome. `SEND_ALLOWED`
            # beside `WITHHELD NOT ARMED` is the single most useful line in a
            # dry run: it says this mail would have gone.
            self._field("decision", decision)
        reason = getattr(outcome, "send_reason", "")
        if reason and reason != getattr(outcome, "detail", ""):
            self._field("because", reason)
        key = getattr(outcome, "idempotency_key", "")
        if key:
            # Twelve characters, not thirty-two: it is grepped out of this log
            # and typed into a query, and the full hash is in `pipeline.log`.
            self._field("fingerprint", key[:12])
        if outcome.draft_id:
            # The provider's id for the message that went out -- the only proof
            # of delivery there is. Named `sent` now; the field on the outcome
            # keeps its old name so the state store needs no migration.
            self._field("sent", outcome.draft_id)
        for note in outcome.degradations:
            self._field("degraded", note)
        self._lines.append("")

    def footer(self, outcomes: list[Any], *, exit_code: int) -> None:
        counts = Counter(o.outcome for o in outcomes)
        elapsed = time.monotonic() - self._started
        self._lines.append(RULE)
        self._lines.append(
            f"SUMMARY id={self.run_id}  {len(outcomes)} thread(s) in {elapsed:.1f}s  "
            f"exit={exit_code}"
        )
        width = max((len(c) for c in counts), default=0)
        for code, count in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0])):
            self._lines.append(f"  {code:<{width}}  {count:>3}   {meaning(code)}")

        degraded = Counter(n for o in outcomes for n in o.degradations)
        if degraded:
            self._lines.append(f"  degradations   {sum(degraded.values()):>3}")
            for note, count in degraded.most_common():
                suffix = f"  (x{count})" if count > 1 else ""
                self._lines.append(f"      - {redact(note)}{suffix}")
        self._lines.append(HEAVY)

    def waiting_on_a_human(self, records: list[Any]) -> None:
        """Threads that got no reply and that no later run will revisit.

        Printed in the run block rather than left to `--health`, because the
        hourly cron does not run `--health`: a backlog reported only there is
        reported to nobody. Takes already-read rows so this module keeps
        importing no storage -- observability renders, it does not query.

        Nothing is printed when the list is empty, so a healthy run stays as
        short as it was.
        """
        if not records:
            return
        self._lines.append(
            f"  waiting on a human  {len(records):>3}   "
            "thread(s) the partner got no reply on; no later run will revisit them"
        )
        counts = Counter(r.outcome for r in records)
        for outcome, count in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0])):
            self._lines.append(f"      - {outcome:<38} {count:>3}")
        oldest = min(records, key=lambda r: r.processed_at)
        self._lines.append(
            f"      oldest {oldest.processed_at[:16]}  {oldest.thread_id} ({oldest.outcome})"
        )

    def aborted(self, reason: str, *, exit_code: int) -> None:
        """A run that never reached its threads still leaves a record.

        The failure mode this exists for is silence: a misconfigured or locked
        run that writes nothing is indistinguishable from a quiet mailbox, and
        that is how a broken cron goes unnoticed for a week.
        """
        elapsed = time.monotonic() - self._started
        self._lines.append(RULE)
        self._lines.append(
            f"ABORTED id={self.run_id}  after {elapsed:.1f}s  exit={exit_code}"
        )
        self._lines.append(f"  reason  {redact(reason)}")
        self._lines.append(HEAVY)

    # -- writing -----------------------------------------------------------
    def flush(self) -> None:
        """Write the whole run at once, after rotating if needed.

        Buffered rather than streamed on purpose: one run's block stays
        contiguous even when two runs overlap, which a line-at-a-time writer
        cannot promise and which makes an interleaved log unreadable exactly
        when you most need it.
        """
        if not self._lines:
            return
        text = "\n".join(self._lines) + "\n"
        self._lines = []
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self._rotate(len(text.encode("utf-8")))
            with self.path.open("a", encoding="utf-8") as handle:
                handle.write(text)
        except OSError as exc:
            logger.warning("could not write the run log at %s: %s", self.path, exc)

    def _rotate(self, incoming: int) -> None:
        if not self.path.exists() or self.path.stat().st_size + incoming <= MAX_BYTES:
            return
        oldest = self.path.with_suffix(self.path.suffix + f".{BACKUP_COUNT}")
        if oldest.exists():
            oldest.unlink()
        for number in range(BACKUP_COUNT - 1, 0, -1):
            source = self.path.with_suffix(self.path.suffix + f".{number}")
            if source.exists():
                source.rename(self.path.with_suffix(self.path.suffix + f".{number + 1}"))
        self.path.rename(self.path.with_suffix(self.path.suffix + ".1"))

    # -- internals ---------------------------------------------------------
    def _field(self, name: str, value: str) -> None:
        if not value:
            return
        self._lines.append(f"   {name:<9} {redact(str(value))}")


def probe_line(finding: Any) -> str:
    """``get-ifsc-details · FREE · staging · called · HTTP 200 · SUCCESS · in reply``."""
    if finding is None:
        return ""
    parts = [finding.slug or "unplaced endpoint", finding.billing, finding.environment]
    if finding.executed:
        parts.append("reused" if finding.decision == "REUSED" else "called")
        if finding.http_status is not None:
            parts.append(f"HTTP {finding.http_status}")
        parts.append(str(finding.verdict))
        parts.append("in reply" if finding.shows_response else "not used")
    else:
        parts.append(f"not called ({finding.decision})")
    return " · ".join(parts)


def _stamp() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _run_id() -> str:
    """Short, sortable, and unique enough to correlate two overlapping runs.

    Not a uuid: an operator reads this out of a log and types it into a grep,
    and six characters is the difference between doing that and not bothering.
    """
    return f"{int(time.time()) % 0xFFFFFF:06x}"
