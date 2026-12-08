"""End to end: threads in, replies out.

Since 2026-09-09 the pipeline **sends**. The owner reversed the draft-only
architecture, so a reply every deterministic gate approves is delivered to the
partner directly rather than left for a person to read and press send on.

That reader was doing real work, and the shape of this module is what replaces
them. The send is not a line at the end of drafting; it is its own sequence,
and each step exists because it was the reader's job:

    diagnose                 -- unchanged, deterministic, the authority
    build the reply          -- unchanged, template or guarded rewrite
    resolve the recipient    -- and the reply-all copies, from envelope metadata only
    validate the reply       -- deterministic, refuses; never redacts
    authorise the send       -- `sendgate.should_send`, one decision, auditable
    claim idempotently       -- committed BEFORE the provider call
    send                     -- the one outbound call in the system
    persist the result       -- the provider's own word, never an inference

**Nothing in this module may send without passing `should_send`, and
`tests/unit/test_send_boundary.py` reads this file's AST to make sure of it.**

Every stage still degrades rather than aborting, and every degradation is
recorded on the result. The governing rule is unchanged and now matters more:
partial evidence produces a partial diagnosis, never a wrong one -- and a
partial diagnosis is not sent.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from typing import Any

from app.apidocs.registry import EndpointRegistry
from app.attachments.detect import IMAGE_KINDS
from app.attachments.extract import extract
from app.config.environments import EnvironmentProfile
from app.config.settings import Settings
from app.curlgen.builder import CurlPair
from app.curlgen.reference import build_reference_curl
from app.diagnosis.advisories import AdvisoryRegistry
from app.diagnosis.context import DiagnosisContext, build_context
from app.diagnosis.engine import diagnose
from app.diagnosis.models import DiagnosisResult
from app.domain.enums import DetectedEnvironment
from app.domain.errors import ProviderError
from app.domain.models import (
    Attachment,
    Message,
    NormalizedRequest,
    NormalizedResponse,
    Thread,
)
from app.drafting.answer import build_answer
from app.drafting.composer import ComposeBudget, Composition, Library, compose
from app.drafting.drafter import (
    Draft,
    build_draft,
    build_multi_draft,
    never_disclose,
    never_disclose_for,
)
from app.drafting.holding import HoldingReply, build_holding_reply
from app.drafting.information import (
    Trigger,
    build_information_request,
    trigger_for,
)
from app.drafting.key_fixed import build_key_fixed_reply
from app.drafting.outbound import validate as validate_outbound
from app.emailing.base import AmbiguousSend, ChainUnavailable, EmailProvider
from app.emailing.mime import address_of
from app.evidence import credential_statement
from app.evidence.normalizer import normalize_calls, normalize_messages
from app.evidence.repair import known_api_names
from app.execution.policy import ExecutionPolicy
from app.execution.runner import ProbeBudget, run_probe
from app.execution.transport import ProbeTransport
from app.llm.base import LLMProvider
from app.llm.compose_runner import ComposeRunner
from app.observability.logging import event
from app.observability.runlog import meaning
from app.ocr.base import OCRProvider
from app.ocr.budget import OcrBudget
from app.ocr.cache import OcrCache
from app.ocr.pipeline import transcribe
from app.partners.developer_key_sync import DeveloperKeySync, KeySync
from app.partners.developer_keys import ThreescaleEdges
from app.partners.models import ResolutionOutcome
from app.partners.provisioning_store import ProvisioningStore
from app.partners.repository import NullPartnerRepository, PartnerCredentialRepository
from app.pipeline import (
    ask_relevance,
    escalation,
    issue_category,
    ops_topic,
    our_end,
    pan_verification,
    question,
)
from app.pipeline.answered import check as answered_check
from app.pipeline.contact import contact_of
from app.pipeline.environment import context_for
from app.pipeline.recipient import RecipientDecision, is_unreplyable
from app.pipeline.recipient import for_thread as recipient_for_thread
from app.pipeline.relay import mark_relays
from app.pipeline.relevance import Relevance, assess, diagnosable_evidence
from app.pipeline.sendgate import (
    SendAuthorisation,
    SendDecision,
    should_send,
    should_send_composed,
    should_send_key_fixed,
)
from app.storage.state import (
    CLOSED_ANSWERED_BY_PERSON,
    CLOSED_OUT_OF_SCOPE,
    CLOSED_OUTCOMES,
    ProcessedRecord,
    SendState,
    StateStore,
    idempotency_key,
)

logger = logging.getLogger(__name__)

#: The Gmail search term for "a message arrived recently". Two days, so a run
#: that failed or a box that was down overnight still catches up.
RECENT_WINDOW = "newer_than:2d"

#: India Standard Time, for the daily digest's "which day is it?". A fixed
#: offset rather than `zoneinfo`: IST has no daylight saving, and the rack's
#: Python may lack the tz database.
IST = timedelta(hours=5, minutes=30)


@dataclass(frozen=True, slots=True)
class ThreadOutcome:
    thread_id: str
    #: `sent` | `skipped_*` | `refused_*` | `withheld_*` | `send_failed`
    #: | `send_result_unknown` | `failed`
    outcome: str
    diagnosis: DiagnosisResult | None = None
    draft: Draft | None = None
    #: The provider's id for the message that was sent. Keeps its old name so
    #: the operator log and the state store need no rename; it is the *sent*
    #: message now, and unlike a draft id its presence is proof of delivery.
    draft_id: str | None = None
    detail: str = ""
    degradations: tuple[str, ...] = field(default_factory=tuple)
    #: Carried for the operator log, not used by any decision. A run log listing
    #: bare thread ids is unreadable -- answering "which ticket was that?" then
    #: needs a Gmail lookup per line, which is how a log stops being read.
    subject: str = ""
    environment: str = ""
    partner: str = ""
    # -- the send audit record --------------------------------------------
    #: What the gate decided, whatever the outcome. On an unarmed run this is
    #: `SEND_ALLOWED` beside an outcome of `withheld_not_armed`, which is the
    #: whole value of a dry run: it says which mails *would* have gone.
    send_decision: str = ""
    #: The gate's own words for that decision.
    send_reason: str = ""
    #: The durable key this reply was claimed under, so "was this exact partner
    #: message already processed?" is answerable from the log alone.
    idempotency_key: str = ""
    #: The provider's id for the message being answered, for the same question.
    source_message_id: str = ""

    @property
    def sent(self) -> bool:
        """Delivered, on the provider's own word. Never inferred from the code."""
        return self.outcome == "sent" and bool(self.draft_id)


