"""Processing state, for idempotency -- and, since sending became direct, for
the send lifecycle.

Two tables, and they answer two different questions.

``processed_thread`` answers *have we already dealt with this evidence?* It is
keyed on the thread and the diagnosis fingerprint, so a re-run with unchanged
evidence is a no-op while a partner replying with new details is correctly
treated as new work. It predates direct sending and is unchanged: it is the
cheap gate that keeps the whole pipeline off a thread it has finished with, and
its rows -- including the historical ``drafted`` ones -- still suppress
re-processing exactly as they did.

``send_attempt`` answers *did a mail go out, and may another?* It exists
because the first table cannot: it holds one row per thread-and-diagnosis with
one ``outcome`` string, written **after** the act, so a process that died
mid-send left no trace at all. Under drafting that cost a duplicate draft
somebody deleted. Under direct sending it costs a partner two copies of the
same reply, and there is no deleting that.

**The claim is taken before the send, not after.** That inversion is the whole
design: a row moves to ``IN_PROGRESS`` in its own committed transaction, and
only then is the provider called. A crash between the two leaves the row
``IN_PROGRESS`` forever, which is deliberate -- a stuck row blocks one thread
and is reported by ``--health``, whereas a row that reset itself on the next
run would resend a mail that may already have been delivered. Fail closed
means the residue points at a human.

**A ``SENT`` and an ``AMBIGUOUS`` row are never re-attempted, at all.** A
``FAILED`` one may be, up to :data:`MAX_SEND_ATTEMPTS`, and only because the
provider *stated* the message did not go -- that is the one case where "try
again" cannot duplicate anything.
"""

from __future__ import annotations

import hashlib
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from pathlib import Path

#: How many times a send whose failure the provider *confirmed* may be
#: re-attempted. Two, not more: a second confirmed failure is a condition with
#: a cause, and grinding a third time costs a run and finds nothing. An
#: ambiguous result does not count against this because it never gets here.
MAX_SEND_ATTEMPTS = 2

#: Withholds that mean a reply exists or is mid-flight, so nobody is waiting.
_REPLY_EXISTS = ("withheld_already_sent", "withheld_send_in_progress")

#: The two ways a thread leaves the "waiting on a person" list without a reply
#: from this service. Both are written *over* a stale refusal or withhold,
#: never instead of a decision: a person answered the partner in Gmail, or the
#: thread was never an API ticket at all (billing, onboarding, marketing mail).
#: Before these existed neither could be recorded -- `skipped_*` outcomes are
#: not stored -- so a refusal written on 2026-09-10 stayed the thread's latest
#: row for good, and 12 of the 15 threads on the rack's list were one of these.
CLOSED_ANSWERED_BY_PERSON = "closed_answered_by_person"
CLOSED_OUT_OF_SCOPE = "closed_out_of_scope"
CLOSED_OUTCOMES = (CLOSED_ANSWERED_BY_PERSON, CLOSED_OUT_OF_SCOPE)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS processed_thread (
    thread_id    TEXT NOT NULL,
    diagnosis_id TEXT NOT NULL,
    draft_id     TEXT,
    outcome      TEXT NOT NULL,
    detail       TEXT,
    processed_at TEXT NOT NULL,
    -- The EPS knowledge version this decision was made under, as
    -- `EndpointRegistry.docs_version` reports it. Nullable, because every row
    -- written before Phase 1 has no honest value and a backfilled guess would
    -- be worse than a null: it would assert that an old decision is
    -- reproducible against a version nobody checked it against.
    knowledge_version TEXT,
    PRIMARY KEY (thread_id, diagnosis_id)
);
CREATE INDEX IF NOT EXISTS idx_processed_thread_id ON processed_thread(thread_id);

