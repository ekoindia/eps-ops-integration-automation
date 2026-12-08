"""The reply we send when we could not work out the answer.

Every other path in this package answers a question. This one admits that we
could not, and asks for exactly what would let us. It exists because the
alternative in production was silence: a thread the send gate blocked was
recorded, logged, and then nothing reached the partner at all, so a ticket we
could not diagnose looked identical to a ticket nobody had read.

**It states no findings.** That is the whole of its safety argument, and it is
why it may be sent in cases where a diagnosis may not. The gates it bypasses --
`SEND_BLOCKED_PARTNER_UNRESOLVED` and `SEND_BLOCKED_UNKNOWN_ENV` above all --
block a *diagnosis* whose credential half or environment half was never
checked. Those halves are the risk. A message that asserts nothing about the
partner's request, quotes nothing back, names no host, port, credential or
field verdict, and carries only a list of things we are asking for, has no
unchecked half to be wrong about. Anything that changes that -- a finding, a
quoted value, a correction, a "your X is wrong" -- makes the safety argument
false and must not be added here. `tests/unit/test_information_request.py`
pins it.

**One per thread, for the life of the thread.** Enforced in the state store on
a `thread_id` primary key rather than on a diagnosis fingerprint. That is the
deliberate difference from `processed_thread`: a diagnosis id changes whenever
the evidence changes, so keying on it would send a fresh "please tell us X"
every time a partner replied with a screenshot -- which is the exact behaviour
that makes an automated mailbox intolerable.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum

from app.diagnosis.context import DiagnosisContext
from app.drafting.templates import GREETING, SIGN_OFF
from app.partners.models import ResolutionOutcome


class Trigger(StrEnum):
    """Why we are asking rather than answering. One per shape, not one per gate.

    The value reaches the operator log and the state store, so it is the
    answer to "what made us write to this partner without a diagnosis?".
    """

    #: Production, and nothing in the thread identifies whose account it is.
    PARTNER_UNIDENTIFIED = "partner_unidentified"
    #: Staging and production give different answers and we cannot tell which.
    ENVIRONMENT_UNKNOWN = "environment_unknown"
    #: The request checks out and no rule explains the response reported.
    NO_EXPLANATION = "no_explanation"
    #: The thread is about our API but carries neither a request nor a response.
    NO_REQUEST_EVIDENCE = "no_request_evidence"
    #: The thread holds several calls whose values disagree, and the field a
    #: correction would name is one of them. We can see a fault; we cannot see
    #: which call the partner wants answered, and picking is a guess.
    MULTIPLE_CANDIDATE_VALUES = "multiple_candidate_values"
    #: The partner reports a fault on our host -- an expired certificate --
    #: and nothing in the thread says which environment or address the call
    #: went to. Decided by the orchestrator through
    #: `our_end.unconfirmed_partner_claim`, never by a send-gate decision.
    UNCONFIRMED_SERVER_FAULT = "unconfirmed_server_fault"
    #: The partner reports a PAN verification failure while onboarding
    #: retailers and the thread carries no request or response (owner,
    #: 2026-12-07; Nexone `1a245b7b6970e053`). Decided by the orchestrator
    #: through `app.pipeline.pan_verification.reported`, never by a send-gate
    #: decision, and armed by its own switch.
    PAN_VERIFICATION_FAILED = "pan_verification_failed"


#: Send-gate decisions that mean "we could not establish enough", and so
#: qualify for an ask.
#:
#: Everything absent from this map is absent on purpose, and the omissions
#: carry more weight than the entries:
#:
#: * `SEND_BLOCKED_REFUSED` with `our_end` -- the standing rule is that we do
#:   not write automatically when the problem is ours. An ask would be a reply
#:   that implies somebody is working on it. **One narrow exception, reached
#:   outside this map** (owner, 2026-10-14): an expired certificate named only
#:   in the partner's words, on a thread that never says which environment or
#:   address -- `Trigger.UNCONFIRMED_SERVER_FAULT`. There we do not yet know
#:   the problem is ours, or on which host, and nobody can check it until the
#:   partner says.
#: * `foreign_credential` -- the thread holds a key that is not this partner's.
#:   Writing back at all before a person has established whose account it is
#:   risks addressing the wrong one.
#: * `SEND_BLOCKED_AMBIGUOUS_DIAGNOSIS` **was** absent, on the reasoning that we
#:   do know the answer and the useful ask names the two values -- which would
#:   be stating a finding. Reversed on 2026-09-18, and recorded rather than
#:   overwritten because the reasoning was sound and only its conclusion was
#:   wrong: an ask that names the values is indeed forbidden, but it is not the
#:   only ask available. `MULTIPLE_CANDIDATE_VALUES` asks for **one** failing
#:   call in isolation and names nothing -- no field, no value, no verdict --
#:   so the safety argument above holds unchanged. What the old bullet cost is
#:   on the record: thread `1a08124d817a0f4a` sat withheld for four days and
#:   ~97 runs while the partner waited, and a person answered it by hand.
#: * `SEND_BLOCKED_SECRET_CONTAINMENT`, `_FACT_GUARD`, `_REPLY_VALIDATION` --
#:   safety verdicts on a body we are not going to send. Re-entering the send
#:   path after one of those, by any route, is how a containment failure turns
#:   into a delivery.
#: * every recipient and thread decision -- there is no established address to
#:   send an ask to either.
#: * `SEND_BLOCKED_CREDENTIAL_LOOKUP_UNAVAILABLE` -- a tunnel that timed out is
#:   our outage. The partner has nothing to supply that would fix it.
#: Keyed by the decision's *string* value rather than by `SendDecision`, so
#: this module imports nothing from `app.pipeline`. Drafting is a leaf: the
#: pipeline asks it for text, never the other way round, and a back-edge here
#: would put `sendgate` and `information` in an import cycle the moment either
#: grew a convenience re-export.
_DECISION_TRIGGERS: dict[str, Trigger] = {
    "SEND_BLOCKED_PARTNER_UNRESOLVED": Trigger.PARTNER_UNIDENTIFIED,
    "SEND_BLOCKED_MULTIPLE_PARTNERS": Trigger.PARTNER_UNIDENTIFIED,
    "SEND_BLOCKED_UNKNOWN_ENV": Trigger.ENVIRONMENT_UNKNOWN,
    "SEND_BLOCKED_AMBIGUOUS_DIAGNOSIS": Trigger.MULTIPLE_CANDIDATE_VALUES,
}

#: Drafter refusal codes that qualify, reached through `SEND_BLOCKED_REFUSED`.
#: `our_end`, `production`, `foreign_credential`, `secret_containment` and
#: `multiple_calls` are deliberately not here -- see above.
_REFUSAL_TRIGGERS: dict[str, Trigger] = {
    "environment_unknown": Trigger.ENVIRONMENT_UNKNOWN,
    "unexplained_response": Trigger.NO_EXPLANATION,
}


@dataclass(frozen=True, slots=True)
class Ask:
    """One thing we need. ``key`` is ours, ``text`` is the partner's."""

    key: str
    text: str