@dataclass(frozen=True, slots=True)
class Orchestrator:
    provider: EmailProvider
    registry: EndpointRegistry
    profile: EnvironmentProfile
    advisories: AdvisoryRegistry = field(default_factory=AdvisoryRegistry.empty)
    #: Deliberate override of "never reply when the issue is ours".
    allow_our_end_replies: bool = False
    #: Whether an authorised reply is actually delivered. **False by default.**
    #:
    #: With it off every gate still runs and `send_decision` still records what
    #: the gate said, so a whole run's send decisions can be read before one
    #: mail exists. It is a field on the orchestrator rather than a lookup
    #: inside the send path so that a test constructing an `Orchestrator`
    #: directly -- which most of the suite does -- cannot accidentally arm it.
    send_replies: bool = False
    #: Whether a thread we could not diagnose gets an ask instead of silence.
    #: Read together with `send_replies`, never instead of it -- see
    #: `Settings.send_information_requests`. Both must be on before one goes.
    send_information_requests: bool = False
    #: Whether a thread carrying a *question* gets an answer built from the
    #: documentation. A third gate, read together with `send_replies` and never
    #: instead of it -- see `Settings.send_doc_answers`.
    send_doc_answers: bool = False
    state: StateStore | None = None
    ocr: OCRProvider | None = None
    ocr_cache: OcrCache | None = None
    llm: LLMProvider | None = None
    format_profile: dict[str, Any] = field(default_factory=dict)
    max_attachment_bytes: int = 10 * 1024 * 1024
    #: Needed to build a production profile per partner. Absent means production
    #: tickets keep the pre-production behaviour: they are refused, not guessed at.
    settings: Settings | None = None
    partners: PartnerCredentialRepository = field(default_factory=NullPartnerRepository)
    provisioning: ProvisioningStore | None = None
    developer_keys: ThreescaleEdges | None = None
    #: Cap on live OCR calls per run. Cache hits do not count. Protects a shared
    #: token-per-minute quota from a single thread full of screenshots.
    ocr_budget: OcrBudget = field(default_factory=OcrBudget)
    #: Calling the API ourselves -- see `app.execution`. **Off by default**, and
    #: off means `run_probe` returns ``None`` and nothing about a reply changes.
    #: What may be called is the policy's and the gate's to say, never this.
    execute_free_apis: bool = False
    #: Production calls too. Read together with `execute_free_apis`, in the gate.
    execute_free_apis_production: bool = False
    execution_policy: ExecutionPolicy = field(default_factory=ExecutionPolicy.empty)
    probe_transport: ProbeTransport | None = None
    probe_budget: ProbeBudget = field(default_factory=ProbeBudget)
    #: How many threads with a message in the last `RECENT_WINDOW` are read on
    #: top of the newest `limit`. Gmail lists by when a thread *started*, so a
    #: partner writing again on a thread that began last week fell outside the
    #: newest 40 and was never read -- 14 of 35 recently active threads on
    #: 2026-10-01. Zero turns it off, and is the default so a test building an
    #: `Orchestrator` by hand sees exactly the listing it set up.
    recent_threads_cap: int = 0
    #: Whether a staff notice goes out for a partner who got no reply. Read
    #: together with `send_replies`, never instead of it -- see
    #: `Settings.send_escalations`. **False by default.**
    send_escalations: bool = False
    #: The first is To, the rest Cc. The provider refuses anything else.
    escalation_recipients: tuple[str, ...] = ()
    #: The IST hour from which the day's digest may go.
    escalation_digest_hour: int = 19
    #: Who sends Phase 1's onboarding approvals. Only sorts the inbox ledger
    #: the dashboard counts; nothing here acts on those mails.
    approval_sender: str = "onboarding.teamsupport@eko.co.in"
    #: The shared mailbox itself. A message it sent did not "come in", so the
    #: per-email count leaves it out. Empty means count every non-draft message.
    mailbox_address: str = ""
    #: The holding reply (2026-10-07). See `holding_replies`.
    send_holding_replies: bool = False
    holding_after_hours: int = 24
    holding_max_age_hours: int = 72
    #: The PAN-verification ask (2026-12-07). See `_ask_about_pan_verification`.
    #: Read together with `send_replies`; independent of
    #: `send_information_requests`. **False by default.**
    send_pan_verification_asks: bool = False
    #: Every thread this run read, enriched, by id -- so `escalate` can word a
    #: notice from the thread that was decided without reading Gmail again.
    #: Mutable state on a frozen dataclass, the way `ocr_budget` is: the
    #: object is fixed, what it has seen this run is not.
    _seen: dict[str, Thread] = field(default_factory=dict, repr=False, compare=False)
    #: Threads this run answered as API tickets although their subject named an
    #: account topic (`OpsRequest.also_api_failure`). `escalate` still tells
    #: staff about that account half, which no reply of ours can do.
    _ops_also: dict[str, ops_topic.OpsRequest] = field(
        default_factory=dict, repr=False, compare=False
    )
    #: The composer: Claude reading the partner's mail and answering from the
    #: eps MCP (owner, 2026-10-06). ``None`` means off -- which is the default
    #: and what every test building an `Orchestrator` by hand gets.
    composer: ComposeRunner | None = None
    compose_library: Library | None = None
    #: Read together with `send_replies`, never instead of it.
    send_composed_answers: bool = False
    compose_budget: ComposeBudget = field(default_factory=ComposeBudget)
    #: The production-401 Developer Key sync (owner, 2026-10-07) -- see
    #: `_sync_developer_key`. ``None`` means off, the default.
    developer_key_sync: DeveloperKeySync | None = None
    #: `DEVELOPER_KEY_SYNC=write`. Even then a key is written only on a run
    #: that may send (`send_replies`) and has a store, so a fix is never made
    #: without the partner being told to retry.
    developer_key_sync_write: bool = False

    # -- batch -------------------------------------------------------------
    def run(self, query: str, limit: int) -> list[ThreadOutcome]:
        thread_ids = self.start_run(query, limit)

        event(logger, "run.start", provider=self.provider.name, threads=len(thread_ids))
        outcomes = [self._process_isolated(thread_id) for thread_id in thread_ids]
        event(
            logger,
            "run.finish",
            sent=sum(1 for o in outcomes if o.sent),
            # Counted from the gate rather than from the outcome, so an unarmed
            # run reports what it would have delivered instead of a flat zero.
            authorised=sum(
                1 for o in outcomes if o.send_decision == str(SendDecision.SEND_ALLOWED)
            ),
            not_sent=sum(1 for o in outcomes if not o.sent),
        )
        return outcomes

    # -- the holding reply ------------------------------------------------
    def holding_replies(self, now: datetime | None = None) -> list[str]:
        """Tell partners we have their email when nobody answered in a day.

        Owner request, 2026-10-07: a partner whose latest email has had no
        answer -- from this bot or from a person -- for `holding_after_hours`
        gets one short acknowledgement, instead of silence. Only emails younger
        than `holding_max_age_hours`, so the old backlog is not told "soon"
        weeks late, and **one per thread, ever**.

        Candidates come from the store, but the store cannot see a colleague
        replying in Gmail, so every candidate is re-read before anything is
        written. Returns one line per thread acted on (or, unarmed, that would
        have been), for the operator's stdout. Never raises.
        """
        if self.state is None:
            return []
        now = now or datetime.now(UTC)
        oldest = now - timedelta(hours=self.holding_max_age_hours)
        newest = now - timedelta(hours=self.holding_after_hours)
        try:
            candidates = self.state.holding_candidates(
                received_after=oldest.isoformat(), received_before=newest.isoformat()
            )
        except Exception:
            # A courtesy mail must never fail a run.
            logger.exception("could not list holding-reply candidates")
            return []
        lines: list[str] = []
        for thread_id in candidates:
            try:
                line = self._holding_reply_for(thread_id, oldest, newest)
            except Exception:
                # One thread's failure costs one thread.
                logger.exception("holding reply failed for %s", thread_id)
                continue
            if line:
                lines.append(line)
        return lines

    def _holding_reply_for(
        self, thread_id: str, oldest: datetime, newest: datetime
    ) -> str | None:
        """Decide one thread from a fresh read; send only through `_send_holding_reply`."""
        try:
            thread = self.provider.get_thread(thread_id)
        except (ProviderError, FileNotFoundError, OSError) as exc:
            logger.warning("could not read %s for a holding reply: %s", thread_id, exc)
            return None
        if escalation.is_internal_notice(thread) or self._from_approval_sender(thread):
            return None
        latest = _latest_partner_message(thread)
        if latest is None or is_unreplyable(address_of(latest.sender)):
            return None
        received = datetime.fromisoformat(_utc_iso(latest.timestamp))
        # Re-checked on the live thread: a newer partner email moves the clock,
        # and an older one means the store's view was stale.
        if not oldest <= received < newest:
            return None
        if _answered_after(thread, latest):
            return None

        reply = build_holding_reply(thread.subject)
        validation = validate_outbound(reply.body, never_disclose=never_disclose_for(self.profile))
        if not validation.ok:
            logger.error("holding reply for %s failed validation: %s", thread_id, validation.summary)
            return None
        recipient = recipient_for_thread(thread, thread_id)
        if not recipient.resolved:
            return None

        armed = self.send_replies and self.send_holding_replies
        event(
            logger,
            "thread.holding_reply",
            thread_id=thread_id,
            armed=armed,
            waited_hours=round((datetime.now(UTC) - received).total_seconds() / 3600, 1),
        )
        if not armed:
            # Composed, checked and not delivered -- and deliberately not
            # claimed, or the switch going on would find the thread used up.
            return f"would send holding reply  {thread_id}"
        return self._send_holding_reply(thread_id, latest.message_id, reply, recipient)

    def _send_holding_reply(
        self,
        thread_id: str,
        message_id: str,
        reply: HoldingReply,
        recipient: RecipientDecision,
    ) -> str | None:
        """The fourth `send_reply` call site. Its text is a constant (`holding.py`).

        Re-checks the arming itself, claims the thread before the provider call,
        and is addressed only from the recipient decision -- each pinned on the
        AST by `test_send_boundary.py`.
        """
        if not (self.send_replies and self.send_holding_replies):
            return None
        if self.state is None:
            return None
        claim = self.state.claim_holding_reply(thread_id, message_id=message_id)
        if not claim.granted:
            return None
        try:
            receipt = self.provider.send_reply(
                thread_id,
                reply.subject,
                reply.body,
                to=recipient.address,
                cc=recipient.cc,
                in_reply_to=recipient.in_reply_to,
            )
        except AmbiguousSend as exc:
            self.state.record_holding(thread_id, SendState.AMBIGUOUS, detail=exc.detail)
            return f"holding reply UNCONFIRMED  {thread_id}"
        except (ProviderError, OSError) as exc:
            self.state.record_holding(thread_id, SendState.FAILED, detail=str(exc))
            return f"holding reply failed  {thread_id}"
        except BaseException as exc:
            self.state.record_holding(
                thread_id,
                SendState.AMBIGUOUS,
                detail=f"{type(exc).__name__} during send — delivery unconfirmed",
            )
            raise
        if not receipt.ok:
            self.state.record_holding(
                thread_id, SendState.AMBIGUOUS, detail=receipt.detail or "unconfirmed receipt"
            )
            return f"holding reply UNCONFIRMED  {thread_id}"
        self.state.record_holding(thread_id, SendState.SENT, message_id=receipt.message_id)
        event(
            logger,
            "thread.holding_reply_sent",
            thread_id=thread_id,
            provider_message_id=receipt.message_id,
        )
        return f"holding reply sent  {thread_id}"

    def start_run(self, query: str, limit: int) -> list[str]:
        """Reset the per-run state and list this run's threads.

        One method for both batch paths. The cron path in `run_pipeline.py`
        lists and loops itself, for its per-thread timing, and it had its own
        copy of the listing -- so anything added to `run` alone (the budgets
        reset once; the recently-active listing) silently missed the path
        production actually takes.
        """
        self.ocr_budget.reset()
        self.probe_budget.reset()
        self.compose_budget.reset()
        if self.developer_key_sync is not None:
            self.developer_key_sync.reset()
        self._seen.clear()
        self._ops_also.clear()
        try:
            thread_ids = self.provider.list_thread_ids(query, limit)
        except ProviderError as exc:
            # No mailbox means no work at all -- fail loudly rather than
            # reporting a successful run that did nothing.
            logger.error("could not list threads: %s", exc)
            raise
        return self._with_recent(query, thread_ids)

    def _with_recent(self, query: str, thread_ids: list[str]) -> list[str]:
        """``thread_ids``, then every recently active thread not already in it.

        The second listing is a best effort. It costs one more list call, and a
        refusal -- quota, most likely -- logs and leaves the run with the
        listing it already has rather than failing a run that has work to do.
        """
        if self.recent_threads_cap <= 0:
            return thread_ids
        recent_query = f"{query} {RECENT_WINDOW}".strip()
        try:
            recent = self.provider.list_thread_ids(recent_query, self.recent_threads_cap)
        except ProviderError as exc:
            logger.warning("could not list recently active threads: %s", exc)
            return thread_ids
        seen = set(thread_ids)
        added = [thread_id for thread_id in recent if thread_id not in seen]
        if added:
            event(logger, "run.recent_threads", added=len(added), listed=len(recent))
        return [*thread_ids, *dict.fromkeys(added)]

    # -- telling a person ---------------------------------------------------
    def escalate(
        self,
        outcomes: Sequence[ThreadOutcome],
        *,
        run_id: str = "",
        now: datetime | None = None,
    ) -> list[str]:
        """Tell staff about every partner this run did not answer, then maybe the digest.

        Returns one line per notice for the run's summary. Never raises: a
        failure here is logged and costs the notice, never the run -- the
        replies that went out are already recorded and must stay so.

        An unarmed run composes every notice and sends none, and says so, the
        way `withheld_not_armed` does for a reply. Nothing is claimed then, so
        arming later is not answered with silence.
        """
        if self.state is None:
            return []
        armed = self.send_replies and self.send_escalations
        lines: list[str] = []
        for outcome in outcomes:
            try:
                notice = escalation.notice_for(
                    outcome.outcome,
                    self._seen.get(outcome.thread_id),
                    detail=outcome.detail,
                    run_id=run_id,
                    diagnosis=outcome.diagnosis,
                    environment=outcome.environment,
                    partner_label=outcome.partner,
                    registry=self.registry,
                    known_prefixes=self._known_prefixes(),
                )
                if notice is not None:
                    self._remember_log_check(notice)
                    lines.extend(self._notify_or_hold(notice, armed))
            except Exception:  # a lost notice must never cost the run
                logger.exception("could not escalate thread %s", outcome.thread_id)
                lines.append(f"notice error  {outcome.thread_id}  (see pipeline.log)")
            try:
                ops = self._ops_also.get(outcome.thread_id)
                if ops is None:
                    continue
                # The account half of a mail whose API half went down the
                # normal path. Its own issue, so its own claim key: the
                # notice above (if any) does not stand in for it.
                notice = escalation.notice_for(
                    "skipped_ops_request",
                    self._seen.get(outcome.thread_id),
                    detail=(
                        f"{ops_topic.TOPIC_TITLE[ops.topic]} (matched {ops.matched!r}); "
                        f"the API question in the same mail was handled as {outcome.outcome}"
                    ),
                    run_id=run_id,
                    registry=self.registry,
                    known_prefixes=self._known_prefixes(),
                )
                if notice is not None:
                    lines.extend(self._notify_or_hold(notice, armed))
            except Exception:  # same reason: never cost the run
                logger.exception("could not escalate the account half of %s", outcome.thread_id)
                lines.append(f"notice error  {outcome.thread_id}  (see pipeline.log)")
        try:
            digest = self._digest(now or datetime.now(UTC), armed=armed)
            if digest:
                lines.append(digest)
        except Exception:  # same reason: never cost the run
            logger.exception("could not send the daily digest")
            lines.append("digest error  (see pipeline.log)")
        return lines

    def _notify_or_hold(self, notice: escalation.Notice, armed: bool) -> list[str]:
        """Send one notice, or on an unarmed run say it would have gone."""
        if not armed:
            event(
                logger,
                "thread.escalation_not_armed",
                thread_id=notice.thread_id,
                issue=str(notice.issue),
            )
            return [f"would notify  {notice.thread_id}  {notice.issue}"]
        return [self._notify(notice)]

    def _remember_log_check(self, notice: escalation.Notice) -> None:
        """Keep the notice's "check our logs?" answer for the dashboard.

        Armed or not: it is a fact about the thread, not a send, so a dry run
        fills the screen too. Guarded on its own, so losing the record never
        costs the notice.
        """
        lookup = notice.log_lookup
        if self.state is None or lookup is None:
            return
        try:
            self.state.record_log_check(
                notice.thread_id,
                notice.trigger_message_id,
                issue=str(notice.issue),
                outcome=notice.outcome,
                check_logs=lookup.check,
                reason=lookup.reason,
                call_time=lookup.call_time,
                call_time_exact=lookup.call_time_exact,
                client_ref_id=lookup.client_ref_id,
                api_path=lookup.api_path,
                credentials_named=lookup.credentials_named,
            )
        except Exception:  # the dashboard's copy is never worth the notice
            logger.exception("could not record the log check for %s", notice.thread_id)

    def _notify(self, notice: escalation.Notice) -> str:
        """Claim, send, record one staff notice. Returns its summary line."""
        assert self.state is not None
        key = (notice.thread_id, notice.trigger_message_id, str(notice.issue))
        if not self.state.claim_escalation(*key, outcome=notice.outcome):
            return f"already told  {notice.thread_id}  {notice.issue}"
        # One staff chain per partner thread (owner, 2026-10-06): the first
        # notice starts it, every later one -- same issue or not -- replies in
        # it, under the first notice's subject so Gmail keeps one conversation.
        chain = self.state.escalation_chain(notice.thread_id)
        chain_id = chain["notice_thread_id"] if chain else ""
        subject = _reply_subject(chain["subject"]) if chain else notice.subject
        try:
            try:
                receipt = self._send_staff_notice(subject, notice.body, chain_thread_id=chain_id)
            except ChainUnavailable as exc:
                # Refused before any send: start a new chain rather than lose
                # the notice. The old chain was deleted, unreadable, or not ours.
                logger.warning("notice chain for %s unusable: %s", notice.thread_id, exc)
                chain, chain_id, subject = None, "", notice.subject
                receipt = self._send_staff_notice(subject, notice.body)
        except AmbiguousSend as exc:
            self.state.finish_escalation(*key, SendState.AMBIGUOUS, detail=exc.detail)
            return f"notice unconfirmed  {notice.thread_id}  {notice.issue}"
        except (ProviderError, OSError) as exc:
            self.state.finish_escalation(*key, SendState.FAILED, detail=str(exc)[:300])
            logger.warning("staff notice for %s failed: %s", notice.thread_id, exc)
            return f"notice failed  {notice.thread_id}  {notice.issue}"
        status = SendState.SENT if receipt.ok else SendState.AMBIGUOUS
        self.state.finish_escalation(
            *key, status, provider_message_id=receipt.message_id, detail=receipt.detail
        )
        if receipt.ok and receipt.thread_id and receipt.thread_id != chain_id:
            try:
                self.state.remember_escalation_chain(
                    notice.thread_id, receipt.thread_id, chain["subject"] if chain else subject
                )
            except Exception:  # the notice went; losing the chain costs only threading
                logger.exception("could not record the notice chain for %s", notice.thread_id)
        event(
            logger,
            "thread.escalated",
            thread_id=notice.thread_id,
            issue=str(notice.issue),
            outcome=notice.outcome,
            provider_message_id=receipt.message_id,
        )
        verb = "notified in chain" if chain_id else "notified"
        return f"{verb}  {notice.thread_id}  {notice.issue}"

    def _digest(self, now: datetime, *, armed: bool) -> str:
        """Send the day's digest on the first armed run at or after the digest hour."""
        assert self.state is not None
        local = now.astimezone(UTC) + IST
        if local.hour < self.escalation_digest_hour:
            return ""
        day = local.date().isoformat()
        start_utc = (
            datetime(local.year, local.month, local.day, tzinfo=UTC) - IST
        ).isoformat()

        waiting = {r.thread_id: r for r in self.state.withholds_needing_a_human(older_than_hours=0)}
        rows: dict[str, escalation.DigestRow] = {
            thread_id: escalation.DigestRow(thread_id, r.outcome, "", "", r.processed_at)
            for thread_id, r in waiting.items()
        }
        # Today's notices for threads the waiting list cannot see -- a skipped
        # thread writes no decision row -- unless something went since, or a
        # person closed it.
        for notice in self.state.escalations_since(start_utc):
            thread_id = notice["thread_id"]
            if thread_id in rows or notice["status"] != str(SendState.SENT):
                continue
            if self.state.sent_anything_since(thread_id, notice["created_at"]):
                continue
            if self.state.latest_outcome(thread_id) in (*CLOSED_OUTCOMES, "sent"):
                continue
            rows[thread_id] = escalation.DigestRow(
                thread_id, notice["outcome"], "", "", notice["created_at"]
            )
        contacts = self.state.contacts(list(rows))
        filled = [
            replace(
                row,
                partner=contacts[row.thread_id].partner_email if row.thread_id in contacts else "",
                subject=contacts[row.thread_id].subject if row.thread_id in contacts else "",
            )
            for row in rows.values()
        ]
        composed = escalation.compose_digest(
            filled, day=day, asked_today=self.state.information_requests_since(start_utc)
        )
        if composed is None:
            return ""
        if not armed:
            return f"would send digest  {day}  ({len(filled)} threads)"
        if not self.state.claim_digest(day):
            return ""
        subject, body = composed
        try:
            receipt = self._send_staff_notice(subject, body)
        except AmbiguousSend as exc:
            self.state.finish_digest(day, SendState.AMBIGUOUS, detail=exc.detail)
            return f"digest unconfirmed  {day}"
        except (ProviderError, OSError) as exc:
            self.state.finish_digest(day, SendState.FAILED, detail=str(exc)[:300])
            return f"digest failed  {day}"
        self.state.finish_digest(
            day,
            SendState.SENT if receipt.ok else SendState.AMBIGUOUS,
            provider_message_id=receipt.message_id,
        )
        event(logger, "run.digest_sent", day=day, threads=len(filled))
        return f"digest sent  {day}  ({len(filled)} threads)"

    def _send_staff_notice(self, subject: str, body: str, *, chain_thread_id: str = ""):
        """The one call to `send_internal` in the codebase.

        Re-checks the arming itself rather than trusting its callers, so a
        caller added later cannot reach the provider from an unarmed run --
        `test_send_boundary.py` pins this guard on the AST, before the call.
        The addresses come from configuration and nowhere else: never from a
        thread, so nothing a partner writes can choose who reads the notice.
        """
        if not (self.send_replies and self.send_escalations):
            raise ProviderError("staff notices are not armed on this run")
        if not self.escalation_recipients:
            raise ProviderError("ESCALATION_RECIPIENTS is empty")
        return self.provider.send_internal(
            subject,
            body,
            to=self.escalation_recipients[0],
            cc=self.escalation_recipients[1:],
            chain_thread_id=chain_thread_id,
        )

    # -- one thread --------------------------------------------------------
    def _process_isolated(self, thread_id: str) -> ThreadOutcome:
        """One ticket's failure costs one ticket.

        `process` already turns a mailbox or filesystem error into a `failed`
        outcome, but an *unexpected* exception -- a rule registry refusing an
        unrecognised profile name, a shape of evidence nothing anticipated --
        used to escape the list comprehension and abort the whole run. Every
        ticket after it then got no `runs.log` block at all, which is exactly
        the "a run that writes nothing looks like a quiet mailbox" failure the
        log design exists to prevent.

        `BaseException` is deliberately not caught, so Ctrl-C and a timeout
        signal still stop the run.
        """
        try:
            return self.process(thread_id)
        except Exception as exc:
            logger.exception("thread %s could not be processed", thread_id)
            return ThreadOutcome(
                thread_id,
                "failed",
                None,
                detail=f"unexpected {type(exc).__name__} — see pipeline.log",
            )

    def _support_accounts(self) -> set[str]:
        """The support mailbox's own address(es), from the provider.

        Empty means no relay is ever marked -- see `relay.mark_relays`.
        """
        accounts = set(getattr(self.provider, "our_addresses", set()) or set())
        account = getattr(self.provider, "account", "")
        if account:
            accounts.add(account)
        return {a for a in accounts if a}

    def process(self, thread_id: str) -> ThreadOutcome:
        try:
            thread = self.provider.get_thread(thread_id)
        except (ProviderError, FileNotFoundError, OSError) as exc:
            logger.warning("could not read thread %s: %s", thread_id, exc)
            return ThreadOutcome(thread_id, "failed", detail=str(exc))

        # A colleague relaying a partner's mail is the partner's question (owner
        # decision 2026-10-07). After the internal-notice check would be too
        # late for nothing and early enough for everything: the answered check,
        # the evidence and the recipient all read the relay as inbound.
        thread = mark_relays(thread, self._support_accounts())
        self._seen[thread_id] = thread

        # Our own staff notices land in this inbox once anybody replies to one.
        # Before anything else, and before the contact is stored: a colleague's
        # "on it" is not a partner ticket, and diagnosing it is how a notice
        # about a thread would become a notice about a notice.
        if escalation.is_internal_notice(thread):
            event(logger, "thread.internal_notice", thread_id=thread_id)
            return ThreadOutcome(
                thread_id,
                "skipped_internal_notice",
                detail="one of reply3's own staff notices, or a reply to one",
                subject=thread.subject,
            )

        self._remember_contact(thread)
        self._remember_inbox(thread)

        # Phase 1's onboarding approvals: `server_creds_share` owns them and mails
        # the credentials itself. Counted above, then left alone -- no diagnosis,
        # no ask, no staff notice. Before this, an approval read in the minutes
        # before Phase 1's reply landed was classified as account mail and staff
        # were told a partner was waiting: 6 notices on 5 approvals by 2026-10-12,
        # one 3 minutes after the credentials had gone (TRADELINKS).
        if self._from_approval_sender(thread):
            event(logger, "thread.approval_mail", thread_id=thread_id)
            return ThreadOutcome(
                thread_id,
                "skipped_approval_mail",
                detail="an onboarding approval; Phase 1 (server_creds_share) shares the credentials",
                subject=thread.subject,
            )

        # Cheapest gate first, and it needs no evidence: if a person has already
        # answered, or a draft is already sitting there, nothing else matters.
        handled = answered_check(thread, self._holding_reply_ids(thread_id))
        if handled.already:
            event(logger, "thread.already_handled", thread_id=thread_id, reason=handled.reason)
            # Skipped either way; *closed* only when a person really sent the
            # partner something. An unsent draft is not an answer -- closing on
            # one retired the thread for good once the draft was discarded,
            # because the evidence was unchanged and every later run was a
            # duplicate. Nor is our own ask or reply, which addresses the
            # partner exactly as a person does and was being recorded as
            # `closed_answered_by_person` over the withhold it was sent from.
            if self._answered_by_a_person(thread_id, handled.replied_by):
                self._close_stale(thread_id, CLOSED_ANSWERED_BY_PERSON, handled.reason)
            return ThreadOutcome(
                thread_id,
                "skipped_already_answered",
                detail=handled.reason,
                subject=thread.subject,
            )

        # Rebinding `thread` is deliberate: every consumer below -- the
        # relevance gate, the partner resolver, the message-time anchor -- must
        # read the enriched attachments, not the empty ones we were handed.
        thread, enrich_notes = self._enrich(thread)
        self._seen[thread_id] = thread
        # A list, because later steps add to it. `_enrich` returns a tuple, and
        # `degradations.append(unplaced)` below raised AttributeError on the
        # first ticket with a path we could not place -- which aborted the
        # whole run, not just that ticket. Found by a dry run on the rack
        # before deploying, 2026-09-23.
        degradations = list(enrich_notes)
        # The documented endpoint set is handed to the normaliser so a console
        # screenshot that names an endpoint without a path can still be resolved.
        request, response = normalize_messages(
            list(thread.messages), self.registry.endpoints(), self._known_prefixes()
        )

        # Account and operations mail -- IP whitelisting, live keys, activation,
        # statements -- before relevance and before diagnosis. None of it is in
        # the documentation, so no reply can be right; a person is told instead
        # (owner, 2026-10-06). It used to reach diagnosis on a typed "Initiator
        # ID:" line and be refused as `environment unknown`.
        ops = ops_topic.classify(thread, request, response)
        if ops is not None and ops.also_api_failure:
            # Both an account request and an API failure (zway Point,
            # 2026-10-13: "Fetch Bill failing (1468) – Request for Production
            # Credentials"). The API half goes on down the normal path; the
            # account half is remembered so `escalate` still tells staff.
            event(
                logger,
                "thread.ops_and_api",
                thread_id=thread_id,
                topic=str(ops.topic),
                matched=ops.matched,
            )
            self._ops_also[thread_id] = ops
            ops = None
        # Before the ops early-return, so account mail is counted too: it
        # writes no decision row, and was invisible to every count until now.
        self._remember_category(thread, request, ops)
        if ops is not None:
            event(
                logger,
                "thread.ops_request",
                thread_id=thread_id,
                topic=str(ops.topic),
                matched=ops.matched,
            )
            return ThreadOutcome(
                thread_id,
                "skipped_ops_request",
                detail=f"{ops_topic.TOPIC_TITLE[ops.topic]} (matched {ops.matched!r})",
                subject=thread.subject,
                degradations=tuple(degradations),
            )

        # Before diagnosing: is this even a ticket about our API? A support
        # inbox also contains newsletters, and drafting a placeholder reply to
        # one is worse than leaving it alone. This gate matters more since the
        # selection became `in:inbox` rather than `is:unread`: read chatter is
        # in scope now too, so relevance -- not the unread flag -- is the only
        # thing keeping a marketing mail out of the drafting stage.
        relevance = assess(thread, request, response)
        if not relevance.actionable:
            # Only threads the keyword gate turns away today, so nothing the
            # pipeline already handles is touched. `None` falls through to
            # exactly the path below.
            pan_ask = self._ask_about_pan_verification(
                thread_id, thread, request, response, degradations
            )
            if pan_ask is not None:
                return pan_ask
        if not relevance.actionable and self._worth_composing(thread, request):
            # The keyword gate turned away real questions that name an API in
            # plain words ("PAN Advanced says pan_missing", "no mobile plans
            # showing"). With the composer on they go to it, and it can still
            # answer "not an API question", which sends nothing.
            event(logger, "thread.relevance_composer", thread_id=thread_id)
            relevance = Relevance(True, "names a documented API or Eko; for the composer")
        if not relevance.actionable:
            event(
                logger,
                "thread.not_actionable",
                thread_id=thread_id,
                reason=relevance.reason,
            )
            # Never closed while an attachment went unread. "Not an API ticket"
            # is then a claim about what we managed to read: an OCR outage
            # makes a screenshot-only ticket look exactly like this, and a
            # close is permanent for as long as the evidence is unchanged --
            # which it is, once the outage ends and the cached fingerprint
            # matches again.
            if not _read_failed(degradations):
                self._close_stale(thread_id, CLOSED_OUT_OF_SCOPE, relevance.reason)
            # M7: an attachment we failed to read is the likeliest reason a
            # screenshot-only ticket looks like no ticket at all, and the log
            # said "does not look like an integration ticket" with the cause
            # computed and thrown away. Carried, and named in the detail.
            return ThreadOutcome(
                thread_id,
                "skipped_not_actionable",
                detail=_with_unread_attachments(relevance.reason, degradations),
                subject=thread.subject,
                degradations=tuple(degradations),
            )

        # Actionable by the marker clause, but with nothing to diagnose. A
        # ledger request or a complaint that happens to name the Eko wallet
        # reaches here with no URL, method, header, body or response at all.
        #
        # `diagnosable_evidence`, not `request_evidence`: the narrower one
        # ignores the response body, and a ticket that pastes only the API's
        # response is the most valuable shape there is -- `invalid_params` is
        # the platform naming its own broken field.
        #
        # Its own outcome because the alternative was to let it fall through to
        # the environment gate and be recorded as
        # `refused_environment_unknown` -- which made the largest number in the
        # operator log (43, against 11 drafts ever created) read as a
        # classification failure when several of them were threads that never
        # contained a request. A metric that cannot tell "we failed" from
        # "there was nothing here" is a metric nobody can act on.
        if diagnosable_evidence(request, response) is None:
            event(logger, "thread.no_request_evidence", thread_id=thread_id)

            # **Answer before asking.** A thread with no request is not always
            # an incomplete fault report -- often it is a question, and the
            # documentation already holds the answer. Asking such a partner to
            # "send us the request and the response" is both useless and rude:
            # there is no failing request, because nothing failed.
            #
            # Tried first for that reason, and it is safe to try first because
            # it declines itself. `Resolution.answerable` is false unless
            # something actually resolved against the pinned bundle, so a
            # genuine incomplete fault report falls straight through to the ask
            # below exactly as it did before.
            answered = self._answer_documented_question(
                thread_id, thread, request=request, response=response
            )
            if answered is not None:
                name, detail = answered
                return ThreadOutcome(
                    thread_id, name, detail=detail, subject=thread.subject
                )

            # With the composer on, a thread with no request is still worth a
            # composed answer -- a question the template path could not place
            # is exactly what it is for. It reaches the composer through the
            # diagnosis path below, which refuses it (environment unknown or
            # nothing to correct) and then hands it on; the ask stays the
            # fallback there.
            if self.composer is not None:
                event(logger, "thread.no_request_to_composer", thread_id=thread_id)
            else:
                return self._no_request_fallback(thread_id, thread, relevance, degradations)

        # Which environment, then -- for production only -- which partner, then
        # a profile carrying that partner's credentials. Classification comes
        # first because it is what decides whether a partner is needed at all.
        context = self._context_for(thread, request, response)
        # Why this environment. Computed on every ticket and, until 2026-10-06,
        # logged nowhere -- so 56 `environment unknown` refusals could only be
        # explained by re-running them.
        event(
            logger,
            "thread.environment",
            thread_id=thread_id,
            environment=str(context.environment.detected),
            reason=context.environment.reason,
            signals=list(context.environment.signals),
            from_statement=context.environment.from_statement,
        )
        # An endpoint we could not place costs more than it looks like. Every
        # endpoint-scoped rule needs the spec -- the documented method, the
        # parameter set, the response table -- so all of them fall silent at
        # once, and the reply that goes out is thinner than one for the same
        # ticket on a path we know, for a reason nothing in it states. Recorded
        # as a degradation so the operator log says which it was; it changes no
        # verdict, and the drafter still reports every finding that stands
        # without the endpoint. Since 2026-09-24 the send gate withholds such a
        # reply (`SEND_BLOCKED_ENDPOINT_UNPLACED`), for the same reason.
        if (unplaced := _unplaced_endpoint(context)) is not None:
            degradations.append(unplaced)
        result = diagnose(context)

        # **The fix is ours: we have not issued this partner production keys.**
        #
        # Standing owner rule -- never reply when the problem or the fix is
        # ours -- and until now nothing could reach it for this case. A partner
        # who has not been provisioned sends production calls with the only
        # credentials the console shows them, the UAT ones, and gets `403
        # Kindly use your production key`. Every credential rule then fires,
        # correctly: the developer key *is* wrong, the signature *is* wrong.
        # The reply lists four corrections the partner cannot make, because the
        # values it asks for do not exist yet.
        #
        # Checked here rather than in a rule because it is account state, not
        # documentation, and `app/diagnosis/` may not reach account state. The
        # diagnosis itself is untouched and fully recorded -- only the
        # unattended *reply* is withheld, and a person reading the thread still
        # sees every verdict.
        if context.environment.is_production:
            stated = credential_statement.read(thread.inbound_text())
            if stated.not_issued and any(
                issue.rule_id.startswith("AUTH.") for issue in result.issues
            ):
                event(
                    logger,
                    "thread.credentials_not_issued",
                    thread_id=thread_id,
                    excerpt=stated.excerpt,
                    platform_corroborated=credential_statement.corroborated(
                        thread.inbound_text()
                    ),
                    auth_findings=sum(
                        1 for issue in result.issues if issue.rule_id.startswith("AUTH.")
                    ),
                )
                # The duplicate gate first, which this exit used to skip: every
                # hourly run re-recorded the refusal with a fresh
                # `processed_at`, so it never aged past the six-hour cutoff and
                # the thread never reached the waiting list. The first decision
                # time is the one that says how long the partner has waited.
                duplicate = self._duplicate(thread_id, thread, context, result)
                if duplicate is not None:
                    return duplicate
                self._record(
                    thread,
                    result.diagnosis_id,
                    "refused_credentials_not_issued",
                    detail=stated.excerpt,
                )
                return ThreadOutcome(
                    thread_id,
                    "refused_credentials_not_issued",
                    result,
                    detail=(
                        "the thread states production credentials were never issued, "
                        "so every credential finding is a correction the partner "
                        "cannot make"
                    ),
                    subject=thread.subject,
                )

        # **The fault is ours, and nothing written down said so.** The same
        # standing rule as the advisory gate in `build_draft`, reached from the
        # evidence rather than from a hand-edited file: a 5xx, an empty 204 on
        # production, "not activated", an unrendered error template, an expired
        # certificate on our host. See `app/pipeline/our_end.py` for the live
        # replies that made this necessary. `--allow-our-end` overrides it
        # exactly as it overrides an advisory.
        if not self.allow_our_end_replies:
            ours = our_end.signal(
                context.response,
                thread.inbound_text(),
                production=context.environment.is_production,
                signing_fault_proven=our_end.signing_fault_proven(result),
            )
            if ours:
                event(logger, "thread.our_end", thread_id=thread_id, reason=ours)
                duplicate = self._duplicate(thread_id, thread, context, result)
                if duplicate is not None:
                    return duplicate
                # A production 401: bring the partner's Developer Key in line
                # with 3scale (owner, 2026-10-07). When that changed ekodb, the
                # fix is made, and the partner is told to retry; otherwise the
                # thread stays ours, with what the check found added.
                synced = self._sync_developer_key(thread_id, thread, context)
                if synced is not None and synced.changed:
                    return self._deliver_key_fixed(
                        thread_id, thread, context, result, synced, degradations
                    )
                if synced is not None:
                    ours = f"{ours}; {synced.summary()}"
                self._record(
                    thread, result.diagnosis_id, "refused_our_end", detail=ours
                )
                # Only the partner's word, and no environment or address to
                # check it against (owner, 2026-10-14): ask which, where and
                # when, rather than leave them with a holding reply. Recorded
                # as ours first, exactly like every other blocked reply that
                # earns an ask, so duplicate suppression is unchanged.
                if our_end.unconfirmed_partner_claim(
                    ours, environment_confirmed=context.environment_confirmed
                ):
                    asked = self._ask_for_information(
                        thread_id, thread, Trigger.UNCONFIRMED_SERVER_FAULT, context=context
                    )
                    if asked is not None:
                        name, detail = asked
                        return ThreadOutcome(
                            thread_id,
                            name,
                            result,
                            detail=f"{detail} (reply blocked: refused_our_end)",
                            subject=thread.subject,
                            environment=str(context.environment.detected),
                            partner=_partner_label(context),
                            degradations=tuple(degradations),
                        )
                return ThreadOutcome(
                    thread_id,
                    "refused_our_end",
                    result,
                    detail=f"our-end issue: {ours}",
                    subject=thread.subject,
                    environment=str(context.environment.detected),
                    partner=_partner_label(context),
                    degradations=tuple(degradations),
                )

        # D2. A thread describing three or more endpoints is a bulk audit, and
        # the fused `request` above is not a description of any call in it --
        # which call wins `primary_key` is not even stable between runs. Each
        # call is diagnosed on its own and the reply answers each in its own
        # section.
        #
        # `result` is still the one computed from the fused request, and it is
        # what the idempotency store and the operator log key on. That is
        # deliberate: `diagnosis_id` is a fingerprint of the *thread's*
        # evidence, so it stays stable whichever path renders the reply, and a
        # thread does not re-draft merely because the floor moved.
        multi = self._multi_call(thread, request)
        if multi is not None:
            return self._answer_each_call(
                thread_id, thread, context, result, multi, degradations
            )

        # Our own call to the API, when the policy and the gate allow one.
        # After the refusals above, so no call is spent on a thread whose reply
        # is withheld anyway; the result is evidence beside, never instead of,
        # what the partner sent, so the diagnosis is taken again with it.
        probed = self._probe(thread_id, context, degradations)
        if probed is not context:
            context = probed
            result = diagnose(context)

        event(
            logger,
            "thread.diagnosed",
            thread_id=thread_id,
            diagnosis_id=result.diagnosis_id,
            environment=str(context.environment.detected),
            # "not required" rather than "identified" on staging: every UAT
            # partner shares one credential set, so nobody was identified and
            # the log should not imply otherwise.
            partner=(
                str(context.partner.outcome)
                if context.environment.is_production
                else "NOT_REQUIRED"
            ),
            issues=len(result.issues),
            rules_fired=sorted({i.rule_id for i in result.issues}),
            degradations=list(degradations),
        )

        duplicate = self._duplicate(thread_id, thread, context, result)
        if duplicate is not None:
            return duplicate

        draft = build_draft(
            context,
            result,
            subject=thread.subject,
            llm=self.llm,
            format_profile=self.format_profile,
            allow_our_end=self.allow_our_end_replies,
        )
        return self._deliver(thread_id, thread, context, result, draft, degradations)

    def _deliver(
        self,
        thread_id: str,
        thread: Thread,
        context: DiagnosisContext,
        result: DiagnosisResult,
        draft: Draft,
        degradations: list[str] | None = None,
        *,
        calls: list[tuple[DiagnosisContext, DiagnosisResult]] | None = None,
        key_fix: KeySync | None = None,
    ) -> ThreadOutcome:
        """Authorise, claim, send, persist -- or say precisely why not.

        ``key_fix`` marks the "fixed on our side, please retry" reply: it is
        authorised by `should_send_key_fixed` instead of `should_send` (there
        is no diagnosis for it to judge, only the recorded key change), gets its
        own idempotency key, and when refused gets no composed answer and no
        ask -- the staff notice follows, as for any withhold.

        Shared by the single-call path and the bulk-audit one. Two copies would
        be two places for a refusal to stop being recorded, and the operator log
        is the only answer to "twenty mails came in, one got a reply, why not
        the other nineteen?".

        **The sequence is fixed and every step is reached on every thread.**
        The recipient and the validation are computed even for a reply that has
        already been refused, so the audit record says what the recipient
        *would* have been -- a refusal that also had no resolvable recipient is
        two problems, and reporting one hides the other from whoever fixes it.
        """
        degradations = degradations or []

        recipient = recipient_for_thread(thread, thread_id)
        # Every call's profile, not only the fused one. A bulk audit mixing a
        # production call into staging ones fuses to a staging context, and
        # the production call's profile is the one holding a partner's
        # Authenticator Key -- the value `never_disclose` exists for.
        forbidden = tuple(
            dict.fromkeys(
                value
                for gated in (context, *(c for c, _r in calls or ()))
                for value in never_disclose(gated)
            )
        )
        validation = validate_outbound(draft.body, never_disclose=forbidden)
        # Facts about the thread the gate cannot read for itself -- see
        # `should_send`. Computed once and handed to every call's check alike.
        thread_facts = {
            "prior_replies": tuple(
                message.body
                for message in thread.messages
                if message.outbound and not message.is_draft and message.body
            ),
            "sent_on_thread": (
                self.state.sent_on_another_thread(thread_id, result.diagnosis_id)
                if self.state is not None
                else ""
            ),
            "no_new_evidence": self._no_new_evidence(thread),
        }
        if key_fix is not None:
            authorisation = should_send_key_fixed(
                key_changed=key_fix.changed,
                key_change_detail=key_fix.summary(),
                draft=draft,
                recipient=recipient,
                validation=validation,
                prior_replies=thread_facts["prior_replies"],
            )
        else:
            authorisation = should_send(
                context=context,
                result=result,
                draft=draft,
                recipient=recipient,
                validation=validation,
                **thread_facts,
            )
        # The bulk-audit path: the fused context above describes no single
        # call, so the gate is asked again about **each** one and the first
        # refusal stands. Checking only the fused one let a production call
        # among staging calls through with its partner never resolved and its
        # credential half never looked up -- `should_send`'s production checks
        # read the fused environment, which was staging. Same function, same
        # validation, so the per-call answer is exactly the single-call one.
        gate_context = context
        if authorisation.allowed:
            for number, (call_context, call_result) in enumerate(calls or (), 1):
                per_call = should_send(
                    context=call_context,
                    result=call_result,
                    draft=draft,
                    recipient=recipient,
                    validation=validation,
                    **thread_facts,
                )
                if not per_call.allowed:
                    authorisation = SendAuthorisation(
                        per_call.decision,
                        f"call {number} ({call_context.endpoint_path or '?'}): "
                        + (per_call.detail or str(per_call.decision)),
                    )
                    gate_context = call_context
                    break
        key = idempotency_key(
            thread_id,
            recipient.in_reply_to,
            f"key-fixed:{result.diagnosis_id}" if key_fix is not None else result.diagnosis_id,
        )

        # The audit line, written for every thread before anything is attempted
        # and whatever the decision. It answers "why was this sent?" and "why
        # was this not?" from one record, and carries the fingerprint that
        # answers "was this exact partner message already processed?".
        event(
            logger,
            "thread.send_decision",
            thread_id=thread_id,
            diagnosis_id=result.diagnosis_id,
            decision=str(authorisation.decision),
            reason=authorisation.detail,
            idempotency_key=key,
            source_message_id=recipient.source_message_id,
            recipient_outcome=str(recipient.outcome),
            environment=str(context.environment.detected),
            partner=_partner_label(context),
            armed=self.send_replies,
            issues=len(result.issues),
            reply_source=draft.source,
            guard=draft.guard.summary if draft.guard else "not run",
            validation=validation.summary,
        )

        def outcome_of(name: str, detail: str, message_id: str | None = None) -> ThreadOutcome:
            return ThreadOutcome(
                thread_id,
                name,
                result,
                draft,
                message_id,
                detail=detail,
                degradations=tuple(degradations),
                subject=thread.subject,
                environment=str(context.environment.detected),
                partner=_partner_label(context),
                send_decision=str(authorisation.decision),
                send_reason=authorisation.detail,
                idempotency_key=key,
                source_message_id=recipient.source_message_id,
            )

        if not authorisation.allowed:
            outcome = _blocked_outcome(authorisation, draft)
            # Recorded first and unchanged. The ask is an addition to this
            # path, not a replacement for it: the diagnosis ledger must keep
            # saying why the *reply* was blocked, or the duplicate suppression
            # that depends on it stops working and the next run re-diagnoses
            # the thread from scratch.
            self._record(
                thread, result.diagnosis_id, outcome, detail=authorisation.detail
            )
            if key_fix is not None:
                # The key was changed and the retry reply could not go. No
                # composed answer and no ask: the fault was ours, and staff are
                # told -- with the change, so they can tell the partner.
                return outcome_of(outcome, f"{authorisation.detail}; {key_fix.summary()}")
            # Before the ask: a composed answer, when the composer is on and
            # this is a refusal it may answer. It reaches the partner only
            # through `should_send_composed` and then the same `_send_authorised`
            # every diagnosis goes through -- no second way out.
            composed = self._compose_reply(
                thread_id, thread, context, result, outcome, authorisation.detail,
                recipient, forbidden,
            )
            if composed is QUIET:
                # Claude read the mail and judged it not an API question, or
                # the fault ours. Both mean no ask either: an ask for "the URL
                # and the response" on a newsletter or on our own outage is the
                # reply that reads as not having been read. Staff are told.
                return outcome_of(
                    outcome,
                    f"{authorisation.detail or draft.refused_reason or ''} "
                    "(composer: not an API question, or ours — no ask)".strip(),
                )
            if composed is None:
                trigger = trigger_for(str(authorisation.decision), draft.refusal_code)
                if trigger is not None:
                    # The context that refused, so an ask for a partner
                    # identifier is built from the production call that needed one.
                    asked = self._ask_for_information(
                        thread_id, thread, trigger, context=gate_context
                    )
                    if asked is not None:
                        name, detail = asked
                        return outcome_of(name, f"{detail} (reply blocked: {outcome})")
                return outcome_of(outcome, authorisation.detail or draft.refused_reason or "")

            # A composed answer passed every check. It takes the diagnosis'
            # place from here on, and goes out through the one send call below,
            # under its own idempotency key.
            composed_draft, composed_authorisation = composed
            if not (self.send_replies and self.send_composed_answers):
                return ThreadOutcome(
                    thread_id,
                    "composed_not_armed",
                    result,
                    composed_draft,
                    detail=(
                        "a composed answer passed every check; sending composed "
                        f"answers is not armed (reply blocked: {outcome})"
                    ),
                    degradations=tuple(degradations),
                    subject=thread.subject,
                    environment=str(context.environment.detected),
                    partner=_partner_label(context),
                    send_decision=str(composed_authorisation.decision),
                    send_reason=composed_authorisation.detail,
                    source_message_id=recipient.source_message_id,
                )
            draft, authorisation = composed_draft, composed_authorisation
            key = idempotency_key(
                thread_id, recipient.in_reply_to, f"composed:{result.diagnosis_id}"
            )

        if not self.send_replies:
            # Authorised and deliberately not delivered. Recorded as its own
            # outcome rather than as a refusal: nothing is wrong with this
            # reply, and a dry run whose log said `refused_*` for a sendable
            # mail would be unreadable exactly when it is being read to decide
            # whether to arm the switch.
            #
            # Deliberately **not** written to `processed_thread`. Recording it
            # would make the thread a duplicate on the next run and the reply
            # would never be sent once the switch went on -- a dry run that
            # silently consumed its own backlog.
            return outcome_of(
                "withheld_not_armed",
                "the reply passed every gate; sending is not armed on this run "
                "(SEND_REPLIES=0 and no --send)",
            )

        return self._send_authorised(
            thread_id, thread, context, result, draft, recipient, key,
            authorisation, degradations,
        )

    def _send_authorised(
        self,
        thread_id: str,
        thread: Thread,
        context: DiagnosisContext,
        result: DiagnosisResult,
        draft: Draft,
        recipient: RecipientDecision,
        key: str,
        authorisation: SendAuthorisation,
        degradations: list[str],
    ) -> ThreadOutcome:
        """Claim, then send, then persist the provider's own answer.

        Split from `_deliver` so the gate and the act are separately readable,
        and so the static test can assert that the only `send_reply` call in
        the codebase sits in a function whose caller has already checked
        `should_send`.

        **The claim is committed before the provider is called.** That ordering
        is the whole idempotency guarantee: a crash, a timeout, a killed cron
        or a second worker all find an `IN_PROGRESS` row and stop. The cost is
        that a process dying mid-send leaves a row nothing automatic will
        retry, which `--health` reports and a person resolves -- and that is
        the correct direction, because the alternative is a partner receiving
        the same answer twice.
        """
        environment = str(context.environment.detected)
        partner = _partner_label(context)

        def outcome_of(name: str, detail: str, message_id: str | None = None) -> ThreadOutcome:
            return ThreadOutcome(
                thread_id,
                name,
                result,
                draft,
                message_id,
                detail=detail,
                degradations=tuple(degradations),
                subject=thread.subject,
                environment=environment,
                partner=partner,
                send_decision=str(authorisation.decision),
                send_reason=authorisation.detail,
                idempotency_key=key,
                source_message_id=recipient.source_message_id,
            )

        if self.state is None:
            # No idempotency store, no send. There is no version of "send and
            # hope" that is acceptable for an irreversible act: without the
            # claim, a re-run mails the partner again. `--no-state` therefore
            # becomes a dry run rather than an unprotected send, which is the
            # only safe reading of that flag now.
            event(logger, "thread.send_withheld_no_state", thread_id=thread_id)
            return outcome_of(
                "withheld_no_idempotency_store",
                "sending needs the idempotency store; this run has none (--no-state)",
            )

        claim = self.state.claim_send(
            key,
            thread_id=thread_id,
            diagnosis_id=result.diagnosis_id,
            source_message_id=recipient.source_message_id,
            in_reply_to=recipient.in_reply_to,
            decision=str(authorisation.decision),
        )
        if not claim.granted:
            existing = claim.existing
            outcome = _CLAIM_OUTCOMES.get(
                claim.blocked_because, "withheld_send_in_progress"
            )
            detail = (
                f"a send for this exact message is {claim.blocked_because}"
                + (f" — {existing.detail}" if existing and existing.detail else "")
            )
            event(
                logger,
                "thread.send_not_claimed",
                thread_id=thread_id,
                idempotency_key=key,
                state=claim.blocked_because,
                provider_message_id=existing.provider_message_id if existing else "",
            )
            return outcome_of(
                outcome,
                detail,
                existing.provider_message_id if existing else None,
            )

        try:
            receipt = self.provider.send_reply(
                thread_id,
                draft.subject,
                draft.body,
                to=recipient.address,
                cc=recipient.cc,
                in_reply_to=recipient.in_reply_to,
            )
        except AmbiguousSend as exc:
            # The one outcome that must never be guessed at. Recorded as
            # ambiguous and never retried automatically: the message may be in
            # the partner's inbox already, and "try again" is how they get two.
            self.state.record_send_ambiguous(key, exc.detail)
            self._record(
                thread, result.diagnosis_id, "send_result_unknown", detail=exc.detail
            )
            logger.error("send result unknown for %s: %s", thread_id, exc.detail)
            event(
                logger,
                "thread.send_ambiguous",
                thread_id=thread_id,
                idempotency_key=key,
                reason=exc.detail,
            )
            return outcome_of("send_result_unknown", exc.detail)
        except (ProviderError, OSError) as exc:
            # The provider said no. Safe to re-attempt, and `claim_send` is
            # what bounds that to `MAX_SEND_ATTEMPTS`. The `send_failed` row
            # below does not stop the next run: `_duplicate` lets a diagnosis
            # through while `send_retry_pending` says an attempt is left, so
            # the re-attempt is actually reached, and the send backlog lists
            # the FAILED row until it is SENT or exhausted.
            self.state.record_send_failed(key, str(exc))
            self._record(
                thread, result.diagnosis_id, "send_failed", detail=str(exc)
            )
            logger.warning("send failed for %s: %s", thread_id, exc)
            event(
                logger,
                "thread.send_failed",
                thread_id=thread_id,
                idempotency_key=key,
                reason=str(exc),
            )
            return outcome_of("send_failed", f"send failed: {exc}")
        except BaseException as exc:
            # Anything else -- including a KeyboardInterrupt landing between
            # the request and the response. The claim must not be left
            # `IN_PROGRESS` silently *and* must not be cleared, because we do
            # not know whether the mail went. Ambiguous is the honest state,
            # and the exception is re-raised so a Ctrl-C still stops the run.
            self.state.record_send_ambiguous(
                key, f"{type(exc).__name__} during send — delivery unconfirmed"
            )
            logger.exception("send interrupted for %s", thread_id)
            raise

        if not receipt.ok:
            # A provider that returned a value without confirming a send. Not
            # trusted: reporting success on anything but an explicit SENT plus
            # a message id is how a system claims to have answered a partner
            # it never wrote to.
            self.state.record_send_ambiguous(key, receipt.detail or "unconfirmed receipt")
            self._record(
                thread,
                result.diagnosis_id,
                "send_result_unknown",
                detail=receipt.detail,
            )
            return outcome_of("send_result_unknown", receipt.detail or "unconfirmed receipt")

        self.state.record_sent(key, receipt.message_id)
        self._record(
            thread, result.diagnosis_id, "sent", draft_id=receipt.message_id
        )
        event(
            logger,
            "thread.sent",
            thread_id=thread_id,
            idempotency_key=key,
            provider_message_id=receipt.message_id,
            source_message_id=recipient.source_message_id,
            copied=len(recipient.cc),
            reply_source=draft.source,
        )
        return outcome_of("sent", "", receipt.message_id)

    # -- the production-401 Developer Key sync --------------------------------
    def _sync_developer_key(
        self, thread_id: str, thread: Thread, context: DiagnosisContext
    ) -> KeySync | None:
        """Check, and maybe fix, the partner's ekodb Developer Key. ``None`` = not applicable.

        Owner, 2026-10-07: on a production 401 with a known partner, compare
        `serviceproviderauthenticator.developer_key` with the key 3scale holds;
        save it when empty, replace it when different. The work and the write
        are `server_creds_share`'s tool -- see `app.partners.developer_key_sync`.

        Not applicable (``None``): the switch is off, not production, not a
        401, or the partner is not exactly one identified CSP code. Then the
        thread is the plain `refused_our_end` it always was.

        Three things keep it cheap and honest:

        * a partner message whose sync already changed the key is not synced
          again -- the recorded change is returned, so a retry reply that
          failed to send goes on the next run instead of being lost behind an
          "already correct";
        * one CSP is checked at most once a day, across threads;
        * the key is written only on a run that may send and has a store, so a
          fix is never made without the partner being told.
        """
        if self.developer_key_sync is None:
            return None
        response = context.response
        if not (
            context.environment.is_production
            and response is not None
            and response.http_status == 401
        ):
            return None
        partner = context.partner
        identity = partner.identity
        if partner.outcome is not ResolutionOutcome.PARTNER_IDENTIFIED or identity is None:
            return None
        csp = identity.csp_code.strip()
        if not csp:
            return None
        message_id = _latest_inbound_id(thread) or ""

        if self.state is not None:
            prior = self.state.key_change_for(thread_id, message_id)
            if prior is not None:
                return KeySync(
                    prior["result"],
                    before=prior["before_edges"],
                    after=prior["after_edges"],
                    detail=f"changed on an earlier run ({prior['created_at'][:16]})",
                )
            since = (datetime.now(UTC) - timedelta(days=1)).isoformat()
            recent = self.state.key_synced_since(csp, since)
            if recent is not None:
                # Checked today already. A change made then is why the key is
                # right now, so for this thread it is "already correct".
                result = "UNCHANGED" if recent["result"] in ("SAVED", "UPDATED") else recent["result"]
                return KeySync(
                    result,
                    before=recent["after_edges"] if result == "UNCHANGED" else recent["before_edges"],
                    after=recent["after_edges"],
                    detail=f"already checked today ({recent['result']} at {recent['created_at'][:16]})",
                )

        write = self.developer_key_sync_write and self.send_replies and self.state is not None
        synced = self.developer_key_sync.sync(
            csp,
            service_provider=identity.service_provider,
            reason=f"production 401 on support thread {thread_id}",
            write=write,
        )
        event(
            logger,
            "thread.developer_key_sync",
            thread_id=thread_id,
            csp_code=csp,
            result=synced.result,
            before=synced.before,
            after=synced.after,
            write=write,
            detail=synced.detail,
        )
        if self.state is not None:
            try:
                self.state.record_key_sync(
                    thread_id,
                    message_id=message_id,
                    csp_code=csp,
                    result=synced.result,
                    before=synced.before,
                    after=synced.after,
                    detail=synced.detail,
                )
            except Exception:  # the audit row must not cost the reply
                logger.exception("could not record the developer key sync for %s", thread_id)
        return synced

    def _deliver_key_fixed(
        self,
        thread_id: str,
        thread: Thread,
        context: DiagnosisContext,
        result: DiagnosisResult,
        synced: KeySync,
        degradations: list[str],
    ) -> ThreadOutcome:
        """The "fixed on our side, please retry" reply, through `_deliver`.

        The body is `app.drafting.key_fixed`'s template plus the documented
        reference cURL for the endpoint, never the diagnosis draft -- whose
        findings are about a fault that was ours. The outcome is ``sent`` with
        the change in its detail, which is what tells staff (see
        `escalation.KEY_FIXED_MARK`).
        """
        curl = ""
        name = ""
        docs_url = ""
        if context.endpoint is not None:
            name = context.endpoint.name
            docs_url = context.endpoint.docs_url or ""
            try:
                curl = build_reference_curl(
                    context.endpoint, context.profile, field_values=self.registry.field_values
                )
            except Exception:  # a missing cURL must not cost the reply
                logger.exception("could not build the reference cURL for %s", thread_id)
        draft = build_key_fixed_reply(
            thread.subject, curl=curl, endpoint_name=name, docs_url=docs_url
        )
        delivered = self._deliver(
            thread_id, thread, context, result, draft, degradations, key_fix=synced
        )
        if delivered.outcome == "sent":
            return replace(delivered, detail=f"{escalation.KEY_FIXED_MARK} {synced.summary()}")
        return delivered

    def _worth_composing(self, thread: Thread, request: NormalizedRequest) -> bool:
        """Whether a thread the keyword gate refused should still reach the composer."""
        if self.composer is None:
            return False
        if request.identified_endpoint_path:
            return True
        return ops_topic.mentions_eko(thread)

    def _ask_about_pan_verification(
        self,
        thread_id: str,
        thread: Thread,
        request: NormalizedRequest,
        response: NormalizedResponse | None,
        degradations: list[str],
    ) -> ThreadOutcome | None:
        """The fixed ask for a PAN verification failure during onboarding.

        Owner, 2026-12-07 (Nexone, `1a245b7b6970e053`): a partner wrote that
        retailer onboarding fails with "The bank could not verify this PAN",
        with prose and a portal screenshot only. The keyword gate found no API
        vocabulary and the ask was declined as "names no API call", so the
        partner heard nothing but the holding reply a day later.

        ``None`` -- and so exactly the old path -- unless **all** of: armed
        (`send_replies` and `send_pan_verification_asks`), a store to claim
        in, no request or response in the thread, the partner's own words
        report the failure in an onboarding context, and the thread has never
        been asked before. The last keeps the partner's follow-up on the
        normal path, where a pasted response can be diagnosed.

        No new send site: it is `_ask_for_information`, whose body states no
        finding, with its one-per-thread claim.
        """
        if not (self.send_replies and self.send_pan_verification_asks):
            return None
        if self.state is None:
            return None
        if diagnosable_evidence(request, response) is not None:
            return None
        if not pan_verification.reported(thread):
            return None
        if self.state.information_request(thread_id) is not None:
            return None
        event(logger, "thread.pan_verification_reported", thread_id=thread_id)
        asked = self._ask_for_information(
            thread_id, thread, Trigger.PAN_VERIFICATION_FAILED
        )
        if asked is None:
            return None
        name, detail = asked
        return ThreadOutcome(
            thread_id,
            name,
            detail=detail,
            subject=thread.subject,
            degradations=tuple(degradations),
        )

    def _no_request_fallback(
        self,
        thread_id: str,
        thread: Thread,
        relevance: Relevance,
        degradations: list[str],
    ) -> ThreadOutcome:
        """What a thread with nothing to diagnose gets when the composer is off."""
        # Nothing to diagnose is the clearest case there is for asking
        # rather than staying silent: the partner has told us something is
        # wrong and has not yet told us what they sent. No context exists
        # at this point in the run and none is needed -- there is, by
        # definition, nothing in the thread to subtract from the ask.
        asked = self._ask_for_information(
            thread_id, thread, Trigger.NO_REQUEST_EVIDENCE
        )
        if asked is not None:
            name, detail = asked
            return ThreadOutcome(
                thread_id, name, detail=detail, subject=thread.subject
            )
        # Not while an attachment went unread, for the reason given at the
        # relevance gate above: the request may be in the image we failed on.
        if not _read_failed(degradations):
            self._close_stale(
                thread_id, CLOSED_OUT_OF_SCOPE, "the thread carries nothing to diagnose"
            )
        return ThreadOutcome(
            thread_id,
            "skipped_no_request_evidence",
            detail=_with_unread_attachments(
                f"mentions the Eko API ({relevance.matched!r}) but the thread carries "
                "nothing to diagnose — no request and no response"
                if relevance.matched
                else "the thread carries nothing to diagnose",
                degradations,
            ),
            subject=thread.subject,
            degradations=tuple(degradations),
        )

    # -- the composer ------------------------------------------------------
    def _compose_reply(
        self,
        thread_id: str,
        thread: Thread,
        context: DiagnosisContext,
        result: DiagnosisResult,
        outcome: str,
        why: str,
        recipient: RecipientDecision,
        forbidden: tuple[str, ...],
    ) -> tuple[Draft, SendAuthorisation] | object | None:
        """A composed answer that passed every check, `QUIET`, or ``None``.

        `QUIET` when Claude ran and said ``not_api`` or ``our_end``: the thread
        then gets no ask either.

        ``None`` leaves the thread exactly as it was before the composer
        existed: the refusal is recorded and the ask or the staff notice
        follows. So a composer outage, an exhausted quota, a failed check or a
        model that says "this one is ours" all cost an answer, never a wrong
        one.
        """
        if self.composer is None or self.compose_library is None or self.settings is None:
            return None
        if outcome not in COMPOSABLE_OUTCOMES:
            return None
        if self.compose_budget.exhausted:
            event(logger, "thread.compose_skipped", thread_id=thread_id, reason="budget")
            return None
        self.compose_budget.take()
        composition = compose(
            self.composer,
            self.compose_library,
            thread,
            staging=self.settings.staging_profile(),
            production=self.settings.production_profile(),
            why_no_reply=f"{meaning(outcome)} ({why})" if why else meaning(outcome),
            result=result,
            request_url=context.request.url or "",
        )
        authorisation = None
        if composition.sendable and composition.draft is not None:
            on_topic, topic_detail = self._composed_on_topic(
                thread, context, composition.grounding.endpoint_slug if composition.grounding else ""
            )
            validation = validate_outbound(
                composition.draft.body,
                never_disclose=tuple(
                    dict.fromkeys(
                        (*forbidden, *never_disclose_for(self.settings.production_profile()))
                    )
                ),
            )
            authorisation = should_send_composed(
                grounded=True,
                grounding_detail="",
                draft=composition.draft,
                recipient=recipient,
                validation=validation,
                prior_replies=tuple(
                    m.body for m in thread.messages if m.outbound and not m.is_draft and m.body
                ),
                on_topic=on_topic,
                topic_detail=topic_detail,
            )
        else:
            authorisation = should_send_composed(
                grounded=False,
                grounding_detail=composition.why_not or f"verdict {composition.verdict}",
                draft=composition.draft or Draft(subject="", body="", curls=_NO_CURLS),
                recipient=recipient,
                validation=validate_outbound("", never_disclose=()),
            )
        self._audit_composition(thread_id, result, composition, authorisation)
        if composition.result.ok and composition.verdict in ("not_api", "our_end"):
            return QUIET
        if not authorisation.allowed or composition.draft is None:
            return None
        return composition.draft, authorisation

    def _composed_on_topic(
        self, thread: Thread, context: DiagnosisContext, slug: str
    ) -> tuple[bool, str]:
        """Whether the API Claude answered about is the one the mail is about.

        Owner decision 2026-10-11. Decided from the thread alone, by
        `issue_category.categorise` -- never by the model:

        * the mail names an API (its URL, or the endpoint outright): the answer
          must be about that API or another of the same product -- "call Get
          Operator Parameters before Fetch Bill" is on topic;
        * only words point at a topic: the answer's API must be in that group;
        * nothing points anywhere: there is no question about an API to answer.
        """
        library = self.compose_library
        spec = library.specs.get(slug) if library is not None else None
        if spec is None:
            return False, f"{slug or 'no endpoint'} is not a documented API"
        category = issue_category.categorise(thread, context.request, None, self.registry)
        if category.basis in ("url", "text"):
            named = library.specs.get(category.endpoint_slug) if library is not None else None
            if category.endpoint_slug == slug or (
                named is not None and named.product_id and named.product_id == spec.product_id
            ):
                return True, ""
            return False, (
                f"the mail is about {category.topic} ({category.endpoint_slug}); "
                f"the answer is about {spec.name} ({slug})"
            )
        if category.basis == "keyword":
            if issue_category.endpoint_group(spec) == category.group:
                return True, ""
            return False, (
                f"the mail is about {category.group_label} ({category.topic}); "
                f"the answer is about {spec.name} ({slug})"
            )
        return False, f"nothing in the mail names an API, so {spec.name} is unsupported"

    def _audit_composition(
        self,
        thread_id: str,
        result: DiagnosisResult,
        composition: Composition,
        authorisation: SendAuthorisation,
    ) -> None:
        grounding = composition.grounding
        output = composition.result.output
        event(
            logger,
            "thread.composed",
            thread_id=thread_id,
            verdict=composition.verdict,
            endpoint=str(output.get("endpoint_slug") or ""),
            environment=grounding.environment if grounding else "",
            grounded=bool(grounding and grounding.ok),
            problems=list(grounding.problems[:6]) if grounding else [],
            failed=composition.result.failed_reason,
            decision=str(authorisation.decision),
            models=list(composition.result.models),
            turns=composition.result.turns,
            denials=composition.result.denials,
            summary=str(output.get("summary") or "")[:200],
        )
        if self.state is None:
            return
        try:
            self.state.record_composition(
                thread_id,
                result.diagnosis_id,
                prompt_sha=composition.prompt_sha,
                verdict=composition.verdict,
                endpoint=str(output.get("endpoint_slug") or ""),
                environment=grounding.environment if grounding else "",
                grounded=bool(grounding and grounding.ok),
                problems="; ".join(grounding.problems) if grounding else composition.why_not,
                decision=str(authorisation.decision),
                models=",".join(composition.result.models),
                turns=composition.result.turns,
            )
        except Exception:  # noqa: BLE001 - losing the audit row must not cost the reply
            logger.warning("could not record the composition for %s", thread_id)

    # -- the ask -----------------------------------------------------------
    def _ask_for_information(
        self,
        thread_id: str,
        thread: Thread,
        trigger: Trigger,
        *,
        context: DiagnosisContext | None = None,
    ) -> tuple[str, str] | None:
        """Write to the partner about a thread we could not answer.

        Returns the outcome and detail when this path decided the thread's
        fate, and ``None`` when it did not -- in which case the caller keeps
        whatever outcome it already had. ``None`` is the common answer and the
        safe one: every check below that fails returns it, so a thread that
        earns no ask is recorded exactly as it was before this existed.

        **This is the second of two places in the codebase that calls
        `send_reply`,** and the one that does so on a thread the send gate
        refused. What makes that defensible is that the body states no finding
        -- see `app.drafting.information`. What makes it survivable is the
        claim: one ask per thread, taken before the provider call, on a
        `thread_id` primary key.
        """
        request = build_information_request(
            trigger=trigger, subject=thread.subject, context=context
        )
        if not request.applies:
            event(
                logger,
                "thread.information_request_declined",
                thread_id=thread_id,
                trigger=str(trigger),
                reason=request.declined or "nothing to ask for",
            )
            return None

        # The same outbound sweep every diagnosis passes through. The ask
        # carries no partner value by construction, so this should never fire
        # -- which is exactly why it is here rather than assumed.
        # **Is asking this thread for a request even about what they wrote?**
        #
        # The ask's safety argument is that it states no findings, which makes
        # it hard to be *wrong*. It says nothing about being *relevant*, and on
        # the live mailbox five of seven candidates were threads with no API
        # call in them at all -- a bank-account change, a retailer
        # registration, a backend approval, an e-sign failure, and a partner
        # asking us to send them a public key. "Please send us your request and
        # response" reads to all five as not having been read.
        #
        # Checked here rather than in `app/drafting/information.py`, which is a
        # leaf and may not import the pipeline.
        # Skipped for the PAN-verification ask only: `pan_verification.reported`
        # has already established relevance, and this check is what declined
        # that mail ("names no API call").
        relevance = (
            ask_relevance.AskRelevance(True)
            if trigger is Trigger.PAN_VERIFICATION_FAILED
            else ask_relevance.assess(
                thread.inbound_text(),
                endpoint_resolved=context is not None and context.endpoint is not None,
            )
        )
        if not relevance.worth_asking:
            event(
                logger,
                "thread.information_request_declined",
                thread_id=thread_id,
                trigger=str(trigger),
                reason=relevance.reason,
            )
            return None

        validation = validate_outbound(
            request.body,
            never_disclose=(
                never_disclose(context) if context is not None else never_disclose_for(self.profile)
            ),
        )
        if not validation.ok:
            logger.error(
                "information request for %s failed validation: %s",
                thread_id,
                validation.summary,
            )
            return None

        recipient = recipient_for_thread(thread, thread_id)
        if not recipient.resolved:
            event(
                logger,
                "thread.information_request_declined",
                thread_id=thread_id,
                trigger=str(trigger),
                reason=f"no recipient: {recipient.detail}",
            )
            return None

        asks = ",".join(request.ask_keys)
        event(
            logger,
            "thread.information_request",
            thread_id=thread_id,
            trigger=str(trigger),
            asks=list(request.ask_keys),
            armed=self.send_replies
            and (
                self.send_pan_verification_asks
                if trigger is Trigger.PAN_VERIFICATION_FAILED
                else self.send_information_requests
            ),
            recipient_outcome=str(recipient.outcome),
        )

        # The PAN-verification ask has its own switch, so arming it arms no
        # other ask and arming the others does not arm it. Inline, not a
        # helper: `test_doc_answer_arming` reads this `if` off the AST.
        if not (
            self.send_replies
            and (
                self.send_pan_verification_asks
                if trigger is Trigger.PAN_VERIFICATION_FAILED
                else self.send_information_requests
            )
        ):
            # Composed, checked, and deliberately not delivered -- the dry-run
            # shape `withheld_not_armed` already has. Deliberately **not**
            # claimed: a claim here would consume the one ask this thread gets
            # and the partner would never receive it once the switch went on.
            return (
                "information_request_not_armed",
                (
                    "an information request was composed and not sent "
                    f"(asks: {asks})"
                ),
            )

        if self.state is None:
            event(logger, "thread.information_request_no_state", thread_id=thread_id)
            return None

        claim = self.state.claim_information_request(
            thread_id, trigger_code=str(trigger), asks=asks
        )
        if not claim.granted:
            return (
                "skipped_information_already_requested",
                "this thread has already been asked for details",
            )

        try:
            receipt = self.provider.send_reply(
                thread_id,
                request.subject,
                request.body,
                to=recipient.address,
                cc=recipient.cc,
                in_reply_to=recipient.in_reply_to,
            )
        except AmbiguousSend as exc:
            self.state.record_information_ambiguous(thread_id, exc.detail)
            logger.error(
                "information request result unknown for %s: %s", thread_id, exc.detail
            )
            return ("information_request_result_unknown", exc.detail)
        except (ProviderError, OSError) as exc:
            # Recorded as failed and never re-attempted -- see
            # `claim_information_request` for why this one does not retry.
            self.state.record_information_failed(thread_id, str(exc))
            logger.warning("information request failed for %s: %s", thread_id, exc)
            return ("information_request_failed", f"send failed: {exc}")
        except BaseException as exc:
            self.state.record_information_ambiguous(
                thread_id, f"{type(exc).__name__} during send — delivery unconfirmed"
            )
            logger.exception("information request interrupted for %s", thread_id)
            raise

        if not receipt.ok:
            self.state.record_information_ambiguous(
                thread_id, receipt.detail or "unconfirmed receipt"
            )
            return (
                "information_request_result_unknown",
                receipt.detail or "unconfirmed receipt",
            )

        self.state.record_information_sent(thread_id, receipt.message_id)
        event(
            logger,
            "thread.information_requested",
            thread_id=thread_id,
            trigger=str(trigger),
            asks=list(request.ask_keys),
            provider_message_id=receipt.message_id,
        )
        return ("information_requested", f"asked the partner for: {asks}")

    def _answer_documented_question(
        self,
        thread_id: str,
        thread: Thread,
        *,
        request: NormalizedRequest | None = None,
        response: NormalizedResponse | None = None,
    ) -> tuple[str, str] | None:
        """Answer a thread that asked a question rather than reporting a fault.

        Returns the outcome and detail when this path decided the thread's
        fate, and ``None`` when it did not -- the same contract
        `_ask_for_information` has, and the same reason: every check that fails
        returns ``None``, so a thread earning no answer is recorded exactly as
        it was before this existed.

        **This is the third place in the codebase that calls `send_reply`.**
        The first sends a diagnosis that passed `sendgate.should_send`; the
        second writes precisely because a gate refused, and is defensible
        because it states no findings. This one does state things, so its
        argument has to be narrower and is: every sentence is a projection of
        a hash-pinned document, assembled by template, with no model anywhere
        on the path (`app.drafting.answer`, and `test_documentation_answer`
        asserts it on the AST).

        What it may not do is answer a thread that *does* carry a request --
        that belongs to the diagnosis path, which can contradict what the
        partner actually sent. It is reached only where
        `diagnosable_evidence` found nothing.
        """
        resolution = question.resolve(
            thread.inbound_text(),
            self.registry,
            profile=self.profile,
        )
        if not resolution.answerable:
            return None

        reference, reference_environment = self._reference_profile(request, response)
        curl = ""
        if resolution.endpoint is not None:
            curl = build_reference_curl(
                resolution.endpoint,
                reference,
                field_values=self.registry.field_values,
            )

        answer = build_answer(
            resolution,
            subject=thread.subject,
            curl=curl,
            uat_example=reference_environment == "staging (UAT example)",
        )
        if not answer.applies:
            return None

        validation = validate_outbound(
            answer.body,
            never_disclose=tuple(
                dict.fromkeys(
                    (*never_disclose_for(self.profile), *never_disclose_for(reference))
                )
            ),
        )
        if not validation.ok:
            logger.error(
                "documentation answer for %s failed validation: %s",
                thread_id,
                validation.summary,
            )
            return None

        recipient = recipient_for_thread(thread, thread_id)
        if not recipient.resolved:
            event(
                logger,
                "thread.answer_declined",
                thread_id=thread_id,
                reason=f"no recipient: {recipient.detail}",
            )
            return None

        kinds = ",".join(sorted({str(fact.kind) for fact in answer.facts}))
        slug = resolution.endpoint.slug if resolution.endpoint is not None else ""
        outcome = (
            "answered_from_docs_partial" if answer.partial else "answered_from_docs"
        )
        detail = f"answered from the documentation: {kinds}"
        if answer.unanswered:
            detail += f"; {len(answer.unanswered)} item(s) named as needing a person"

        event(
            logger,
            "thread.documentation_answer",
            thread_id=thread_id,
            answered=kinds,
            endpoint=slug,
            basis=resolution.endpoint_basis,
            open_items=len(answer.unanswered),
            armed=self.send_replies and self.send_doc_answers,
            recipient_outcome=str(recipient.outcome),
            knowledge_version=self.registry.docs_version,
            reference_environment=reference_environment,
        )

        if not (self.send_replies and self.send_doc_answers):
            # Composed, checked, not delivered -- and deliberately **not**
            # claimed, for the reason the ask path records: a claim here would
            # consume the one answer this question gets, and the partner would
            # never receive it once the switch went on.
            return ("answer_not_armed", f"a documentation answer was composed: {kinds}")

        if self.state is None:
            event(logger, "thread.answer_no_state", thread_id=thread_id)
            return None

        print_ = question.fingerprint(resolution, self.registry.docs_version)
        claim = self.state.claim_documentation_answer(
            thread_id,
            fingerprint=print_,
            answered=kinds,
            open_items=len(answer.unanswered),
            endpoint_slug=slug,
            knowledge_version=self.registry.docs_version,
        )
        if not claim.granted:
            return (
                "skipped_question_already_answered",
                "this question has already been answered on this thread",
            )

        try:
            receipt = self.provider.send_reply(
                thread_id,
                answer.subject,
                answer.body,
                to=recipient.address,
                cc=recipient.cc,
                in_reply_to=recipient.in_reply_to,
            )
        except AmbiguousSend as exc:
            self.state.record_answer_ambiguous(thread_id, print_, exc.detail)
            logger.error("answer result unknown for %s: %s", thread_id, exc.detail)
            return ("answer_result_unknown", exc.detail)
        except (ProviderError, OSError) as exc:
            self.state.record_answer_failed(thread_id, print_, str(exc))
            logger.warning("documentation answer failed for %s: %s", thread_id, exc)
            return ("answer_failed", f"send failed: {exc}")
        except BaseException:
            self.state.record_answer_ambiguous(
                thread_id, print_, "interrupted during send — delivery unconfirmed"
            )
            logger.exception("documentation answer interrupted for %s", thread_id)
            raise

        if not receipt.ok:
            self.state.record_answer_ambiguous(
                thread_id, print_, receipt.detail or "unconfirmed receipt"
            )
            return ("answer_result_unknown", receipt.detail or "unconfirmed receipt")

        self.state.record_answer_sent(thread_id, print_, receipt.message_id)
        event(
            logger,
            "thread.answered_from_docs",
            thread_id=thread_id,
            answered=kinds,
            provider_message_id=receipt.message_id,
        )
        return (outcome, detail)

    # -- helpers -----------------------------------------------------------
    def _no_new_evidence(self, thread: Thread) -> bool:
        """We already replied, and the partner's latest message has nothing to diagnose.

        "Replied" means any message of ours *after* the partner first wrote --
        a credentials mail that opens the thread is not a reply. The latest
        message is read on its own, through the same normaliser and the same
        predicate the no-request gate uses, so "nothing to diagnose" has one
        meaning. Its quoted history is stripped by the normaliser, which is
        what keeps our own earlier reply from counting as new evidence.
        """
        messages = [m for m in thread.messages if not m.is_draft]
        first_inbound = next(
            (index for index, m in enumerate(messages) if not m.outbound), None
        )
        if first_inbound is None:
            return False
        if not any(m.outbound for m in messages[first_inbound + 1 :]):
            return False
        latest = next((m for m in reversed(messages) if not m.outbound), None)
        if latest is None:
            return False
        # Without its subject: the subject is the thread's, and an endpoint slug
        # in it ("…for activate-aeps-fingpay") is not something this message
        # added. It made "Pls send the API document as a PDF" read as evidence.
        request, response = normalize_messages(
            [replace(latest, subject="")], self.registry.endpoints(), self._known_prefixes()
        )
        return diagnosable_evidence(request, response) is None

    def _duplicate(
        self,
        thread_id: str,
        thread: Thread,
        context: DiagnosisContext,
        result: DiagnosisResult,
    ) -> ThreadOutcome | None:
        """`skipped_duplicate` when this evidence was already decided, else ``None``.

        One gate for the three exits that record a decision, so none of them
        can be the one that forgets it -- `refused_credentials_not_issued` was.

        **A confirmed send failure is not a decision.** `send_failed` is
        recorded like any outcome, and treating it as final made the next run
        stop here, so `claim_send`'s re-attempt on FAILED was never reached
        and the partner got nothing on the first 403. It is let through while
        `send_retry_pending` says an attempt is left; `claim_send` still takes
        the claim, so a retry is one mail at most and an AMBIGUOUS row -- whose
        processed outcome is `send_result_unknown` -- is never retried.
        """
        if self.state is None:
            return None
        seen = self.state.already_processed(thread_id, result.diagnosis_id)
        if seen is None or _retryable(self.state, seen) or self._composed_now_armed(seen):
            return None
        if _partner_wrote_since(seen, thread):
            # Same evidence, but a new message from the partner: "any update?",
            # or the same cURL pasted again. Decided afresh rather than matched
            # to the old row, so the existing gates answer it -- a reminder
            # reaches `no_new_evidence`, a re-pasted request `repeat_reply` --
            # and whatever they decide is recorded, and escalated, instead of a
            # silent DUPLICATE on every run for the life of the thread.
            event(
                logger,
                "thread.partner_wrote_again",
                thread_id=thread_id,
                previous_outcome=seen.outcome,
            )
            return None
        event(logger, "thread.skipped_duplicate", thread_id=thread_id)
        return ThreadOutcome(
            thread_id,
            "skipped_duplicate",
            result,
            detail=seen.outcome,
            subject=thread.subject,
            environment=str(context.environment.detected),
            partner=_partner_label(context),
        )

    def _holding_reply_ids(self, thread_id: str) -> frozenset[str]:
        """Our holding replies on this thread, which the answered gate must not count."""
        if self.state is None:
            return frozenset()
        try:
            return self.state.holding_reply_message_ids(thread_id)
        except Exception:  # noqa: BLE001 - the gate then behaves as it always did
            logger.warning("could not read the holding replies for thread %s", thread_id)
            return frozenset()

    def _composed_now_armed(self, seen: ProcessedRecord) -> bool:
        """A composed answer held only because composed sending was off, now on.

        `composed_not_armed` records the refusal it was composed over, so the
        next run matched that row and every later one was `skipped_duplicate`:
        the answer never went once the switch was turned on. Re-decided for
        `_TRANSIENT_RETRY_WINDOW` after it was composed, and only on a run that
        can compose and send one, so it cannot re-run Claude every hour on a
        box where composing is off.
        """
        if self.state is None or self.composer is None:
            return False
        if not (self.send_replies and self.send_composed_answers):
            return False
        composed = _instant(self.state.composed_unsent_since(seen.thread_id, seen.diagnosis_id))
        return composed is not None and datetime.now(UTC) - composed < _TRANSIENT_RETRY_WINDOW

    def _answered_by_a_person(self, thread_id: str, replied_by: tuple[str, ...]) -> bool:
        """Whether a sent message that was *not* ours answered the partner.

        Our own mails are recognised by the provider id each send path records.
        Without a store there is nothing to subtract, and nothing to close
        either -- `_close_stale` is a no-op then.
        """
        if not replied_by:
            return False
        if self.state is None:
            return True
        return bool(set(replied_by) - self.state.our_sent_message_ids(thread_id))

    def _reference_profile(
        self,
        request: NormalizedRequest | None,
        response: NormalizedResponse | None,
    ) -> tuple[EnvironmentProfile, str]:
        """The profile a documentation answer's reference cURL is built against.

        `self.profile` is the staging profile on every real run (`factory`
        builds it with `staging_profile()`), so a partner who told us they are
        on production was handed a staging-host command with nothing saying
        so. The thread's own environment verdict decides it now, classified
        the way `context_for` classifies -- against the staging profile, with
        no partner lookup, because a base URL is not a credential and this
        path must not open an SSH tunnel to print one.

        Returns the label for the audit line too. ``staging (UAT example)``
        means nothing established the environment and the command is the
        staging one by default.
        """
        if request is None or self.settings is None:
            return self.profile, f"{self.profile.name} (loaded profile)"
        verdict = build_context(
            request=request,
            profile=self.settings.staging_profile(),
            registry=self.registry,
            response=response,
            advisories=self.advisories,
        ).environment.detected
        if verdict is DetectedEnvironment.PRODUCTION:
            return self.settings.production_profile(), "production"
        if verdict is DetectedEnvironment.STAGING:
            return self.profile, "staging"
        return self.profile, "staging (UAT example)"

    def _known_prefixes(self) -> tuple[str, ...]:
        """The API names a mangled path segment may be snapped back onto (G2).

        Supplied by the pipeline rather than held in `app.evidence.repair`,
        which declares no vocabulary of its own -- that is what keeps a second
        hardcoded copy of the prefixes from existing, which
        `scope.PRODUCTION_PATH_MARKERS` already is.

        **Both environments, always**, even though the environment has not been
        classified yet at this point in `process` -- it cannot be, because
        classification reads the URL this repairs. That is the safe direction:
        a segment equal to *either* name is left alone, and one close to both
        is a near-tie the repair abstains on rather than breaking. Narrowing it
        to one environment is what would let a staging URL be snapped onto the
        production prefix and flip `classify_environment`.

        Without `settings` the loaded profile is the only source, which is the
        pre-production shape and stays correct: one name means the other cannot
        be snapped to at all.
        """
        prefixes = [self.profile.version_prefix]
        if self.settings is not None:
            prefixes.append(self.settings.staging_version_prefix)
            prefixes.append(self.settings.production_version_prefix)
        return known_api_names(*prefixes)

    def _multi_call(
        self, thread: Thread, request: NormalizedRequest
    ) -> list[tuple[DiagnosisContext, DiagnosisResult]] | None:
        """One context and diagnosis per call, or ``None`` for an ordinary ticket.

        `normalize_calls` decides the floor and returns a single fused pair
        below it, so the check here is on what it gave back rather than on a
        second copy of the threshold -- two spellings of "is this a bulk
        audit?" is two answers to one question.
        """
        if request.distinct_calls < 2:
            return None
        calls = normalize_calls(
            list(thread.messages), self.registry.endpoints(), self._known_prefixes()
        )
        if len(calls) < 2:
            return None
        diagnosed = []
        for call_request, call_response in calls:
            context = self._context_for(thread, call_request, call_response)
            diagnosed.append((context, diagnose(context)))
        return diagnosed

    def _answer_each_call(
        self,
        thread_id: str,
        thread: Thread,
        context: DiagnosisContext,
        result: DiagnosisResult,
        calls: list[tuple[DiagnosisContext, DiagnosisResult]],
        degradations: list[str],
    ) -> ThreadOutcome:
        """The bulk-audit path: one reply, one section per call."""
        event(
            logger,
            "thread.diagnosed_each_call",
            thread_id=thread_id,
            diagnosis_id=result.diagnosis_id,
            calls=len(calls),
            endpoints=[c.endpoint_path or "?" for c, _r in calls],
            issues=[len(r.issues) for _c, r in calls],
            degradations=list(degradations),
        )

        duplicate = self._duplicate(thread_id, thread, context, result)
        if duplicate is not None:
            return duplicate

        draft = build_multi_draft(
            calls, subject=thread.subject, allow_our_end=self.allow_our_end_replies
        )
        return self._deliver(
            thread_id, thread, context, result, draft, degradations, calls=calls
        )

    def _probe(
        self, thread_id: str, context: DiagnosisContext, degradations: list[str]
    ) -> DiagnosisContext:
        """Attach our own call's result, or leave the context exactly as it was.

        A probe that raises costs the probe, never the ticket: the diagnosis
        then runs on the partner's evidence alone, which is precisely what it
        did before API testing existed.
        """
        try:
            evidence = run_probe(
                context,
                thread_id=thread_id,
                policy=self.execution_policy,
                transport=self.probe_transport,
                store=self.state,
                armed=self.execute_free_apis,
                production_armed=self.execute_free_apis_production,
                budget=self.probe_budget,
                allow_our_end=self.allow_our_end_replies,
            )
        except Exception as exc:
            logger.exception("thread %s: the API test raised", thread_id)
            degradations.append(f"our own API call could not be made ({type(exc).__name__})")
            return context
        if evidence is None:
            return context
        event(
            logger,
            "thread.probe",
            thread_id=thread_id,
            endpoint=evidence.slug,
            billing=evidence.billing,
            side_effect=evidence.side_effect,
            environment=evidence.environment,
            decision=evidence.decision,
            executed=evidence.executed,
            http_status=evidence.http_status,
            transport=evidence.transport_class,
            policy_version=evidence.policy_version,
        )
        return replace(context, probe=evidence)

    def _context_for(
        self,
        thread: Thread,
        request: NormalizedRequest,
        response: NormalizedResponse | None,
    ) -> DiagnosisContext:
        """Delegated so the CLI and the pipeline classify identically."""
        if self.settings is None:
            # No production configuration loaded. Keeps the pre-production
            # behaviour: a live request is refused, never judged by UAT
            # constants. Used by tests that build an Orchestrator directly.
            return build_context(
                request=request,
                profile=self.profile,
                registry=self.registry,
                response=response,
                advisories=self.advisories,
            )
        return context_for(
            thread=thread,
            request=request,
            response=response,
            settings=self.settings,
            registry=self.registry,
            partners=self.partners,
            provisioning=self.provisioning,
            developer_keys=self.developer_keys,
            advisories=self.advisories,
        )

    def _enrich(self, thread: Thread) -> tuple[Thread, tuple[str, ...]]:
        """Fill in attachment text, by extraction or OCR, and rebuild the thread.

        **Returning a `Thread` rather than a list of messages is the whole
        point.** This used to hand back `list[Message]` and the caller kept the
        original `thread`, so everything downstream that reads
        `thread.inbound_text()` -- the relevance gate and the partner resolver
        -- saw the *un-enriched* attachments, whose `text` is always `None`
        until this runs. A CSP code or an Eko marker present only in an OCR'd
        screenshot or a PDF was therefore invisible to both, while the evidence
        extractor could see it perfectly well: the resolver reported "no
        identifier in the thread" about a thread that named its partner.

        `replace` rather than a hand-built `Message`, because the hand-built one
        omitted `is_draft` and `recipients`. That was latent only because the
        already-answered gate runs before this; it would have become a real bug
        the moment anything after this point read either field.
        """
        degradations: list[str] = []
        enriched: list[Message] = []

        for message in thread.messages:
            if not message.attachments:
                enriched.append(message)
                continue
            attachments = tuple(
                self._read_attachment(message, attachment, degradations)
                for attachment in message.attachments
            )
            enriched.append(replace(message, attachments=attachments))
        return replace(thread, messages=tuple(enriched)), tuple(degradations)

    def _read_attachment(
        self, message: Message, attachment: Attachment, degradations: list[str]
    ) -> Attachment:
        try:
            data = self.provider.get_attachment(message.message_id, attachment)
        except (ProviderError, OSError) as exc:
            degradations.append(_ReadFailure(f"{attachment.filename}: download failed ({exc})"))
            return attachment
        if not data:
            degradations.append(_ReadFailure(f"{attachment.filename}: no content available"))
            return attachment

        outcome = extract(data, max_bytes=self.max_attachment_bytes, filename=attachment.filename)
        if outcome.skipped_reason:
            # A logo or an icon was skipped on purpose; anything else skipped
            # is an attachment whose content we do not know.
            decorative = outcome.kind in IMAGE_KINDS
            degradations.append(
                outcome.skipped_reason if decorative else _ReadFailure(outcome.skipped_reason)
            )
            return attachment

        text = outcome.text
        source = outcome.source
        if outcome.needs_ocr:
            if self.ocr is None:
                degradations.append(_ReadFailure(f"{attachment.filename}: OCR is not configured"))
                return attachment
            cached = self.ocr_cache.get(outcome.digest) if self.ocr_cache else None
            if cached is None and self.ocr_budget.exhausted:
                degradations.append(
                    _ReadFailure(f"{attachment.filename}: OCR budget for this run is exhausted")
                )
                return attachment
            read = transcribe(data, outcome.kind, outcome.digest, self.ocr, self.ocr_cache)
            if cached is None:
                self.ocr_budget.take()
            event(
                logger,
                "attachment.ocr",
                filename=attachment.filename,
                digest=outcome.digest[:12],
                cached=read.cached,
                ok=read.ok,
                # The run log said `ok: true` on all 2,256 OCR events while
                # three images had in fact transcribed to nothing, so "did it
                # succeed" was not a question the log could answer. A length
                # can be read at a glance and a zero cannot hide (G1).
                chars=len(read.text),
            )
            if not read.ok:
                degradations.append(
                    _ReadFailure(f"{attachment.filename}: OCR failed ({read.failed_reason})")
                )
                return attachment
            if not read.has_text:
                # Succeeded and returned nothing usable. Distinct from the
                # branch above because nothing failed: the provider answered,
                # and the answer was blank. Left unrecorded, this set `text=""`
                # and the thread was diagnosed as though the screenshot had
                # never been attached -- so a reply asked for a URL the partner
                # had sent us a picture of.
                degradations.append(
                    _ReadFailure(f"{attachment.filename}: OCR returned no readable text")
                )
                return attachment
            text = read.text

        return Attachment(
            attachment_id=attachment.attachment_id,
            filename=attachment.filename,
            content_type=attachment.content_type,
            text=text,
            source=source,
        )

    def _close_stale(self, thread_id: str, outcome: str, reason: str) -> None:
        """Retire a stale refusal or withhold now that this run knows better.

        A `skipped_*` outcome is not stored, so without this a thread refused on
        one run and then answered by a person in Gmail -- or recognised, on
        better code, as no API ticket at all -- kept its old refusal as its
        latest row, and sat on the "waiting on a person" list for good. Writes
        nothing unless the latest row really is waiting; see
        `StateStore.close_if_waiting`.
        """
        if self.state is not None and self.state.close_if_waiting(thread_id, outcome, reason):
            event(logger, "thread.closed", thread_id=thread_id, outcome=outcome, reason=reason)

    def _remember_contact(self, thread) -> None:
        """Store the subject and partner address the dashboard shows.

        Guarded: this exists so a person can find a thread, and losing it must
        never cost the partner their reply.
        """
        if self.state is None:
            return
        try:
            subject, email = contact_of(thread)
            self.state.record_contact(thread.thread_id, subject, email)
        except Exception:  # noqa: BLE001 - a lost contact must never cost a reply
            logger.warning("could not store the contact for thread %s", thread.thread_id)

    def _remember_inbox(self, thread: Thread) -> None:
        """One row per conversation, and one per email, for the dashboard's counts.

        After the internal-notice gate on purpose: our own staff notices are
        not mail that came in. Guarded like `_remember_contact` -- a count is
        never worth a partner's reply.
        """
        if self.state is None or not thread.messages:
            return
        try:
            first = thread.messages[0]
            self.state.record_inbox_thread(
                thread.thread_id,
                first_message_at=_utc_iso(first.timestamp),
                from_approval_sender=address_of(first.sender) == self.approval_sender,
            )
            # Every email that arrived, not only the first: a partner's third
            # follow-up is a third email somebody has to read.
            received = [
                (message.message_id, _utc_iso(message.timestamp))
                for message in thread.messages
                if not message.is_draft
                and message.message_id
                and address_of(message.sender) != self.mailbox_address
            ]
            self.state.record_inbox_messages(thread.thread_id, received)
            # A first guess from the words alone, never overwriting a better one:
            # threads that stop at "already answered" never reach the full pass.
            category = (
                issue_category.from_approval()
                if self._from_approval_sender(thread)
                else issue_category.from_words(thread)
            )
            self.state.record_category(
                thread.thread_id,
                group=category.group,
                topic=category.topic,
                basis=category.basis,
                only_if_absent=True,
            )
        except Exception:  # noqa: BLE001 - a lost count must never cost a reply
            logger.warning("could not store the inbox row for thread %s", thread.thread_id)

    def category_of(self, thread: Thread) -> issue_category.Category | None:
        """What `_remember_category` would store for ``thread``; ``None`` for our notices.

        For `scripts/backfill_categories.py`, so a backfill categorises with this
        exact logic rather than a copy of it. No OCR: attachments are not read,
        which only costs a screenshot-only thread its endpoint -- it falls to the
        keyword pass. Pure; writes nothing.
        """
        if escalation.is_internal_notice(thread):
            return None
        if self._from_approval_sender(thread):
            return issue_category.from_approval()
        request, response = normalize_messages(
            list(thread.messages), self.registry.endpoints(), self._known_prefixes()
        )
        ops = ops_topic.classify(thread, request, response)
        if ops is not None and ops.also_api_failure:
            ops = None  # categorised by its API half, exactly as `process` does
        return issue_category.categorise(thread, request, ops, self.registry)

    def store_backfill(self, thread: Thread, category: issue_category.Category) -> None:
        """Write the contact, inbox rows and category a run would have written."""
        if self.state is None:
            return
        self._remember_contact(thread)
        self._remember_inbox(thread)
        self.state.record_category(
            thread.thread_id,
            group=category.group,
            topic=category.topic,
            basis=category.basis,
            endpoint_slug=category.endpoint_slug,
            knowledge_version=self.registry.docs_version,
        )

    def _from_approval_sender(self, thread: Thread) -> bool:
        return bool(thread.messages) and (
            address_of(thread.messages[0].sender) == self.approval_sender
        )

    def _remember_category(self, thread: Thread, request, ops) -> None:
        """What the thread is about, from the best evidence this run read.

        Dashboard only -- no gate reads it. Guarded like `_remember_contact`.
        Phase 1's approval threads stay where the early pass put them.
        """
        if self.state is None or self._from_approval_sender(thread):
            return
        try:
            category = issue_category.categorise(thread, request, ops, self.registry)
            self.state.record_category(
                thread.thread_id,
                group=category.group,
                topic=category.topic,
                basis=category.basis,
                endpoint_slug=category.endpoint_slug,
                knowledge_version=self.registry.docs_version,
            )
        except Exception:  # noqa: BLE001 - a lost count must never cost a reply
            logger.warning("could not store the category for thread %s", thread.thread_id)

    def _record(self, thread: Thread, diagnosis_id: str, outcome: str, **kwargs) -> None:
        """Persist one decision, stamped with the knowledge that produced it.

        The stamp is applied **here**, not at the five call sites, and that is
        the point: an outcome recorded without it is a row nobody can reproduce,
        and a call site added tomorrow would forget. `docs_version` is already
        folded into `diagnosis_id`, so this column adds no new behaviour -- it
        makes the version *legible* rather than only hashed, which is what lets
        an operator answer "which knowledge decided this?" without re-deriving
        a fingerprint.

        The partner's latest message id is stamped here for the same reason.
        It is what `_duplicate` compares, and taking the thread rather than its
        id is what makes forgetting it impossible: a row written without it is
        a row that suppresses every later message from that partner.
        """
        if self.state is not None:
            kwargs.setdefault("knowledge_version", self.registry.docs_version)
            kwargs.setdefault("last_inbound_message_id", _latest_inbound_id(thread))
            self.state.record(thread.thread_id, diagnosis_id, outcome, **kwargs)




