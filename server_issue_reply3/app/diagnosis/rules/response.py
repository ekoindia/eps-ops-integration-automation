"""Response rules -- two levels, per the published error-code table.

A status code corroborates; it does not accuse. HTTP 403 is documented as
"incorrect secret-key or timestamp", so on its own it is reported as LIKELY and
names only those two fields. It is never allowed to become a confident claim
about a user code or a developer key that we have no evidence for.

Transaction-scope codes travel *inside* an HTTP 200, so a 200 is not by itself
a success.
"""

from __future__ import annotations

from itertools import pairwise
from typing import Any

from app.diagnosis.context import DiagnosisContext
from app.diagnosis.models import Issue
from app.diagnosis.registry import ValidationRule
from app.domain.enums import (
    Confidence,
    IssueCategory,
    IssueCode,
    RuleAuthority,
    ValidationStatus,
)

_SUCCESS_TRANSACTION_CODES = {0}


def _documented(context: DiagnosisContext, code: int, *, scope: str):
    """The published meaning for a code: **this endpoint's first**.

    Three sources, in order, and the order is the whole point.

    1. **The endpoint's own** `responseTypes` / `errorScenarios`. 41 documented
       response types across 25 endpoints and 136 error scenarios across 59,
       and none of it was read -- every verdict came from a global table
       instead. That cannot express what the documentation actually says:
       `status: 97` is *"invalid Aadhaar encryption"* on the AePS eKYC calls
       and *"a required field is missing"* on BBPS, and a single table has to
       pick one and be wrong about the other.
    2. **The published global table**, `topics.errors` -- sixteen codes that
       hold across every endpoint.
    3. **The environment's own extras**, which for production is the
       Integration Guide's nine codes. Last because they are a hand
       transcription and cannot be cited as a doc page.

    No rule changed to gain this. The endpoint returns the same `StatusCode`
    shape the tables return, so it is simply asked first -- and deliberately
    **not** a second rule beside the existing ones: two rules reporting the
    same code is one symptom with two owners, which this codebase already
    records as the way a partner gets sent in two directions at once.
    """
    endpoint = context.endpoint
    if endpoint is not None:
        scoped = endpoint.status_code(code, scope=scope)
        if scoped is not None:
            return scoped
    table = context.registry.error_codes
    found = table.http(code) if scope == "http" else table.transaction(code)
    if found is not None:
        return found
    extra = context.profile.extra_status_codes()
    return extra.http(code) if scope == "http" else extra.transaction(code)


def _documented_state(context: DiagnosisContext, response):
    """A documented state the endpoint reports *inside* a success envelope."""
    endpoint = context.endpoint
    if endpoint is None:
        return None
    raw = response.body_field("response_type_id")
    try:
        code = int(str(raw).strip())
    except (TypeError, ValueError):
        return None
    documented = endpoint.status_code(code, scope="transaction")
    return documented if documented is not None and documented.informational else None


def _from_response_type(context: DiagnosisContext, response) -> int | None:
    """A code taken from ``response_type_id``, where the endpoint documents it.

    Deliberately narrow. An id the endpoint's table does not carry tells us
    nothing -- and `-1`, which every documented failure in the Guide uses,
    tells us nothing by design.
    """
    endpoint = context.endpoint
    if endpoint is None:
        return None
    raw = response.body_field("response_type_id")
    try:
        code = int(str(raw).strip())
    except (TypeError, ValueError):
        return None
    if code < 0:
        return None
    return code if endpoint.status_code(code, scope="transaction") is not None else None


def _failure_without_a_code(response) -> bool:
    """``response_status_id`` says a failure and nothing names it.

    Kept because dropping the field entirely would lose a real case: a
    response reporting a failure that carries no `status` and no documented
    `response_type_id` is still a failure, and saying so -- at `UNCONFIRMED`,
    naming nothing -- beats silence. What it must never do is put a number
    beside "expected 0".
    """
    if response.body_field("status") is not None:
        return False
    raw = response.body_field("response_status_id")
    try:
        # **Only `1`.** The Guide: "response_status_id may be 0, -1, or 1
        # across these APIs (lookups and bill fetch often return -1 on
        # success)". A `!= 0` test therefore reported a successful lookup as a
        # failure -- the same fault in a new place, and on the very field this
        # change stopped trusting.
        return int(str(raw).strip()) == 1
    except (TypeError, ValueError):
        return False