#: The catalogue. Partner-facing wording lives here and nowhere else, so the
#: test that asserts no finding ever appears in an ask has one place to read.
_CATALOGUE: dict[str, str] = {
    "environment": (
        "Whether this call is against production or UAT (staging)."
    ),
    "csp_code": "Your Eko code (CSP code).",
    "initiator_id": "The initiator_id you are sending with the request.",
    "url": "The full request URL, including the host and the port.",
    "method": "The HTTP method you are using for this call.",
    "request_body": (
        "The complete request body as you send it, with the field names."
    ),
    "response": (
        "The exact response you receive, including the HTTP status and the "
        "full response body."
    ),
    "occurred_at": (
        "The date and time of one failing call, with the timezone, so we can "
        "locate it."
    ),
    "client_ref_id": (
        "The client_ref_id you sent on that call, if your request carries one."
    ),
    #: The one ask `_already_supplied` can never subtract, and that is the
    #: point of it. Every other request-shaped key is removed once the thread
    #: carries a request -- and a thread reaching
    #: `MULTIPLE_CANDIDATE_VALUES` carries several, which is the problem. An
    #: ask built only from subtractable keys would decline itself and leave
    #: the silence this trigger exists to end.
    #:
    #: It asks for an artefact, not a value, so it states no finding: it does
    #: not say which field disagrees, what we think the right value is, or
    #: that anything is wrong at all.
    "single_failing_call": (
        "One failing call on its own: the complete request as you send it, "
        "and the exact response you get back for that same call. A fresh "
        "mail carrying just that one call is ideal."
    ),
    #: Asked only by `Trigger.PAN_VERIFICATION_FAILED`, and deliberately **not**
    #: in `ASK_KEYS`, so the composer's menu is unchanged. One artefact, in
    #: whatever form the partner has it: the extractor reads a cURL, a Postman
    #: transcription, a logged request envelope or header map, and a console
    #: dump. Headers are asked for because `sendgate` treats a body shown
    #: without them as an excerpt and will not send a correction about it; the
    #: key values may be masked, and a masked key is judged on what is visible.
    "pan_failing_request": (
        "The complete request your system sends for one failing retailer: the "
        "full URL (including the host and the port), the headers, and the full "
        "request body. A cURL command or a copy from your server logs is fine. "
        "Please mask the values of developer_key and secret-key."
    ),
}

#: Rendering order, fixed so two runs over the same thread produce the same
#: mail. Dict order would do it too; naming it says it is load-bearing.
_ORDER = (
    "pan_failing_request",
    "environment",
    "csp_code",
    "initiator_id",
    "url",
    "method",
    "request_body",
    "response",
    "single_failing_call",
    "occurred_at",
    "client_ref_id",
)

#: The ask menu the composer may choose from (2026-10-11): keys only, so a
#: composed ask never carries words of the model's own. Public on purpose.
#: The PAN-verification key is excluded on purpose: widening the model's menu
#: is not part of that fix.
_TRIGGER_ONLY_KEYS = frozenset({"pan_failing_request"})
ASK_KEYS: tuple[str, ...] = tuple(key for key in _ORDER if key not in _TRIGGER_ONLY_KEYS)


def ask_text(key: str) -> str:
    """The partner-facing wording for an ask key; empty for an unknown key."""
    return _CATALOGUE.get(key, "")

#: What each trigger asks for before anything already in the thread is
#: subtracted.
_WANTED: dict[Trigger, tuple[str, ...]] = {
    Trigger.PARTNER_UNIDENTIFIED: ("csp_code", "initiator_id"),
    # Not just the environment and the URL, though those are what the gate
    # actually blocked on. A thread reaches this trigger because it carried too
    # little to pin down, and the commonest shape of that -- the BWSSB ticket
    # is the specimen -- is a partner who pasted the *response* and never the
    # request: no URL to read an environment off, no body to check, and no code
    # identifying whose account it is. Asking only the two things the gate
    # named earns one round trip and still leaves us unable to answer.
    #
    # Nothing here is asked blind. `_already_supplied` subtracts whatever the
    # thread holds, so a partner who did paste their response is not asked for
    # it again -- which is exactly what happens on this ticket.
    Trigger.ENVIRONMENT_UNKNOWN: (
        "environment",
        "csp_code",
        "url",
        "request_body",
        "response",
    ),
    Trigger.NO_EXPLANATION: (
        "csp_code",
        "initiator_id",
        "occurred_at",
        "client_ref_id",
    ),
    Trigger.NO_REQUEST_EVIDENCE: (
        "environment",
        "url",
        "method",
        "request_body",
        "response",
    ),
    # Three keys, none of them subtractable, so this ask cannot decline
    # itself -- see `single_failing_call` in the catalogue. `occurred_at` and
    # `client_ref_id` are what let a person find the call at our end once the
    # partner names it.
    Trigger.MULTIPLE_CANDIDATE_VALUES: (
        "single_failing_call",
        "occurred_at",
        "client_ref_id",
    ),
    # What locates a TLS failure: which environment, the exact address (host
    # and port each carry their own certificate), and when. No `response` --
    # a refused handshake has none -- and no request body, which plays no part
    # in a certificate check.
    Trigger.UNCONFIRMED_SERVER_FAULT: (
        "environment",
        "url",
        "occurred_at",
    ),
    # What lets the rule engine diagnose the partner's follow-up: the call as
    # sent (Onboard User's body carries the first_name, last_name and dob the
    # bank checks) and what came back. No CSP code: the initiator_id in the
    # request identifies the partner. The trigger is only taken on a thread with
    # no request or response, so neither is ever subtracted.
    Trigger.PAN_VERIFICATION_FAILED: (
        "pan_failing_request",
        "response",
    ),
}