#: Refusals the composer may try to answer. Each is the rule engine saying "I
#: cannot prove anything", not "this must not be answered". Deliberately absent:
#: `refused_our_end` (owner rule: never reply when the issue is ours),
#: `refused_foreign_credential` and `refused_credentials_not_issued` (a person
#: must decide), `withheld_multiple_partners`, a lookup outage (retried), and
#: every send-safety block (secret containment, validation, recipient, repeat).
COMPOSABLE_OUTCOMES = frozenset(
    {
        "refused_environment_unknown",
        "withheld_unknown_env",
        "withheld_nothing_to_correct",
        "withheld_ambiguous_diagnosis",
        "withheld_endpoint_unplaced",
        "withheld_partner_unresolved",
        "withheld_no_new_evidence",
        "refused_unexplained_response",
    }
)

_NO_CURLS = CurlPair(original="", corrected=None)

#: `_compose_reply`'s answer when Claude judged the thread not ours to answer.
QUIET = object()


def _reply_subject(subject: str) -> str:
    """``Re: <subject>``, once, so a notice chain keeps one subject."""
    return subject if subject.lower().startswith("re:") else f"Re: {subject}"


def _partner_label(context) -> str:
    """Who the credentials were compared against, for the operator log.

    ``NOT_REQUIRED`` on staging rather than blank: every UAT partner shares one
    credential set, so nobody was identified and a blank would read as a
    failure to identify rather than as there being nobody to identify.
    """
    if not context.environment.is_production:
        return "NOT_REQUIRED"
    identity = context.partner.identity
    code = identity.csp_code if identity else ""
    name = identity.display_name if identity else ""
    outcome = str(context.partner.outcome)
    if code and name:
        return f"{code} ({name})"
    return f"{code} [{outcome}]" if code else outcome


