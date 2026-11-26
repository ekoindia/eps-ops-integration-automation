"""The response bodies, in one file so the whole surface can be read at once.

Two conventions worth stating, because both are the reason a field is missing
rather than an oversight:

**No credential value leaves here, masked or otherwise.** Not the staging
constants, not a partner's Developer Key, not a hint. The API reports *what the
pipeline decided*; the values it decided over stay in the process.

**No reply body, and no partner email address.** The sent message lives in
Gmail under the id these rows carry, and copying its text into an HTTP response
would put our answer to a partner into any browser cache, proxy log or
screenshot on the way. `runlog.py` makes the same exclusion for the same
reason, and this is the surface with more readers.
"""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

Strict = ConfigDict(extra="forbid")


# -- health -----------------------------------------------------------------
class CheckOut(BaseModel):
    """One readiness check, exactly as ``app.observability.health`` produced it."""

    model_config = Strict

    name: str
    ok: bool
    detail: str


class HealthResponse(BaseModel):
    model_config = Strict

    status: Literal["ok", "degraded"]
    version: str
    #: Whether this deployment may deliver a reply at all (``SEND_REPLIES``).
    send_armed: bool
    #: The two send paths ``SEND_REPLIES`` gates but does not arm. Both are the
    #: **conjunction**, not the flag: each call site reads ``send_replies and
    #: <its own flag>``, so reporting either alone would show a box as writing
    #: to partners while ``SEND_REPLIES=0`` holds every send shut.
    information_requests_armed: bool
    doc_answers_armed: bool
    #: `SEND_REPLIES and SEND_ESCALATIONS`: whether a partner who got no reply
    #: is reported to staff by mail. Never the flag alone, for the same reason.
    escalations_armed: bool
    #: Whether this box calls the EPS API itself (``EXECUTE_FREE_APIS``), and
    #: production too -- the **conjunction** with the first, as the gate reads
    #: it. Read-only: nothing over HTTP can arm either.
    api_testing_armed: bool
    api_testing_production_armed: bool
    #: Endpoints the execution policy allows at all. ``None`` when the policy
    #: file will not load -- a run on this box would stop at startup.
    api_testing_callable: int | None
    run_trigger_enabled: bool
    auth_enabled: bool
    state_store_present: bool
    gmail_token_present: bool
    #: Sends nothing automatic will touch again: ambiguous, stuck, exhausted.
    #: The one count that degrades ``status``, because each is one partner who
    #: is not being answered and none of them resolves itself.
    send_backlog: int
    checks: list[CheckOut]


# -- meta and config --------------------------------------------------------
class OutcomeMeaning(BaseModel):
    model_config = Strict

    code: str
    meaning: str
    #: ``sent`` | ``skipped`` | ``refused`` | ``withheld`` | ``failed``
    family: str


class MetaResponse(BaseModel):
    """The vocabulary a dashboard needs to render this service without hard-coding it."""

    model_config = Strict

    service: str
    version: str
    docs_version: str
    endpoint_count: int
    outcomes: list[OutcomeMeaning]
    #: Every value the `?family=` filter accepts, `other` included. Served so a
    #: dashboard's dropdown cannot offer a family the filter then refuses, and
    #: cannot omit one it accepts.
    families: list[str]
    send_states: list[str]


class ConfigResponse(BaseModel):
    """Configuration, minus every secret. Switch positions and paths only."""

    model_config = Strict

    environment: str
    send_armed: bool
    #: Conjunctions, as on ``HealthResponse`` and for the same reason.
    information_requests_armed: bool
    doc_answers_armed: bool
    #: `SEND_REPLIES and SEND_ESCALATIONS`: whether a partner who got no reply
    #: is reported to staff by mail. Never the flag alone, for the same reason.
    escalations_armed: bool
    api_testing_armed: bool
    api_testing_production_armed: bool
    api_testing_callable: int | None
    email_provider: str
    gmail_account: str
    gmail_query: str
    max_emails_per_run: int
    llm_provider: str
    claude_model: str
    ocr_model: str
    ocr_enabled: bool
    partner_source: str
    bundle_package: str
    bundle_version: str
    production_base_url: str
    staging_base_url: str
    db_path: str
    run_log_path: str
    auth_enabled: bool
    run_trigger_enabled: bool
    cors_origins: list[str]


