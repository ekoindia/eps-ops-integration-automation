"""`decide` -- the one execution authorisation.

The sibling of `app.pipeline.sendgate.should_send`, and built to the same
shape for the same reasons: **pure**, no I/O, no clock, no model, no network.
It reads facts other stages already established and returns one decision with
one reason. A test enumerates every policy entry against every environment and
flag, so inverting any condition here fails the build.

**`ALLOWED` is the last statement in the function.** Every branch above it
returns a block. A condition that is forgotten, mistyped or inverted therefore
cannot open the gate by falling through -- the only way to reach the end is to
have passed every check on the way.

What it deliberately does not read: the partner's cURL, the partner's
response, and anything a model wrote. A partner who pasted a runnable command
for a CHARGED endpoint has not authorised us to spend their money.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from app.domain.enums import BillingClass, DetectedEnvironment, SideEffect
from app.execution.policy import PolicyEntry


class ProbeBlock(StrEnum):
    NOT_ARMED = "NOT_ARMED"
    NO_STATE_STORE = "NO_STATE_STORE"
    MULTI_CALL = "MULTI_CALL"
    ENDPOINT_UNRESOLVED = "ENDPOINT_UNRESOLVED"
    ENDPOINT_FROM_TEXT = "ENDPOINT_FROM_TEXT"
    METHOD_MISMATCH = "METHOD_MISMATCH"
    OUR_END_ADVISORY = "OUR_END_ADVISORY"
    POLICY_MISSING = "POLICY_MISSING"
    POLICY_UNREVIEWED = "POLICY_UNREVIEWED"
    BILLING_CHARGED = "BILLING_CHARGED"
    BILLING_UNKNOWN = "BILLING_UNKNOWN"
    SIDE_EFFECT = "SIDE_EFFECT"
    ENVIRONMENT_UNKNOWN = "ENVIRONMENT_UNKNOWN"
    ENVIRONMENT_FROM_STATEMENT = "ENVIRONMENT_FROM_STATEMENT"
    ENVIRONMENT_MISMATCH = "ENVIRONMENT_MISMATCH"
    ENVIRONMENT_NOT_PERMITTED = "ENVIRONMENT_NOT_PERMITTED"
    PRODUCTION_NOT_ARMED = "PRODUCTION_NOT_ARMED"
    PARTNER_UNRESOLVED = "PARTNER_UNRESOLVED"
    FOREIGN_CREDENTIAL = "FOREIGN_CREDENTIAL"
    CREDENTIALS_UNAVAILABLE = "CREDENTIALS_UNAVAILABLE"
    MISSING_INPUT = "MISSING_INPUT"
    MISSING_INPUT_OCR = "MISSING_INPUT_OCR"
    BUDGET_EXHAUSTED = "BUDGET_EXHAUSTED"


#: The operator-log sentence for every block. `test_execution_gate` walks the
#: enum, so a new reason without a sentence fails the build.
BLOCK_MEANINGS: dict[ProbeBlock, str] = {
    ProbeBlock.NOT_ARMED: "API testing is switched off (EXECUTE_FREE_APIS=0)",
    ProbeBlock.NO_STATE_STORE: "no state store for this run, so a call could not be made idempotent",
    ProbeBlock.MULTI_CALL: "the thread describes more than one endpoint",
    ProbeBlock.ENDPOINT_UNRESOLVED: "the endpoint could not be placed in the documentation",
    ProbeBlock.ENDPOINT_FROM_TEXT: (
        "the endpoint was identified from the partner's prose, not from a URL they sent"
    ),
    ProbeBlock.METHOD_MISMATCH: (
        "the partner's HTTP method is unknown or is not the documented one for this path"
    ),
    ProbeBlock.OUR_END_ADVISORY: "a known problem on our side affects this endpoint",
    ProbeBlock.POLICY_MISSING: "the endpoint has no entry in the execution policy",
    ProbeBlock.POLICY_UNREVIEWED: "the endpoint's policy entry has not been reviewed",
    ProbeBlock.BILLING_CHARGED: "the endpoint is CHARGED in the billing map",
    ProbeBlock.BILLING_UNKNOWN: "the endpoint's billing class is not FREE",
    ProbeBlock.SIDE_EFFECT: "the endpoint changes state, sends a message or moves money",
    ProbeBlock.ENVIRONMENT_UNKNOWN: "the environment could not be established",
    ProbeBlock.ENVIRONMENT_FROM_STATEMENT: (
        "the environment rests only on the partner's own words"
    ),
    ProbeBlock.ENVIRONMENT_MISMATCH: "the request and the loaded profile disagree on environment",
    ProbeBlock.ENVIRONMENT_NOT_PERMITTED: "the policy does not permit this endpoint here",
    ProbeBlock.PRODUCTION_NOT_ARMED: (
        "production API testing is switched off (EXECUTE_FREE_APIS_PRODUCTION=0)"
    ),
    ProbeBlock.PARTNER_UNRESOLVED: "the production partner was not identified",
    ProbeBlock.FOREIGN_CREDENTIAL: "the thread carries a credential that is not this partner's",
    ProbeBlock.CREDENTIALS_UNAVAILABLE: "we do not hold the credentials this call needs",
    ProbeBlock.MISSING_INPUT: "a required parameter was not in the thread",
    ProbeBlock.MISSING_INPUT_OCR: "a required parameter was read only from a screenshot",
    ProbeBlock.BUDGET_EXHAUSTED: "this run's API-testing budget is spent",
}


@dataclass(frozen=True, slots=True)
class ProbeFacts:
    """Everything `decide` may read. Already computed; nothing here is fetched."""

    armed: bool
    production_armed: bool
    has_state_store: bool
    distinct_calls: int
    endpoint_known: bool
    #: The endpoint was matched from what the partner *wrote*, not from a URL.
    endpoint_from_prose: bool
    #: The partner's method is known and is the resolved spec's method. The
    #: registry falls back to a sibling spec on a missing or wrong method, and
    #: calling that sibling would test a call the partner never made.
    method_matches: bool
    #: An `our_end` advisory is live for this endpoint and not overridden.
    our_end_advisory: bool
    entry: PolicyEntry | None
    detected: DetectedEnvironment
    from_statement: bool
    #: The loaded profile's name -- ``staging`` or ``production``.
    profile_name: str
    partner_identified: bool
    foreign_credential: bool
    credentials_available: bool
    missing_inputs: tuple[str, ...]
    ocr_inputs: tuple[str, ...]
    budget_remaining: int


@dataclass(frozen=True, slots=True)
class ExecutionDecision:
    allowed: bool
    block: ProbeBlock | None = None

    @property
    def reason(self) -> str:
        if self.block is None:
            return "every execution check passed"
        return BLOCK_MEANINGS[self.block]


def _blocked(block: ProbeBlock) -> ExecutionDecision:
    return ExecutionDecision(False, block)


_PROFILE_OF = {
    DetectedEnvironment.STAGING: "staging",
    DetectedEnvironment.PRODUCTION: "production",
}


def decide(facts: ProbeFacts) -> ExecutionDecision:
    """May we call this endpoint ourselves, now? First refusal wins."""
    if not facts.armed:
        return _blocked(ProbeBlock.NOT_ARMED)
    if not facts.has_state_store:
        return _blocked(ProbeBlock.NO_STATE_STORE)
    if facts.distinct_calls >= 2:
        return _blocked(ProbeBlock.MULTI_CALL)
    if not facts.endpoint_known:
        return _blocked(ProbeBlock.ENDPOINT_UNRESOLVED)
    if facts.endpoint_from_prose:
        return _blocked(ProbeBlock.ENDPOINT_FROM_TEXT)
    if not facts.method_matches:
        return _blocked(ProbeBlock.METHOD_MISMATCH)
    if facts.our_end_advisory:
        return _blocked(ProbeBlock.OUR_END_ADVISORY)

    entry = facts.entry
    if entry is None:
        return _blocked(ProbeBlock.POLICY_MISSING)
    # CHARGED first: it is the billing map's own verdict, it needs no review to
    # be believed, and it is the reason an operator most needs to read.
    if entry.billing is BillingClass.CHARGED:
        return _blocked(ProbeBlock.BILLING_CHARGED)
    if entry.reviewed is not True:
        return _blocked(ProbeBlock.POLICY_UNREVIEWED)
    if entry.billing is not BillingClass.FREE:
        return _blocked(ProbeBlock.BILLING_UNKNOWN)
    if entry.side_effect is not SideEffect.NONE:
        return _blocked(ProbeBlock.SIDE_EFFECT)

    if facts.detected not in _PROFILE_OF:
        return _blocked(ProbeBlock.ENVIRONMENT_UNKNOWN)
    if facts.from_statement:
        return _blocked(ProbeBlock.ENVIRONMENT_FROM_STATEMENT)
    environment = _PROFILE_OF[facts.detected]
    if environment != facts.profile_name:
        return _blocked(ProbeBlock.ENVIRONMENT_MISMATCH)
    if environment not in entry.environments:
        return _blocked(ProbeBlock.ENVIRONMENT_NOT_PERMITTED)

    if environment == "production":
        if not facts.production_armed:
            return _blocked(ProbeBlock.PRODUCTION_NOT_ARMED)
        if not facts.partner_identified:
            return _blocked(ProbeBlock.PARTNER_UNRESOLVED)
    if facts.foreign_credential:
        return _blocked(ProbeBlock.FOREIGN_CREDENTIAL)
    if not facts.credentials_available:
        return _blocked(ProbeBlock.CREDENTIALS_UNAVAILABLE)

    if facts.missing_inputs:
        return _blocked(ProbeBlock.MISSING_INPUT)
    if facts.ocr_inputs:
        return _blocked(ProbeBlock.MISSING_INPUT_OCR)
    if facts.budget_remaining <= 0:
        return _blocked(ProbeBlock.BUDGET_EXHAUSTED)

    return ExecutionDecision(True)