#: Claim state -> outcome. Three distinct outcomes, not one "duplicate":
#:
#: * `ALREADY_SENT` is the ordinary, healthy case -- a re-run over a thread we
#:   have answered;
#: * `IN_PROGRESS` is either a concurrent worker or a process that died
#:   mid-send, and the pipeline cannot tell which, so it stops either way;
#: * `AMBIGUOUS` and `ATTEMPTS_EXHAUSTED` are rows nothing automatic will
#:   touch again, which is a different sentence in the operator log and a
#:   different action for the person reading it.
_CLAIM_OUTCOMES = {
    "SENT": "withheld_already_sent",
    "IN_PROGRESS": "withheld_send_in_progress",
    "AMBIGUOUS": "withheld_prior_send_ambiguous",
    "ATTEMPTS_EXHAUSTED": "withheld_send_attempts_exhausted",
    "FAILED": "withheld_send_attempts_exhausted",
}


def _blocked_outcome(authorisation: SendAuthorisation, draft: Draft) -> str:
    """The run outcome for a blocked send.

    `SEND_BLOCKED_REFUSED` keeps the **drafter's** own code, so
    `refused_our_end`, `refused_production` and the rest read in `runs.log`
    exactly as they always have. That is not nostalgia: those codes are what
    the existing alerting and `test_runlog.py` are built on, and renaming a
    live refusal to `withheld_refused` would lose the reason while claiming to
    add one.

    Everything else becomes `withheld_<reason>`, derived from the decision
    rather than listed here -- one spelling of each reason, so a new decision
    cannot arrive without a matching outcome.
    """
    if authorisation.decision is SendDecision.SEND_BLOCKED_REFUSED:
        return f"refused_{draft.refusal_code or 'unknown'}"
    return "withheld_" + str(authorisation.decision).removeprefix("SEND_BLOCKED_").lower()