#: Why we are writing, in the partner's words. No finding, no value, no
#: correction -- see the module docstring.
_REASON: dict[Trigger, str] = {
    Trigger.PARTNER_UNIDENTIFIED: (
        "This request is against production. The thread does not carry an "
        "identifier we can match to your account, so we are not able to check "
        "it against the credentials issued to you."
    ),
    Trigger.ENVIRONMENT_UNKNOWN: (
        "We could not establish whether this request is against production or "
        "UAT. The two are configured differently, so answering without "
        "knowing which one you are on would risk sending you details that do "
        "not apply to your setup."
    ),
    Trigger.NO_EXPLANATION: (
        "As far as we are able to check it, the request itself is in order, "
        "so the response you are seeing is not explained by anything in it. "
        "We need to trace the call at our end."
    ),
    Trigger.NO_REQUEST_EVIDENCE: (
        "The thread does not yet carry the request or the response, so there "
        "is nothing for us to check."
    ),
    # Names no field and no value. "The details differ between them" is as
    # close as this may come: saying *which* detail differs, or what we
    # believe it should be, is a finding and belongs in a reply that passed
    # the send gate -- which by construction this one did not.
    Trigger.MULTIPLE_CANDIDATE_VALUES: (
        "This thread now carries more than one call, and the details differ "
        "between them. We are not able to tell which of them you would like "
        "us to look at, and an answer written against a different call than "
        "the one you are asking about would not apply to yours."
    ),
    # Repeats the partner's own report and confirms nothing: not that the
    # certificate expired, not that it is ours, not that anything was fixed.
    Trigger.UNCONFIRMED_SERVER_FAULT: (
        "You have reported a certificate error, but the thread does not say "
        "whether the call was made to production or to UAT "
        "(staging), or which address it was sent to. Our environments are "
        "served separately, so we need these details to check the right one."
    ),
    # Repeats the partner's own report, then asks them to check something.
    # Neither sentence is a verdict on their data: it does not say anything
    # they sent is wrong, only what the bank compares.
    Trigger.PAN_VERIFICATION_FAILED: (
        "You have reported that PAN verification fails during retailer "
        "onboarding. The bank matches the retailer's name and date of birth "
        "against the PAN record, so please also check that the first name, "
        "last name and date of birth your system sends are exactly as printed "
        "on the PAN card, including every initial."
    ),
}

#: Stated on every ask, because an ask is the one message in the system that
#: invites the partner to send us things. Left off, the honest reading of
#: "send us the initiator_id you are using" is "send us your credentials".
_SECRECY_NOTE = (
    "Please do not send your developer_key, secret-key, access key or any "
    "generated signature by email. If any of those are needed, tell us and we "
    "will arrange a secure channel for them."
)

_CLOSE = "Once we have the above we will look into this and come back to you."

#: The sentence before `_REASON`. Per-trigger because the default asserts
#: something `MULTIPLE_CANDIDATE_VALUES` must not assert: on that trigger we
#: *can* see a fault, and telling the partner we cannot identify a cause would
#: be untrue in the one direction that matters -- it invites them to stop
#: looking. It says nothing about what we found, only that we cannot say which
#: call it belongs to.
_PREAMBLE_DEFAULT = "We are not able to identify the cause from the details shared so far."
_PREAMBLE: dict[Trigger, str] = {
    Trigger.MULTIPLE_CANDIDATE_VALUES: (
        "We need one more thing before we can answer this accurately."
    ),
}