# -- statistics -------------------------------------------------------------
class PeriodCounts(BaseModel):
    """One column of the dashboard's Today / Last 7 days / Month to date table."""

    model_config = Strict

    #: The window's start, ISO-8601 UTC. Calendar boundaries are IST midnights.
    since: str
    #: Every email that arrived in the window, one per message: a partner's
    #: follow-up counts again. Excludes mail the shared mailbox sent.
    messages_received: int = 0
    #: Inbox conversations whose first message arrived in the window. The next
    #: three partition it: `creds_share` + `partner_tickets` + `other`.
    emails_received: int = 0
    #: From the onboarding approval sender: Phase 1 (credentials share) mail.
    creds_share: int = 0
    #: Partner tickets reply3 reached a decision on.
    partner_tickets: int = 0
    #: Neither -- newsletters, internal mail, anything skipped.
    other: int = 0
    threads_handled: int
    replies_sent: int
    asks_sent: int


class Periods(BaseModel):
    model_config = Strict

    today: PeriodCounts
    last_7_days: PeriodCounts
    month_to_date: PeriodCounts


class StatsResponse(BaseModel):
    model_config = Strict

    #: Decision **rows**: one per thread x diagnosis, so a thread re-decided
    #: three times counts three times. Kept with its original meaning because a
    #: client already reads it; the per-thread question is `threads_seen` below.
    threads_processed: int
    #: Outcome code -> count, over every decision row this box has ever written.
    outcomes: dict[str, int]
    #: Outcome family -> count, the same rows folded by `outcomes.family`. Served
    #: rather than left to the client so the fold cannot drift from `/meta`'s,
    #: and so a dashboard does not reimplement a 38-code vocabulary to draw one
    #: bar. Sums to `outcomes` by construction.
    families: dict[str, int]
    #: Send state -> count.
    sends: dict[str, int]
    sent: int
    send_backlog: int

    # -- per THREAD, and these five partition `threads_seen` ------------------
    #: Distinct threads with at least one decision row.
    threads_seen: int
    #: Of those, with a SENT send: a reply carrying findings reached the partner.
    threads_answered: int
    #: A mail went out carrying no answer -- we asked for what we needed. Counted
    #: apart from `threads_answered` on purpose: an ask is not a reply, and
    #: folding it in would report a partner as answered who is still waiting.
    threads_asked: int
    #: No reply from us, and none owed: a person answered the partner in Gmail,
    #: or the thread was never an API ticket. Apart from `threads_not_answered`
    #: so an invoice request or a newsletter is not read as a partner we failed.
    threads_closed: int = 0
    #: The partner got nothing from us on that thread, and is owed something.
    #: This is "not sent".
    threads_not_answered: int

    #: Information-request state -> count.
    information_requests: dict[str, int]
    information_sent: int

    # -- who is waiting on a person -------------------------------------------
    #: Threads refused or withheld on their latest run that no later run will
    #: revisit. The larger half of "needs a human", and invisible until now:
    #: thread 1a08124d817a0f4a waited four days across ~97 runs that each
    #: recorded `skipped_duplicate` and said nothing.
    waiting_on_a_human: int
    #: `send_backlog` and `waiting_on_a_human` OVERLAP -- a thread whose send
    #: went AMBIGUOUS and whose latest outcome is `withheld_prior_send_ambiguous`
    #: is in both. This is the de-duplicated union, and it is the number to put
    #: on a screen. Adding the other two would over-count the very case that is
    #: hardest to notice.
    needs_a_human_threads: int
    #: Threads that left that list without a reply from us, by closing outcome
    #: (`closed_answered_by_person`, `closed_out_of_scope`). Their own number,
    #: not folded into "waiting": a partner a person already answered, or an
    #: invoice request, is not one this service owes a reply to -- and a list
    #: that counted them read 15 on 2026-09-23 when 3 were API tickets.
    closed_threads: dict[str, int] = Field(default_factory=dict)
    #: People's verdicts on the replies the bot sent (owner, 2026-10-07):
    #: ``right``, ``wrong`` and ``unreviewed``. The only measure of whether the
    #: bot's replies are correct; empty until somebody reviews one.
    reviews: dict[str, int] = Field(default_factory=dict)
    #: Threads whose latest partner message needs our server logs read, and
    #: nobody has marked them checked yet (owner, 2026-10-08). **Overlaps**
    #: `needs_a_human_threads` -- most of them are also waiting on a reply --
    #: so it is shown beside that number, never added to it.
    log_checks_open: int = 0

    last_processed_at: str | None
    #: Calendar windows in IST: since midnight today, since midnight six days
    #: ago (today is one of the seven), and since midnight on the 1st.
    periods: Periods


# -- should somebody read our logs? -----------------------------------------
class LogSearchOut(BaseModel):
    """What to search our logs by. Request identifiers only, never a credential."""

    model_config = Strict

    #: When the call was made, in IST, or ``None`` when nothing says.
    call_time: str | None
    #: True when `call_time` is their secret-key-timestamp; False when it is
    #: only when they wrote to us, which is a window rather than a moment.
    call_time_exact: bool
    client_ref_id: str | None
    api_path: str | None
    #: Which of ``initiator_id``, ``user_code``, ``developer_key`` the partner
    #: wrote. Names only: the values are in the staff notice email.
    credentials_in_notice: list[str]