#: Withholds caused by our own infrastructure, not by the partner's mail. They
#: are decided afresh on every run for `_TRANSIENT_RETRY_WINDOW`, because the
#: diagnosis id does not change when the cause clears: "IP Whitelisting Request
#: – 46550001" was skipped as a duplicate 115 times after the partner database
#: came back (rack, 2026-09-24 → 10-06).
_TRANSIENT_OUTCOMES = frozenset({"withheld_credential_lookup_unavailable"})
_TRANSIENT_RETRY_WINDOW = timedelta(days=7)


def _retryable(state: StateStore, seen: ProcessedRecord) -> bool:
    """Whether ``seen`` is a decision the next run should make again.

    A recorded `send_failed` whose send still has a confirmed-failure retry
    left, or an infrastructure withhold younger than a week.
    """
    if seen.outcome in _TRANSIENT_OUTCOMES:
        decided = _instant(seen.processed_at)
        return decided is not None and datetime.now(UTC) - decided < _TRANSIENT_RETRY_WINDOW
    return seen.outcome == "send_failed" and state.send_retry_pending(
        seen.thread_id, seen.diagnosis_id
    )


def _instant(stamp: str | None) -> datetime | None:
    """An ISO timestamp as an aware instant, or ``None`` when unusable."""
    if not stamp:
        return None
    try:
        parsed = datetime.fromisoformat(stamp)
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def _latest_inbound_id(thread: Thread) -> str | None:
    """The provider id of the partner's latest message, or ``None`` when there is none."""
    latest = next(
        (m for m in reversed(thread.messages) if not m.outbound and not m.is_draft),
        None,
    )
    return latest.message_id if latest is not None and latest.message_id else None


