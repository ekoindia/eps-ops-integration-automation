"""Every response body the API can produce.

**The rule that shapes this whole file: fields are listed explicitly, never dumped.**  The state
store's rows carry ``password_fingerprint`` and ``user_key_fingerprint``; a truncated SHA-256 is not
reversible, but publishing one lets a caller confirm a guess, and nothing outside the pipeline needs
them.  So no response model is built from ``RequestRow`` by inheritance or ``model_dump``.  A column
added to the table cannot leak by default -- somebody has to come here and choose to expose it, and
``test_api.py::test_response_models_do_not_leak_new_state_columns`` fails if they do it by accident.

The same reasoning demotes two other things to booleans. A **draft id** is a handle into a real
mailbox; whether a draft exists is the operational question. A **message id** is likewise a handle,
and "did it go out" is what an operator can act on -- the id answers nothing extra.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from ..intake import IntakeRow
from ..intake import Outcome as IntakeOutcome
from ..models import Stage
from ..state import RequestRow


class _Out(BaseModel):
    model_config = ConfigDict(extra="forbid")


# -- health and status ---------------------------------------------------------------------------


class HealthResponse(_Out):
    """The liveness probe. Unauthenticated, so it carries counts and switches -- never a row."""

    status: Literal["ok", "degraded"]
    version: str
    dry_run: bool
    account_creation_enabled: bool
    email_send_enabled: bool
    state_store_present: bool
    gmail_token_present: bool
    #: Requests waiting on a human because a gate refused. Routine under the cron division of
    #: labour -- every new-account partner lands here -- so it is reported but NEVER affects
    #: ``status``. A health signal that is red most weeks stops being read within a fortnight.
    blocked_count: int
    #: Requests that exhausted MAX_ATTEMPTS. Abnormal, so any non-zero value degrades ``status``.
    parked_count: int
    #: Approval-shaped mail that could not be parsed and has not been resolved by hand. Degrades
    #: ``status``, unlike ``blocked_count``: a mail nobody can read has NO request row anywhere, so
    #: if this is not the signal then there is no signal -- which was the state of the world until
    #: the intake ledger existed, and it silently lost CSP 40790001.
    unparsed_count: int
    # -- added for the dashboard; none of these affects `status` ----------------------------------
    #: Whether an API key is configured. Reported because "the API is open" is a fact an operator
    #: should be able to see without reading .env on the box.
    auth_enabled: bool = False
    ip_whitelist_enabled: bool = False
    application_accept_enabled: bool = False
    run_trigger_enabled: bool = False
    #: Something -- cron, a shell, or this API -- currently holds the run lock.
    run_in_progress: bool = False


class GatesOut(_Out):
    """The four switches that decide what a run may do to the outside world."""

    allow_account_creation: bool
    allow_application_accept: bool
    allow_ip_whitelist: bool
    allow_email_send: bool


class ConfigOut(_Out):
    """The non-secret runtime configuration, so the dashboard can explain itself.

    Everything here is a policy or a shape. **No credential, no host, no path that would help
    somebody reach the database, and no recipient override value** -- only whether one is set, since
    "credentials are being redirected" is the operationally important half and the address itself is
    not the dashboard's business.
    """

    version: str
    dry_run: bool
    gates: GatesOut
    credential_recipient_override_set: bool
    max_attempts: int
    max_sends_per_run: int
    run_timeout_seconds: int
    gmail_search_window: str
    process_only_after: str | None
    approval_sender: str
    gmail_account: str
    api: dict[str, Any]


class StageCount(_Out):
    stage: Stage
    count: int


class PeriodOut(_Out):
    """One column of the dashboard's Today / Last 7 days / Month to date table."""

    #: The window's start, ISO-8601 UTC. Calendar boundaries are IST midnights.
    since: str
    received: int
    credentials_shared: int
    ips_whitelisted: int


class PeriodsOut(_Out):
    today: PeriodOut
    last_7_days: PeriodOut
    month_to_date: PeriodOut