def _is_a_transaction_code(context: DiagnosisContext, code: int | None) -> bool:
    """Whether the documentation calls this a transaction code and not an HTTP one.

    Both halves matter. `200` is documented in the HTTP table *and* `0` in the
    transaction table, and a genuine `403` must stay an HTTP status -- so a code
    listed under `http` anywhere is never reclassified.
    """
    if code is None:
        return False
    if _documented(context, code, scope="http") is not None:
        return False
    return _documented(context, code, scope="transaction") is not None


class HttpStatusRule(ValidationRule):
    rule_id = "RESPONSE.HTTP_STATUS"
    category = IssueCategory.RESPONSE
    authority = RuleAuthority.DOCUMENTATION

    def evaluate(self, context: DiagnosisContext) -> list[Issue]:
        response = context.response
        if response is None or response.http_status is None:
            return []
        code = response.http_status
        if code < 400:
            return []
        if _is_a_transaction_code(context, code):
            # A number the partner labelled "Response" that our own tables
            # document as a *transaction* code is not an HTTP status, and
            # calling it one is a factually wrong sentence: `461`, `463`,
            # `342`, `347`, `319` and `346` are all Eko transaction outcomes
            # that fall in the range an HTTP status occupies, and none is a
            # real HTTP code. A live BBPS ticket wrote `Response: 461` and the
            # reply opened "including the HTTP 461 you reported" on a call that
            # never returned an HTTP error at all.
            #
            # `TransactionStatusRule` picks it up instead -- see the fallback
            # there -- so the code is still explained, just correctly.
            return []

        documented = _documented(context, code, scope="http")
        meaning = documented.meaning if documented else None

        return [
            Issue(
                issue_code=IssueCode.HTTP_ERROR_STATUS,
                category=self.category,
                field_name="http_status",
                status=ValidationStatus.INVALID,
                rule_id=self.rule_id,
                authority=documented.authority if documented else self.authority,
                # Corroborating evidence only. Aggregation promotes this to
                # CONFIRMED when an independent rule proved a matching cause.
                confidence=Confidence.LIKELY,
                evidence_reference=context.ref("response_status"),
                provided_value=str(code),
                expected_value="200",
                explanation=(
                    f"The API returned HTTP {code}. {meaning}"
                    if meaning
                    else f"The API returned HTTP {code}."
                ),
                solution=(
                    "Please apply the corrections listed above and retry the request."
                ),
            )
        ]