def _partner_wrote_since(seen: ProcessedRecord, thread: Thread) -> bool:
    """Whether the partner has written since ``seen`` was decided.

    A row from before the column existed carries no id. It used to be trusted
    as it always was, on the theory that "their next new message stamps them"
    -- but a duplicate is never recorded, so nothing ever stamped them, and 222
    of 235 rows on the rack (2026-10-06) suppressed every later message from
    their partner for good. Such a row is now compared by time instead: a
    partner message sent after the row was written is a new message.
    """
    if not seen.last_inbound_message_id:
        decided = _instant(seen.processed_at)
        latest = next(
            (m for m in reversed(thread.messages) if not m.outbound and not m.is_draft),
            None,
        )
        sent = _instant(latest.timestamp) if latest is not None else None
        return decided is not None and sent is not None and sent > decided
    latest = _latest_inbound_id(thread)
    return latest is not None and latest != seen.last_inbound_message_id


class _ReadFailure(str):
    """A degradation saying an attachment's content could not be read.

    A `str`, so it goes everywhere a degradation already goes -- the result,
    the log, the operator block -- unchanged. The type is what `_read_failed`
    reads, rather than a pattern over the sentence, which would break the day
    somebody rewords one.
    """

    __slots__ = ()


def _read_failed(degradations: Sequence[str]) -> bool:
    """Whether any attachment on the thread went unread. Never true for a logo."""
    return any(isinstance(note, _ReadFailure) for note in degradations)


