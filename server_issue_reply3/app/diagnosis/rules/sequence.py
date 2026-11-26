"""Sequencing: the call the documentation says had to succeed first.

31 of the bundle's 41 documented response types carry a ``next`` slug, and
together they are a **documented sequencing graph** -- ``activate-aeps-fingpay``
answers ``1297 "User does not exist"`` with *call Onboard User*;
``dmt-get-sender`` answers ``308 "Sender not found"`` with *call Onboard
Sender*; ``bbps-pay-bill`` answers ``208`` with *re-fetch the bill*. All of it
was loaded and read by nothing.

That is what makes this finding `DOCUMENTATION` rather than invented. We are not
inferring a workflow from what the partner sent; we are quoting the endpoint's
own answer to the code it returned.

Three deliberate limits.

**It requires a pasted response.** Use case F4 -- "the partner skipped a step"
-- is not detectable from a request alone, and the plan says so outright. A
request carrying no response tells us nothing about sequencing, and a rule that
guessed here would tell partners to re-run calls that had already succeeded.

**It never fires on the endpoint's documented success.** ``dmt-get-sender``'s
``309 "Sender found"`` also carries a ``next``, and it is the happy path: the
partner did nothing wrong and there is no prerequisite to report. Only a code
the endpoint does not name as its success reaches this rule, and the
`informational` states -- outcomes reported inside a success envelope -- are
excluded for the same reason.

**It says how often the step has to be done, where the documentation says.**
The endpoint graph answers *which* call comes next and cannot answer *how often*.
The bundle's recipes can: `activate-aeps-fingpay` is `frequency: once` for the
life of an agent, `aeps-fingpay-daily-auth` is `frequency: daily`. Told only
"call Daily Auth and retry", a partner fixes today and is broken again tomorrow
morning. `RecipeTable` produces no finding of its own -- this rule stays the
single owner, which is the "one symptom, two owners" failure this codebase has
recorded three times.

**It states the step, never the code.** `RESPONSE.TRANSACTION_STATUS` already
reports the code and its documented meaning, and two rules reporting one number
is the "one symptom, two owners" failure this codebase has recorded twice. This
one adds what that rule cannot: the *call to make*, as a command the partner can
run.
"""

from __future__ import annotations

from app.apidocs.models import EndpointSpec
from app.diagnosis.context import DiagnosisContext
from app.diagnosis.models import Issue
from app.diagnosis.registry import ValidationRule
from app.diagnosis.rules.commands import call_command
from app.domain.enums import (
    Confidence,
    IssueCategory,
    IssueCode,
    RuleAuthority,
    ValidationStatus,
)


class PrerequisiteNotMetRule(ValidationRule):
    rule_id = "SEQUENCE.PREREQUISITE_NOT_MET"
    category = IssueCategory.SEQUENCE
    authority = RuleAuthority.DOCUMENTATION

    def evaluate(self, context: DiagnosisContext) -> list[Issue]:
        endpoint = context.endpoint
        response = context.response
        if endpoint is None or response is None:
            return []
        # Every carried code is tried, not just the first parseable one. The
        # sequencing codes travel in `response_type_id` *inside* a `status: 0`
        # envelope -- `dmt-get-sender`'s own sample is
        # `{"status": 0, "response_status_id": -1, "response_type_id": 309}` --
        # so returning on the first field read 0, found nothing documented, and
        # this rule could never fire on the shape it was written for.
        # `payload._documented_failure` already loops both fields; the two
        # helpers had simply diverged.
        for code in _reported_codes(response):
            documented = endpoint.status_code(code, scope="transaction")
            if documented is None or documented.informational:
                # `informational` covers both the endpoint's own success id and
                # the outcomes it reports inside a `status: 0` envelope. Neither
                # is a prerequisite the partner failed to meet.
                continue
            documented_type = endpoint.response_type(code)
            next_slug = documented_type.next_slug if documented_type else ""
            if not next_slug:
                continue
            if not _condition_holds(documented_type, response):
                # The documented next step applies to one reason only, and this
                # response either names a different one or does not say. See
                # `_condition_holds`.
                continue
            target = _by_slug(context, next_slug)
            if target is None or target.path == endpoint.path:
                # An unresolvable slug, or one pointing back at the call they
                # made. "Call this endpoint first" about the endpoint they just
                # called is not advice, and naming a step we cannot turn into a
                # path is the half-answer `prerequisite_command` exists to
                # replace.
                continue
            return self._issue(context, target)
        return []

    def _issue(self, context: DiagnosisContext, target: EndpointSpec) -> list[Issue]:
        return [
            Issue(
                issue_code=IssueCode.PREREQUISITE_NOT_MET,
                category=self.category,
                field_name="sequence",
                status=ValidationStatus.INVALID,
                rule_id=self.rule_id,
                authority=self.authority,
                confidence=Confidence.CONFIRMED,
                evidence_reference=context.ref("response_body"),
                # No `provided_value`: the code belongs to the response rule,
                # and repeating it here is the second owner this rule's
                # docstring refuses to become.
                explanation=(
                    f"The documentation answers this response with a next step: "
                    f"the {target.name} API ({target.method} {target.path})."
                ),
                solution=(
                    f"Please call the {target.name} API and complete that step, then "
                    f"retry this request.{_how_often(context, target)}"
                ),
                prerequisite_command=call_command(context, target),
            )
        ]


def _reported_codes(response) -> list[int]:
    """Every transaction code the response carries, in reading order.

    A *list*, not the first one found. Eko's envelope carries two of these at
    once -- `status` is the transport-level outcome and `response_type_id` the
    documented detail -- and on the sequencing responses the detail is the whole
    answer while `status` is `0`. Returning early on `status` meant the caller
    asked the endpoint about `0`, got nothing, and stopped.

    Deliberately **not** ``response_status_id``: the Guide says it may be 0, -1
    or 1 across these APIs and that lookups often return -1 on success, and
    reading it as the outcome has already called a successful lookup a failure
    once.
    """
    codes: list[int] = []
    for field in ("status", "response_type_id"):
        raw = response.body_field(field)
        if raw is None:
            continue
        try:
            code = int(str(raw).strip())
        except (TypeError, ValueError):
            continue
        if code not in codes:
            codes.append(code)
    return codes


def _by_slug(context: DiagnosisContext, slug: str) -> EndpointSpec | None:
    for spec in context.registry.endpoints():
        if spec.slug == slug:
            return spec
    return None


def sequence_rules() -> list[ValidationRule]:
    return [PrerequisiteNotMetRule()]


def _how_often(context: DiagnosisContext, target: EndpointSpec) -> str:
    """The documented cadence of the prerequisite, as a sentence, or nothing.

    Silent where the documentation is silent. ``frequency`` is stated on 5 of
    the 24 recipe steps, and absent means *the documentation does not say* --
    which is not the same as "every time". Inventing a cadence here would be the
    "absence of a documented counterpart is not evidence" mistake this codebase
    has made three times, and it would be worse than usual: a wrong "you only
    need to do this once" tells a partner to stop doing something they must
    repeat daily.
    """
    match context.registry.recipes.frequency_of(target.slug):
        case "once":
            return (
                " The documentation records this as a one-time step, so once it has "
                "succeeded it should not need repeating."
            )
        case "daily":
            return (
                " The documentation records this as a daily step: it has to be "
                "completed again each day before transacting."
            )
        case _:
            return ""


def _condition_holds(documented, response) -> bool:
    """Whether a conditional next-step's condition is met by this response.

    **This is the 2026-09-16 incident.** One of the 31 documented next-steps is
    not unconditional: `aeps-fingpay-daily-auth`'s 1714 says *"if `data.reason`
    is 'Please complete bank eKYC to process the transaction.', re-run the full
    eKYC from Send OTP"*. The rule read `next` and fired regardless, so a partner
    whose daily KYC failed for some other reason was told to re-run the entire
    eKYC -- expensive, wrong, and stated with the authority of the documentation.

    Fails **closed**. An unconditional step returns true; a conditional one
    returns true only when the response actually carries the documented value.
    A response that does not show the field at all returns false, and that
    asymmetry is the whole point: staying silent costs a next step we could have
    named, while firing costs a partner a day of unnecessary re-onboarding.
    """
    condition = documented.next_condition if documented is not None else None
    if condition is None:
        return True
    if response is None:
        return False
    field_path, expected = condition
    actual = _response_field(response, field_path)
    if actual is None:
        return False
    return str(actual).strip().rstrip(".").casefold() == expected.strip().rstrip(".").casefold()


def _response_field(response, path: str):
    """A dotted path out of the reported response body, or ``None``.

    `data.reason` is the only shape in use. Read tolerantly -- a partner pastes
    the envelope or just its `data` -- so both ``{"data": {"reason": ...}}`` and
    a bare ``{"reason": ...}`` answer.
    """
    body = dict(response.body or ())
    parts = path.split(".")
    for candidate in (parts, parts[1:]):
        current = body
        for key in candidate:
            if not isinstance(current, dict) or key not in current:
                current = None
                break
            current = current[key]
        if current is not None:
            return current
    return None