@dataclass(frozen=True, slots=True)
class InformationRequest:
    """An ask, ready to send, or a decision not to make one."""

    trigger: Trigger | None = None
    asks: tuple[Ask, ...] = field(default_factory=tuple)
    subject: str = ""
    body: str = ""
    #: Operator-facing reason this was not produced. Empty when it was.
    declined: str = ""

    @property
    def applies(self) -> bool:
        return self.trigger is not None and bool(self.body)

    @property
    def ask_keys(self) -> tuple[str, ...]:
        return tuple(ask.key for ask in self.asks)


def trigger_for(decision: str, refusal_code: str = "") -> Trigger | None:
    """Which ask, if any, a blocked send earns.

    Pure, and separate from rendering, so the policy question -- *may we write
    to this partner at all?* -- is answerable in a test without building a
    context, a thread or a mailbox. Takes the decision as a string for the
    reason given on `_DECISION_TRIGGERS`.
    """
    decision = str(decision)
    if decision == "SEND_ALLOWED":
        return None
    if decision == "SEND_BLOCKED_REFUSED":
        return _REFUSAL_TRIGGERS.get(refusal_code or "")
    return _DECISION_TRIGGERS.get(decision)


def build_information_request(
    *,
    trigger: Trigger,
    subject: str,
    context: DiagnosisContext | None = None,
) -> InformationRequest:
    """Render the ask for ``trigger``, minus anything the thread already has.

    ``context`` is optional because `Trigger.NO_REQUEST_EVIDENCE` is decided
    before a context exists -- that path has, by definition, nothing to
    subtract.
    """
    wanted = _WANTED[trigger]
    have = _already_supplied(context)
    keys = [key for key in _ORDER if key in wanted and key not in have]
    if not keys:
        # Everything this trigger would ask for is already in the thread.
        # Sending "please send us nothing" is worse than staying quiet, and a
        # person reading the log gets a more useful signal from the decline.
        return InformationRequest(
            declined="the thread already carries everything this ask would request"
        )

    asks = tuple(Ask(key, _CATALOGUE[key]) for key in keys)
    reply_subject = (
        subject if subject.lower().startswith("re:") else f"Re: {subject}".strip()
    )
    return InformationRequest(
        trigger=trigger,
        asks=asks,
        subject=reply_subject,
        body=_render(trigger, asks),
    )


def _already_supplied(context: DiagnosisContext | None) -> set[str]:
    """Keys the thread already answers, so the ask does not re-request them.

    Asking a partner for something they have already sent is how an automated
    mailbox teaches people to stop reading it.
    """
    if context is None:
        return set()
    have: set[str] = set()
    request = context.request
    parsed = request.parsed_url()
    if request.url and parsed is not None and parsed.host:
        have.add("url")
    if request.method:
        have.add("method")
    if (request.body or request.raw_body) and not context.no_request_was_shared:
        # The same trap `no_request_was_shared` exists for, one layer up. The
        # extractor scrapes a labelled prose line into `body`, so a thread whose
        # only request-shaped content is "Initiator ID: 9000023811" reads as
        # having supplied a request body -- and the ask then does not request
        # the one artefact that would let us diagnose the ticket at all.
        have.add("request_body")
    if context.response is not None:
        have.add("response")
    if context.environment_confirmed:
        have.add("environment")
    if context.partner.outcome is ResolutionOutcome.PARTNER_IDENTIFIED:
        have.update({"csp_code", "initiator_id"})
    return have


def _render(trigger: Trigger, asks: tuple[Ask, ...]) -> str:
    parts = [
        GREETING,
        "",
        "Thank you for writing in. We have reviewed this thread.",
        "",
        _PREAMBLE.get(trigger, _PREAMBLE_DEFAULT) + " " + _REASON[trigger],
        "",
        "So that we can take this forward, please send us the following:",
        "",
    ]
    parts.extend(f"{number}. {ask.text}" for number, ask in enumerate(asks, 1))
    parts.extend(["", _SECRECY_NOTE, "", _CLOSE, "", SIGN_OFF])
    return "\n".join(parts).strip() + "\n"