def _with_unread_attachments(detail: str, degradations: Sequence[str]) -> str:
    """``detail``, plus a warning when attachments could not be read.

    "Nothing to diagnose" is a claim about the thread; when a screenshot failed
    to download or OCR returned nothing, it is a claim about what we managed to
    read, and the operator deciding whether to look needs the difference.
    """
    if not degradations:
        return detail
    return (
        f"{detail} — but {len(degradations)} attachment problem(s) were recorded "
        "(see degradations), so the request may be in an image we could not read"
    )


def _unplaced_endpoint(context: DiagnosisContext) -> str | None:
    """A stated path that resolved to no documented endpoint.

    Silent in the two cases that are not a gap: a thread that named no path at
    all (there is nothing to place, and `skipped_no_request_evidence` already
    owns the empty case), and one whose endpoint was identified from the text
    rather than the URL -- a console screenshot naming the endpoint resolves
    fine and the URL never mattered.
    """
    if context.endpoint is not None:
        # H8: an endpoint identified from the text can stand in for a URL path
        # that placed nowhere. The reply is then about a different call than the
        # one in the partner's URL, and the log is the only place that says so.
        stated = context.stated_endpoint_path
        if context.endpoint_from_text and stated:
            return (
                f"the endpoint could not be placed from {stated!r}; the reply is about "
                f"{context.endpoint.slug}, identified from the text instead"
            )
        return None
    # `context.endpoint_path`, not `bare_path_of`: that one answers only "is this
    # a *bare* path", by design, and returns empty for a full URL. The context's
    # own accessor is the one built to handle both, and using anything else here
    # would re-create the divergence its docstring records.
    path = context.endpoint_path
    if not path or path == "/":
        return None
    return (
        f"the endpoint could not be placed from {path!r}: every endpoint-scoped "
        "check stayed silent, so this reply covers less than one on a documented path"
    )


def _utc_iso(timestamp: str) -> str:
    """A message's ``Date:`` as UTC ISO-8601, or now when it is missing or junk.

    UTC because every other stamp in the store is, so the dashboard's window
    comparison stays a plain string comparison.
    """
    try:
        parsed = datetime.fromisoformat(timestamp)
    except (TypeError, ValueError):
        return datetime.now(UTC).isoformat()
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC).isoformat()


def _latest_partner_message(thread: Thread):
    """The newest message a partner wrote: not ours, not an unsent draft."""
    for message in reversed(thread.messages):
        if not message.outbound and not message.is_draft:
            return message
    return None


def _answered_after(thread: Thread, partner_message) -> bool:
    """Whether anybody on our side -- the bot or a person -- wrote after it.

    `outbound` covers the whole Eko domain, so a colleague answering from their
    own address counts. An unsent draft does not: the partner never saw it.
    """
    seen = False
    for message in thread.messages:
        if message is partner_message:
            seen = True
            continue
        if seen and message.outbound and not message.is_draft:
            return True
    return False