class StatsOut(_Out):
    """Everything a dashboard's top row needs, in one request.

    One endpoint rather than six, because a summary assembled from six calls can show six different
    moments -- and the moment when ``parked`` has already cleared but ``blocked`` has not yet
    refreshed is precisely the one that sends somebody looking for a problem that is gone.
    """

    generated_at: str
    total_requests: int
    by_stage: list[StageCount]
    completed_total: int
    completed_last_24h: int
    completed_last_7d: int
    completed_last_30d: int
    #: Calendar windows in IST: since midnight today, since midnight six days ago (today counts as
    #: one of the seven), and since midnight on the 1st. The rolling ``completed_last_*`` above stay
    #: as they were because the Provisioned tile reads them.
    periods: PeriodsOut
    #: Needs somebody: PARKED plus QUARANTINED plus the unresolved intake queue. BLOCKED is
    #: deliberately excluded -- it is a work queue, not an alarm, and folding it in here would put
    #: the number permanently non-zero on the rack.
    needs_attention: int
    blocked: int
    parked: int
    quarantined: int
    failed: int
    intake_by_outcome: dict[str, int]
    intake_unresolved: int
    whitelist_by_outcome: dict[str, int]
    whitelist_total: int
    last_activity_at: str | None
    #: When ``run-once`` last finished, whatever it found -- from ``state/last_run.json``. Not
    #: ``last_activity_at``, which is the newest stage transition and so stands still through every
    #: run that finds no work. ``None`` on a box that has not run since the heartbeat was added.
    last_run_at: str | None = None
    #: Whether that run reached its end (``False``: it timed out or raised). ``None`` with no run.
    last_run_ok: bool | None = None
    run_in_progress: bool
    gates: GatesOut


# -- requests ------------------------------------------------------------------------------------


class RequestSummary(_Out):
    """A state row, reduced to what is safe to publish.

    Fingerprints are deliberately absent: not reversible, but publishing one lets a caller confirm
    a guess, and nothing outside the pipeline needs them.
    """

    csp_code: str
    stage: Stage
    attempts: int
    created_at: str
    updated_at: str
    completed_at: str | None
    account_path: str | None
    has_credentials_draft: bool
    has_reply_draft: bool
    #: Whether each mail actually went out. Distinct from the draft flags: a draft exists whether
    #: or not it was ever sent, so "sent" is the only question an operator can act on.
    credentials_sent: bool
    reply_sent: bool
    last_error: str | None


class TransitionEntry(_Out):
    from_stage: str | None
    to_stage: str
    at: str
    note: str | None


class RequestDetail(RequestSummary):
    threescale_account_id: str | None
    threescale_application_id: str | None
    gmail_thread_id: str | None
    transitions: list[TransitionEntry]


class ActivityEntry(_Out):
    """One line of the cross-request activity feed."""

    csp_code: str
    from_stage: str | None
    to_stage: str
    at: str
    note: str | None


# -- intake --------------------------------------------------------------------------------------


class IntakeOut(_Out):
    """One ledger row. Subjects and senders only -- the ledger never holds a body."""

    gmail_message_id: str
    gmail_thread_id: str | None
    sender: str | None
    subject: str | None
    #: The mail's own ``Date:`` header, for display only. Never an ordering key: it is RFC 2822, so
    #: it sorts alphabetically and "Fri, 8 Aug" would land before "Mon, 2 Feb".
    internal_date: str | None
    first_seen_at: str
    last_seen_at: str
    outcome: IntakeOutcome
    reason: str | None
    csp_code: str | None
    resolved_at: str | None
    needs_human: bool


class ResolveBody(BaseModel):
    """Body of ``POST /api/v1/intake/{id}/resolve``."""

    model_config = ConfigDict(extra="forbid")

    note: str | None = Field(default=None, max_length=500, description="what was done, kept on the row")


# -- whitelist requests --------------------------------------------------------------------------


class WhitelistOut(_Out):
    """One standalone IP-whitelist request.

    Keyed on the Gmail message id and not on the CSP code, because the unit of work is one request
    mail: the same partner may legitimately send three over a year, which is exactly what INV-2
    forbids for provisioning.
    """

    gmail_message_id: str
    csp_code: str
    application_id: str | None
    ips_requested: list[str]
    ips_added: list[str]
    outcome: str
    detail: str | None
    at: str


# -- meta ----------------------------------------------------------------------------------------


class StageInfo(_Out):
    """What a stage means, so a dashboard does not hardcode this codebase's vocabulary."""

    stage: Stage
    #: Position on the happy path, or ``-1`` for the off-path stages.
    rank: int
    terminal: bool
    #: How a UI should treat it. ``queue`` is the one worth reading twice: BLOCKED is routine work
    #: waiting on a person, NOT an error, and colouring it red is how a signal stops being read.
    severity: Literal["pending", "progress", "done", "queue", "error", "ignored"]
    description: str


class MetaOut(_Out):
    version: str
    stages: list[StageInfo]
    run_results: list[str]
    intake_outcomes: list[str]
    whitelist_outcomes: list[str]


# -- runs ----------------------------------------------------------------------------------------


class RunResult(_Out):
    """One message's outcome, as returned by the legacy synchronous ``POST /run``."""

    result: str
    message_id: str
    csp_code: str | None
    detail: str


class RunRequest(BaseModel):
    """Body of ``POST /api/v1/runs``."""

    model_config = ConfigDict(extra="forbid")

    mode: Literal["run-once", "dry-run"] = "dry-run"
    #: One message instead of a poll. ``dry-run`` with no id takes the newest approval mail.
    message_id: str | None = Field(default=None, max_length=64)


class RunStatusOut(_Out):
    """Whether anything is running, and who is holding the lock."""

    #: A run started by *this process* is in flight.
    api_run_active: bool
    #: The run lock is held by anything at all -- cron included. A snapshot; see ``runlock``.
    run_in_progress: bool
    trigger_enabled: bool


# -- converters ------------------------------------------------------------------------------------


def request_summary(row: RequestRow) -> RequestSummary:
    return RequestSummary(
        csp_code=row.csp_code,
        stage=row.stage,
        attempts=row.attempts,
        created_at=row.created_at,
        updated_at=row.updated_at,
        completed_at=row.completed_at,
        account_path=row.account_path,
        # Booleans rather than the ids: whether a draft exists is the operational question, and a
        # draft id is a handle into someone's mailbox.
        has_credentials_draft=bool(row.credentials_draft_id),
        has_reply_draft=bool(row.reply_draft_id),
        credentials_sent=bool(row.credentials_message_id),
        reply_sent=bool(row.reply_message_id),
        last_error=row.last_error,
    )


def request_detail(row: RequestRow, transitions: list[dict[str, Any]]) -> RequestDetail:
    return RequestDetail(
        **request_summary(row).model_dump(),
        threescale_account_id=row.threescale_account_id,
        threescale_application_id=row.threescale_application_id,
        gmail_thread_id=row.gmail_thread_id,
        transitions=[TransitionEntry(**t) for t in transitions],
    )


def intake_out(row: IntakeRow) -> IntakeOut:
    return IntakeOut(
        gmail_message_id=row.gmail_message_id,
        gmail_thread_id=row.gmail_thread_id,
        sender=row.sender,
        subject=row.subject,
        internal_date=row.internal_date,
        first_seen_at=row.first_seen_at,
        last_seen_at=row.last_seen_at,
        outcome=row.outcome,
        reason=row.reason,
        csp_code=row.csp_code,
        resolved_at=row.resolved_at,
        needs_human=row.needs_human,
    )


def whitelist_out(row: dict[str, Any]) -> WhitelistOut:
    def _split(value: object) -> list[str]:
        text = str(value or "")
        return [part for part in text.split(",") if part]

    return WhitelistOut(
        gmail_message_id=str(row["gmail_message_id"]),
        csp_code=str(row["csp_code"]),
        application_id=row.get("application_id"),
        ips_requested=_split(row.get("ips_requested")),
        ips_added=_split(row.get("ips_added")),
        outcome=str(row["outcome"]),
        detail=row.get("detail") or None,
        at=str(row["at"]),
    )


# -- authentication ----------------------------------------------------------------------------
# The one place a request body carries a secret. `LoginIn` is an input model, so the "never dump a
# row" rule above does not apply to it -- but its counterpart does: `UserOut` lists its fields
# explicitly and `password_hash` is not among them, so no route can return one by handing this a
# database row.


class LoginIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: str = Field(min_length=3, max_length=320)
    #: No maximum that would reject a passphrase, and no minimum beyond non-empty: a length rule
    #: enforced at the door tells an attacker the shape of what they are guessing, and the real
    #: protection is PBKDF2 over 600k iterations, not a policy on the input.
    password: str = Field(min_length=1)


class UserOut(_Out):
    """An operator account. Deliberately has no ``password_hash`` field."""

    email: str
    created_at: str
    last_login_at: str | None = None


class TokenOut(_Out):
    access_token: str
    token_type: Literal["bearer"] = "bearer"
    #: Seconds, so a client can schedule its own expiry without parsing the token it holds.
    expires_in: int
    user: UserOut