class LogCheckOut(BaseModel):
    """One thread whose logs our team should read (owner, 2026-10-08)."""

    model_config = Strict

    thread_id: str
    subject: str | None
    partner_email: str | None
    #: The staff-notice issue code and its heading in plain words.
    issue: str
    issue_title: str
    outcome: str
    meaning: str
    family: str
    #: Why the bot thinks the logs are worth reading, as the notice says it.
    reason: str
    search: LogSearchOut
    #: When the partner message this is about was first seen.
    created_at: str
    checked_at: str | None
    checked_by: str | None
    note: str | None


class LogCheckIn(BaseModel):
    """Say that our logs for a thread have been read."""

    model_config = Strict

    note: str = Field(default="", max_length=500)


# -- issue categories -------------------------------------------------------
class CategoryTopic(BaseModel):
    model_config = Strict

    label: str
    count: int
    #: The documented endpoint when the topic came from one; empty otherwise.
    endpoint_slug: str


class CategoryGroup(BaseModel):
    """One kind of issue, e.g. BBPS. The four status counts are per thread and
    do not partition `count`: a thread can be in none of them (still open, or
    closed without a reply owed)."""

    model_config = Strict

    key: str
    label: str
    count: int
    answered: int
    asked: int
    waiting: int
    with_staff: int
    #: Onboarding approvals whose credentials Phase 1 mailed.
    creds_shared: int
    topics: list[CategoryTopic]


class CategoriesResponse(BaseModel):
    model_config = Strict

    period: str
    since: str
    #: Conversations that started in the window -- the same number as
    #: `periods.<window>.emails_received` on `/stats`.
    total: int
    groups: list[CategoryGroup]


class CategoryThreadOut(BaseModel):
    """A conversation in a category. Account mail has no decision row, so this
    is built from the inbox, not from `processed_thread`."""

    model_config = Strict

    thread_id: str
    first_message_at: str
    group: str
    group_label: str
    topic: str
    #: Why it was counted here: url / text / ops / keyword / approval / none.
    basis: str
    endpoint_slug: str
    #: `creds_shared` | `creds_not_shared` (onboarding approvals, from Phase 1's
    #: ledger) | `answered` | `asked` | `waiting` | `with_staff` | `open`.
    status: str
    subject: str | None
    partner_email: str | None


# -- threads ----------------------------------------------------------------
class ThreadOut(BaseModel):
    """One decision: a thread, a diagnosis fingerprint, and what happened."""

    model_config = Strict

    thread_id: str
    diagnosis_id: str
    outcome: str
    #: ``outcome`` in words, from ``runlog.MEANINGS``. Served rather than left
    #: to the client because a table of ``refused_environment_unknown`` needs a
    #: second document to read, and a table that needs one is not read.
    meaning: str
    family: str
    detail: str | None
    #: The provider's id for the message that was sent, when one was. Its
    #: presence is the proof of delivery; the column keeps the old ``draft_id``
    #: name in the store, and is served under the name it now means.
    sent_message_id: str | None
    processed_at: str
    #: The EPS knowledge version this decision was made under. ``None`` for
    #: rows written before Phase 1 -- served as null rather than backfilled,
    #: because "we do not know which knowledge decided this" is the true
    #: answer for those rows and a plausible guess is the dangerous one.
    knowledge_version: str | None = None
    #: The thread's subject line, redacted, and the address of the partner's
    #: latest message. Owner request 2026-09-30, so a person can find the
    #: thread; ``None`` when no run has stored them yet.
    subject: str | None = None
    partner_email: str | None = None


class SendOut(BaseModel):
    """One send attempt, the audit record. Never carries the message text."""

    model_config = Strict

    idempotency_key: str
    thread_id: str
    diagnosis_id: str
    status: str
    #: Non-empty only on ``SENT``.
    provider_message_id: str
    decision: str
    detail: str
    attempts: int
    #: ``reply``, ``information_request`` or ``documentation_answer``. Only
    #: the backlog serves the last two: an ask or an answer that did not go
    #: out is never re-attempted, so it belongs on the same list.
    kind: str = "reply"
    #: True for a mail that has not reached the partner and is not known to be
    #: on its way: ambiguous, stuck ``IN_PROGRESS``, or refused by the
    #: provider -- including a refusal the next run will re-attempt.
    needs_a_human: bool
    created_at: str
    updated_at: str