CREATE TABLE IF NOT EXISTS send_attempt (
    idempotency_key     TEXT PRIMARY KEY,
    thread_id           TEXT NOT NULL,
    diagnosis_id        TEXT NOT NULL,
    -- The provider's id for the message being answered, and its RFC-822
    -- Message-ID. Both are in the audit record because the question asked
    -- afterwards is "which mail was this a reply to?", and the key alone is a
    -- hash that answers nothing.
    source_message_id   TEXT NOT NULL DEFAULT '',
    in_reply_to         TEXT NOT NULL DEFAULT '',
    status              TEXT NOT NULL,
    -- The provider's id for the message it created. Non-empty only on SENT,
    -- and it is the only proof of delivery -- the deliberate opposite of a
    -- draft id, which exists whether or not anything was sent.
    provider_message_id TEXT NOT NULL DEFAULT '',
    -- The send decision that authorised this attempt, for the audit trail.
    decision            TEXT NOT NULL DEFAULT '',
    detail              TEXT NOT NULL DEFAULT '',
    attempts            INTEGER NOT NULL DEFAULT 0,
    created_at          TEXT NOT NULL,
    updated_at          TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_send_attempt_thread ON send_attempt(thread_id);
CREATE INDEX IF NOT EXISTS idx_send_attempt_status ON send_attempt(status);

-- The "we could not work it out, here is what we need" mail.
--
-- `thread_id` is the whole primary key, and that is the point of the table
-- existing at all rather than the ask riding on `send_attempt`. A send is
-- keyed by diagnosis, so a thread legitimately earns a second one when the
-- evidence changes. An ask must not: a partner who replies with a screenshot
-- has changed the diagnosis fingerprint and changed nothing about whether we
-- have already asked them for their CSP code. One row, one thread, for the
-- life of the thread.
CREATE TABLE IF NOT EXISTS information_request (
    thread_id           TEXT PRIMARY KEY,
    trigger_code        TEXT NOT NULL,
    -- The `Ask.key`s, comma separated, so the log can answer "what did we ask
    -- this partner for?" without reconstructing the thread.
    asks                TEXT NOT NULL DEFAULT '',
    status              TEXT NOT NULL,
    provider_message_id TEXT NOT NULL DEFAULT '',
    detail              TEXT NOT NULL DEFAULT '',
    created_at          TEXT NOT NULL,
    updated_at          TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_information_request_status
    ON information_request(status);

-- One documentation answer per thread **per question**, which is the whole
-- reason this is not keyed on `thread_id` alone the way `information_request`
-- is. An ask is a single act: either we needed details or we did not. An
-- answer is not -- a partner who asked about the GSTIN contract in March may
-- ask about a response code in June, on the same thread, and that second
-- question deserves a second answer.
--
-- The fingerprint is over what was *answered*, so re-running a thread whose
-- facts have not changed is a no-op and a genuinely new question is not.
CREATE TABLE IF NOT EXISTS documentation_answer (
    thread_id           TEXT NOT NULL,
    question_fingerprint TEXT NOT NULL,
    -- The `QuestionKind`s answered, comma separated, so the operator log can
    -- say what was answered without rebuilding the thread.
    answered            TEXT NOT NULL DEFAULT '',
    -- How many things were named as needing a person. A partial answer is the
    -- common case and the count is what makes that legible at a glance.
    open_items          INTEGER NOT NULL DEFAULT 0,
    endpoint_slug       TEXT NOT NULL DEFAULT '',
    -- The pinned bundle that produced it. Every claim is traceable to the
    -- snapshot that made it, which is what a documentation answer is for.
    knowledge_version   TEXT NOT NULL DEFAULT '',
    status              TEXT NOT NULL,
    provider_message_id TEXT NOT NULL DEFAULT '',
    detail              TEXT NOT NULL DEFAULT '',
    created_at          TEXT NOT NULL,
    updated_at          TEXT NOT NULL,
    PRIMARY KEY (thread_id, question_fingerprint)
);
CREATE INDEX IF NOT EXISTS idx_documentation_answer_thread
    ON documentation_answer(thread_id);
CREATE INDEX IF NOT EXISTS idx_documentation_answer_status
    ON documentation_answer(status);

-- One row per call **we** made to the EPS API (app/execution/).
--
-- Claimed BEFORE the call, completed after -- the `send_attempt` shape. A
-- `claimed` row with no completion means a run died mid-call, and it is never
-- re-executed: the same thread and the same request reuse what is here, so a
-- thread processed twice calls the API once. `policy_version` is recorded and
-- deliberately NOT in the key: reviewing one entry edits the file, and keying
-- on its hash re-called every thread in the inbox on each review.
--
-- Only a usable response is kept. A call that failed before or around the
-- server (TLS, DNS, refused, timeout, 5xx, degraded upstream) is released, so a
-- later run can try again once the fault clears.
--
-- `response_envelope` is already redacted, and in production already cut to
-- the envelope keys. No credential, signature, timestamp or query value is
-- stored; `request_fingerprint` is a hash over the non-secret inputs.
CREATE TABLE IF NOT EXISTS api_probe (
    thread_id           TEXT NOT NULL,
    request_fingerprint TEXT NOT NULL,
    policy_version      TEXT NOT NULL,
    endpoint_slug       TEXT NOT NULL,
    method              TEXT NOT NULL,
    environment         TEXT NOT NULL,
    status              TEXT NOT NULL,
    transport_class     TEXT NOT NULL DEFAULT '',
    http_status         INTEGER,
    response_envelope   TEXT NOT NULL DEFAULT '',
    knowledge_version   TEXT NOT NULL DEFAULT '',
    attempts            INTEGER NOT NULL DEFAULT 0,
    claimed_at          TEXT NOT NULL,
    completed_at        TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (thread_id, request_fingerprint)
);

-- Who wrote in and about what, so an operator can find a thread on the
-- dashboard without opening Gmail id by id. Owner request, 2026-09-30: until
-- then the store held no subject and no address on purpose, and the dashboard
-- could only show a thread id.
--
-- One row per thread, overwritten by every run that reads it, so it follows
-- the partner's latest message. Deliberately apart from `processed_thread`:
-- a thread is read on runs that record no decision (already answered, not an
-- API ticket), and the row still belongs to it.
-- One staff notice per thread, per partner message, per issue (2026-10-01).
--
-- The notice that tells a person a partner got no reply. Keyed on the
-- partner's message so a thread that stays unanswered across hourly runs is
-- notified once, and a partner who writes again -- still unanswered -- is
-- notified again. `issue` is in the key because a re-decided thread can move
-- from one reason to another, and that is news.
--
-- Claimed before the send, like every other outbound table here. A FAILED row
-- is re-attempted once on a later run (the provider said it did not go); an
-- AMBIGUOUS one never is.
CREATE TABLE IF NOT EXISTS escalation_notice (
    thread_id           TEXT NOT NULL,
    trigger_message_id  TEXT NOT NULL,
    issue               TEXT NOT NULL,
    outcome             TEXT NOT NULL DEFAULT '',
    status              TEXT NOT NULL,
    provider_message_id TEXT NOT NULL DEFAULT '',
    attempts            INTEGER NOT NULL DEFAULT 0,
    detail              TEXT NOT NULL DEFAULT '',
    created_at          TEXT NOT NULL,
    updated_at          TEXT NOT NULL,
    PRIMARY KEY (thread_id, trigger_message_id, issue)
);
CREATE INDEX IF NOT EXISTS idx_escalation_notice_created
    ON escalation_notice(created_at);

-- One staff email chain per partner thread (owner, 2026-10-06).
--
-- The first notice about a partner thread starts a new mail; every later one,
-- for the same issue or a different one, is sent as a reply in that chain. The
-- chain id is the Gmail thread id Gmail handed back for our OWN notice -- never
-- a partner's thread -- and the provider re-checks that the chain holds only
-- notices and staff replies before it replies into it. `subject` is the first
-- notice's subject, reused so the chain stays one conversation.
CREATE TABLE IF NOT EXISTS escalation_chain (
    thread_id         TEXT PRIMARY KEY,
    notice_thread_id  TEXT NOT NULL,
    subject           TEXT NOT NULL,
    created_at        TEXT NOT NULL,
    updated_at        TEXT NOT NULL
);

-- One daily digest per IST day.
CREATE TABLE IF NOT EXISTS escalation_digest (
    day                 TEXT PRIMARY KEY,
    status              TEXT NOT NULL,
    provider_message_id TEXT NOT NULL DEFAULT '',
    detail              TEXT NOT NULL DEFAULT '',
    created_at          TEXT NOT NULL,
    updated_at          TEXT NOT NULL
);

-- One row per composer run (Claude + the eps MCP, added 2026-10-06): what
-- was asked (a hash, never the prompt -- it holds the partner's mail), what
-- came back, what the checks said and what was decided. The answer's own text
-- is not stored: it is in Gmail under the sent message id when it went, and a
-- composed answer that did not go is a draft nobody approved.
CREATE TABLE IF NOT EXISTS composed_answer (
    thread_id    TEXT NOT NULL,
    diagnosis_id TEXT NOT NULL,
    prompt_sha   TEXT NOT NULL,
    verdict      TEXT,
    endpoint     TEXT,
    environment  TEXT,
    grounded     INTEGER NOT NULL,
    problems     TEXT,
    decision     TEXT NOT NULL,
    models       TEXT,
    turns        INTEGER,
    composed_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS thread_contact (
    thread_id     TEXT PRIMARY KEY,
    subject       TEXT NOT NULL DEFAULT '',
    -- The bare address of the latest inbound, non-draft message, lowercased.
    -- Empty when the thread has no inbound message with a sender.
    partner_email TEXT NOT NULL DEFAULT '',
    updated_at    TEXT NOT NULL
);

-- Every conversation a run read from the inbox, once, for the dashboard's
-- "emails received" counts. Written for mail reply3 skips too, which is the
-- point: `processed_thread` only holds threads that reached a decision, so it
-- cannot say how much mail came in. `first_message_at` is the first message's
-- Date in UTC, so a thread counts on the day it arrived, not the day a run
-- happened to read it. `from_approval_sender` marks Phase 1's onboarding mail.
CREATE TABLE IF NOT EXISTS inbox_thread (
    thread_id            TEXT PRIMARY KEY,
    first_message_at     TEXT NOT NULL,
    from_approval_sender INTEGER NOT NULL DEFAULT 0,
    first_seen_at        TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_inbox_thread_first_message
    ON inbox_thread(first_message_at);

-- Every email that arrived, one row per message, for the "emails received"
-- count. Separate from `inbox_thread` because a follow-up is a new email but
-- not a new conversation. Mail sent from the shared mailbox and unsent drafts
-- are never written here.
CREATE TABLE IF NOT EXISTS inbox_message (
    message_id  TEXT PRIMARY KEY,
    thread_id   TEXT NOT NULL,
    received_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_inbox_message_received
    ON inbox_message(received_at);

-- What each conversation is about, for the dashboard's topic counts. One row
-- per thread, latest read wins (a partner can move to a new topic), but it is
-- counted on the day the conversation started, via `inbox_thread`. `basis`
-- says why: url / text / ops / keyword / approval / none. Read by the
-- dashboard only -- no gate reads it, so it can never change a reply.
CREATE TABLE IF NOT EXISTS thread_category (
    thread_id         TEXT PRIMARY KEY,
    grp               TEXT NOT NULL,
    topic             TEXT NOT NULL,
    endpoint_slug     TEXT NOT NULL DEFAULT '',
    basis             TEXT NOT NULL,
    knowledge_version TEXT NOT NULL DEFAULT '',
    updated_at        TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_thread_category_grp ON thread_category(grp);

-- The "we have your email and will get back to you" reply (2026-10-07). One
-- per THREAD, ever: a second "we will get back to you soon" on the same
-- conversation reads worse than none. Claimed BEFORE the provider call, like
-- `information_request`, and never retried on FAILED for the same reason.
-- `message_id` is the partner message it acknowledged, for the audit.
CREATE TABLE IF NOT EXISTS holding_reply (
    thread_id           TEXT PRIMARY KEY,
    message_id          TEXT NOT NULL DEFAULT '',
    status              TEXT NOT NULL,
    provider_message_id TEXT NOT NULL DEFAULT '',
    detail              TEXT NOT NULL DEFAULT '',
    created_at          TEXT NOT NULL,
    updated_at          TEXT NOT NULL
);

-- Every production-401 Developer Key sync (owner, 2026-10-07): what the
-- `server_creds_share` tool found and did, as edges only -- never a key. Read
-- back for three things: a partner message that already caused a change is
-- not synced again (its "please retry" mail is sent from this row instead,
-- so a failed send is not lost); one CSP is synced at most once a day; and
-- the audit of every key this bot changed in ekodb.
CREATE TABLE IF NOT EXISTS developer_key_sync (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    thread_id           TEXT NOT NULL,
    message_id          TEXT NOT NULL DEFAULT '',
    csp_code            TEXT NOT NULL,
    result              TEXT NOT NULL,
    before_edges        TEXT NOT NULL DEFAULT '',
    after_edges         TEXT NOT NULL DEFAULT '',
    detail              TEXT NOT NULL DEFAULT '',
    created_at          TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_developer_key_sync_thread
    ON developer_key_sync (thread_id, message_id);
CREATE INDEX IF NOT EXISTS idx_developer_key_sync_csp
    ON developer_key_sync (csp_code, created_at);

-- A person's verdict on one reply the bot sent (owner, 2026-10-07): was it
-- right? Nobody had ever recorded that, so "how often is the bot correct" had
-- no answer. Keyed on the sent message's provider id -- a thread can carry
-- several replies, and each is judged on its own. Latest verdict wins: a
-- reviewer may change their mind. Written only by the operator API, and only
-- for a message that `send_attempt` records as SENT on that thread.
CREATE TABLE IF NOT EXISTS reply_review (
    provider_message_id TEXT PRIMARY KEY,
    thread_id           TEXT NOT NULL,
    verdict             TEXT NOT NULL CHECK (verdict IN ('right', 'wrong')),
    note                TEXT NOT NULL DEFAULT '',
    reviewer            TEXT NOT NULL DEFAULT '',
    reviewed_at         TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_reply_review_thread ON reply_review (thread_id);

-- Should our team read our server logs for this thread (owner, 2026-10-08)?
--
-- `escalation_facts` decides it for every staff notice, and until now the
-- answer lived only in the notice body, which is never stored. One row per
-- thread x partner message, written on every run that composes the notice --
-- armed or not, because it is a fact about the thread, not a send. Holds the
-- search keys a log search needs and **no credential value**:
-- `credentials_named` lists which credentials the partner wrote, comma-joined,
-- and the values stay in the notice. `checked_*` is a person saying they have
-- looked; a new partner message is a new row, so it opens again.
CREATE TABLE IF NOT EXISTS log_check (
    thread_id           TEXT NOT NULL,
    trigger_message_id  TEXT NOT NULL,
    issue               TEXT NOT NULL,
    outcome             TEXT NOT NULL DEFAULT '',
    check_logs          INTEGER NOT NULL,
    reason              TEXT NOT NULL DEFAULT '',
    call_time           TEXT NOT NULL DEFAULT '',
    call_time_exact     INTEGER NOT NULL DEFAULT 0,
    client_ref_id       TEXT NOT NULL DEFAULT '',
    api_path            TEXT NOT NULL DEFAULT '',
    credentials_named   TEXT NOT NULL DEFAULT '',
    created_at          TEXT NOT NULL,
    updated_at          TEXT NOT NULL,
    checked_at          TEXT,
    checked_by          TEXT NOT NULL DEFAULT '',
    note                TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (thread_id, trigger_message_id)
);
CREATE INDEX IF NOT EXISTS idx_log_check_thread ON log_check (thread_id, created_at);
"""


class SendState(StrEnum):
    """The lifecycle. Every one of these is a state a run can find a row in.

    ``IN_PROGRESS`` is the load-bearing one. It is written *before* the
    provider call, so finding it means either another worker is sending right
    now or a previous one died mid-send. Both answers are "do not send", and
    the pipeline cannot tell them apart -- which is why it does not try.
    """

    IN_PROGRESS = "IN_PROGRESS"
    SENT = "SENT"
    FAILED = "FAILED"
    #: The provider neither confirmed nor denied. Terminal until a human looks.
    AMBIGUOUS = "AMBIGUOUS"


@dataclass(frozen=True, slots=True)
class InformationRecord:
    """One ask, in whatever state it reached."""

    thread_id: str
    trigger_code: str
    asks: str
    status: SendState
    provider_message_id: str
    detail: str
    created_at: str
    updated_at: str


@dataclass(frozen=True, slots=True)
class CategoryRow:
    """One conversation and what it is about. See `StateStore.category_rows`."""

    thread_id: str
    first_message_at: str
    group: str
    topic: str
    endpoint_slug: str
    basis: str


@dataclass(frozen=True, slots=True)
class ThreadTotals:
    """What happened to each thread this box has decided anything about.

    Five counts that **partition** ``seen``, so a dashboard can render them as
    one bar without the parts exceeding the whole. The grain is deliberate:
    ``outcome_counts`` is per decision *row* -- one per thread x diagnosis, so a
    thread re-decided three times is three rows -- and "how many partners did we
    answer" is a question about threads.

    Anchored on ``processed_thread`` rather than on ``send_attempt``. A run that
    died between ``record_sent`` and ``record`` leaves a SENT send with no
    processed row, and such a thread counts here as ``silent`` rather than
    ``answered``. That is the right side to fail on: the same thread is in the
    send backlog, which is where a person will find it, and over-reporting
    answered partners is the error that goes unnoticed.
    """

    #: Distinct threads with at least one decision row.
    seen: int
    #: Of those, with a SENT send: a reply carrying findings went out.
    answered: int
    #: No SENT send, but a SENT information request -- a mail went out carrying
    #: no answer. Neither sent nor unsent, which is why it is its own bucket and
    #: not folded into either neighbour.
    asked: int
    #: Neither, and no reply is owed: the latest row closes the thread, because
    #: a person answered the partner or it was never an API ticket. Counted
    #: apart from ``silent`` so an invoice request or a newsletter is not read
    #: as a partner this service failed -- 12 of the 22 "not answered" on the
    #: rack on 2026-09-23 were these.
    closed: int = 0
    #: None of the above. The partner got nothing from us on that thread.
    silent: int = 0


@dataclass(frozen=True, slots=True)
class ProcessedRecord:
    thread_id: str
    diagnosis_id: str
    draft_id: str | None
    outcome: str
    detail: str | None
    processed_at: str
    #: `None` for every row written before Phase 1, and for a store whose
    #: caller did not supply one. Never inferred from today's snapshot: the
    #: question this column answers is "which knowledge decided *this* row?",
    #: and answering it with the version that happens to be loaded now is how
    #: an audit trail starts lying.
    knowledge_version: str | None = None
    #: The provider id of the partner's latest message when this was decided.
    #: `None` on every row written before 2026-10-01. It is what lets a partner
    #: writing again -- "any update?", the same cURL pasted a second time -- be
    #: read again, rather than matching this row forever: `diagnosis_id` is a
    #: fingerprint of the *evidence*, and a reminder adds none.
    last_inbound_message_id: str | None = None


@dataclass(frozen=True, slots=True)
class ThreadContact:
    thread_id: str
    subject: str
    partner_email: str
    updated_at: str


@dataclass(frozen=True, slots=True)
class SendRecord:
    idempotency_key: str
    thread_id: str
    diagnosis_id: str
    source_message_id: str
    in_reply_to: str
    status: SendState
    provider_message_id: str
    decision: str
    detail: str
    attempts: int
    created_at: str
    updated_at: str
    #: Which of the three send paths this row belongs to: ``reply`` (the
    #: `send_attempt` table), ``information_request`` or
    #: ``documentation_answer``. Only the send backlog produces the other two,
    #: so one list can report a stuck mail whichever path wrote it.
    kind: str = "reply"


#: The `SendRecord.kind` of each send path, as the backlog names it.
KIND_REPLY = "reply"
KIND_INFORMATION_REQUEST = "information_request"
KIND_DOCUMENTATION_ANSWER = "documentation_answer"


@dataclass(frozen=True, slots=True)
class Claim:
    """Whether this process may send, and if not, what is already there."""

    granted: bool
    key: str
    existing: SendRecord | None = None

    @property
    def blocked_because(self) -> str:
        """The existing state's name, or ``""`` when the claim was granted."""
        if self.granted or self.existing is None:
            return ""
        if (
            self.existing.status is SendState.FAILED
            and self.existing.attempts >= MAX_SEND_ATTEMPTS
        ):
            return "ATTEMPTS_EXHAUSTED"
        return str(self.existing.status)


def idempotency_key(thread_id: str, in_reply_to: str, diagnosis_id: str) -> str:
    """A durable key over the three things that make a reply unique.

    All three are needed, and each rules out a real duplicate or a real missed
    reply:

    * **thread** -- the conversation;
    * **the Message-ID being answered** -- so a partner writing again on the
      same thread with the same problem can be answered again, rather than
      being permanently silenced by our first reply. This is the RFC-822 id,
      not the provider's, because it is the one both sides agree on;
    * **the diagnosis fingerprint** -- so a re-run over identical evidence is
      a no-op, which is what makes a retry or a restart safe.

    A hash rather than a joined string: a Message-ID is partner-supplied text
    of unbounded length and arbitrary content, and a primary key built from it
    would be one malformed header away from a storage error on the path that
    prevents duplicate mail.
    """
    material = f"{thread_id}\n{in_reply_to}\n{diagnosis_id}"
    return hashlib.sha256(material.encode("utf-8")).hexdigest()[:32]


PROBE_CLAIMED = "claimed"
PROBE_COMPLETED = "completed"


@dataclass(frozen=True, slots=True)
class ProbeRecord:
    thread_id: str
    request_fingerprint: str
    policy_version: str
    endpoint_slug: str
    method: str
    environment: str
    status: str
    transport_class: str
    http_status: int | None
    response_envelope: str
    attempts: int
    completed_at: str

    @property
    def completed(self) -> bool:
        return self.status == PROBE_COMPLETED


@dataclass(frozen=True, slots=True)
class ReviewRecord:
    provider_message_id: str
    thread_id: str
    verdict: str
    note: str
    reviewer: str
    reviewed_at: str


@dataclass(frozen=True, slots=True)
class LogCheckRecord:
    """One thread's latest answer to "should we read our logs?"."""

    thread_id: str
    trigger_message_id: str
    issue: str
    outcome: str
    check_logs: bool
    reason: str
    call_time: str
    call_time_exact: bool
    client_ref_id: str
    api_path: str
    credentials_named: tuple[str, ...]
    created_at: str
    checked_at: str | None
    checked_by: str
    note: str


#: Which log checks a listing returns. ``open`` is the work queue.
LOG_CHECK_STATES = ("open", "checked", "all")

#: Longest note kept on a log check, for the reason `REVIEW_NOTE_MAX` is short.
LOG_CHECK_NOTE_MAX = 500

#: The two verdicts a reviewer may give. Anything else is refused before SQL.
REVIEW_VERDICTS = ("right", "wrong")

#: Longest note kept. A note is for "why", not for pasting the thread.
REVIEW_NOTE_MAX = 500


class StateStore:
    def __init__(self, path: Path | str) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as connection:
            connection.executescript(_SCHEMA)
            _migrate(connection)
            connection.commit()

    def _connect(self) -> sqlite3.Connection:
        # `isolation_level=None` so the explicit `BEGIN IMMEDIATE` in
        # `claim_send` is the transaction rather than sqlite3's implicit one --
        # with the default, the driver opens a deferred transaction and the
        # write lock is taken too late to serialise two processes racing for
        # one claim.
        connection = sqlite3.connect(self.path, timeout=30, isolation_level=None)
        connection.row_factory = sqlite3.Row
        return connection

    # -- the composer's audit ------------------------------------------------
    def record_composition(
        self,
        thread_id: str,
        diagnosis_id: str,
        *,
        prompt_sha: str,
        verdict: str,
        endpoint: str,
        environment: str,
        grounded: bool,
        problems: str,
        decision: str,
        models: str,
        turns: int,
    ) -> None:
        with closing(self._connect()) as connection:
            connection.execute(
                "INSERT INTO composed_answer (thread_id, diagnosis_id, prompt_sha, verdict, "
                "endpoint, environment, grounded, problems, decision, models, turns, "
                "composed_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    thread_id, diagnosis_id, prompt_sha, verdict, endpoint, environment,
                    int(grounded), problems[:1000], decision, models, turns, _now(),
                ),
            )

    def compositions(self, thread_id: str) -> list[sqlite3.Row]:
        with closing(self._connect()) as connection:
            return connection.execute(
                "SELECT * FROM composed_answer WHERE thread_id = ? ORDER BY composed_at",
                (thread_id,),
            ).fetchall()

    def composed_unsent_since(self, thread_id: str, diagnosis_id: str) -> str | None:
        """When an answer for this diagnosis passed every check and never went, else ``None``.

        The *latest* composition decides, so a re-run whose answer failed a
        check stops the thread being retried. Read by `_duplicate`: a composed
        answer held only because composed sending was off is not a decision,
        and once the switch is on the thread must be decided again -- on the
        rack three partners waited with an approved answer that no run ever
        revisited (1a1255a6502d418b, 2026-10-10).
        """
        with closing(self._connect()) as connection:
            row = connection.execute(
                "SELECT decision, composed_at FROM composed_answer "
                "WHERE thread_id = ? AND diagnosis_id = ? "
                "ORDER BY composed_at DESC LIMIT 1",
                (thread_id, diagnosis_id),
            ).fetchone()
            if row is None or row["decision"] != "SEND_ALLOWED":
                return None
            sent = connection.execute(
                "SELECT 1 FROM send_attempt WHERE thread_id = ? AND diagnosis_id = ? "
                "AND status = ? LIMIT 1",
                (thread_id, diagnosis_id, str(SendState.SENT)),
            ).fetchone()
        return None if sent else row["composed_at"]

    def holding_reply_message_ids(self, thread_id: str) -> frozenset[str]:
        """Provider ids of the holding replies we sent on this thread."""
        with closing(self._connect()) as connection:
            rows = connection.execute(
                "SELECT provider_message_id FROM holding_reply "
                "WHERE thread_id = ? AND provider_message_id <> ''",
                (thread_id,),
            ).fetchall()
        return frozenset(row["provider_message_id"] for row in rows)

    # -- the processed gate (unchanged) ------------------------------------
    def already_processed(self, thread_id: str, diagnosis_id: str) -> ProcessedRecord | None:
        with closing(self._connect()) as connection:
            row = connection.execute(
                "SELECT * FROM processed_thread WHERE thread_id = ? AND diagnosis_id = ?",
                (thread_id, diagnosis_id),
            ).fetchone()
        return _to_record(row) if row else None

    def record(
        self,
        thread_id: str,
        diagnosis_id: str,
        outcome: str,
        *,
        draft_id: str | None = None,
        detail: str | None = None,
        knowledge_version: str | None = None,
        last_inbound_message_id: str | None = None,
    ) -> None:
        """Record what happened to this thread-and-diagnosis.

        ``draft_id`` keeps its name and now carries the *sent* message id. The
        column was deliberately not renamed: a rename means a migration on a
        live database whose only purpose would be cosmetic, and the historical
        rows really do hold draft ids. ``send_attempt.provider_message_id`` is
        where a send is authoritatively recorded; this is the operator's index.
        """
        with closing(self._connect()) as connection:
            connection.execute(
                "INSERT OR REPLACE INTO processed_thread "
                "(thread_id, diagnosis_id, draft_id, outcome, detail, processed_at, "
                "knowledge_version, last_inbound_message_id) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    thread_id,
                    diagnosis_id,
                    draft_id,
                    outcome,
                    detail,
                    _now(),
                    knowledge_version,
                    last_inbound_message_id,
                ),
            )
            connection.commit()

    def history(self, thread_id: str) -> list[ProcessedRecord]:
        with closing(self._connect()) as connection:
            rows = connection.execute(
                "SELECT * FROM processed_thread WHERE thread_id = ? ORDER BY processed_at",
                (thread_id,),
            ).fetchall()
        return [_to_record(row) for row in rows]

    # -- who wrote in ------------------------------------------------------
    def record_contact(self, thread_id: str, subject: str, partner_email: str) -> None:
        """Remember a thread's subject and the partner's address, latest wins."""
        with closing(self._connect()) as connection:
            connection.execute(
                "INSERT OR REPLACE INTO thread_contact "
                "(thread_id, subject, partner_email, updated_at) VALUES (?, ?, ?, ?)",
                (thread_id, subject, partner_email, _now()),
            )
            connection.commit()

    def contacts(self, thread_ids: list[str] | tuple[str, ...]) -> dict[str, ThreadContact]:
        """The stored contact for each id that has one; ids without one are absent."""
        unique = sorted(set(thread_ids))
        if not unique:
            return {}
        found: dict[str, ThreadContact] = {}
        with closing(self._connect()) as connection:
            # Chunked under SQLite's default host-parameter limit.
            for start in range(0, len(unique), 500):
                chunk = unique[start : start + 500]
                marks = ", ".join("?" for _ in chunk)
                rows = connection.execute(
                    f"SELECT * FROM thread_contact WHERE thread_id IN ({marks})", chunk
                ).fetchall()
                for row in rows:
                    found[row["thread_id"]] = ThreadContact(
                        thread_id=row["thread_id"],
                        subject=row["subject"],
                        partner_email=row["partner_email"],
                        updated_at=row["updated_at"],
                    )
        return found

    def threads_without_contact(self) -> list[str]:
        """Decided threads the store has no contact for -- what a backfill reads."""
        with closing(self._connect()) as connection:
            rows = connection.execute(
                "SELECT DISTINCT thread_id FROM processed_thread "
                "WHERE thread_id NOT IN (SELECT thread_id FROM thread_contact) "
                "ORDER BY thread_id"
            ).fetchall()
        return [row["thread_id"] for row in rows]

    # -- the send lifecycle ------------------------------------------------
    def send_record(self, key: str) -> SendRecord | None:
        with closing(self._connect()) as connection:
            row = connection.execute(
                "SELECT * FROM send_attempt WHERE idempotency_key = ?", (key,)
            ).fetchone()
        return _to_send_record(row) if row else None

    def claim_send(
        self,
        key: str,
        *,
        thread_id: str,
        diagnosis_id: str,
        source_message_id: str = "",
        in_reply_to: str = "",
        decision: str = "",
    ) -> Claim:
        """Take the exclusive right to send this reply, or report who has it.

        The whole point is that this is **one committed transaction**, so two
        workers -- two cron runs on two machines, a run and a hand-triggered
        one -- cannot both come away believing they may send. ``BEGIN
        IMMEDIATE`` takes sqlite's write lock at the start rather than on the
        first write, which is what makes the read-then-write below atomic
        across processes; the file lock in ``pipeline.locking`` only excludes
        processes on the *same* machine and so cannot be relied on for this.

        A granted claim leaves the row ``IN_PROGRESS``. The caller must then
        call :meth:`record_sent`, :meth:`record_send_failed` or
        :meth:`record_send_ambiguous` on every path, including the exceptional
        ones -- a claim taken and never resolved is a thread that stops being
        answered, which is the safe failure but still a failure.
        """
        stamp = _now()
        with closing(self._connect()) as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                row = connection.execute(
                    "SELECT * FROM send_attempt WHERE idempotency_key = ?", (key,)
                ).fetchone()
                if row is None:
                    connection.execute(
                        "INSERT INTO send_attempt (idempotency_key, thread_id, diagnosis_id, "
                        "source_message_id, in_reply_to, status, decision, attempts, "
                        "created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?, ?)",
                        (
                            key,
                            thread_id,
                            diagnosis_id,
                            source_message_id,
                            in_reply_to,
                            str(SendState.IN_PROGRESS),
                            decision,
                            stamp,
                            stamp,
                        ),
                    )
                    connection.execute("COMMIT")
                    return Claim(True, key)

                existing = _to_send_record(row)
                if (
                    existing.status is SendState.FAILED
                    and existing.attempts < MAX_SEND_ATTEMPTS
                ):
                    # The provider said it did not send. Re-attempting cannot
                    # duplicate anything, which is why this is the only status
                    # that is not terminal.
                    connection.execute(
                        "UPDATE send_attempt SET status = ?, attempts = attempts + 1, "
                        "decision = ?, updated_at = ? WHERE idempotency_key = ?",
                        (str(SendState.IN_PROGRESS), decision, stamp, key),
                    )
                    connection.execute("COMMIT")
                    return Claim(True, key)

                connection.execute("COMMIT")
                return Claim(False, key, existing)
            except BaseException:
                connection.execute("ROLLBACK")
                raise

    def record_sent(self, key: str, provider_message_id: str, detail: str = "") -> None:
        """The provider named the message it created. The only proof of send."""
        self._finish(key, SendState.SENT, provider_message_id, detail)

    def record_send_failed(self, key: str, detail: str) -> None:
        self._finish(key, SendState.FAILED, "", detail)

    def record_send_ambiguous(self, key: str, detail: str) -> None:
        """The provider neither confirmed nor denied delivery.

        Terminal by design. Nothing automatic reads this row again, because
        every automatic reading of it ends in either "send again" -- which may
        duplicate a delivered mail -- or "give up", which is what this already
        is. A human resolves it by reading the mailbox.
        """
        self._finish(key, SendState.AMBIGUOUS, "", detail)

    def _finish(
        self, key: str, status: SendState, provider_message_id: str, detail: str
    ) -> None:
        with closing(self._connect()) as connection:
            connection.execute(
                "UPDATE send_attempt SET status = ?, provider_message_id = ?, detail = ?, "
                "updated_at = ? WHERE idempotency_key = ?",
                (str(status), provider_message_id, detail, _now(), key),
            )
            connection.commit()

    def send_retry_pending(self, thread_id: str, diagnosis_id: str) -> bool:
        """Whether a confirmed failure on this diagnosis still has an attempt left.

        The one question `processed_thread` cannot answer. A `send_failed` row
        there used to make the next run stop at `skipped_duplicate`, so
        `claim_send`'s re-attempt on FAILED was unreachable from the pipeline:
        a 403 on `messages/send` -- a token minted without `gmail.send` --
        retired the thread on its first try, and it sat on no queue at all.
        Only FAILED counts -- the provider *stated* nothing went. AMBIGUOUS is
        never retried, and `claim_send` still decides; this only lets the
        pipeline get as far as asking it.
        """
        with closing(self._connect()) as connection:
            row = connection.execute(
                "SELECT 1 FROM send_attempt WHERE thread_id = ? AND diagnosis_id = ? "
                "AND status = ? AND attempts < ? LIMIT 1",
                (thread_id, diagnosis_id, str(SendState.FAILED), MAX_SEND_ATTEMPTS),
            ).fetchone()
        return row is not None

    def sent_on_another_thread(self, thread_id: str, diagnosis_id: str) -> str:
        """Another thread this exact diagnosis was already delivered on, or ``""``.

        A partner who writes the same mail twice gets two threads with one
        evidence fingerprint, and on 2026-09-23 both were answered with the
        same reply a second apart. `SENT` only: a failed or ambiguous attempt
        elsewhere is not an answer the partner has.
        """
        with closing(self._connect()) as connection:
            row = connection.execute(
                "SELECT thread_id FROM send_attempt WHERE diagnosis_id = ? AND thread_id <> ? "
                "AND status = ? ORDER BY created_at LIMIT 1",
                (diagnosis_id, thread_id, str(SendState.SENT)),
            ).fetchone()
        return row[0] if row else ""

    def our_sent_message_ids(self, thread_id: str) -> set[str]:
        """Provider ids of every mail this service sent on the thread, by any path.

        So the already-answered gate can tell our own reply, ask,
        documentation answer or holding reply from a person's. All four address
        the partner, and our ask being read as "a person answered" closed a
        withheld thread as `closed_answered_by_person` -- a statement about a
        person nobody made, and one `/stats` then counted twice over.

        The holding reply was missing from this list until 2026-10-11, and it
        did exactly that on the rack: 18 of the first 30 closed their thread
        within the hour, so a partner told "we will get back to you" dropped
        off the waiting queue and was never got back to.
        """
        with closing(self._connect()) as connection:
            rows = connection.execute(
                "SELECT provider_message_id AS id FROM send_attempt "
                "WHERE thread_id = ? AND provider_message_id <> '' "
                "UNION SELECT provider_message_id FROM information_request "
                "WHERE thread_id = ? AND provider_message_id <> '' "
                "UNION SELECT provider_message_id FROM documentation_answer "
                "WHERE thread_id = ? AND provider_message_id <> '' "
                "UNION SELECT provider_message_id FROM holding_reply "
                "WHERE thread_id = ? AND provider_message_id <> ''",
                (thread_id, thread_id, thread_id, thread_id),
            ).fetchall()
        return {row["id"] for row in rows}

    def sends_needing_a_human(self) -> list[SendRecord]:
        """Mails that did not reach the partner and are not known to be on their way.

        Read by ``--health`` and by nothing that decides anything. A stuck
        ``IN_PROGRESS`` row is the cost of claiming before sending, and it is
        only an acceptable cost while something says out loud that it is there
        -- otherwise a crash silently retires one partner's thread and the
        first anyone hears of it is the partner asking again.

        **Every FAILED reply, not only an exhausted one.** A confirmed failure
        with an attempt left is retried by the next run, but until that retry
        succeeds the partner has nothing, and the usual cause -- a token
        minted without `gmail.send` -- fails the retry too. Listing it only
        once exhausted meant a refusal was invisible for the hour that
        mattered.

        **All three send paths.** An ask or a documentation answer that went
        AMBIGUOUS, stuck IN_PROGRESS or FAILED is never re-attempted (see
        `claim_information_request`), and this list read `send_attempt` only,
        so those were reported nowhere. They carry their table in `kind`.
        """
        stuck = (str(SendState.AMBIGUOUS), str(SendState.IN_PROGRESS), str(SendState.FAILED))
        with closing(self._connect()) as connection:
            # A FAILED row with a retry left is superseded by any SENT reply on
            # its thread: the retry went out under a new key (the partner wrote
            # again, so `in_reply_to` moved) and the old row will never be
            # claimed again. Exhausted, AMBIGUOUS and IN_PROGRESS rows stay
            # listed whatever came after -- the first is the provider refusing
            # twice, and the other two may be a copy already in the partner's
            # inbox, which a later send does not settle.
            replies = connection.execute(
                "SELECT * FROM send_attempt s WHERE s.status IN (?, ?, ?) "
                "AND NOT (s.status = ? AND s.attempts < ? AND s.thread_id IN "
                "    (SELECT thread_id FROM send_attempt WHERE status = ?))",
                (*stuck, str(SendState.FAILED), MAX_SEND_ATTEMPTS, str(SendState.SENT)),
            ).fetchall()
            asks = connection.execute(
                "SELECT * FROM information_request WHERE status IN (?, ?, ?)", stuck
            ).fetchall()
            answers = connection.execute(
                "SELECT * FROM documentation_answer WHERE status IN (?, ?, ?)", stuck
            ).fetchall()
        records = [_to_send_record(row) for row in replies]
        records.extend(
            _secondary_send_record(row, KIND_INFORMATION_REQUEST, row["thread_id"])
            for row in asks
        )
        records.extend(
            _secondary_send_record(
                row,
                KIND_DOCUMENTATION_ANSWER,
                f"{row['thread_id']}:{row['question_fingerprint']}",
            )
            for row in answers
        )
        return sorted(records, key=lambda record: record.updated_at)

    def withholds_needing_a_human(self, *, older_than_hours: int = 6) -> list[ProcessedRecord]:
        """Threads the partner got nothing on, and nothing automatic will revisit.

        The gap this closes is the one thread `1a08124d817a0f4a` fell into: a
        send blocked on 2026-09-10, then `skipped_duplicate` on every run for
        four days because the evidence had not changed, so the block was
        correct and invisible at the same time. Nobody learned the partner was
        waiting until they wrote in again and a person answered by hand.

        `skipped_duplicate` is working as designed and is deliberately not
        touched here: re-diagnosing unchanged evidence would produce the same
        block, and re-sending on it would be the duplicate-mail failure the
        table exists to prevent. The fix for an invisible wait is to make it
        visible, not to retry it.

        Selects the **latest** row per thread, so a thread that was withheld
        and later answered -- by a reply, by an ask, or by a person -- drops
        out on its own. Read by `--health` and by the run summary; nothing
        here decides anything.
        """
        cutoff = (datetime.now(UTC) - timedelta(hours=older_than_hours)).isoformat()
        with closing(self._connect()) as connection:
            rows = connection.execute(
                "SELECT p.* FROM processed_thread p "
                "JOIN (SELECT thread_id, MAX(processed_at) AS latest "
                "      FROM processed_thread GROUP BY thread_id) last "
                "  ON last.thread_id = p.thread_id AND last.latest = p.processed_at "
                # `_` is a single-character wildcard in LIKE, hence the escape:
                # unescaped, `withheld_%` also matches an outcome named
                # `withheldsomething`, and a predicate that happens to be right
                # today is how this quietly widens later.
                "WHERE (p.outcome LIKE 'withheld/_%' ESCAPE '/' "
                "       OR p.outcome LIKE 'refused/_%' ESCAPE '/') "
                # Both mean a reply exists or is mid-flight, so no partner is
                # waiting on a person for them.
                "  AND p.outcome NOT IN (?, ?) "
                "  AND p.processed_at <= ? "
                # A reply clears the thread only if it went *after* the latest
                # decision, for the reason given for the ask just below. Until
                # 2026-10-01 this was thread-wide, which was harmless while a
                # partner's reminder was a duplicate nobody re-decided: now it
                # is re-decided, and "we replied once, in September" must not
                # hide a partner who has been chasing since.
                "  AND NOT EXISTS (SELECT 1 FROM send_attempt s "
                "      WHERE s.thread_id = p.thread_id AND s.status = ? "
                "        AND s.updated_at >= p.processed_at) "
                # An ask clears the thread only if it came *after* the latest
                # decision. A partner who answers our ask produces a new
                # diagnosis, and when that one is withheld too they are waiting
                # again -- a thread-wide exclusion hid them for good, since a
                # thread is asked once for its whole life. ISO-8601 UTC stamps
                # from `_now`, so the string comparison is the time comparison.
                "  AND NOT EXISTS (SELECT 1 FROM information_request i "
                "      WHERE i.thread_id = p.thread_id AND i.status = ? "
                "        AND i.updated_at >= p.processed_at) "
                "ORDER BY p.processed_at",
                (*_REPLY_EXISTS, cutoff, str(SendState.SENT), str(SendState.SENT)),
            ).fetchall()
        return [_to_record(row) for row in rows]

    def close_if_waiting(self, thread_id: str, outcome: str, detail: str) -> bool:
        """Close a thread whose latest row is a refusal or a withhold.

        Returns whether it closed anything. A thread whose latest row is not
        waiting -- a reply went out, it was already closed, or it was never
        recorded -- is left alone, so this can be called on every skip without
        writing a row per run.

        The closing row is keyed on the outcome itself as its ``diagnosis_id``,
        which no fingerprint can collide with. Being the newest row is all it
        needs to do: `withholds_needing_a_human` reads the latest row per
        thread, and a partner who writes again produces a diagnosis row that is
        newer still, so a thread that needs a person again reappears on its own.
        That last part was only true when the new message changed the evidence
        until 2026-10-01: a reminder fingerprinted the same, matched the old
        row and was a duplicate. `last_inbound_message_id` is what makes it
        true for every new partner message. The real diagnosis rows are untouched and keep suppressing
        re-processing exactly as before.
        """
        if outcome not in CLOSED_OUTCOMES:
            raise ValueError(f"not a closing outcome: {outcome!r}")
        with closing(self._connect()) as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                latest = connection.execute(
                    "SELECT outcome FROM processed_thread WHERE thread_id = ? "
                    "ORDER BY processed_at DESC LIMIT 1",
                    (thread_id,),
                ).fetchone()
                if latest is None or not is_waiting_outcome(latest["outcome"]):
                    connection.execute("COMMIT")
                    return False
                connection.execute(
                    "INSERT OR REPLACE INTO processed_thread "
                    "(thread_id, diagnosis_id, draft_id, outcome, detail, processed_at) "
                    "VALUES (?, ?, NULL, ?, ?, ?)",
                    (thread_id, outcome, outcome, detail, _now()),
                )
                connection.execute("COMMIT")
                return True
            except BaseException:
                connection.execute("ROLLBACK")
                raise

    def closed_thread_counts(self) -> dict[str, int]:
        """Threads whose latest row closes them, by closing outcome.

        Per thread, not per row, and on the latest row only: a thread closed
        and then reopened by a partner's new message is not closed any more.

        The same exclusions as ``thread_totals().closed``, so the two sum to
        the same number: a closed thread we had already answered or asked is
        counted there as answered or asked, and `/stats` served
        ``closed_threads`` and ``threads_closed`` disagreeing until they did.
        """
        sent = str(SendState.SENT)
        with closing(self._connect()) as connection:
            rows = connection.execute(
                "SELECT p.outcome, COUNT(*) AS n FROM processed_thread p "
                "JOIN (SELECT thread_id, MAX(processed_at) AS latest "
                "      FROM processed_thread GROUP BY thread_id) last "
                "  ON last.thread_id = p.thread_id AND last.latest = p.processed_at "
                "WHERE p.outcome IN (?, ?) "
                "  AND p.thread_id NOT IN "
                "      (SELECT thread_id FROM send_attempt WHERE status = ?) "
                "  AND p.thread_id NOT IN "
                "      (SELECT thread_id FROM information_request WHERE status = ?) "
                "GROUP BY p.outcome",
                (*CLOSED_OUTCOMES, sent, sent),
            ).fetchall()
        return {row["outcome"]: row["n"] for row in rows}

    # -- read-only listings, for the operator API --------------------------
    #
    # Every one of these returns ``(rows, total)`` from **one** ``WHERE``
    # clause. A table that renders rows without a matching count cannot tell
    # "these are the nine refusals" from "these are nine of four hundred", and
    # a count built from a second, separately-written filter is how those two
    # quietly stop agreeing. Nothing here writes, and nothing here creates the
    # database: a read must never be the reason a state store exists.

    def list_processed(
        self,
        *,
        outcome: str | None = None,
        outcome_prefix: str | None = None,
        thread_id: str | None = None,
        outcome_not_prefixes: tuple[str, ...] = (),
        outcome_not_in: tuple[str, ...] = (),
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[ProcessedRecord], int]:
        """Decisions, newest first, with their total under the same ``WHERE``.

        ``outcome_not_prefixes`` and ``outcome_not_in`` express a *complement*:
        everything this service's vocabulary does not name. That is what the
        `other` family actually means, and without it a filter for it has to be
        either refused or -- as it was until 2026-09-18 -- silently ignored,
        returning an unfiltered page carrying the full total.
        """
        where, params = _filters(
            ("outcome = ?", outcome),
            (
                f"outcome LIKE ? ESCAPE '{_LIKE_ESCAPE}'",
                _like_prefix(outcome_prefix) if outcome_prefix else None,
            ),
            ("thread_id = ?", thread_id),
            *[
                (f"outcome NOT LIKE ? ESCAPE '{_LIKE_ESCAPE}'", _like_prefix(prefix))
                for prefix in outcome_not_prefixes
            ],
            *[("outcome <> ?", code) for code in outcome_not_in],
        )
        with closing(self._connect()) as connection:
            total = connection.execute(
                f"SELECT COUNT(*) FROM processed_thread {where}", params
            ).fetchone()[0]
            rows = connection.execute(
                f"SELECT * FROM processed_thread {where} "
                "ORDER BY processed_at DESC LIMIT ? OFFSET ?",
                (*params, limit, offset),
            ).fetchall()
        return [_to_record(row) for row in rows], total

    def thread_totals(self) -> ThreadTotals:
        """Answered / asked / closed / silent, per thread. See ``ThreadTotals``.

        Four statements on one connection rather than one clever join: each
        reads as the sentence it implements, and ``silent`` is computed in
        Python precisely so the four provably partition ``seen`` instead of
        being three counts that ought to add up.
        """
        sent = str(SendState.SENT)
        with closing(self._connect()) as connection:
            seen = connection.execute(
                "SELECT COUNT(DISTINCT thread_id) FROM processed_thread"
            ).fetchone()[0]
            answered = connection.execute(
                "SELECT COUNT(DISTINCT thread_id) FROM processed_thread "
                "WHERE thread_id IN (SELECT thread_id FROM send_attempt WHERE status = ?)",
                (sent,),
            ).fetchone()[0]
            asked = connection.execute(
                "SELECT COUNT(DISTINCT thread_id) FROM processed_thread "
                "WHERE thread_id IN "
                "      (SELECT thread_id FROM information_request WHERE status = ?) "
                "  AND thread_id NOT IN "
                "      (SELECT thread_id FROM send_attempt WHERE status = ?)",
                (sent, sent),
            ).fetchone()[0]
            closed = connection.execute(
                "SELECT COUNT(*) FROM processed_thread p "
                "JOIN (SELECT thread_id, MAX(processed_at) AS latest "
                "      FROM processed_thread GROUP BY thread_id) last "
                "  ON last.thread_id = p.thread_id AND last.latest = p.processed_at "
                "WHERE p.outcome IN (?, ?) "
                "  AND p.thread_id NOT IN "
                "      (SELECT thread_id FROM send_attempt WHERE status = ?) "
                "  AND p.thread_id NOT IN "
                "      (SELECT thread_id FROM information_request WHERE status = ?)",
                (*CLOSED_OUTCOMES, sent, sent),
            ).fetchone()[0]
        return ThreadTotals(
            seen=seen,
            answered=answered,
            asked=asked,
            closed=closed,
            silent=seen - answered - asked - closed,
        )

    def record_inbox_thread(
        self, thread_id: str, *, first_message_at: str, from_approval_sender: bool
    ) -> None:
        """Note a conversation the inbox held. Idempotent: the first sighting wins."""
        with closing(self._connect()) as connection:
            connection.execute(
                "INSERT OR IGNORE INTO inbox_thread "
                "(thread_id, first_message_at, from_approval_sender, first_seen_at) "
                "VALUES (?, ?, ?, ?)",
                (thread_id, first_message_at, int(from_approval_sender), _now()),
            )
            connection.commit()

    def record_inbox_messages(
        self, thread_id: str, messages: list[tuple[str, str]]
    ) -> None:
        """Note each ``(message_id, received_at)`` once; a re-read changes nothing."""
        if not messages:
            return
        with closing(self._connect()) as connection:
            connection.executemany(
                "INSERT OR IGNORE INTO inbox_message (message_id, thread_id, received_at) "
                "VALUES (?, ?, ?)",
                [(message_id, thread_id, at) for message_id, at in messages],
            )
            connection.commit()

    def record_category(
        self,
        thread_id: str,
        *,
        group: str,
        topic: str,
        basis: str,
        endpoint_slug: str = "",
        knowledge_version: str = "",
        only_if_absent: bool = False,
    ) -> None:
        """Store what a thread is about. ``only_if_absent`` never overwrites.

        The early, subject-only guess is written with it, so a thread that stops
        at "already answered" on a later run cannot replace a category its
        endpoint once proved with a keyword hunch.
        """
        verb = "INSERT OR IGNORE" if only_if_absent else "INSERT OR REPLACE"
        with closing(self._connect()) as connection:
            connection.execute(
                f"{verb} INTO thread_category "
                "(thread_id, grp, topic, endpoint_slug, basis, knowledge_version, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (thread_id, group, topic, endpoint_slug, basis, knowledge_version, _now()),
            )
            connection.commit()

    def category_rows(
        self, since: str, *, group: str | None = None, topic: str | None = None
    ) -> list[CategoryRow]:
        """Every conversation that started at or after ``since``, with its category.

        Anchored on `inbox_thread`, so the total is the "conversations arrived"
        number the dashboard already shows; a thread never categorised reads as
        ``other``. Newest conversation first.
        """
        where = ["i.first_message_at >= ?"]
        params: list[str] = [since]
        if group:
            where.append("COALESCE(c.grp, 'other') = ?")
            params.append(group)
        if topic:
            where.append("COALESCE(c.topic, 'Not matched') = ?")
            params.append(topic)
        with closing(self._connect()) as connection:
            rows = connection.execute(
                "SELECT i.thread_id, i.first_message_at, "
                "       COALESCE(c.grp, 'other') AS grp, "
                "       COALESCE(c.topic, 'Not matched') AS topic, "
                "       COALESCE(c.endpoint_slug, '') AS endpoint_slug, "
                "       COALESCE(c.basis, 'none') AS basis "
                "FROM inbox_thread i LEFT JOIN thread_category c ON c.thread_id = i.thread_id "
                f"WHERE {' AND '.join(where)} "
                "ORDER BY i.first_message_at DESC",
                params,
            ).fetchall()
        return [
            CategoryRow(
                thread_id=row["thread_id"],
                first_message_at=row["first_message_at"],
                group=row["grp"],
                topic=row["topic"],
                endpoint_slug=row["endpoint_slug"],
                basis=row["basis"],
            )
            for row in rows
        ]

    def reply_status_sets(self) -> tuple[set[str], set[str]]:
        """(answered, asked) thread ids: a SENT reply or doc answer, and a SENT ask.

        An ask is not an answer, so a thread in both counts as answered only.
        """
        sent = str(SendState.SENT)
        with closing(self._connect()) as connection:
            answered = {
                row[0]
                for row in connection.execute(
                    "SELECT thread_id FROM send_attempt WHERE status = ? "
                    "UNION SELECT thread_id FROM documentation_answer WHERE status = ?",
                    (sent, sent),
                )
            }
            asked = {
                row[0]
                for row in connection.execute(
                    "SELECT thread_id FROM information_request WHERE status = ?", (sent,)
                )
            }
        return answered, asked - answered

    def staff_notified_threads(self) -> set[str]:
        """Threads a staff notice actually went out for. Account mail lands here."""
        with closing(self._connect()) as connection:
            return {
                row[0]
                for row in connection.execute(
                    "SELECT DISTINCT thread_id FROM escalation_notice WHERE status = ?",
                    (str(SendState.SENT),),
                )
            }

    def holding_candidates(self, *, received_after: str, received_before: str) -> list[str]:
        """Threads whose latest email came in inside the window and got no holding reply.

        Only threads the pipeline treated as a partner's request: a decision row
        exists, or the thread was routed as account mail (`basis = 'ops'`). A
        newsletter or a keyword-only guess is never a candidate. Whether anybody
        answered since is NOT decided here -- the store cannot see a person's
        reply in Gmail -- so the caller re-reads each thread before writing.
        """
        with closing(self._connect()) as connection:
            rows = connection.execute(
                "SELECT m.thread_id, MAX(m.received_at) AS latest FROM inbox_message m "
                "WHERE m.thread_id NOT IN (SELECT thread_id FROM holding_reply) "
                "  AND (m.thread_id IN (SELECT thread_id FROM processed_thread) "
                "       OR m.thread_id IN "
                "          (SELECT thread_id FROM thread_category WHERE basis = 'ops')) "
                "GROUP BY m.thread_id "
                "HAVING latest >= ? AND latest < ? "
                "ORDER BY latest",
                (received_after, received_before),
            ).fetchall()
        return [row["thread_id"] for row in rows]

    def claim_holding_reply(self, thread_id: str, *, message_id: str) -> Claim:
        """Take the one holding reply this thread gets. See the table comment."""
        stamp = _now()
        with closing(self._connect()) as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                row = connection.execute(
                    "SELECT 1 FROM holding_reply WHERE thread_id = ?", (thread_id,)
                ).fetchone()
                if row is not None:
                    connection.execute("COMMIT")
                    return Claim(False, thread_id, None)
                connection.execute(
                    "INSERT INTO holding_reply (thread_id, message_id, status, "
                    "created_at, updated_at) VALUES (?, ?, ?, ?, ?)",
                    (thread_id, message_id, str(SendState.IN_PROGRESS), stamp, stamp),
                )
                connection.execute("COMMIT")
                return Claim(True, thread_id)
            except BaseException:
                connection.execute("ROLLBACK")
                raise

    def record_holding(
        self, thread_id: str, status: SendState, *, message_id: str = "", detail: str = ""
    ) -> None:
        with closing(self._connect()) as connection:
            connection.execute(
                "UPDATE holding_reply SET status = ?, provider_message_id = ?, detail = ?, "
                "updated_at = ? WHERE thread_id = ?",
                (str(status), message_id, detail[:500], _now(), thread_id),
            )
            connection.commit()

    # -- the production-401 Developer Key sync ------------------------------
    def record_key_sync(
        self,
        thread_id: str,
        *,
        message_id: str,
        csp_code: str,
        result: str,
        before: str = "",
        after: str = "",
        detail: str = "",
    ) -> None:
        with closing(self._connect()) as connection:
            connection.execute(
                "INSERT INTO developer_key_sync (thread_id, message_id, csp_code, result, "
                "before_edges, after_edges, detail, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (thread_id, message_id, csp_code, result, before, after, detail[:500], _now()),
            )

    def key_change_for(self, thread_id: str, message_id: str) -> sqlite3.Row | None:
        """The sync that changed ekodb for this partner message, if one did."""
        with closing(self._connect()) as connection:
            return connection.execute(
                "SELECT * FROM developer_key_sync WHERE thread_id = ? AND message_id = ? "
                "AND result IN ('SAVED', 'UPDATED') ORDER BY id DESC LIMIT 1",
                (thread_id, message_id),
            ).fetchone()

    def key_synced_since(self, csp_code: str, since: str) -> sqlite3.Row | None:
        """The latest sync for ``csp_code`` that reached a verdict at or after ``since``.

        A run that never reached 3scale (busy, failed, not configured) does not
        count, so it does not use up the partner's daily check.
        """
        with closing(self._connect()) as connection:
            return connection.execute(
                "SELECT * FROM developer_key_sync WHERE csp_code = ? AND created_at >= ? "
                "AND result IN ('SAVED', 'UPDATED', 'UNCHANGED', 'WOULD_SAVE', "
                "'WOULD_UPDATE', 'REFUSED') ORDER BY id DESC LIMIT 1",
                (csp_code, since),
            ).fetchone()

    def holding_status_counts(self) -> dict[str, int]:
        with closing(self._connect()) as connection:
            rows = connection.execute(
                "SELECT status, COUNT(*) AS n FROM holding_reply GROUP BY status"
            ).fetchall()
        return {row["status"]: row["n"] for row in rows}

    def period_counts(self, since: str) -> dict[str, int]:
        """What happened at or after ``since`` (ISO-8601 UTC), for the period table.

        ``threads_handled`` is distinct threads with a decision in the window.
        ``replies_sent`` counts delivered mails that carried an answer -- a
        findings reply or a documentation answer -- by when they went out;
        ``asks_sent`` counts the "here is what we need" mails apart, because an
        ask is not a reply. ``updated_at`` is the send time: a SENT row is
        never written again.
        """
        sent = str(SendState.SENT)
        with closing(self._connect()) as connection:
            handled = connection.execute(
                "SELECT COUNT(DISTINCT thread_id) FROM processed_thread WHERE processed_at >= ?",
                (since,),
            ).fetchone()[0]
            replies = connection.execute(
                "SELECT COUNT(*) FROM send_attempt WHERE status = ? AND updated_at >= ?",
                (sent, since),
            ).fetchone()[0]
            answers = connection.execute(
                "SELECT COUNT(*) FROM documentation_answer WHERE status = ? AND updated_at >= ?",
                (sent, since),
            ).fetchone()[0]
            asks = connection.execute(
                "SELECT COUNT(*) FROM information_request WHERE status = ? AND updated_at >= ?",
                (sent, since),
            ).fetchone()[0]
            inbox = connection.execute(
                "SELECT COUNT(*), "
                "       COALESCE(SUM(from_approval_sender), 0), "
                "       COALESCE(SUM(from_approval_sender = 0 AND thread_id IN "
                "                    (SELECT thread_id FROM processed_thread)), 0) "
                "FROM inbox_thread WHERE first_message_at >= ?",
                (since,),
            ).fetchone()
            messages = connection.execute(
                "SELECT COUNT(*) FROM inbox_message WHERE received_at >= ?", (since,)
            ).fetchone()[0]
        received, creds_share, partner = inbox
        return {
            # Conversations that came in, split three ways that always add up:
            # Phase 1 approvals, partner tickets reply3 decided on, and the rest.
            # Every email, follow-ups included. Not a partition of anything.
            "messages_received": messages,
            "emails_received": received,
            "creds_share": creds_share,
            "partner_tickets": partner,
            "other": received - creds_share - partner,
            "threads_handled": handled,
            "replies_sent": replies + answers,
            "asks_sent": asks,
        }

    def list_sends(
        self,
        *,
        status: str | None = None,
        thread_id: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[SendRecord], int]:
        where, params = _filters(("status = ?", status), ("thread_id = ?", thread_id))
        with closing(self._connect()) as connection:
            total = connection.execute(
                f"SELECT COUNT(*) FROM send_attempt {where}", params
            ).fetchone()[0]
            rows = connection.execute(
                f"SELECT * FROM send_attempt {where} ORDER BY updated_at DESC LIMIT ? OFFSET ?",
                (*params, limit, offset),
            ).fetchall()
        return [_to_send_record(row) for row in rows], total

    def outcome_counts(self) -> dict[str, int]:
        """How many threads ended in each outcome, ever. The dashboard's headline."""
        with closing(self._connect()) as connection:
            rows = connection.execute(
                "SELECT outcome, COUNT(*) AS n FROM processed_thread GROUP BY outcome"
            ).fetchall()
        return {row["outcome"]: row["n"] for row in rows}

    def send_status_counts(self) -> dict[str, int]:
        with closing(self._connect()) as connection:
            rows = connection.execute(
                "SELECT status, COUNT(*) AS n FROM send_attempt GROUP BY status"
            ).fetchall()
        return {row["status"]: row["n"] for row in rows}

    def last_processed_at(self) -> str | None:
        """When this box last decided anything. ``None`` on an untouched store.

        The single most useful number on a dashboard: a pipeline whose cron has
        been wedged since Tuesday looks, by every other measure here, exactly
        like one with a quiet mailbox.

        A **closing** row is not a decision and is left out. It is bookkeeping
        written over an old one -- by hand with `scripts/close_thread.py`, or by
        a run that only skipped -- and counting it made the board read "Last
        decision: 3 min ago" at 19:13 on 2026-09-23, the moment twelve threads
        were closed by an operator, on a box whose last diagnosis was at 18:00.
        """
        with closing(self._connect()) as connection:
            row = connection.execute(
                "SELECT MAX(processed_at) AS at FROM processed_thread "
                "WHERE outcome NOT IN (?, ?)",
                CLOSED_OUTCOMES,
            ).fetchone()
        return row["at"] if row and row["at"] else None

    # -- staff notices (escalation) ----------------------------------------
    def claim_escalation(
        self, thread_id: str, trigger_message_id: str, issue: str, *, outcome: str = ""
    ) -> bool:
        """Take the right to send this one notice. False when it is not ours to send.

        Granted for a new key, and for a FAILED row with an attempt left -- the
        provider said that notice did not go, so a second try cannot duplicate
        it. Never for SENT, IN_PROGRESS or AMBIGUOUS.
        """
        stamp = _now()
        with closing(self._connect()) as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                row = connection.execute(
                    "SELECT status, attempts FROM escalation_notice "
                    "WHERE thread_id = ? AND trigger_message_id = ? AND issue = ?",
                    (thread_id, trigger_message_id, issue),
                ).fetchone()
                if row is None:
                    connection.execute(
                        "INSERT INTO escalation_notice (thread_id, trigger_message_id, "
                        "issue, outcome, status, attempts, created_at, updated_at) "
                        "VALUES (?, ?, ?, ?, ?, 1, ?, ?)",
                        (
                            thread_id,
                            trigger_message_id,
                            issue,
                            outcome,
                            str(SendState.IN_PROGRESS),
                            stamp,
                            stamp,
                        ),
                    )
                    connection.execute("COMMIT")
                    return True
                if (
                    row["status"] == str(SendState.FAILED)
                    and row["attempts"] < MAX_SEND_ATTEMPTS
                ):
                    connection.execute(
                        "UPDATE escalation_notice SET status = ?, attempts = attempts + 1, "
                        "updated_at = ? WHERE thread_id = ? AND trigger_message_id = ? "
                        "AND issue = ?",
                        (str(SendState.IN_PROGRESS), stamp, thread_id, trigger_message_id, issue),
                    )
                    connection.execute("COMMIT")
                    return True
                connection.execute("COMMIT")
                return False
            except BaseException:
                connection.execute("ROLLBACK")
                raise

    def finish_escalation(
        self,
        thread_id: str,
        trigger_message_id: str,
        issue: str,
        status: SendState,
        *,
        provider_message_id: str = "",
        detail: str = "",
    ) -> None:
        with closing(self._connect()) as connection:
            connection.execute(
                "UPDATE escalation_notice SET status = ?, provider_message_id = ?, "
                "detail = ?, updated_at = ? "
                "WHERE thread_id = ? AND trigger_message_id = ? AND issue = ?",
                (
                    str(status),
                    provider_message_id,
                    detail,
                    _now(),
                    thread_id,
                    trigger_message_id,
                    issue,
                ),
            )
            connection.commit()

    def escalation_chain(self, thread_id: str) -> sqlite3.Row | None:
        """The staff email chain for this partner thread, or ``None`` before its first notice."""
        with closing(self._connect()) as connection:
            return connection.execute(
                "SELECT * FROM escalation_chain WHERE thread_id = ?", (thread_id,)
            ).fetchone()

    def remember_escalation_chain(
        self, thread_id: str, notice_thread_id: str, subject: str
    ) -> None:
        """Record (or move) the staff chain for a partner thread.

        ``notice_thread_id`` must be the thread Gmail reported for a notice we
        just sent -- the one place it may come from.
        """
        stamp = _now()
        with closing(self._connect()) as connection:
            connection.execute(
                "INSERT INTO escalation_chain (thread_id, notice_thread_id, subject, "
                "created_at, updated_at) VALUES (?, ?, ?, ?, ?) "
                "ON CONFLICT(thread_id) DO UPDATE SET notice_thread_id = excluded.notice_thread_id, "
                "subject = excluded.subject, updated_at = excluded.updated_at",
                (thread_id, notice_thread_id, subject, stamp, stamp),
            )
            connection.commit()

    def escalations_since(self, since: str) -> list[sqlite3.Row]:
        """Notices created at or after ``since`` (ISO-8601 UTC), oldest first."""
        with closing(self._connect()) as connection:
            return connection.execute(
                "SELECT * FROM escalation_notice WHERE created_at >= ? ORDER BY created_at",
                (since,),
            ).fetchall()

    def latest_outcome(self, thread_id: str) -> str | None:
        """The outcome of the thread's newest decision row, or ``None``."""
        with closing(self._connect()) as connection:
            row = connection.execute(
                "SELECT outcome FROM processed_thread WHERE thread_id = ? "
                "ORDER BY processed_at DESC LIMIT 1",
                (thread_id,),
            ).fetchone()
        return row["outcome"] if row else None

    def sent_anything_since(self, thread_id: str, since: str) -> bool:
        """Whether a reply, an ask or a documentation answer went on the thread since ``since``."""
        sent = str(SendState.SENT)
        with closing(self._connect()) as connection:
            for table in ("send_attempt", "information_request", "documentation_answer"):
                row = connection.execute(
                    f"SELECT 1 FROM {table} WHERE thread_id = ? AND status = ? "
                    "AND updated_at >= ? LIMIT 1",
                    (thread_id, sent, since),
                ).fetchone()
                if row is not None:
                    return True
        return False

    def information_requests_since(self, since: str) -> int:
        with closing(self._connect()) as connection:
            row = connection.execute(
                "SELECT COUNT(*) AS n FROM information_request "
                "WHERE status = ? AND updated_at >= ?",
                (str(SendState.SENT), since),
            ).fetchone()
        return int(row["n"]) if row else 0

    def claim_digest(self, day: str) -> bool:
        """Take today's digest. A FAILED one may be taken again; anything else may not."""
        stamp = _now()
        with closing(self._connect()) as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                row = connection.execute(
                    "SELECT status FROM escalation_digest WHERE day = ?", (day,)
                ).fetchone()
                if row is not None and row["status"] != str(SendState.FAILED):
                    connection.execute("COMMIT")
                    return False
                connection.execute(
                    "INSERT OR REPLACE INTO escalation_digest "
                    "(day, status, created_at, updated_at) VALUES (?, ?, ?, ?)",
                    (day, str(SendState.IN_PROGRESS), stamp, stamp),
                )
                connection.execute("COMMIT")
                return True
            except BaseException:
                connection.execute("ROLLBACK")
                raise

    def finish_digest(
        self, day: str, status: SendState, *, provider_message_id: str = "", detail: str = ""
    ) -> None:
        with closing(self._connect()) as connection:
            connection.execute(
                "UPDATE escalation_digest SET status = ?, provider_message_id = ?, detail = ?, "
                "updated_at = ? WHERE day = ?",
                (str(status), provider_message_id, detail, _now(), day),
            )
            connection.commit()

    # -- the information-request lifecycle ---------------------------------
    def information_request(self, thread_id: str) -> InformationRecord | None:
        with closing(self._connect()) as connection:
            row = connection.execute(
                "SELECT * FROM information_request WHERE thread_id = ?", (thread_id,)
            ).fetchone()
        return _to_information_record(row) if row else None

    def claim_information_request(
        self, thread_id: str, *, trigger_code: str, asks: str = ""
    ) -> Claim:
        """Take the one right to ask this thread's partner for details.

        Modelled on :meth:`claim_send` and deliberately stricter than it in one
        respect: **there is no re-attempt on FAILED.** A send that the provider
        refused is a reply the partner is owed and re-trying it costs nothing;
        an ask that failed to go out is a message of no value to them, and
        grinding at it every hour for a thread that will never be answerable is
        how this feature would turn into a nuisance. A person can clear the row
        if they disagree.

        ``BEGIN IMMEDIATE`` for the same reason as `claim_send`: two runs must
        not both come away believing they may write.
        """
        stamp = _now()
        with closing(self._connect()) as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                row = connection.execute(
                    "SELECT * FROM information_request WHERE thread_id = ?",
                    (thread_id,),
                ).fetchone()
                if row is not None:
                    connection.execute("COMMIT")
                    return Claim(False, thread_id, None)
                connection.execute(
                    "INSERT INTO information_request (thread_id, trigger_code, asks, "
                    "status, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?)",
                    (
                        thread_id,
                        trigger_code,
                        asks,
                        str(SendState.IN_PROGRESS),
                        stamp,
                        stamp,
                    ),
                )
                connection.execute("COMMIT")
                return Claim(True, thread_id)
            except BaseException:
                connection.execute("ROLLBACK")
                raise

    def record_information_sent(
        self, thread_id: str, provider_message_id: str, detail: str = ""
    ) -> None:
        self._finish_information(thread_id, SendState.SENT, provider_message_id, detail)

    def record_information_failed(self, thread_id: str, detail: str) -> None:
        self._finish_information(thread_id, SendState.FAILED, "", detail)

    def record_information_ambiguous(self, thread_id: str, detail: str) -> None:
        self._finish_information(thread_id, SendState.AMBIGUOUS, "", detail)

    def _finish_information(
        self, thread_id: str, status: SendState, message_id: str, detail: str
    ) -> None:
        with closing(self._connect()) as connection:
            connection.execute(
                "UPDATE information_request SET status = ?, provider_message_id = ?, "
                "detail = ?, updated_at = ? WHERE thread_id = ?",
                (str(status), message_id, detail[:500], _now(), thread_id),
            )
            connection.commit()

    # -- documentation answers ---------------------------------------------

    def claim_documentation_answer(
        self,
        thread_id: str,
        *,
        fingerprint: str,
        answered: str = "",
        open_items: int = 0,
        endpoint_slug: str = "",
        knowledge_version: str = "",
    ) -> Claim:
        """Take the one right to answer **this question** on this thread.

        Keyed on `(thread_id, fingerprint)` rather than on the thread, which is
        the one place this diverges from `claim_information_request` and is
        deliberate: an ask is a single act per thread, but a partner may ask a
        second, different question on a thread we already answered, and keying
        on the thread alone would silence us for good.

        No re-attempt on FAILED, for the reason the information claim records:
        grinding hourly at a thread that will never be answerable is how a
        feature becomes a nuisance. A person can clear the row.

        ``BEGIN IMMEDIATE``, as everywhere else here: two runs must not both
        come away believing they may write.
        """
        stamp = _now()
        with closing(self._connect()) as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                row = connection.execute(
                    "SELECT * FROM documentation_answer "
                    "WHERE thread_id = ? AND question_fingerprint = ?",
                    (thread_id, fingerprint),
                ).fetchone()
                if row is not None:
                    connection.execute("COMMIT")
                    return Claim(False, thread_id, None)
                connection.execute(
                    "INSERT INTO documentation_answer (thread_id, question_fingerprint, "
                    "answered, open_items, endpoint_slug, knowledge_version, status, "
                    "created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        thread_id,
                        fingerprint,
                        answered,
                        int(open_items),
                        endpoint_slug,
                        knowledge_version,
                        str(SendState.IN_PROGRESS),
                        stamp,
                        stamp,
                    ),
                )
                connection.execute("COMMIT")
                return Claim(True, thread_id)
            except BaseException:
                connection.execute("ROLLBACK")
                raise

    def record_answer_sent(
        self, thread_id: str, fingerprint: str, provider_message_id: str, detail: str = ""
    ) -> None:
        self._finish_answer(thread_id, fingerprint, SendState.SENT, provider_message_id, detail)

    def record_answer_failed(self, thread_id: str, fingerprint: str, detail: str) -> None:
        self._finish_answer(thread_id, fingerprint, SendState.FAILED, "", detail)

    def record_answer_ambiguous(self, thread_id: str, fingerprint: str, detail: str) -> None:
        self._finish_answer(thread_id, fingerprint, SendState.AMBIGUOUS, "", detail)

    def _finish_answer(
        self,
        thread_id: str,
        fingerprint: str,
        status: SendState,
        message_id: str,
        detail: str,
    ) -> None:
        with closing(self._connect()) as connection:
            connection.execute(
                "UPDATE documentation_answer SET status = ?, provider_message_id = ?, "
                "detail = ?, updated_at = ? "
                "WHERE thread_id = ? AND question_fingerprint = ?",
                (str(status), message_id, detail[:500], _now(), thread_id, fingerprint),
            )
            connection.commit()

    def answer_status_counts(self) -> dict[str, int]:
        with closing(self._connect()) as connection:
            rows = connection.execute(
                "SELECT status, COUNT(*) AS n FROM documentation_answer GROUP BY status"
            ).fetchall()
        return {row["status"]: row["n"] for row in rows}

    def information_status_counts(self) -> dict[str, int]:
        with closing(self._connect()) as connection:
            rows = connection.execute(
                "SELECT status, COUNT(*) AS n FROM information_request GROUP BY status"
            ).fetchall()
        return {row["status"]: row["n"] for row in rows}

    # -- api_probe: our own calls to EPS -----------------------------------
    def probe_record(self, thread_id: str, fingerprint: str) -> ProbeRecord | None:
        with closing(self._connect()) as connection:
            row = connection.execute(
                "SELECT * FROM api_probe WHERE thread_id = ? AND request_fingerprint = ? "
                "ORDER BY claimed_at DESC",
                (thread_id, fingerprint),
            ).fetchone()
        return _to_probe_record(row) if row else None

    def claim_probe(
        self,
        thread_id: str,
        *,
        fingerprint: str,
        policy_version: str,
        endpoint_slug: str,
        method: str,
        environment: str,
        knowledge_version: str = "",
    ) -> bool:
        """Take the one right to call the API for this request. ``BEGIN IMMEDIATE``.

        False when any row exists -- completed or not. A claim with no
        completion is a run that died mid-call; calling again would be a second
        call the first run may already have made.
        """
        stamp = _now()
        with closing(self._connect()) as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                row = connection.execute(
                    "SELECT 1 FROM api_probe WHERE thread_id = ? AND request_fingerprint = ?",
                    (thread_id, fingerprint),
                ).fetchone()
                if row is not None:
                    connection.execute("COMMIT")
                    return False
                connection.execute(
                    "INSERT INTO api_probe (thread_id, request_fingerprint, policy_version, "
                    "endpoint_slug, method, environment, status, knowledge_version, "
                    "claimed_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        thread_id, fingerprint, policy_version, endpoint_slug, method,
                        environment, PROBE_CLAIMED, knowledge_version, stamp,
                    ),
                )
                connection.execute("COMMIT")
                return True
            except BaseException:
                connection.execute("ROLLBACK")
                raise

    def release_probe(self, thread_id: str, *, fingerprint: str) -> None:
        """Drop a claim whose call produced nothing worth keeping, so a later
        run may try again. Only for failures -- a usable result is completed."""
        with closing(self._connect()) as connection:
            connection.execute(
                "DELETE FROM api_probe WHERE thread_id = ? AND request_fingerprint = ?",
                (thread_id, fingerprint),
            )

    def complete_probe(
        self,
        thread_id: str,
        *,
        fingerprint: str,
        transport_class: str,
        http_status: int | None,
        response_envelope: str,
        attempts: int,
    ) -> None:
        with closing(self._connect()) as connection:
            connection.execute(
                "UPDATE api_probe SET status = ?, transport_class = ?, http_status = ?, "
                "response_envelope = ?, attempts = ?, completed_at = ? "
                "WHERE thread_id = ? AND request_fingerprint = ?",
                (
                    PROBE_COMPLETED, transport_class, http_status, response_envelope,
                    int(attempts), _now(), thread_id, fingerprint,
                ),
            )

    def record_review(
        self,
        thread_id: str,
        provider_message_id: str,
        verdict: str,
        *,
        note: str = "",
        reviewer: str = "",
    ) -> ReviewRecord | None:
        """Store a verdict on one sent reply, or ``None`` if there is no such reply.

        The reply must be a ``SENT`` row in ``send_attempt`` for this exact
        thread: a verdict on a message this bot never sent, or on another
        thread's, is a review of nothing.
        """
        if verdict not in REVIEW_VERDICTS:
            raise ValueError(f"verdict must be one of {REVIEW_VERDICTS}")
        note = (note or "").strip()[:REVIEW_NOTE_MAX]
        now = _now()
        with closing(self._connect()) as connection:
            sent = connection.execute(
                "SELECT 1 FROM send_attempt WHERE thread_id = ? AND provider_message_id = ? "
                "AND status = ?",
                (thread_id, provider_message_id, SendState.SENT.value),
            ).fetchone()
            if sent is None or not provider_message_id:
                return None
            connection.execute(
                "INSERT INTO reply_review (provider_message_id, thread_id, verdict, note, "
                "reviewer, reviewed_at) VALUES (?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(provider_message_id) DO UPDATE SET verdict = excluded.verdict, "
                "note = excluded.note, reviewer = excluded.reviewer, "
                "reviewed_at = excluded.reviewed_at",
                (provider_message_id, thread_id, verdict, note, reviewer or "", now),
            )
        return ReviewRecord(provider_message_id, thread_id, verdict, note, reviewer or "", now)

    def reviews_for(self, thread_id: str) -> list[ReviewRecord]:
        with closing(self._connect()) as connection:
            rows = connection.execute(
                "SELECT provider_message_id, thread_id, verdict, note, reviewer, reviewed_at "
                "FROM reply_review WHERE thread_id = ? ORDER BY reviewed_at",
                (thread_id,),
            ).fetchall()
        return [ReviewRecord(*tuple(row)) for row in rows]

    def review_counts(self) -> dict[str, int]:
        """``right``, ``wrong`` and ``unreviewed`` over every reply the bot sent."""
        with closing(self._connect()) as connection:
            right, wrong = (
                connection.execute(
                    "SELECT COUNT(*) FROM reply_review WHERE verdict = ?", (verdict,)
                ).fetchone()[0]
                for verdict in REVIEW_VERDICTS
            )
            unreviewed = connection.execute(
                "SELECT COUNT(*) FROM send_attempt s WHERE s.status = ? "
                "AND s.provider_message_id <> '' AND NOT EXISTS (SELECT 1 FROM reply_review r "
                "WHERE r.provider_message_id = s.provider_message_id)",
                (SendState.SENT.value,),
            ).fetchone()[0]
        return {"right": right, "wrong": wrong, "unreviewed": unreviewed}

    # -- should somebody read our logs? ---------------------------------------
    def record_log_check(
        self,
        thread_id: str,
        trigger_message_id: str,
        *,
        issue: str,
        outcome: str,
        check_logs: bool,
        reason: str,
        call_time: str = "",
        call_time_exact: bool = False,
        client_ref_id: str = "",
        api_path: str = "",
        credentials_named: tuple[str, ...] = (),
    ) -> None:
        """Store the log decision for one partner message; the latest run's wins.

        A person's "checked" survives a re-run of the same message -- the
        decision is refreshed, the person's word is not erased. A new partner
        message is a new row, so a thread they write about again opens again.
        """
        now = _now()
        with closing(self._connect()) as connection:
            connection.execute(
                "INSERT INTO log_check (thread_id, trigger_message_id, issue, outcome, "
                "check_logs, reason, call_time, call_time_exact, client_ref_id, api_path, "
                "credentials_named, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(thread_id, trigger_message_id) DO UPDATE SET "
                "issue = excluded.issue, outcome = excluded.outcome, "
                "check_logs = excluded.check_logs, reason = excluded.reason, "
                "call_time = excluded.call_time, call_time_exact = excluded.call_time_exact, "
                "client_ref_id = excluded.client_ref_id, api_path = excluded.api_path, "
                "credentials_named = excluded.credentials_named, "
                "updated_at = excluded.updated_at",
                (
                    thread_id,
                    trigger_message_id,
                    issue,
                    outcome,
                    int(check_logs),
                    reason,
                    call_time,
                    int(call_time_exact),
                    client_ref_id,
                    api_path,
                    ",".join(credentials_named),
                    now,
                    now,
                ),
            )

    def log_checks(self, state: str = "open") -> list[LogCheckRecord]:
        """Threads whose latest partner message needs a look at our logs.

        The **latest** row per thread decides, so a thread whose newest
        message no longer points at us drops out. ``open`` also leaves out a
        thread we have replied to since -- the bot or anybody else whose send
        this box recorded. ``checked`` is what a person has marked; ``all``
        is both. Newest first.
        """
        if state not in LOG_CHECK_STATES:
            raise ValueError(f"state must be one of {LOG_CHECK_STATES}")
        where = ""
        params: tuple[str, ...] = ()
        if state == "open":
            where = (
                "AND c.checked_at IS NULL "
                "AND NOT EXISTS (SELECT 1 FROM send_attempt s WHERE s.thread_id = c.thread_id "
                "    AND s.status = ? AND s.updated_at >= c.created_at) "
            )
            params = (SendState.SENT.value,)
        elif state == "checked":
            where = "AND c.checked_at IS NOT NULL "
        with closing(self._connect()) as connection:
            rows = connection.execute(
                f"SELECT c.* FROM log_check c {_LATEST_LOG_CHECK} "
                f"WHERE c.check_logs = 1 {where}"
                "ORDER BY c.created_at DESC",
                params,
            ).fetchall()
        return [_to_log_check(row) for row in rows]

    def log_check_counts(self) -> dict[str, int]:
        """``open`` and ``checked``, by the same rules `log_checks` lists them."""
        return {state: len(self.log_checks(state)) for state in ("open", "checked")}

    def mark_log_checked(
        self, thread_id: str, *, checked_by: str = "", note: str = ""
    ) -> LogCheckRecord | None:
        """A person has read the logs for this thread's latest message.

        ``None`` when the thread's latest message needs no log check, so a
        mark can never be filed against nothing. Marking again replaces the
        note: a person may add what they found.
        """
        note = (note or "").strip()[:LOG_CHECK_NOTE_MAX]
        now = _now()
        with closing(self._connect()) as connection:
            row = connection.execute(
                f"SELECT c.* FROM log_check c {_LATEST_LOG_CHECK} "
                "WHERE c.thread_id = ? AND c.check_logs = 1",
                (thread_id,),
            ).fetchone()
            if row is None:
                return None
            connection.execute(
                "UPDATE log_check SET checked_at = ?, checked_by = ?, note = ? "
                "WHERE thread_id = ? AND trigger_message_id = ?",
                (now, checked_by or "", note, thread_id, row["trigger_message_id"]),
            )
            updated = connection.execute(
                "SELECT * FROM log_check WHERE thread_id = ? AND trigger_message_id = ?",
                (thread_id, row["trigger_message_id"]),
            ).fetchone()
        return _to_log_check(updated)

    def sent_for_thread(self, thread_id: str) -> list[SendRecord]:
        with closing(self._connect()) as connection:
            rows = connection.execute(
                "SELECT * FROM send_attempt WHERE thread_id = ? ORDER BY created_at",
                (thread_id,),
            ).fetchall()
        return [_to_send_record(row) for row in rows]


#: The escape character for every ``LIKE`` prefix in this module. `/` rather
#: than the more usual `\` because a backslash in a Python string literal that
#: is also a SQL literal is two levels of escaping to get wrong. It matches the
#: one `withholds_needing_a_human` already uses -- two spellings of an escape
#: character is two predicates that disagree about what `_` means.
_LIKE_ESCAPE = "/"


def _like_prefix(prefix: str) -> str:
    """A ``LIKE`` pattern matching exactly this prefix, wildcards neutralised.

    ``_`` is a single-character wildcard in SQL, so an unescaped ``refused_%``
    also matches a hypothetical ``refusedxyz``. That is harmless only for as
    long as no such code exists -- and a predicate that happens to be right
    today is how this quietly widens later.
    """
    escaped = (
        prefix.replace(_LIKE_ESCAPE, _LIKE_ESCAPE * 2)
        .replace("_", f"{_LIKE_ESCAPE}_")
        .replace("%", f"{_LIKE_ESCAPE}%")
    )
    return f"{escaped}%"


def _filters(*clauses: tuple[str, str | None]) -> tuple[str, tuple[str, ...]]:
    """Build one ``WHERE`` from the filters that were actually supplied.

    The clause text is a literal from the call site and only the values are
    bound, so no caller-supplied string ever reaches the SQL itself.
    """
    active = [(clause, value) for clause, value in clauses if value]
    if not active:
        return "", ()
    return "WHERE " + " AND ".join(c for c, _ in active), tuple(v for _, v in active)


def _now() -> str:
    return datetime.now(UTC).isoformat()


#: Joins each `log_check` row to its thread's newest one, so only that survives.
#: `created_at` is set once per partner message, so newest means latest message.
_LATEST_LOG_CHECK = (
    "JOIN (SELECT thread_id, MAX(created_at) AS latest FROM log_check GROUP BY thread_id) "
    "last ON last.thread_id = c.thread_id AND last.latest = c.created_at"
)


def _to_log_check(row: sqlite3.Row) -> LogCheckRecord:
    return LogCheckRecord(
        thread_id=row["thread_id"],
        trigger_message_id=row["trigger_message_id"],
        issue=row["issue"],
        outcome=row["outcome"],
        check_logs=bool(row["check_logs"]),
        reason=row["reason"],
        call_time=row["call_time"],
        call_time_exact=bool(row["call_time_exact"]),
        client_ref_id=row["client_ref_id"],
        api_path=row["api_path"],
        credentials_named=tuple(name for name in row["credentials_named"].split(",") if name),
        created_at=row["created_at"],
        checked_at=row["checked_at"],
        checked_by=row["checked_by"],
        note=row["note"],
    )


def _optional(row: sqlite3.Row, column: str) -> str | None:
    """A column that may not exist on a row selected from an older database.

    `_migrate` adds `knowledge_version` on open, so in this process it always
    exists -- but a row can also arrive from a query written elsewhere, and
    `sqlite3.Row` raises `IndexError` rather than returning `None` for a column
    it does not carry. Degrading to "we do not know" beats a traceback on the
    read path of an operator dashboard.
    """
    try:
        return row[column]
    except (IndexError, KeyError):
        return None


def _migrate(connection: sqlite3.Connection) -> None:
    """Additive, idempotent column adds for databases that predate a change.

    `CREATE TABLE IF NOT EXISTS` does nothing to a table that already exists,
    so a new column never reaches a live store without this. Every migration
    here must be additive and nullable: this runs on open, on the one machine
    that answers partners, and a failure here is a service that will not start.
    """
    existing = {row["name"] for row in connection.execute("PRAGMA table_info(processed_thread)")}
    if "knowledge_version" not in existing:
        connection.execute("ALTER TABLE processed_thread ADD COLUMN knowledge_version TEXT")
    if "last_inbound_message_id" not in existing:
        connection.execute(
            "ALTER TABLE processed_thread ADD COLUMN last_inbound_message_id TEXT"
        )


def is_waiting_outcome(outcome: str) -> bool:
    """A refusal or withhold that leaves the partner with nothing.

    The Python twin of the predicate in `withholds_needing_a_human`, which
    cannot share it because that one is SQL. `test_withheld_backlog` pins them
    to the same answers.
    """
    return outcome.startswith(("withheld_", "refused_")) and outcome not in _REPLY_EXISTS


def _to_record(row: sqlite3.Row) -> ProcessedRecord:
    return ProcessedRecord(
        thread_id=row["thread_id"],
        diagnosis_id=row["diagnosis_id"],
        draft_id=row["draft_id"],
        outcome=row["outcome"],
        detail=row["detail"],
        processed_at=row["processed_at"],
        knowledge_version=_optional(row, "knowledge_version"),
        last_inbound_message_id=_optional(row, "last_inbound_message_id"),
    )


def _to_send_record(row: sqlite3.Row) -> SendRecord:
    return SendRecord(
        idempotency_key=row["idempotency_key"],
        thread_id=row["thread_id"],
        diagnosis_id=row["diagnosis_id"],
        source_message_id=row["source_message_id"],
        in_reply_to=row["in_reply_to"],
        status=SendState(row["status"]),
        provider_message_id=row["provider_message_id"],
        decision=row["decision"],
        detail=row["detail"],
        attempts=row["attempts"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )


def _secondary_send_record(row: sqlite3.Row, kind: str, key: str) -> SendRecord:
    """An ask or a documentation answer, in the shape the send backlog reports.

    Their tables have no idempotency key, diagnosis or attempt count: they are
    claimed once per thread (or per question) and never re-attempted, so the
    key is the table's own primary key, namespaced by ``kind`` so it can never
    be mistaken for a `send_attempt` key.
    """
    return SendRecord(
        idempotency_key=f"{kind}:{key}",
        thread_id=row["thread_id"],
        diagnosis_id="",
        source_message_id="",
        in_reply_to="",
        status=SendState(row["status"]),
        provider_message_id=row["provider_message_id"],
        decision="",
        detail=row["detail"],
        attempts=1,
        created_at=row["created_at"],
        updated_at=row["updated_at"],
        kind=kind,
    )


def _to_probe_record(row: sqlite3.Row) -> ProbeRecord:
    return ProbeRecord(
        thread_id=row["thread_id"],
        request_fingerprint=row["request_fingerprint"],
        policy_version=row["policy_version"],
        endpoint_slug=row["endpoint_slug"],
        method=row["method"],
        environment=row["environment"],
        status=row["status"],
        transport_class=row["transport_class"],
        http_status=row["http_status"],
        response_envelope=row["response_envelope"],
        attempts=row["attempts"],
        completed_at=row["completed_at"],
    )


def _to_information_record(row: sqlite3.Row) -> InformationRecord:
    return InformationRecord(
        thread_id=row["thread_id"],
        trigger_code=row["trigger_code"],
        asks=row["asks"],
        status=SendState(row["status"]),
        provider_message_id=row["provider_message_id"],
        detail=row["detail"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )
