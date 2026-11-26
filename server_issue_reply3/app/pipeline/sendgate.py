"""The send authorisation. One function, one decision, deterministic.

This module is the answer to *why was this email sent?* and *why was this one
not?*. It is a pure function of already-computed facts -- no clock, no
database, no provider, no model -- so a decision can be reproduced from the
record, and a test can construct any case without a mailbox.

**The LLM decides nothing here.** It never reaches this module; it is not even
importable from it. What the model produced is one input, ``draft``, and it is
treated exactly as untrusted text: it is validated, and it is validated by
deterministic code. The model does not know whether a credential is right,
whether a partner is identified, or whether a mail may go -- those are read off
the engine's verdict, the partner resolution and the envelope.

**Order is part of the design, not an implementation detail.** A grave reason
must not be hidden behind a mild one -- the same reasoning
``build_draft`` records for checking `PARTNER.FOREIGN_CREDENTIAL` first. So a
secret in the text is reported ahead of a malformed reply, and both ahead of
an unresolved recipient, even though any of the three alone stops the send.

**Arming is deliberately not decided here.** Whether this deployment may send
at all is a configuration question, and folding it in would mean an unarmed run
reported `SEND_BLOCKED_NOT_ARMED` for every thread and told an operator nothing
about which ones *would* have gone. The gate answers "is this reply fit to
send?"; the orchestrator then answers "and are we sending today?". That is what
makes a dry run worth reading.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import StrEnum

from app.diagnosis.context import DiagnosisContext
from app.diagnosis.models import DiagnosisResult, Issue
from app.domain.enums import Confidence, IssueCategory, IssueCode, ValidationStatus
from app.drafting.drafter import Draft
from app.drafting.outbound import OutboundVerdict
from app.partners.models import ResolutionOutcome
from app.pipeline.recipient import RecipientDecision, RecipientOutcome


class SendDecision(StrEnum):
    """The verdict, and the audit reason in one value.

    ``SEND_ALLOWED`` is the only member that permits a send. Everything else
    is a refusal naming its own cause, because an operator asking "why did
    nineteen of twenty mails get no reply?" cannot act on a single
    ``BLOCKED``.
    """

    SEND_ALLOWED = "SEND_ALLOWED"

    #: A refusal the drafter already made -- `our_end`, `production`,
    #: `foreign_credential`, `environment_unknown`, `multiple_calls`,
    #: `unexplained_response`, `secret_containment`. Those gates predate direct
    #: sending and are unchanged; this is the gate reporting that it honoured
    #: one, and `SendAuthorisation.detail` carries which.
    SEND_BLOCKED_REFUSED = "SEND_BLOCKED_REFUSED"

    SEND_BLOCKED_SECRET_CONTAINMENT = "SEND_BLOCKED_SECRET_CONTAINMENT"
    SEND_BLOCKED_REPLY_VALIDATION = "SEND_BLOCKED_REPLY_VALIDATION"
    SEND_BLOCKED_FACT_GUARD = "SEND_BLOCKED_FACT_GUARD"
    SEND_BLOCKED_UNKNOWN_ENV = "SEND_BLOCKED_UNKNOWN_ENV"
    SEND_BLOCKED_PARTNER_UNRESOLVED = "SEND_BLOCKED_PARTNER_UNRESOLVED"
    SEND_BLOCKED_MULTIPLE_PARTNERS = "SEND_BLOCKED_MULTIPLE_PARTNERS"
    SEND_BLOCKED_CREDENTIAL_LOOKUP_UNAVAILABLE = "SEND_BLOCKED_CREDENTIAL_LOOKUP_UNAVAILABLE"
    SEND_BLOCKED_AMBIGUOUS_DIAGNOSIS = "SEND_BLOCKED_AMBIGUOUS_DIAGNOSIS"
    SEND_BLOCKED_RECIPIENT_UNRESOLVED = "SEND_BLOCKED_RECIPIENT_UNRESOLVED"
    SEND_BLOCKED_AMBIGUOUS_RECIPIENT = "SEND_BLOCKED_AMBIGUOUS_RECIPIENT"
    SEND_BLOCKED_AMBIGUOUS_THREAD = "SEND_BLOCKED_AMBIGUOUS_THREAD"
    SEND_BLOCKED_INTERNAL_ERROR = "SEND_BLOCKED_INTERNAL_ERROR"
    #: The partner's URL named a path no documented endpoint matches, or the
    #: reply is about an endpoint identified from the text instead of the one in
    #: their URL. Every endpoint-scoped check is silent then, and the replies
    #: that went out on this shape (2026-09-10..24) said only "we could not
    #: verify this endpoint" -- nothing a partner can act on.
    SEND_BLOCKED_ENDPOINT_UNPLACED = "SEND_BLOCKED_ENDPOINT_UNPLACED"
    #: Nothing in the reply is a proven fault the partner can correct: only
    #: "not present in what you shared" and "could not verify" lines. Eleven
    #: partners wrote back about replies of that shape; none was helped by one.
    SEND_BLOCKED_NOTHING_TO_CORRECT = "SEND_BLOCKED_NOTHING_TO_CORRECT"
    #: The reply says what an earlier message on this thread already said, or
    #: this exact diagnosis was already sent to the partner on another thread.
    SEND_BLOCKED_REPEAT_REPLY = "SEND_BLOCKED_REPEAT_REPLY"
    #: We have already replied on this thread, and the partner's latest message
    #: carries no request or response to diagnose -- a question, a "please
    #: update", a request for a document. Re-diagnosing the old request answers
    #: none of those.
    SEND_BLOCKED_NO_NEW_EVIDENCE = "SEND_BLOCKED_NO_NEW_EVIDENCE"
    #: A composed answer (Claude + the eps MCP, added 2026-10-06) whose facts
    #: did not all check out against the documentation, or which the model
    #: itself said was ours or not an API question.
    SEND_BLOCKED_COMPOSED_UNGROUNDED = "SEND_BLOCKED_COMPOSED_UNGROUNDED"
    #: A composed answer whose quotes all check out, but about a different API
    #: than the partner's mail (2026-10-11). "Confirm IP whitelisting" was
    #: answered about Bank Account Verification and passed the old fact check,
    #: because every fact in it was real -- just not about their question.
    SEND_BLOCKED_COMPOSED_OFF_TOPIC = "SEND_BLOCKED_COMPOSED_OFF_TOPIC"

    @property
    def allowed(self) -> bool:
        return self is SendDecision.SEND_ALLOWED


@dataclass(frozen=True, slots=True)
class SendAuthorisation:
    decision: SendDecision
    #: What a person needs to know beyond the code, in words. Never a
    #: credential, never the reply body, never a partner address.
    detail: str = ""

    @property
    def allowed(self) -> bool:
        return self.decision.allowed


#: Partner resolutions that permit a production reply to be sent.
#:
#: `PARTNER_IDENTIFIED` only. A production reply that reached this point on an
#: unidentified partner is a real and useful *diagnosis* -- it reports every
#: provable request fault and asks for the missing identifier, which is why
#: `build_draft` does not refuse it and must not start. But it is a diagnosis
#: whose credential half was never checked, so under direct sending it is a
#: mail we would be sending without knowing whose request it describes.
#: Withheld, and the diagnosis is in the log for a human to send by hand.
_SENDABLE_RESOLUTIONS = frozenset({ResolutionOutcome.PARTNER_IDENTIFIED})

#: How each recipient failure maps onto a decision. Three buckets, not one,
#: because the fixes differ: a missing `Message-ID` is a provider or parsing
#: problem, two addresses in a `From` is a judgement call for a person, and a
#: thread mismatch is a bug.
_RECIPIENT_DECISIONS = {
    RecipientOutcome.NO_INBOUND_SENDER: SendDecision.SEND_BLOCKED_RECIPIENT_UNRESOLVED,
    RecipientOutcome.NO_MESSAGE_ID: SendDecision.SEND_BLOCKED_RECIPIENT_UNRESOLVED,
    RecipientOutcome.AMBIGUOUS_SENDER: SendDecision.SEND_BLOCKED_AMBIGUOUS_RECIPIENT,
    RecipientOutcome.MALFORMED_ADDRESS: SendDecision.SEND_BLOCKED_AMBIGUOUS_RECIPIENT,
    RecipientOutcome.UNREPLYABLE_ADDRESS: SendDecision.SEND_BLOCKED_AMBIGUOUS_RECIPIENT,
    RecipientOutcome.THREAD_MISMATCH: SendDecision.SEND_BLOCKED_AMBIGUOUS_THREAD,
}


def should_send(
    *,
    context: DiagnosisContext,
    result: DiagnosisResult,
    draft: Draft,
    recipient: RecipientDecision,
    validation: OutboundVerdict,
    internal_error: str = "",
    prior_replies: tuple[str, ...] = (),
    sent_on_thread: str = "",
    no_new_evidence: bool = False,
) -> SendAuthorisation:
    """Whether this reply may be delivered to this recipient.

    Every argument is required and keyword-only. A positional signature here
    would let a caller transpose the diagnosis and the draft and get an answer
    anyway; this is the one function in the system where an argument mix-up
    ends in a partner receiving something.

    ``internal_error`` is how a caller says "something threw while producing
    this". It is first because an authorisation computed over inputs that are
    known to be incomplete is worse than no authorisation.

    The last three are facts about the *thread*, computed by the caller because
    this module reads no mailbox and no database: ``prior_replies`` is the text
    of every message we already sent on it, ``sent_on_thread`` names another
    thread this exact diagnosis was already delivered on, and
    ``no_new_evidence`` says we replied before and the partner's latest message
    has nothing in it to diagnose. Defaulted, so a caller that knows none of
    them gets the old behaviour rather than a refusal.
    """
    if internal_error:
        return SendAuthorisation(
            SendDecision.SEND_BLOCKED_INTERNAL_ERROR, internal_error
        )

    # The drafter's own gates, honoured before anything is inspected. Checked
    # here rather than trusted: a refusal carries an empty body, so validating
    # first would report "the reply is empty" and bury the real reason.
    if not draft.should_create:
        return SendAuthorisation(
            SendDecision.SEND_BLOCKED_REFUSED,
            f"{draft.refusal_code or 'unknown'}: {draft.refused_reason or ''}".strip(": "),
        )

    if validation.leaks_a_secret:
        # Reported separately from the rest of validation on purpose: this one
        # means a credential nearly left the building and wants somebody now.
        return SendAuthorisation(
            SendDecision.SEND_BLOCKED_SECRET_CONTAINMENT, validation.summary
        )
    if not validation.ok:
        return SendAuthorisation(
            SendDecision.SEND_BLOCKED_REPLY_VALIDATION, validation.summary
        )

    if draft.guard is not None and not draft.guard.ok:
        # **This blocks a reply whose body is the deterministic template.**
        # `_rewrite` falls back to the baseline when the guard rejects a
        # rewrite, so the text here is the correct one and under drafting a
        # reviewer would have sent it. It is withheld anyway: a guard rejection
        # says the model altered a fact on *this* ticket, and the owner's rule
        # is that a reply violating fact or evidence constraints is not sent.
        # The cost is real and is the intended trade -- the diagnosis is in the
        # log and a person can send it. Running `--no-llm` removes the whole
        # class, because there is then no rewrite to reject.
        return SendAuthorisation(
            SendDecision.SEND_BLOCKED_FACT_GUARD, draft.guard.summary
        )

    if not context.environment_confirmed:
        # `build_draft` deliberately still drafts here when a finding stands
        # independently of the environment -- refusing outright made
        # `refused_environment_unknown` the largest outcome in the log and
        # threw away every provable fault. That reasoning holds for a *draft* a
        # person reads. It does not hold for a mail: the reply carries an
        # honest "which environment are you on?" question and says nothing
        # about the host, the port or any credential, and sending a partial
        # answer to a partner who may be live on production is not a call this
        # system gets to make unattended.
        return SendAuthorisation(
            SendDecision.SEND_BLOCKED_UNKNOWN_ENV,
            "the environment could not be established, so the reply is partial",
        )

    if context.environment.is_production:
        outcome = context.partner.outcome
        if outcome is ResolutionOutcome.MULTIPLE_PARTNERS_MATCHED:
            return SendAuthorisation(
                SendDecision.SEND_BLOCKED_MULTIPLE_PARTNERS,
                f"{len(context.partner.candidates)} partner records matched",
            )
        if outcome is ResolutionOutcome.LOOKUP_UNAVAILABLE:
            # Distinct from "not found", exactly as the resolver keeps them
            # distinct: a tunnel that timed out is our problem, and a reply
            # built over it has an unverified credential half.
            return SendAuthorisation(
                SendDecision.SEND_BLOCKED_CREDENTIAL_LOOKUP_UNAVAILABLE,
                "the partner credential lookup was unavailable",
            )
        if outcome not in _SENDABLE_RESOLUTIONS and _needs_the_partner(result, context):
            # Only when the reply corrects a credential that is the partner's
            # own. A reply about the method, a required field or a UAT key on
            # production is true whoever sent it; holding those for a person
            # left 9 partners waiting on the rack (2026-09-10 → 10-06) for a
            # check the reply never made.
            return SendAuthorisation(
                SendDecision.SEND_BLOCKED_PARTNER_UNRESOLVED,
                f"partner resolution was {outcome}",
            )

    ambiguous = _ambiguous_fields(context, result)
    if ambiguous:
        # Two values for one field in one thread, and the reply corrects that
        # field. `aggregation.py`'s R-04 already caps such a finding to
        # `LIKELY` so it cannot be stated as certain -- which was the right
        # answer for a draft. For a mail it is not enough: the correction we
        # would send names one of two values the partner appears to have used,
        # and picking is a guess.
        return SendAuthorisation(
            SendDecision.SEND_BLOCKED_AMBIGUOUS_DIAGNOSIS,
            "the reply corrects "
            + ", ".join(sorted(ambiguous))
            + ", for which the thread carries more than one value",
        )

    if not recipient.resolved:
        return SendAuthorisation(
            _RECIPIENT_DECISIONS.get(
                recipient.outcome, SendDecision.SEND_BLOCKED_RECIPIENT_UNRESOLVED
            ),
            recipient.detail,
        )

    # The four below were added on 2026-09-24 after reading every reply this
    # gate had allowed since sending was armed: 29 automatic replies on 21
    # threads, and 20 of those threads got at least one that was wrong or
    # useless. None of the four changes what is diagnosed or drafted -- the
    # draft is still recorded for a person -- only whether it goes unattended.
    # They sit after the recipient check so a reply with nowhere to go still
    # says so first.
    if no_new_evidence:
        return SendAuthorisation(
            SendDecision.SEND_BLOCKED_NO_NEW_EVIDENCE,
            "we already replied on this thread and the partner's latest message carries "
            "no request or response — it is a question or a follow-up for a person",
        )

    if sent_on_thread:
        return SendAuthorisation(
            SendDecision.SEND_BLOCKED_REPEAT_REPLY,
            f"this exact diagnosis was already sent on thread {sent_on_thread}",
        )
    if _repeats_a_prior_reply(draft.body, prior_replies):
        return SendAuthorisation(
            SendDecision.SEND_BLOCKED_REPEAT_REPLY,
            "the reply repeats what we already sent on this thread",
        )

    unplaced = _unplaced(context)
    if unplaced:
        return SendAuthorisation(SendDecision.SEND_BLOCKED_ENDPOINT_UNPLACED, unplaced)

    shows_our_call = result.probe is not None and result.probe.shows_response
    if not shows_our_call and not any(
        _is_a_correction(issue, context) for issue in result.issues
    ):
        return SendAuthorisation(
            SendDecision.SEND_BLOCKED_NOTHING_TO_CORRECT,
            "nothing in the reply is a proven fault the partner can correct — it only "
            "lists what was not shown or could not be verified",
        )

    return SendAuthorisation(SendDecision.SEND_ALLOWED)


#: Credential findings that are true without knowing whose request it is: a
#: fixed UAT credential sent to production is wrong for every partner, and a
#: timestamp that is malformed, in seconds, or past the two-minute window by the
#: server's own `Date` is wrong whoever sent it -- no partner record is read to
#: decide any of them.
_PARTNER_INDEPENDENT_AUTH = frozenset({"AUTH.SANDBOX_CREDENTIAL", "AUTH.SECRET_KEY_TIMESTAMP"})


def _needs_the_partner(result: DiagnosisResult, context: DiagnosisContext) -> bool:
    """Whether the reply corrects a credential only this partner's record can judge."""
    return any(
        issue.rule_id.startswith(("AUTH.", "PARTNER."))
        and issue.rule_id not in _PARTNER_INDEPENDENT_AUTH
        and _is_a_correction(issue, context)
        for issue in result.issues
    )


def should_send_composed(
    *,
    grounded: bool,
    grounding_detail: str,
    draft: Draft,
    recipient: RecipientDecision,
    validation: OutboundVerdict,
    prior_replies: tuple[str, ...] = (),
    on_topic: bool = True,
    topic_detail: str = "",
) -> SendAuthorisation:
    """Whether a composed answer may be delivered. Pure, like `should_send`.

    **The model's output reaches this function only as facts already checked
    by deterministic code.** ``grounded`` is `grounding.check`'s verdict, never
    the model's own: the model can make the bot quieter (``our_end``,
    ``not_api``) and can never make it send. Then the same last checks every
    reply meets -- no secret, a valid body, a resolvable recipient, not a
    repeat of what we already said.
    """
    if not grounded:
        return SendAuthorisation(
            SendDecision.SEND_BLOCKED_COMPOSED_UNGROUNDED, grounding_detail
        )
    if not on_topic:
        return SendAuthorisation(SendDecision.SEND_BLOCKED_COMPOSED_OFF_TOPIC, topic_detail)
    if validation.leaks_a_secret:
        return SendAuthorisation(
            SendDecision.SEND_BLOCKED_SECRET_CONTAINMENT, validation.summary
        )
    if not validation.ok:
        return SendAuthorisation(
            SendDecision.SEND_BLOCKED_REPLY_VALIDATION, validation.summary
        )
    if not recipient.resolved:
        return SendAuthorisation(
            _RECIPIENT_DECISIONS.get(
                recipient.outcome, SendDecision.SEND_BLOCKED_RECIPIENT_UNRESOLVED
            ),
            recipient.detail,
        )
    if _repeats_a_prior_reply(draft.body, prior_replies):
        return SendAuthorisation(
            SendDecision.SEND_BLOCKED_REPEAT_REPLY,
            "the composed answer repeats what we already sent on this thread",
        )
    return SendAuthorisation(SendDecision.SEND_ALLOWED, "composed answer passed every check")


def should_send_key_fixed(
    *,
    key_changed: bool,
    key_change_detail: str,
    draft: Draft,
    recipient: RecipientDecision,
    validation: OutboundVerdict,
    prior_replies: tuple[str, ...] = (),
) -> SendAuthorisation:
    """Whether the "fixed on our side, please retry" reply may go. Pure.

    ``key_changed`` is the creds_share tool's own report that it saved or
    replaced the partner's Developer Key in ekodb and read it back -- recorded
    in the store, never inferred. Without it the reply would claim a fix
    nobody made, which is exactly what "never reply when the fix is ours"
    forbids, so it is refused as ``refused_our_end`` would be. Then the same
    last checks every reply meets.
    """
    if not key_changed:
        return SendAuthorisation(
            SendDecision.SEND_BLOCKED_NOTHING_TO_CORRECT,
            key_change_detail or "no Developer Key change was made on our side",
        )
    if validation.leaks_a_secret:
        return SendAuthorisation(
            SendDecision.SEND_BLOCKED_SECRET_CONTAINMENT, validation.summary
        )
    if not validation.ok:
        return SendAuthorisation(
            SendDecision.SEND_BLOCKED_REPLY_VALIDATION, validation.summary
        )
    if not recipient.resolved:
        return SendAuthorisation(
            _RECIPIENT_DECISIONS.get(
                recipient.outcome, SendDecision.SEND_BLOCKED_RECIPIENT_UNRESOLVED
            ),
            recipient.detail,
        )
    if _repeats_a_prior_reply(draft.body, prior_replies):
        return SendAuthorisation(
            SendDecision.SEND_BLOCKED_REPEAT_REPLY,
            "the retry reply repeats what we already sent on this thread",
        )
    return SendAuthorisation(
        SendDecision.SEND_ALLOWED,
        f"we fixed the partner's Developer Key ({key_change_detail}); they are told to retry",
    )


def _ambiguous_fields(context: DiagnosisContext, result: DiagnosisResult) -> set[str]:
    """Fields the reply corrects for which the thread holds two values.

    Only fields a *reported issue* is about. Ambiguity on a field nothing
    reports is not a reason to withhold a reply -- the thread may well contain
    two `user_code` values in a quoted chain while the fault is a wrong method,
    and refusing there would withhold a correct answer over an irrelevant
    disagreement.
    """
    return {
        issue.field_name
        for issue in result.issues
        if issue.field_name
        and issue.field_name not in _PER_CALL_FIELDS
        and context.is_ambiguous(issue.field_name)
    }


#: Fields whose value is *meant* to differ on every attempt. Two of them in one
#: thread is a partner who retried, not a partner whose request we cannot pin
#: down -- and what the reply says about them ("generate a fresh signature from
#: a fresh timestamp", "use a new client_ref_id") does not depend on which value
#: was the latest. Withholding on them held "DMT Biometric EKYC Failed (2135)"
#: and three other threads for a person (rack, 2026-09-10 → 10-06). Identity
#: fields -- `initiator_id`, `developer_key`, `user_code` -- and `amount` stay
#: strict: there the reply names one of two values, and picking is a guess.
_PER_CALL_FIELDS = frozenset(
    {"secret_key", "secret_key_timestamp", "client_ref_id", "request_id"}
)


#: Rules whose `MISSING` verdict is a correction rather than an observation.
#:
#: Only where the documentation names the thing as required *and* we were shown
#: an actual request -- see `_is_a_correction`. Every other `MISSING` reads "was
#: not present in what you shared", which is a statement about the email, not
#: about the request: the partners who got those replies had sent the header,
#: they had simply not pasted it.
_REQUIRED_BY_THE_DOCUMENTATION = frozenset(
    {
        "PAYLOAD.REQUIRED_FIELD",
        "PAYLOAD.REQUIRED_QUERY_PARAM",
        "PAYLOAD.REQUIRED_PATH_PARAM",
        "PAYLOAD.CONDITIONAL_FIELD",
        "PAYLOAD.WADH",
    }
)


def _is_a_correction(issue: Issue, context: DiagnosisContext) -> bool:
    """Whether this finding tells the partner something to change, and is proven.

    `CONFIRMED`, and about the request -- a response code and a documented next
    step describe what happened, and on the live replies both were wrong often
    enough (a 208 read as an amount mismatch on a prepaid recharge, a 1714
    "re-run eKYC" with an empty `data.reason`) that neither may carry a reply on
    its own.
    """
    if issue.confidence is not Confidence.CONFIRMED:
        return False
    if issue.issue_code is IssueCode.TRANSACTION_STATE:
        return False
    if issue.category in (IssueCategory.RESPONSE, IssueCategory.SEQUENCE):
        return False
    if issue.rule_id == "PAYLOAD.TYPE":
        # A number where the documentation says string is true and worth
        # saying, but it is not what makes a call fail -- and on the one live
        # reply it carried alone, it stood in for an answer to the question the
        # partner had actually asked.
        return False
    if issue.status is ValidationStatus.INVALID:
        return True
    if issue.status is ValidationStatus.MISSING and issue.rule_id in _REQUIRED_BY_THE_DOCUMENTATION:
        # A field is only provably absent from a request we were shown. A
        # description in prose ("the body contains initiator_id and
        # client_ref_id") is not one, and on the DigiKhata ticket it produced
        # three `CONFIRMED` "required field missing" findings for a call the
        # partner had told us was working.
        #
        # And a request with a host: a bare `POST /customer/.../sender/{id}`
        # line under "Current failing API:" is a description too.
        #
        # And a request with headers, not only a body: a JSON block under "the
        # request payload being sent is:" is routinely a shortened excerpt, and
        # on the AePS cash-withdrawal ticket it produced four "required field
        # missing" findings about fields the partner's working calls carried.
        request = context.request
        return context.parsed_url() is not None and bool(request.headers)
    return False