class TransactionStatusRule(ValidationRule):
    rule_id = "RESPONSE.TRANSACTION_STATUS"
    category = IssueCategory.RESPONSE
    authority = RuleAuthority.DOCUMENTATION

    def evaluate(self, context: DiagnosisContext) -> list[Issue]:
        response = context.response
        if response is None:
            return []
        raw = response.body_field("status")
        if raw is None:
            # **Not `response_status_id`.** The Integration Guide is explicit:
            # "response_status_id may be 0, -1, or 1 across these APIs
            # (lookups and bill fetch often return -1 on success); rely on
            # status and the documented response_type_id to branch." Reading it
            # as the outcome therefore called a *successful* lookup a failure.
            #
            # `response_type_id` is the documented alternative, and it is only
            # usable where the endpoint's own table says what the id means --
            # `-1` appears in every documented failure and names nothing.
            raw = _from_response_type(context, response)
        if raw is not None and _is_a_transaction_code(context, response.http_status):
            try:
                if int(str(raw).strip()) in _SUCCESS_TRANSACTION_CODES:
                    # The pasted body reports success while the partner reported
                    # a failure code. A success body cannot explain the failure
                    # they wrote in, and `HttpStatusRule` has already stood
                    # down for this code -- so reading the body here dropped
                    # the only code the ticket contained.
                    raw = None
            except (TypeError, ValueError):
                pass
        if raw is None and _is_a_transaction_code(context, response.http_status):
            # The partner wrote `Response: 461` in prose and pasted no body, so
            # the code arrived as `http_status`. It is documented as a
            # transaction outcome, so this rule owns it -- otherwise the honest
            # alternative to the wrong "HTTP 461" sentence would be saying
            # nothing at all about the one code the partner did give us.
            raw = response.http_status
        if raw is None:
            if _failure_without_a_code(response):
                return [self._unnamed_failure(context, response)]
            return []
        try:
            code = int(raw)
        except (TypeError, ValueError):
            return []
        if code in _SUCCESS_TRANSACTION_CODES:
            # `status: 0` is not always the end of it. `bbps-district-discome`
            # documents 2434 as *"Districts could not be fetched. The envelope
            # still carries `status: 0`, so branch on this id rather than on
            # `status`"* -- and fifteen of the bundle's 136 error scenarios are
            # that shape. Returning here read the envelope and ignored the
            # documentation's own instruction about it.
            state = _documented_state(context, response)
            return [self._state(context, state)] if state is not None else []

        documented = _documented(context, code, scope="transaction")
        message = response.body_field("message")
        detail = documented.meaning if documented else (str(message) if message else None)

        if documented is not None and documented.informational:
            return [self._state(context, documented)]

        return [
            Issue(
                issue_code=IssueCode.TRANSACTION_ERROR_STATUS,
                category=self.category,
                field_name="status",
                status=ValidationStatus.INVALID,
                rule_id=self.rule_id,
                authority=documented.authority if documented else self.authority,
                confidence=Confidence.LIKELY if documented else Confidence.UNCONFIRMED,
                evidence_reference=context.ref("response_body"),
                provided_value=str(code),
                expected_value="0",
                explanation=(
                    f"The API responded with transaction status {code}. {detail}"
                    if detail
                    else (
                        f"The API responded with transaction status {code}, which is not "
                        "documented in the current error-code table."
                    )
                ),
                solution=(
                    "Please review the corrections above and retry; if the same status "
                    "persists, share the full response so we can investigate."
                ),
            )
        ]


    def _state(self, context: DiagnosisContext, documented) -> Issue:
        """State, not a fault.

        `expected_value` is deliberately absent: there is nothing for the
        partner to change, and printing `expected: 0` beside "already
        activated" is what produced a reply telling somebody their working
        service had failed.
        """
        return Issue(
            issue_code=IssueCode.TRANSACTION_STATE,
            category=self.category,
            field_name="status",
            status=ValidationStatus.NOT_APPLICABLE,
            rule_id=self.rule_id,
            authority=documented.authority,
            confidence=Confidence.CONFIRMED,
            evidence_reference=context.ref("response_body"),
            provided_value=str(documented.code),
            explanation=documented.partner_note or documented.meaning,
            solution="",
        )

    def _unnamed_failure(self, context: DiagnosisContext, response) -> Issue:
        """`response_status_id` says a failure and nothing names it.

        `UNCONFIRMED`, and carrying **no** `expected_value`: the whole reason
        `response_status_id` is no longer read as the outcome is that the Guide
        says it may be 0, -1 or 1 across these APIs and that lookups often
        return -1 on success. So the honest statement is that the response
        reports a failure without naming one -- not a number beside
        "expected 0", which is what the old fallback produced on a call that
        had worked.
        """
        return Issue(
            issue_code=IssueCode.TRANSACTION_ERROR_STATUS,
            category=self.category,
            field_name="status",
            status=ValidationStatus.UNCONFIRMED,
            rule_id=self.rule_id,
            authority=self.authority,
            confidence=Confidence.UNCONFIRMED,
            evidence_reference=context.ref("response_body"),
            explanation=(
                "The response reports a failure but does not carry a status code or a "
                "documented response_type_id, so the specific cause could not be identified."
            ),
            solution=(
                "Please share the complete response body exactly as the API returned it, "
                "including any invalid_params field."
            ),
        )


#: Values that positively say "this payload carried nothing". `None` is in the
#: set because a pasted `"data": null` is a statement; a `data` key that is
#: simply *absent* from the parsed body is not, and never reaches here.
_EMPTY_PAYLOADS: tuple[Any, ...] = ({}, [], "", None)

#: HTTP statuses whose whole meaning is "no body". A 204 is the only positive
#: evidence of emptiness available when nothing was pasted to parse.
_NO_CONTENT_STATUSES = frozenset({204, 205})


def _reads_as_success(context: DiagnosisContext, response) -> bool:
    """Whether the partner's own response reports the call as having worked.

    Three ways it is *not* a success, and each already has an owner:
    an HTTP error (`HttpStatusRule`), a non-zero transaction status
    (`TransactionStatusRule`), and a documented state inside a success envelope
    (`TransactionStatusRule` again, via `_documented_state`). Standing down on
    all three is what keeps one symptom to one owner -- `bbps-district-discome`
    documents 2434 as *"Districts could not be fetched"* while the envelope
    still carries `status: 0`, so an empty payload there is already explained
    and reporting it twice would send the partner in two directions at once.
    """
    if response.http_status is not None and response.http_status >= 400:
        return False
    raw = response.body_field("status")
    if raw is not None:
        try:
            if int(str(raw).strip()) not in _SUCCESS_TRANSACTION_CODES:
                return False
        except (TypeError, ValueError):
            return False
    return _documented_state(context, response) is None