class InformationOut(BaseModel):
    """One ask: what we needed from the partner, and whether it reached them.

    **No ask text.** `_render` in `app/drafting/information.py` builds
    partner-facing mail and the table has no column for it; this model must
    never gain one, for the same reason `ThreadOut` carries no reply body. What
    is served is the fixed vocabulary -- a trigger code and catalogue keys --
    neither of which is partner-derived.
    """

    model_config = Strict

    thread_id: str
    #: Why we asked, from `information.Trigger`.
    trigger_code: str
    #: `information._CATALOGUE` keys, split server-side so no client parses a
    #: comma-separated string into a list and gets the empty case wrong.
    asks: list[str]
    status: str
    #: Non-empty only on SENT. The proof the ask actually went.
    provider_message_id: str
    detail: str
    created_at: str
    updated_at: str


class ReviewOut(BaseModel):
    """A person's verdict on one reply the bot sent."""

    model_config = Strict

    provider_message_id: str
    verdict: str
    note: str
    reviewer: str
    reviewed_at: str


class ReviewIn(BaseModel):
    """Mark one sent reply right or wrong."""

    model_config = Strict

    provider_message_id: str = Field(min_length=1, max_length=128)
    verdict: Literal["right", "wrong"]
    note: str = Field(default="", max_length=500)


class ThreadDetail(BaseModel):
    """Everything this box knows about one thread."""

    model_config = Strict

    thread_id: str
    history: list[ThreadOut]
    sends: list[SendOut]
    #: The ask on this thread, if one was ever made. One per thread for the life
    #: of the thread, unlike sends. Absent from this model until 2026-09-18,
    #: which meant "everything this box knows" omitted a whole table.
    information: InformationOut | None = None
    #: The same pair each ``history`` row carries, stated once for the thread.
    subject: str | None = None
    partner_email: str | None = None
    #: Verdicts on this thread's sent replies, keyed by the sent message id.
    reviews: list[ReviewOut] = Field(default_factory=list)


# -- documented endpoints ---------------------------------------------------
class EndpointOut(BaseModel):
    """One documented EPS endpoint, as the diagnosis engine sees it."""

    model_config = Strict

    slug: str
    name: str
    method: str
    path: str
    summary: str
    category: str
    docs_url: str
    required_headers: list[str]
    required_params: list[str]


# -- runs -------------------------------------------------------------------
#: No separator, no leading dot (so no `..`), nothing a shell or a path reads
#: specially. Enforced here and again where the path is built.
ThreadId = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_-][A-Za-z0-9._-]{0,127}$")]


class RunRequest(BaseModel):
    """What to run. Both modes are non-arming -- see ``routers/runs.py``."""

    model_config = Strict

    #: ``dry-run`` forces sending off for this run whatever ``.env`` says.
    #: ``run`` honours the configured arming and nothing more: there is no mode
    #: that arms a deployment which is not already armed.
    mode: Literal["dry-run", "run"] = "dry-run"
    #: Process only these threads. Empty means the configured Gmail query.
    #: A plain name only (M14): Gmail thread ids are hex and saved samples are
    #: file stems, and the value reaches a filesystem path in `--inbox` mode.
    threads: list[ThreadId] = Field(default_factory=list, max_length=20)


class RunStatusOut(BaseModel):
    model_config = Strict

    #: A run started from *this* process is still going.
    api_run_active: bool
    #: The pipeline lock is held by anything at all, cron included.
    run_lock_held: bool
    trigger_enabled: bool
    send_armed: bool


class RunLogOut(BaseModel):
    """The tail of the operator log, redacted, as text."""

    model_config = Strict

    path: str
    present: bool
    lines: int
    text: str


# -- authentication ----------------------------------------------------------
# The one place a request body carries a secret. `UserOut` lists its fields
# explicitly and `password_hash` is not among them, so no route can return one
# by handing this a database row.


class LoginIn(BaseModel):
    model_config = Strict

    email: str = Field(min_length=3, max_length=320)
    #: No maximum that would reject a passphrase, and no minimum beyond
    #: non-empty: a length rule enforced at the door tells an attacker the
    #: shape of what they are guessing, and the real protection is PBKDF2 over
    #: 600k iterations, not a policy on the input.
    password: str = Field(min_length=1)


class UserOut(BaseModel):
    """An operator account. Deliberately has no ``password_hash`` field."""

    model_config = Strict

    email: str
    created_at: str
    last_login_at: str | None = None


class TokenOut(BaseModel):
    model_config = Strict

    access_token: str
    token_type: Literal["bearer"] = "bearer"
    #: Seconds, so a client can schedule its own expiry without parsing the
    #: token it holds.
    expires_in: int
    user: UserOut