def _unplaced(context: DiagnosisContext) -> str:
    """Why the reply cannot be about the call the partner made, or ``""``."""
    if context.endpoint is None:
        path = context.endpoint_path
        if path and path != "/":
            return (
                f"the path {path!r} matches no documented endpoint, so no endpoint-scoped "
                "check could run"
            )
        return ""
    stated = context.stated_endpoint_path
    if context.endpoint_from_text and stated and stated != "/":
        return (
            f"the partner's URL gave {stated!r}, and the reply is about "
            f"{context.endpoint.slug}, identified from the text instead"
        )
    return ""


_WORD = re.compile(r"[a-z0-9_]+(?:[.:/@-][a-z0-9_]+)*")

#: How much of a new reply may already be in an earlier one before it counts
#: as a repeat. The replies that were sent twice on 2026-09-18 and 2026-09-23
#: matched 100%; a reply that changed one finding in five stays well below.
_REPEAT_THRESHOLD = 0.85
_SHINGLE = 8


def _shingles(text: str) -> set[tuple[str, ...]]:
    words = _WORD.findall(text.lower())
    return {tuple(words[i : i + _SHINGLE]) for i in range(len(words) - _SHINGLE + 1)}


def _repeats_a_prior_reply(body: str, prior_replies: tuple[str, ...]) -> bool:
    """Whether most of ``body`` is already in one message we sent.

    Word shingles rather than lines, because a sent reply comes back from the
    mailbox re-wrapped and quoted, and the line breaks are the provider's.
    Containment rather than similarity, because the earlier message carries the
    partner's quoted history underneath it and is always the longer text.
    """
    mine = _shingles(body)
    if not mine:
        return False
    for prior in prior_replies:
        theirs = _shingles(prior)
        if theirs and len(mine & theirs) / len(mine) >= _REPEAT_THRESHOLD:
            return True
    return False