def _is_empty(value: Any) -> bool:
    """``True`` for a payload that positively carried nothing.

    Identity-free comparison on purpose: `0` and `False` are legitimate
    documented values and must not read as empty, which `value in
    _EMPTY_PAYLOADS` would get wrong (``0 == False`` and ``0 in ({}, [], "",
    None)`` is False, but the next person to widen that tuple would find out
    the hard way).
    """
    if value is None:
        return True
    if isinstance(value, dict | list | str):
        return not value
    return False


class DataShapeRule(ValidationRule):
    """E5. A documented success whose payload is not what the docs describe.

    Three of one live ticket's ten issues were this shape, and **no rule could
    speak on any of them**: every rule judges the request, and on all three the
    request was correct. So the drafter fell through to what it always has to
    say -- a partner asking why `entries` came back empty was told to use GET,
    add a `Content-Type` and send their Developer Key, on a call that had
    returned `status: 0`. The wording was honest ("not present in what you
    shared", because they pasted a URL rather than a full command) and the
    reply was still a credential checklist answering a question about response
    content.

    What this rule may say is bounded by what the bundle actually is: **one
    worked example per endpoint, not a schema.** So the presence of a key in
    the example is evidence and its absence is not, and every arm below is a
    fact about the response rather than a reading of the example:

    * the endpoint answered `204 No Content` where a payload is documented;
    * the `data` the partner pasted is present and empty, where the
      documentation shows one populated;
    * a key the documentation shows carrying **rows** came back as an empty
      list;
    * the returned object shares **no** key at all with the documented one.

    The last is `LIKELY` and the rest `CONFIRMED`, for the reason
    `PAYLOAD.UNDOCUMENTED_FIELD` is never confident: a documented example that
    omits an optional key is ordinary, so a *partial* mismatch says nothing and
    is deliberately silent. Only a total one is worth a sentence.

    **It never reports a documented field as missing**, which is the finding
    this shape most invites and the one the bundle cannot support.

    It also accuses nobody. `IssueCategory.RESPONSE` renders as a symptom note
    rather than a numbered correction, and the solution asks for what a person
    would need to trace the call -- it does not tell the partner to change a
    request that is correct, and it claims no work on our side.
    """

    rule_id = "RESPONSE.DATA_SHAPE"
    category = IssueCategory.RESPONSE
    authority = RuleAuthority.DOCUMENTATION

    def evaluate(self, context: DiagnosisContext) -> list[Issue]:
        response = context.response
        endpoint = context.endpoint
        if response is None or endpoint is None:
            return []
        documented = endpoint.documented_data
        if not documented.populated:
            # `activate-user-service` documents `"data": {}`, so an empty
            # payload there is the documented success. Comparing against the
            # documentation rather than assuming emptiness is wrong is the
            # whole reason `DocumentedData.populated` exists.
            return []
        if not _reads_as_success(context, response):
            return []

        shown = ", ".join(documented.fields)
        no_content = (
            response.http_status in _NO_CONTENT_STATUSES and not response.body
        )
        if no_content:
            return [
                self._issue(
                    context,
                    provided=f"HTTP {response.http_status}",
                    confidence=Confidence.CONFIRMED,
                    explanation=(
                        f"The API answered HTTP {response.http_status} with no content, while "
                        f"the documentation for {endpoint.name} describes a response carrying "
                        f"{shown} under data."
                    ),
                )
            ]

        # Everything below needs a `data` key the partner actually pasted.
        # A body with no `data` in it is a body we were not shown -- absence of
        # evidence, which this codebase has paid for reading as evidence of
        # absence more than once.
        if not any(key == "data" for key, _ in response.body):
            return []
        data = response.body_field("data")

        if _is_empty(data):
            return [
                self._issue(
                    context,
                    provided="empty",
                    confidence=Confidence.CONFIRMED,
                    explanation=(
                        "The response reports success but its data payload is empty, while "
                        f"the documentation for {endpoint.name} describes it carrying {shown}."
                    ),
                )
            ]

        if not isinstance(data, dict):
            return []

        empty_collections = [
            key
            for key in documented.collections
            if key in data and isinstance(data[key], list) and not data[key]
        ]
        if empty_collections:
            named = ", ".join(empty_collections)
            return [
                self._issue(
                    context,
                    provided=f"{named}: empty",
                    confidence=Confidence.CONFIRMED,
                    explanation=(
                        f"The response reports success but {named} came back empty, while the "
                        f"documentation for {endpoint.name} shows that list carrying rows."
                    ),
                )
            ]

        if data and not (set(data) & set(documented.fields)):
            # Total mismatch only. A response missing *some* documented keys is
            # an optional field in a worked example, and reporting that would
            # be inventing a schema out of one illustration.
            return [
                self._issue(
                    context,
                    provided=", ".join(sorted(data)),
                    confidence=Confidence.LIKELY,
                    explanation=(
                        "The data object in the response shares no field with the one the "
                        f"documentation for {endpoint.name} describes, which lists {shown}."
                    ),
                )
            ]
        return []

    def _issue(
        self,
        context: DiagnosisContext,
        *,
        provided: str,
        confidence: Confidence,
        explanation: str,
    ) -> Issue:
        return Issue(
            issue_code=IssueCode.RESPONSE_DATA_SHAPE,
            category=self.category,
            field_name="data",
            status=ValidationStatus.INVALID,
            rule_id=self.rule_id,
            # A Touras endpoint reaches this rule through the Guide layer, and
            # the Guide is authoritative but not a page we can link a partner
            # to. `spec_authority` is the one place that distinction lives.
            authority=self.authority,
            confidence=confidence,
            evidence_reference=context.ref("response_body"),
            provided_value=provided,
            # Deliberately no `expected_value`. There is nothing here for the
            # partner to change -- the request was correct -- and a value under
            # "Please use:" would tell them to send a response.
            explanation=explanation,
            solution=(
                "Please share the exact date and time of this call along with the complete "
                "response as the API returned it, so the call can be traced."
            ),
        )


#: UAT answers this response type, after about 30 seconds, for a "pattern"
#: mobile number -- 9123456789, 9876543210, 9999999999 -- the documentation's
#: own example included (tested 2026-09-26). A business rule: the docs say
#: nothing about it. Was a composer house fact until 2026-10-11.
UAT_PATTERN_NUMBER_STATUS = 2137


def is_pattern_mobile(value: str) -> bool:
    """A 10-digit number UAT treats as a test pattern: one repeated digit, or a
    run of consecutive digits after the first (9123456789, 9876543210)."""
    digits = value.strip()
    if len(digits) != 10 or not digits.isdigit():
        return False
    if len(set(digits)) == 1:
        return True
    tail = [int(d) for d in digits[1:]]
    steps = {b - a for a, b in pairwise(tail)}
    return steps in ({1}, {-1})


class UatPatternNumberRule(ValidationRule):
    """UAT answered 2137 to a request carrying a pattern mobile number.

    Silent outside staging, for any other status, and when no pattern number
    is visible in the request: 2137 is undocumented, and without the number in
    hand we would only be guessing at its cause (`pipeline.question` never
    explains an undocumented code for exactly that reason).
    """

    rule_id = "RESPONSE.UAT_PATTERN_NUMBER"
    category = IssueCategory.RESPONSE
    authority = RuleAuthority.BUSINESS_RULE

    def evaluate(self, context: DiagnosisContext) -> list[Issue]:
        response = context.response
        if response is None or not context.environment.is_staging:
            return []
        codes = {response.body_field("status"), response.body_field("response_type_id")}
        if UAT_PATTERN_NUMBER_STATUS not in {_as_int(code) for code in codes}:
            return []
        for name, value in context.request.body:
            if isinstance(value, str | int) and is_pattern_mobile(str(value)):
                return [
                    Issue(
                        issue_code=IssueCode.TRANSACTION_ERROR_STATUS,
                        category=self.category,
                        field_name=name,
                        status=ValidationStatus.INVALID,
                        rule_id=self.rule_id,
                        authority=self.authority,
                        confidence=Confidence.LIKELY,
                        evidence_reference=context.ref(name),
                        provided_value=str(value),
                        explanation=(
                            "On UAT, response type 2137 \"Suspicious Response Received\" is "
                            f"returned for pattern mobile numbers such as {value}, including "
                            "the example in our documentation."
                        ),
                        solution=(
                            "Please test with a real-looking, non-sequential 10-digit mobile "
                            "number instead."
                        ),
                    )
                ]
        return []


def _as_int(value: Any) -> int | None:
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return None

