"""Request body rules.

Only documented expectations are enforced. Where the published specification is
silent, these rules say so rather than inventing a constraint -- an invented
rule in a support reply is worse than no rule at all.

Credential-bearing body fields (``initiator_id``, ``user_code``) are handled by
the AUTH rules, so they are skipped here to avoid duplicate findings.
"""

from __future__ import annotations

import re
from typing import Any

from app.apidocs.renamed_fields import real_names
from app.config.environments import CREDENTIALS
from app.diagnosis.context import DiagnosisContext
from app.diagnosis.models import Issue
from app.diagnosis.registry import ValidationRule
from app.diagnosis.rules.authentication import auth_rule_owns
from app.diagnosis.rules.commands import AUTH_HEADERS, call_command
from app.domain.enums import (
    Confidence,
    IssueCategory,
    IssueCode,
    RuleAuthority,
    ValidationStatus,
)

_CREDENTIAL_BODY_FIELDS = {name for spec in CREDENTIALS for name in spec.body_names}

#: Query and path parameters are evidenced by the URL, not by a body.
_URL_EVIDENCE = "url"

#: `28.6139,77.2090`. Whitespace after the comma is tolerated; a partner
#: pasting from a map viewer gets one either way.
_LATLONG = re.compile(r"^-?\d+(?:\.\d+)?\s*,\s*-?\d+(?:\.\d+)?$")

#: Documented type name -> acceptable Python types.
_TYPE_MAP: dict[str, tuple[type, ...]] = {
    "string": (str,),
    "number": (int, float),
    "integer": (int,),
    "boolean": (bool,),
    "object": (dict,),
    "array": (list, tuple),
}


class RequiredFieldRule(ValidationRule):
    rule_id = "PAYLOAD.REQUIRED_FIELD"
    category = IssueCategory.PAYLOAD
    authority = RuleAuthority.DOCUMENTATION

    def evaluate(self, context: DiagnosisContext) -> list[Issue]:
        endpoint = context.endpoint
        if endpoint is None:
            if (
                context.endpoint_status is ValidationStatus.UNCONFIRMED
                and context.request.body
            ):
                return [
                    Issue(
                        issue_code=IssueCode.PAYLOAD_UNCONFIRMED,
                        category=self.category,
                        field_name="request_body",
                        status=ValidationStatus.UNCONFIRMED,
                        rule_id=self.rule_id,
                        authority=self.authority,
                        confidence=Confidence.UNCONFIRMED,
                        evidence_reference=context.ref("body"),
                        explanation=(
                            "The request body could not be validated because the endpoint "
                            "could not be confirmed from the documentation."
                        ),
                        solution="Please confirm the endpoint you are calling.",
                    )
                ]
            return []

        if not endpoint.required_body_params() and not endpoint.params_in("body"):
            # A query-only endpoint has no body to be missing. Saying "the
            # request body was not visible" about one is a question the
            # documentation already answers.
            return []

        # A body of typed labels only (`Initiator ID: …`) is not a body we saw,
        # and judging it as one reported every other field CONFIRMED missing.
        no_body = context.request.raw_body is None and (
            not context.request.body or context.request.body_from_labels_only
        )
        # "Body fields: initiator_id, gstin, business_name" is not a body we can
        # see, but it is a list we can hold against the documentation -- and the
        # reply that said "the request body was not visible" to the partner who
        # wrote that line was answering a question they had already answered.
        # Only when no body is visible: a body we can see is the request, and a
        # list of names in some other message never excuses a field it lacks.
        described_only = no_body and bool(context.request.declared_body)

        if not described_only and (context.no_request_was_shared or no_body):
            return [
                Issue(
                    issue_code=IssueCode.PAYLOAD_UNCONFIRMED,
                    category=self.category,
                    field_name="request_body",
                    status=ValidationStatus.MISSING,
                    rule_id=self.rule_id,
                    authority=self.authority,
                    confidence=Confidence.UNCONFIRMED,
                    evidence_reference=context.ref("body"),
                    expected_value=", ".join(p.name for p in endpoint.required_params()),
                    explanation="The request body was not visible in what was shared.",
                    solution="Please share the request body you are sending.",
                )
            ]

        issues: list[Issue] = []
        # Body parameters only. This rule's every sentence says "request body",
        # and with query and path parameters now loaded it would have been
        # telling a partner that a query parameter was missing from a body they
        # never sent one in. `PAYLOAD.REQUIRED_QUERY_PARAM` and
        # `PAYLOAD.REQUIRED_PATH_PARAM` own those, and say where they belong.
        renamed = real_names(endpoint.slug)
        for param in endpoint.required_body_params():
            if param.name in _CREDENTIAL_BODY_FIELDS and auth_rule_owns(context, param.name):
                continue
            if param.name in renamed and context.request.body_field(renamed[param.name]) is not None:
                # Sent under the name the API really reads (`pan_number`):
                # reporting the documented `pan` missing would repeat the docs'
                # mistake. `PAYLOAD.FIELD_NAME` owns the field name itself.
                continue
            if described_only:
                if context.request.declares_body_field(param.name):
                    continue
            elif context.request.body_field(param.name) is not None:
                continue
            elif param.name in context.request.withheld_body:
                # Present with its value hidden -- `"piddata":
                # "<VALID_MANTRA_L1_PIDDATA>"` in a body we can otherwise see.
                # The field is there; the partner chose not to paste the value.
                continue
            flattened = (
                [] if described_only else _flattened_parts(param, context.request.body_map())
            )
            if flattened:
                issues.append(self._sent_flat(context, param, flattened))
                continue
            issues.append(
                Issue(
                    issue_code=IssueCode.MISSING_REQUIRED_FIELD,
                    category=self.category,
                    field_name=param.name,
                    status=ValidationStatus.MISSING,
                    rule_id=self.rule_id,
                    authority=self.authority,
                    # LIKELY for a list of names: it is their account of the
                    # request, not the request itself. LIKELY too for a body
                    # shown with **no headers at all** -- a JSON block under
                    # "the request payload being sent is:", which on the live
                    # AePS cash-withdrawal ticket was a three-field excerpt of
                    # a call whose other fields were plainly being sent (it
                    # worked below the OTP threshold).
                    confidence=(
                        Confidence.LIKELY
                        if described_only or not context.request.headers
                        else Confidence.CONFIRMED
                    ),
                    evidence_reference=context.ref("body"),
                    # Not `param.name`: the draft renders `expected_value`
                    # after "Please use:", and echoing the field's own name
                    # back there says nothing a partner can act on. The
                    # documented description does -- "RSA-encrypted,
                    # Base64-encoded Aadhaar number of the agent" is the
                    # difference between a list and an instruction.
                    expected_value=None,
                    explanation=(
                        f"The required field {param.name} is not in the list of body "
                        "fields you gave us."
                        if described_only
                        else f"The required field {param.name} is missing from the request body."
                    ),
                    solution=(
                        f"Please include {param.name}: {_described(param)}"
                        if _described(param)
                        else f"Please include {param.name} in the request body."
                    ),
                )
            )
        return issues


    def _sent_flat(self, context: DiagnosisContext, param, parts: list[str]) -> Issue:
        """Sent, but not in the documented shape -- never "missing"."""
        listed = ", ".join(sorted(parts))
        documented = ", ".join(param.example)
        return Issue(
            issue_code=IssueCode.WRONG_FIELD_SHAPE,
            category=self.category,
            field_name=param.name,
            status=ValidationStatus.UNCONFIRMED,
            rule_id=self.rule_id,
            authority=self.authority,
            # LIKELY: the documentation describes one nested object, and on the
            # thread that found this the flat form got past validation -- so
            # whether it is accepted is not something we can confirm.
            confidence=Confidence.LIKELY,
            evidence_reference=context.ref("body"),
            provided_value=listed,
            explanation=(
                f"{param.name} was sent as separate fields ({listed}). The documentation "
                f"describes it as one nested object with the keys {documented}."
            ),
            solution=(
                f"If the request is refused at validation, send {param.name} as one nested "
                "object with those keys."
            ),
        )

def _described(param) -> str:
    """The documentation's own one-line description of a parameter.

    Trimmed to a single sentence: the bundle's descriptions sometimes run to a
    paragraph with a markdown link in them, and a reply is not the place to
    reproduce the whole doc page -- the draft already links it.
    """
    text = (param.description or "").strip()
    if not text:
        return ""
    sentence = text.split(". ")[0].strip().rstrip(".")
    return f"{sentence}." if sentence else ""


def _flattened_parts(param, body: dict) -> list[str]:
    """The body keys that carry an object parameter's parts as separate fields.

    `office_address` is documented as one nested object with keys `line`,
    `city`, `state`, `state_id`, `pincode`. A PHP wrapper on a live thread sent
    `office_address_line`, `office_address_city`, … instead, and the reply told
    the partner both address objects were **missing** -- every part of which
    they had sent, on a call that had got past validation to a bank-name error.

    The parts come from the documented example's own keys, never guessed, and
    at least half of them must be present: two stray keys sharing a prefix are
    not an address.
    """
    if param.type_name != "object" or not isinstance(param.example, dict):
        return []
    keys = list(param.example)
    if not keys:
        return []
    found = [
        candidate
        for key in keys
        for candidate in (f"{param.name}_{key}", f"{param.name}.{key}")
        if candidate in body
    ]
    covered = {key for key in keys if f"{param.name}_{key}" in body or f"{param.name}.{key}" in body}
    return found if 2 * len(covered) >= len(keys) else []


class RequiredQueryParamRule(ValidationRule):
    """A documented query parameter the request does not carry.

    New because the endpoint registry used to discard every parameter that was
    not `in: body`, so all 88 documented query parameters were invisible and
    all 30 GET endpoints were unvalidatable on the payload side.
    `bbps-fetch-bill` documents **eight** required parameters and every one of
    them is a query parameter: a partner who sent three was told about none of
    the other five.

    The query string arrives in `request.body` -- `_from_query_string` parses
    `?a=1&b=2` into body candidates at structured precision -- so presence is
    checked there. That conflates "sent in the query" with "sent in a JSON
    body", and deliberately: telling the two apart would need evidence we do
    not have, and reporting a field as absent when the partner did send it
    somewhere is the worse error.
    """

    rule_id = "PAYLOAD.REQUIRED_QUERY_PARAM"
    category = IssueCategory.PAYLOAD
    authority = RuleAuthority.DOCUMENTATION

    def evaluate(self, context: DiagnosisContext) -> list[Issue]:
        endpoint = context.endpoint
        if endpoint is None:
            return []
        if context.no_request_was_shared:
            # The body rule's sibling case. With the endpoint known from a
            # pasted response code and no request anywhere in the thread, every
            # documented query parameter reads as absent -- and on a GET
            # endpoint like `bbps-fetch-bill` that is eight `CONFIRMED`
            # corrections about a URL nobody sent. `URL.NO_URL` already reports
            # the one true thing here, and the ask requests the request.
            return []
        issues: list[Issue] = []
        for param in endpoint.required_in("query"):
            if param.name in _CREDENTIAL_BODY_FIELDS and auth_rule_owns(context, param.name):
                continue  # owned by the AUTH rules -- where they actually speak (H2)
            if context.request.field_anywhere(param.name) is not None:
                continue
            issues.append(
                Issue(
                    issue_code=IssueCode.MISSING_REQUIRED_PARAM,
                    category=self.category,
                    field_name=param.name,
                    status=ValidationStatus.MISSING,
                    rule_id=self.rule_id,
                    authority=self.authority,
                    confidence=Confidence.CONFIRMED,
                    evidence_reference=context.ref(_URL_EVIDENCE),
                    # The documented description, not the field's own name --
                    # the draft prints this after "Please use:", where the name
                    # repeated back says nothing actionable.
                    expected_value=None,
                    explanation=(
                        f"The required query parameter {param.name} was not present in the "
                        "request URL."
                    ),
                    solution=(
                        f"Please add {param.name} to the query string: {param.description}"
                        if param.description
                        else f"Please add {param.name} to the query string."
                    ),
                )
            )
        return issues


class RequiredPathParamRule(ValidationRule):
    """A path placeholder the request never filled in.

    43 of the 101 documented paths carry a `{param}`, and a partner pasting
    from the documentation leaves it literally in place --
    `/admin/network/agent/{user_code}/aeps-fingpay/activate`. The registry
    matches by template, so that path *resolves*; nothing then noticed that the
    value was a placeholder rather than an agent code.
    """

    rule_id = "PAYLOAD.REQUIRED_PATH_PARAM"
    category = IssueCategory.PAYLOAD
    authority = RuleAuthority.DOCUMENTATION

    def evaluate(self, context: DiagnosisContext) -> list[Issue]:
        endpoint = context.endpoint
        if endpoint is None or context.endpoint_path is None:
            return []
        if context.endpoint_from_text:
            # The path here is the **documented** template, because the
            # endpoint was identified from what the partner wrote rather than
            # read out of a URL they sent. Its `{user_code}` is ours, not
            # theirs, and reporting it told a partner who had pasted no URL at
            # all that their URL still carried a placeholder. `build_pair`
            # guards the same way and for the same reason.
            return []
        if _the_call_succeeded(context):
            # A literal `{customer_mobile}` in the path cannot have produced the
            # success response pasted beside it. The partner was writing the
            # documented notation *about* a call -- on the ticket this was found
            # on they gave the real number two lines further down -- and being
            # told to "substitute the customer_mobile" answered none of the
            # seven questions they asked.
            return []
        captured = endpoint.captured_path_params(context.endpoint_path)
        issues: list[Issue] = []
        for param in endpoint.required_in("path"):
            value = captured.get(param.name)
            if value is None or not _is_a_placeholder(value):
                continue
            if _names_another_parameter(value, param.name):
                # `{CUSTOMER_MOBILE}` where the documented segment is
                # `{customer_id}`: the partner's own redaction, not the
                # documentation pasted unfilled. A partner who pastes from the
                # page carries the page's own name; one who masks their
                # customer's number writes a name of their own.
                continue
            issues.append(
                Issue(
                    issue_code=IssueCode.MISSING_REQUIRED_PARAM,
                    category=self.category,
                    field_name=param.name,
                    status=ValidationStatus.MISSING,
                    rule_id=self.rule_id,
                    authority=self.authority,
                    confidence=Confidence.CONFIRMED,
                    evidence_reference=context.ref(_URL_EVIDENCE),
                    provided_value=value or None,
                    explanation=(
                        f"The URL still contains the placeholder for {param.name} rather "
                        "than a real value."
                    ),
                    solution=(
                        f"Please substitute the {param.name} into the path: "
                        f"{param.description}"
                        if param.description
                        else f"Please substitute the real {param.name} into the path."
                    ),
                )
            )
        return issues


class UndocumentedFieldRule(ValidationRule):
    """A field the documentation does not list, reported as a question.

    **`LIKELY`, never `CONFIRMED`, and that is not caution for its own sake.**
    The published bundle is demonstrably incomplete -- the Integration Guide's
    own ISSUES section lists corrections to it -- so "this is not a documented
    parameter" is a statement about our snapshot, not about the request.

    Silent where the documentation says the set is open: BBPS bill-fetch and
    pay both say the fields "vary by operator" and name `Get Operator
    Parameters` as the source of truth, so a field we cannot see is exactly
    what those endpoints are documented to expect.

    Silent too on a **Guide-sourced** endpoint, which is decision D4 and the
    same reasoning one step further. The Integration Guide states one primary
    input per API and shows one worked call; it never claims to enumerate the
    parameter set, so "not one of the documented parameters" would be a
    statement about a list the document never wrote. `EndpointSpec.source`
    carries that distinction rather than a hand-kept list of Guide paths --
    a list is a second place to forget.
    """

    rule_id = "PAYLOAD.UNDOCUMENTED_FIELD"
    category = IssueCategory.PAYLOAD
    authority = RuleAuthority.DOCUMENTATION

    def evaluate(self, context: DiagnosisContext) -> list[Issue]:
        endpoint = context.endpoint
        if endpoint is None or endpoint.parameters_vary:
            return []
        if not endpoint.params:
            return []  # nothing documented at all is not evidence of anything
        documented = {p.name for p in endpoint.params} | set(real_names(endpoint.slug).values())
        issues: list[Issue] = []
        for name, _value in context.request.body:
            if name in documented or name in _CREDENTIAL_BODY_FIELDS:
                continue
            issues.append(
                Issue(
                    issue_code=IssueCode.UNDOCUMENTED_FIELD,
                    category=self.category,
                    field_name=name,
                    status=ValidationStatus.INVALID,
                    rule_id=self.rule_id,
                    authority=self.authority,
                    confidence=Confidence.LIKELY,
                    evidence_reference=context.ref(name),
                    provided_value=str(name),
                    explanation=(
                        f"{name} is not one of the parameters documented for this endpoint."
                    ),
                    solution=(
                        f"Please confirm whether {name} is needed. If it is required for "
                        "your integration, tell us and we will check the documentation."
                    ),
                )
            )
        return issues


#: A value that is *visibly* a placeholder: `{user_code}`, `<user_code>`,
#: `:user_code`, an ellipsis, a run of x or *.
#:
#: **An all-caps word is not one.** `[A-Z][A-Z_]{3,}` was in here and it
#: matched `IDFB` -- the documented example value for `bank_code` on
#: `GET /tools/reference/bank/{bank_code}` -- so a correct request was told
#: "the URL still contains the placeholder for bank_code", at `CONFIRMED`, as
#: numbered fix #1. It also matched `MANTRA`, the device model this repository
#: already records as accepted and not to be "fixed".
#:
#: The lesson is the one recorded twice already: a value with no documented
#: counterpart is not thereby wrong. A placeholder announces itself with
#: punctuation; capital letters are just capital letters.
_PLACEHOLDER_VALUE = re.compile(
    r"^\s*(?:\{[^}]*\}|<[^>]*>|:[A-Za-z_]\w*|\.{3,}|x{3,}|\*{3,})\s*$",
    re.IGNORECASE,
)


def _is_a_placeholder(value: str) -> bool:
    return not value.strip() or bool(_PLACEHOLDER_VALUE.match(value))


def _names_another_parameter(value: str, documented: str) -> bool:
    """A `{NAME}` placeholder whose NAME is not the documented parameter's."""
    inner = value.strip()
    if not (inner.startswith("{") and inner.endswith("}")):
        return False
    return inner[1:-1].strip().lower() != documented.lower()


def _the_call_succeeded(context: DiagnosisContext) -> bool:
    """Whether the pasted response reports success -- `status: 0`."""
    response = context.response
    if response is None:
        return False
    status = response.body_field("status")
    return status is not None and str(status).strip() == "0"


class FieldTypeRule(ValidationRule):
    rule_id = "PAYLOAD.TYPE"
    category = IssueCategory.PAYLOAD
    authority = RuleAuthority.DOCUMENTATION

    def evaluate(self, context: DiagnosisContext) -> list[Issue]:
        endpoint = context.endpoint
        if endpoint is None:
            return []
        issues: list[Issue] = []
        query_names = set(context.request.query_params())
        typed_body = context.request.body_carries_types()
        for name, value in context.request.body:
            param = endpoint.param(name)
            if param is None or value is None:
                continue
            accepted = _TYPE_MAP.get(param.type_name)
            if not accepted or _matches_type(value, accepted):
                continue
            if not typed_body and _reads_as(value, accepted):
                # The same fact as the URL case below, for a body: form-encoded
                # (`--data-urlencode 'amount=100'`, the Guide's own shape for all
                # of DMT) and multipart values are text on the wire, so "a str
                # was sent" was CONFIRMED about the only spelling possible.
                continue
            if _carried_in_the_url(param, name, query_names) and _reads_as(value, accepted):
                # A URL has no types. Every query and path value arrives as
                # text, and the extractor puts query values into `body` so the
                # credential rules can find them -- so a documented `number`
                # reached here as the string it is required to be on the wire,
                # and a live BBPS reply told a partner that `category=8` in
                # their query string "is documented as number, but a str was
                # sent". The only correction available was the one they had
                # already made.
                #
                # The check is not dropped, only narrowed: `category=eight`
                # still cannot be read as a number and is still reported.
                continue
            issues.append(
                Issue(
                    issue_code=IssueCode.WRONG_FIELD_TYPE,
                    category=self.category,
                    field_name=name,
                    status=ValidationStatus.INVALID,
                    rule_id=self.rule_id,
                    authority=self.authority,
                    confidence=Confidence.CONFIRMED,
                    evidence_reference=context.ref("body"),
                    provided_value=f"{value!r} ({type(value).__name__})",
                    expected_value=param.type_name,
                    explanation=(
                        f"The field {name} is documented as {param.type_name}, "
                        f"but a {type(value).__name__} was sent."
                    ),
                    solution=f"Please send {name} as {param.type_name}.",
                )
            )
        return issues


#: Kept as the fallback for a registry with no reviewed table -- a test built
#: straight from a bundle, or a deployment whose `config/field_expectations.json`
#: is missing. The live source is that file; see
#: :mod:`app.apidocs.field_expectations` for why it is reviewed rather than
#: derived at runtime.
LOOKUP_ID_FIELDS: tuple[tuple[tuple[str, ...], str], ...] = (
    (("address_as_per_proof", "state_id"), "Get States"),
    (("office_address", "state_id"), "Get States"),
    (("shop_type",), "Get Shop Types"),
)


#: How the documentation names the call that supplies a varying parameter set.
#: Matched structurally rather than by slug: the endpoint is the one whose path
#: template carries an `operator_id` and ends in `/parameters`. A slug list is a
#: second place to forget, and if the bundle ever renames it this finds nothing
#: and the rule falls silent -- which is the right way to be wrong here.
_PARAMETER_SOURCE_SUFFIX = "/parameters"
_OPERATOR_PATH_PARAM = "operator_id"


class OperatorParametersRule(ValidationRule):
    """The documentation says another call decides this call's parameter set.

    `bbps-fetch-bill` and `bbps-pay-bill` both state "**Parameters vary by
    operator**", and the bundle records that as `EndpointSpec.parameters_vary`.
    It was read by exactly one thing -- a guard stopping
    `PAYLOAD.UNDOCUMENTED_FIELD` reporting a field the operator legitimately
    requires. Nothing ever said the positive half out loud, so the single most
    common BBPS ticket there is -- *"it works for this biller and fails for
    that one, same code, same credentials"* -- was answered with a list of
    findings about the eight parameters the bundle *can* enumerate, none of
    which differ between the two billers, and no mention of the call that
    answers the question.

    Three limits, each of which costs a false finding if dropped:

    **It requires a failure the endpoint documents.** Without one this would
    fire on every successful bill fetch, telling partners to go and look up
    parameters for a call that worked.

    **It never names a parameter.** We do not hold the per-operator table and
    must not guess at it. The finding is that the set is *unestablished* for
    this operator, and the fix is the call that establishes it.

    **It reports the operator, not the response code.**
    `RESPONSE.TRANSACTION_STATUS` owns the code and its documented meaning.
    One symptom with two owners is a failure this codebase has recorded twice.
    """

    rule_id = "PAYLOAD.PREREQUISITE_LOOKUP"
    category = IssueCategory.PAYLOAD
    authority = RuleAuthority.DOCUMENTATION

    def evaluate(self, context: DiagnosisContext) -> list[Issue]:
        endpoint = context.endpoint
        if endpoint is None or not endpoint.parameters_vary:
            return []
        if not _documented_failure(endpoint, context.response):
            return []
        field = _operator_field(endpoint)
        if field is None:
            return []
        operator = context.request.field_anywhere(field.name)
        if operator is None or not str(operator).strip():
            # `PAYLOAD.REQUIRED_*` owns a parameter that is simply absent, and
            # without the number there is no lookup to hand back anyway.
            return []
        source = _parameter_source(context)
        if source is None:
            return []
        operator = str(operator).strip()
        return [
            Issue(
                issue_code=IssueCode.PREREQUISITE_CALL,
                category=self.category,
                # Not `phone_operator_code`: that field is present, correct and
                # quoted back two lines later, and naming it here put
                # "phone_operator_code: not provided in the thread" into the
                # same diagnosis that printed its value. What is missing is the
                # operator's parameter set, which really is in neither the
                # request nor our documentation.
                field_name="operator_parameters",
                status=ValidationStatus.MISSING,
                rule_id=self.rule_id,
                authority=self.authority,
                # The documented fact -- that the set varies and that this call
                # supplies it -- is certain. What stays unstated is which
                # parameter is missing, and the finding does not claim to know.
                confidence=Confidence.CONFIRMED,
                evidence_reference=context.ref(f"body:{field.name}"),
                # No `provided_value`. The operator id is not the thing being
                # reported -- it is correct, and printing "Provided: 56" under
                # this heading reads as a verdict on the number. The
                # explanation names the operator where it belongs, in a
                # sentence.
                explanation=(
                    f"{endpoint.name} does not take the same parameters for every biller — "
                    f"the documentation states that they vary by operator, and the published "
                    f"parameter list is only the set common to all of them. It does not say "
                    f"which additional parameters operator {operator} requires, and a biller "
                    f"that needs one rejects every account number until it is sent. "
                    f"That is the difference between two billers failing and succeeding on "
                    f"otherwise identical requests."
                ),
                solution=(
                    f"Please call the {source.name} API for operator {operator}, and send "
                    f"every parameter it returns on this request as well. The set it returns "
                    f"is per operator, so it is worth reading once for each biller you "
                    f"support rather than assuming the common list."
                ),
                prerequisite_command=call_command(
                    context, source, {_OPERATOR_PATH_PARAM: operator}
                ),
            )
        ]


def _documented_failure(endpoint, response) -> bool:
    """Whether the pasted response is a failure this endpoint documents.

    Deliberately **not** ``response_status_id``: the Guide says it may be 0, -1
    or 1 across these APIs and that lookups often return -1 on success, and
    reading it as the outcome has already called a successful lookup a failure
    once.
    """
    if response is None:
        return False
    for name in ("status", "response_type_id"):
        raw = response.body_field(name)
        if raw is None:
            continue
        try:
            code = int(str(raw).strip())
        except (TypeError, ValueError):
            continue
        documented = endpoint.status_code(code, scope="transaction")
        if documented is not None and not documented.informational:
            return True
    return False


def _operator_field(endpoint):
    """The parameter carrying the operator id, as the endpoint spells it.

    Both BBPS endpoints call it `phone_operator_code` and both describe it as
    "the `operator_id` from the Get Operators response", so the description is
    what joins the two names -- the endpoint we are answering and the endpoint
    we are pointing at do not agree on the spelling.
    """
    for param in endpoint.params:
        if _OPERATOR_PATH_PARAM in (param.description or ""):
            return param
    return None


def _parameter_source(context):
    for spec in context.registry.endpoints():
        if not spec.path.endswith(_PARAMETER_SOURCE_SUFFIX):
            continue
        if _OPERATOR_PATH_PARAM in spec.path_template_params():
            return spec
    return None


#: The endpoint's own description saying this field carries ciphertext:
#: *"RSA-encrypted, Base64-encoded Aadhaar number of the agent."* Both words are
#: required, so "12-digit Aadhaar number of the sender" -- the description on
#: `activate-aeps-fingpay` and on the two DMT/PPI OTP calls, where a plaintext
#: Aadhaar is correct -- does not match.
_ENCRYPTED_FIELD = re.compile(r"\brsa\b.*\bbase\s?64\b|\bbase\s?64\b.*\brsa\b", re.IGNORECASE)

#: Exactly twelve digits, and nothing adjacent. The UIDAI rule is twelve digits
#: beginning 2-9; the leading digit is deliberately not required here, because
#: the finding is "this is not ciphertext", not "this is not a valid Aadhaar" --
#: and a partner sending a malformed number in a field wanting ciphertext has
#: the same problem either way.
_TWELVE_DIGITS = re.compile(r"^\d{12}$")

#: A redaction, not a value. `secret-key` already learned this order: testing
#: the shape first told every partner who masked their input that it was
#: malformed.
_MASKED = re.compile(r"[*x]{3,}|\.{3,}|X{3,}|\u2026|\u2022{3,}")

#: A customer's identity number. Never quoted back, whatever the rule: the
#: reason `AadhaarNotEncryptedRule` leaves `provided_value` empty holds for a
#: wrong-length Aadhaar or PAN exactly as for a plaintext one.
_IDENTITY_FIELDS = frozenset(
    {"aadhar", "aadhaar", "aadhar_number", "aadhaar_number", "aadhar_no", "aadhaar_no",
     "pan", "pan_number", "pan_no"}
)


class AadhaarNotEncryptedRule(ValidationRule):
    """A plaintext Aadhaar in a field documented as RSA ciphertext.

    Conflict C6 in one rule. The same field name means two different things
    across the platform: `activate-aeps-fingpay` and the DMT and PPI OTP calls
    document `aadhar` as *"12-digit Aadhaar number"* and a plain number there is
    correct, while the six AePS eKYC and transaction calls document it as
    *"RSA-encrypted, Base64-encoded"* and a plain number there fails with the
    documented `status: 97`, "invalid Aadhaar encryption".

    **The endpoint decides, and it decides from its own description.** The plan
    called for a reviewed list of endpoint slugs; the bundle already states it
    per endpoint, and reading it there is what makes the required invariant --
    *never fire on `activate-aeps-fingpay`, whose own sample sends a plaintext
    Aadhaar* -- hold by construction rather than by somebody remembering to keep
    a list correct.

    **The value is never quoted.** An Aadhaar is a customer's national identity
    number, and the sibling project's corpus records 175 of them reaching a
    store because nothing had ever looked. `provided_value` stays empty and no
    sentence here interpolates the field's value.
    """

    rule_id = "PAYLOAD.AADHAAR_ENCRYPTION"
    category = IssueCategory.PAYLOAD
    authority = RuleAuthority.DOCUMENTATION

    def evaluate(self, context: DiagnosisContext) -> list[Issue]:
        endpoint = context.endpoint
        if endpoint is None:
            return []
        issues: list[Issue] = []
        for param in endpoint.params:
            if not _ENCRYPTED_FIELD.search(param.description or ""):
                continue
            raw = context.request.field_anywhere(param.name)
            if raw is None:
                continue  # `PAYLOAD.REQUIRED_FIELD` owns an absent field
            value = str(raw).strip()
            if _MASKED.search(value):
                issues.append(self._unreadable(context, param))
                continue
            if not _TWELVE_DIGITS.match(value):
                # Anything else is either ciphertext or a shape we cannot
                # judge, and "that does not look encrypted to me" about a
                # base64 blob is exactly the invented finding this file refuses
                # to produce.
                continue
            issues.append(self._plaintext(context, param))
        return issues

    def _plaintext(self, context: DiagnosisContext, param) -> Issue:
        return Issue(
            issue_code=IssueCode.AADHAAR_NOT_ENCRYPTED,
            category=self.category,
            field_name=param.name,
            status=ValidationStatus.INVALID,
            rule_id=self.rule_id,
            authority=self.authority,
            confidence=Confidence.CONFIRMED,
            evidence_reference=context.ref(f"body:{param.name}"),
            # Deliberately empty, and so is `expected_value`. The value is a
            # customer's Aadhaar number: it is not quoted back, not written
            # into the corrected command, and not carried into the reply.
            provided_value=None,
            expected_value=None,
            explanation=(
                f"{param.name} was sent as a plain twelve-digit number. This endpoint "
                "documents it as an RSA-encrypted, Base64-encoded value, and a plain "
                "number is what the platform reports as invalid Aadhaar encryption."
            ),
            solution=(
                f"Please send {param.name}: {_described(param)}"
                if _described(param)
                else (
                    f"Please encrypt the Aadhaar number with the Eko RSA public key and "
                    f"send the Base64-encoded result as {param.name}."
                )
            ),
        )

    def _unreadable(self, context: DiagnosisContext, param) -> Issue:
        """Masked. Reported as "could not check", never as a fault.

        A redaction is not a twelve-digit number and it is not ciphertext
        either, so the honest answer is that we could not tell -- the same
        answer `secret-key` gives a masked signature, and for the same reason:
        the alternative told every partner who protected the value that it was
        malformed.
        """
        return Issue(
            issue_code=IssueCode.AADHAAR_NOT_ENCRYPTED,
            category=self.category,
            field_name=param.name,
            status=ValidationStatus.UNCONFIRMED,
            rule_id=self.rule_id,
            authority=self.authority,
            confidence=Confidence.UNCONFIRMED,
            evidence_reference=context.ref(f"body:{param.name}"),
            explanation=(
                f"{param.name} was masked in what was shared, so it could not be checked "
                "against the RSA-encrypted, Base64-encoded form this endpoint documents."
            ),
            solution=(
                "Please confirm that this field carries the Base64 of the RSA-encrypted "
                "Aadhaar rather than the number itself. Do not send us the number."
            ),
        )


#: "Required for **operator 190 (UPPCL) only**". The markdown emphasis is part
#: of the published description, and the number is what makes the rule safe:
#: a conditional stated without one is a condition we cannot evaluate, and this
#: pattern simply does not match it.
_CONDITIONAL_ON_OPERATOR = re.compile(
    r"required\s+for\s+\W*operator\s+(\d+)", re.IGNORECASE
)


class ConditionalFieldRule(ValidationRule):
    """A field the documentation requires only for one operator.

    `district_discome` is optional on BBPS Fetch Bill and Pay Bill for every
    biller but one: *"Required for **operator 190 (UPPCL) only** — resolve it
    via the District Discome endpoint."* `required: false` is therefore true
    and useless, and `PAYLOAD.REQUIRED_FIELD` correctly says nothing -- so a
    UPPCL bill fetch missing the one field UPPCL needs got a diagnosis listing
    everything that was already right.

    **The condition is read from the documentation, never from a table here.**
    The description states the operator number, and the endpoint that resolves
    the value is found by its shape rather than by slug -- the documented path
    carrying that same operator number and ending in the field's own name. A
    hand-kept list of conditional fields would be a second place to forget,
    which is the reason `parameters_vary` is derived and not listed either. If
    the wording ever changes this finds nothing and the rule falls silent,
    which is the right way for it to be wrong.
    """

    rule_id = "PAYLOAD.CONDITIONAL_FIELD"
    category = IssueCategory.PAYLOAD
    authority = RuleAuthority.DOCUMENTATION

    def evaluate(self, context: DiagnosisContext) -> list[Issue]:
        endpoint = context.endpoint
        if endpoint is None:
            return []
        operator_field = _operator_field(endpoint)
        if operator_field is None:
            return []
        operator = str(context.request.field_anywhere(operator_field.name) or "").strip()
        if not operator:
            return []
        issues: list[Issue] = []
        for param in endpoint.params:
            match = _CONDITIONAL_ON_OPERATOR.search(param.description or "")
            if match is None or match.group(1) != operator:
                continue
            if context.request.field_anywhere(param.name) is not None:
                continue
            source = _conditional_source(context, param.name, operator)
            issues.append(
                Issue(
                    issue_code=IssueCode.MISSING_CONDITIONAL_FIELD,
                    category=self.category,
                    field_name=param.name,
                    status=ValidationStatus.MISSING,
                    rule_id=self.rule_id,
                    authority=self.authority,
                    # The documentation states the condition and the request
                    # states the operator. Nothing here is inferred.
                    confidence=Confidence.CONFIRMED,
                    evidence_reference=context.ref(_URL_EVIDENCE),
                    # No `provided_value`: the field is absent, and the
                    # operator id -- which is correct -- belongs in the
                    # sentence rather than under a "Provided:" heading.
                    explanation=(
                        f"{param.name} is optional for most billers but the documentation "
                        f"requires it for operator {operator}, which is the operator this "
                        f"request names. It is not present in the request."
                    ),
                    solution=(
                        f"Please send {param.name}: {_described(param)}"
                        if _described(param)
                        else f"Please send {param.name} on this request."
                    ),
                    prerequisite_command=(
                        call_command(context, source) if source is not None else ""
                    ),
                )
            )
        return issues


def _conditional_source(context: DiagnosisContext, field: str, operator: str):
    """The documented call that resolves a conditional field, or ``None``.

    Joined structurally, the same way `_parameter_source` is: the endpoint whose
    path carries this operator number and whose last segment is the field's own
    name with underscores as hyphens -- `district_discome` ->
    `/customer/payment/bbps/operators/190/district-discome`. That join is exact
    and checkable, where matching the description's prose ("resolve it via the
    District Discome endpoint") against the spec's name ("Get District Discome
    (UPPCL)") is a guess wearing the clothes of a lookup.
    """
    wanted = f"/{field.replace('_', '-')}"
    for spec in context.registry.endpoints():
        if spec.path.rstrip("/").endswith(wanted) and f"/{operator}/" in spec.path:
            return spec
    return None


class LookupIdRule(ValidationRule):
    """A lookup id must be the id, not the label it stands for.

    Deliberately reports **only** that the value is not an id, never what the
    right id is. We do not hold the lookup tables, and a guessed state code in
    a support reply is worse than telling the partner where to fetch it.
    """

    rule_id = "PAYLOAD.LOOKUP_ID"
    category = IssueCategory.PAYLOAD
    authority = RuleAuthority.DOCUMENTATION

    def evaluate(self, context: DiagnosisContext) -> list[Issue]:
        endpoint = context.endpoint
        if endpoint is None:
            return []
        issues: list[Issue] = []
        for path, lookup in _lookup_fields(context, endpoint):
            # Only judge a field this endpoint actually documents, so the table
            # cannot leak a finding onto an unrelated API that happens to use
            # the same field name for something else.
            if endpoint.param(path[0]) is None:
                continue
            value = _dig(context.request.body_map(), path)
            if value is None or _is_lookup_id(value):
                continue
            label = ".".join(path)
            issues.append(
                Issue(
                    prerequisite_command=_lookup_command(context, lookup),
                    issue_code=IssueCode.WRONG_LOOKUP_ID,
                    category=self.category,
                    field_name=label,
                    status=ValidationStatus.INVALID,
                    rule_id=self.rule_id,
                    authority=self.authority,
                    confidence=Confidence.CONFIRMED,
                    evidence_reference=context.ref("body"),
                    provided_value=str(value),
                    explanation=(
                        f"{label} carries a name rather than the numeric id the API "
                        f"expects. It is the id returned by the {lookup} API."
                    ),
                    solution=(
                        f"Please call the {lookup} API, find the matching entry, and send "
                        f"its numeric id as {label}."
                    ),
                )
            )
        return issues


def _lookup_fields(
    context: DiagnosisContext, endpoint: Any
) -> tuple[tuple[tuple[str, ...], str], ...]:
    """This endpoint's reviewed lookup-id fields, or the built-in fallback."""
    reviewed = context.registry.field_expectations.for_endpoint(endpoint.path)
    found = tuple(
        (expectation.path, expectation.lookup_api)
        for expectation in reviewed
        if expectation.shape == "lookup_id"
    )
    return found or LOOKUP_ID_FIELDS


def _lookup_command(context: DiagnosisContext, lookup: str) -> str:
    """A runnable call to the API that supplies this id, or ``""``.

    Telling a partner to "call the Get States API" and leaving them to work out
    the host, the port, the path and the three headers is most of the work of
    the ticket. Degrades to empty rather than guessing: an endpoint we cannot
    find by name, or an initiator_id we do not have, produces no command at all.
    The credentials are placeholders -- they are the partner's own values and
    we do not print them back, and there is no signature we may disclose.
    """
    spec = context.registry.by_name(lookup)
    if spec is None:
        return ""
    initiator = context.request.body_field("initiator_id") or context.request.header(
        "initiator_id"
    )
    if not initiator:
        return ""
    url = f"{context.profile.base_url()}{spec.path}?initiator_id={initiator}"
    return " \\\n".join([f"curl --location '{url}'", *AUTH_HEADERS])


def _dig(body: dict[str, Any], path: tuple[str, ...]) -> Any | None:
    current: Any = body
    for key in path:
        if not isinstance(current, dict) or key not in current:
            return None
        current = current[key]
    return current


def _is_lookup_id(value: Any) -> bool:
    if isinstance(value, bool):
        return False
    if isinstance(value, int):
        return True
    return isinstance(value, str) and value.strip().isdigit()


class DocumentedConstraintRule(ValidationRule):
    """Enforces only constraints the documentation states in so many words."""

    rule_id = "PAYLOAD.CONSTRAINT"
    category = IssueCategory.PAYLOAD
    authority = RuleAuthority.DOCUMENTATION

    def evaluate(self, context: DiagnosisContext) -> list[Issue]:
        endpoint = context.endpoint
        if endpoint is None:
            return []
        issues: list[Issue] = []
        for name, value in context.request.body:
            param = endpoint.param(name)
            if param is None or param.max_length is None or not isinstance(value, str):
                continue
            if len(value) <= param.max_length:
                continue
            issues.append(
                Issue(
                    issue_code=IssueCode.CONSTRAINT_VIOLATION,
                    category=self.category,
                    field_name=name,
                    status=ValidationStatus.INVALID,
                    rule_id=self.rule_id,
                    authority=self.authority,
                    confidence=Confidence.CONFIRMED,
                    evidence_reference=context.ref("body"),
                    provided_value=f"{len(value)} characters",
                    expected_value=f"at most {param.max_length} characters",
                    explanation=(
                        f"The field {name} is {len(value)} characters long; the documentation "
                        f"allows a maximum of {param.max_length}."
                    ),
                    solution=f"Please shorten {name} to {param.max_length} characters or fewer.",
                )
            )
        return issues


def _carried_in_the_url(param, name: str, query_names: set[str]) -> bool:
    """Whether this value travelled somewhere that cannot carry a type.

    Either the documentation places it in the URL, or the request actually put
    it there. Both are asked because neither is sufficient alone: a partner may
    send a documented body field in the query string, and a request handed
    straight to the engine -- a golden case, `diagnose_file.py` -- has a URL
    with no extraction behind it.
    """
    return param.location in ("query", "path") or name in query_names


def _reads_as(value: Any, accepted: tuple[type, ...]) -> bool:
    """Whether a wire string spells a value of one of the accepted types."""
    if not isinstance(value, str):
        return False
    text = value.strip()
    if not text:
        return False
    for kind in accepted:
        if kind is bool:
            if text.lower() in ("true", "false"):
                return True
        elif kind in (int, float):
            try:
                kind(text)
            except ValueError:
                continue
            return True
    return False


def _matches_type(value: Any, accepted: tuple[type, ...]) -> bool:
    # bool is a subclass of int in Python; do not let True satisfy "number".
    if isinstance(value, bool) and bool not in accepted:
        return False
    return isinstance(value, accepted)


class ApiRejectedFieldRule(ValidationRule):
    """The API named the offending field itself, in ``invalid_params``.

    This is the only rule here whose expected value comes from neither the
    documentation nor a constant: the platform said it, in the response the
    partner pasted. So it is CONFIRMED, and the explanation quotes the API
    verbatim rather than paraphrasing.

    Why it earns its place: ``461`` is *"Failed! Please try after some time"*,
    which names nothing, and `config/production_status_codes.json` already says
    the real cause is in ``invalid_params``. Nothing read it. A partner sat for
    six days on a 461 whose response had been naming the broken field all along
    -- their own client dropped the key before logging it, so neither they nor
    we ever saw it. Where it does survive, it is the single most specific fact
    in the whole ticket.
    """

    rule_id = "PAYLOAD.API_REJECTED_FIELD"
    category = IssueCategory.PAYLOAD
    authority = RuleAuthority.BUSINESS_RULE

    def evaluate(self, context: DiagnosisContext) -> list[Issue]:
        response = context.response
        if response is None:
            return []
        reported = response.body_field("invalid_params")
        if not isinstance(reported, dict) or not reported:
            return []
        issues: list[Issue] = []
        # Sorted, because a dict's order is the partner's paste order and a
        # diagnosis has to be reproducible.
        for field_name, message in sorted(reported.items()):
            covered = _accepted_values_for(context, str(field_name))
            if covered is not None and covered.accepted:
                # `PAYLOAD.KNOWN_VALUE` owns this field: it reports the same
                # symptom and can also name the value that works. Two rules on
                # one symptom is how a partner gets two headings saying
                # different things about one field, and `_dedupe` keys on
                # `(rule_id, field)` so it would not have collapsed them.
                continue
            detail = str(message).strip()
            sent = context.request.body_field(field_name)
            provided = str(sent).strip() if sent is not None else ""
            issues.append(
                Issue(
                    issue_code=IssueCode.API_REPORTED_INVALID_PARAM,
                    category=self.category,
                    field_name=str(field_name),
                    status=ValidationStatus.INVALID,
                    rule_id=self.rule_id,
                    authority=self.authority,
                    confidence=Confidence.CONFIRMED,
                    evidence_reference=context.ref("response_body"),
                    # `None`, not `""`, when the thread never showed us the
                    # value. The renderer prints `provided_value` whenever it is
                    # not None, so the empty string produced a bare
                    # "Provided:" line with nothing after it -- a reply telling
                    # a partner what they sent, and then not saying.
                    provided_value=provided or None,
                    explanation=(
                        f"The API rejected {field_name} and said so in the response: "
                        f'"{detail}".'
                        if detail
                        else f"The API rejected {field_name}, naming it in invalid_params."
                    ),
                    solution=_rejected_field_solution(field_name, provided),
                )
            )
        return issues


class RenamedFieldRule(ValidationRule):
    """The documented field name is not the one the API reads (2026-10-11).

    `app/apidocs/renamed_fields.py` holds the reviewed pairs. Today one:
    `pan-advanced` documents ``pan`` and reads ``pan_number`` -- sending
    ``pan`` returns ``pan_missing``. It was a composer "house fact" until the
    owner ruled (2026-10-11) that Claude answers only from the MCP; deterministic
    code is where a correction to the MCP belongs.

    Fires only on the failure's own symptom: the response names the missing
    field (``pan_missing``) -- `CONFIRMED` when the request shows the documented
    name too, else `LIKELY`. Never on the request alone (a request with no
    response shows no failure), and never on some other failure (a 401 or a
    wrong port has its own owner; adding "send pan_number" there is noise).
    Silent when the partner already sends the real name.
    """

    rule_id = "PAYLOAD.FIELD_NAME"
    category = IssueCategory.PAYLOAD
    authority = RuleAuthority.BUSINESS_RULE

    def evaluate(self, context: DiagnosisContext) -> list[Issue]:
        endpoint = context.endpoint
        if endpoint is None:
            return []
        issues: list[Issue] = []
        for documented, real in sorted(real_names(endpoint.slug).items()):
            if context.request.body_field(real) is not None:
                continue
            sent = context.request.body_field(documented)
            if not _response_mentions(context, f"{documented}_missing"):
                continue
            confidence = Confidence.CONFIRMED if sent is not None else Confidence.LIKELY
            issues.append(
                Issue(
                    issue_code=IssueCode.WRONG_FIELD_NAME,
                    category=self.category,
                    field_name=documented,
                    status=ValidationStatus.INVALID,
                    rule_id=self.rule_id,
                    authority=self.authority,
                    confidence=confidence,
                    evidence_reference=context.ref(documented if sent is not None else "response_body"),
                    provided_value=documented if sent is not None else None,
                    expected_value=real,
                    explanation=(
                        f"This API reads the field as {real}. A request carrying {documented} "
                        f"instead is answered with {documented}_missing."
                    ),
                    solution=(
                        f"Please send the value in a body field named {real} (not {documented}). "
                        "Our documentation shows the older name and we are correcting it."
                    ),
                )
            )
        return issues


def _response_mentions(context: DiagnosisContext, needle: str) -> bool:
    response = context.response
    if response is None:
        return False
    text = " ".join(str(part) for part in (response.raw_body, response.body) if part)
    return needle.lower() in text.lower()


class KnownFieldValueRule(ValidationRule):
    """The API rejected a field, and we know what it accepts.

    Sits between `ApiRejectedFieldRule`, which reports the field the API named
    and can say nothing more about it, and the documentation, which on this
    field is wrong. `config/endpoint_field_values.json` is where somebody wrote
    the answer down; this is what reads it.

    The ticket it exists for: a UAT partner blocked on
    ``461 invalid_params {"modelname": "Incorrect model name"}`` who had tried
    our documented example and three spellings around it, and asked which value
    is whitelisted. The reply that went out said "Please correct modelname and
    retry" -- their own error message, returned to them.

    `BUSINESS_RULE`, never `DOCUMENTATION`: the whole premise of an entry is
    that the published page does not say this, and citing the documentation for
    a value it contradicts would be a false citation. And `CONFIRMED`, because
    the finding is not an inference -- the API named the field itself, and the
    accepted value is one somebody observed working.

    **Silent when the value they sent is already an accepted one.** The table
    then says the field is fine, and the 461 is about something else; reporting
    it would tell a partner to change a value that works. `RESPONSE.*` still
    reports the code, and `also_check` still offers the other known causes.
    """

    rule_id = "PAYLOAD.KNOWN_VALUE"
    category = IssueCategory.PAYLOAD
    authority = RuleAuthority.BUSINESS_RULE

    def evaluate(self, context: DiagnosisContext) -> list[Issue]:
        response = context.response
        if response is None:
            return []
        reported = response.body_field("invalid_params")
        if not isinstance(reported, dict) or not reported:
            return []
        issues: list[Issue] = []
        for field_name in sorted(str(name) for name in reported):
            known = _accepted_values_for(context, field_name)
            if known is None or not known.accepted:
                # An entry recording only that our documented example is
                # refused has nothing this rule can state. The doc-defect rule
                # owns it, and the drafter refuses the thread.
                continue
            sent = context.request.body_field(field_name)
            provided = str(sent).strip() if sent is not None else ""
            if provided and known.permits(provided):
                continue
            issues.append(
                Issue(
                    issue_code=IssueCode.FIELD_VALUE_NOT_ACCEPTED,
                    category=self.category,
                    field_name=field_name,
                    status=ValidationStatus.INVALID,
                    rule_id=self.rule_id,
                    authority=self.authority,
                    confidence=Confidence.CONFIRMED,
                    evidence_reference=context.ref("response_body"),
                    provided_value=provided or None,
                    expected_value=known.stated,
                    explanation=known.explanation,
                    solution=known.solution,
                )
            )
        return issues


class DocumentedExampleRejectedRule(ValidationRule):
    """The value the API rejected is the one our own documentation prescribes.

    **Read from `config/endpoint_field_values.json`, not from the bundle, and
    the golden suite is why.** The first cut compared the rejected value against
    the endpoint spec's own ``example`` for any field on any endpoint, which
    needed no config at all -- and it fired on `prod_029`, where a partner sent
    `pan: ABCDE1234F` to the PAN-verification API and got "The pan format is
    invalid.". That example is a specimen of the *shape*: it is nobody's PAN and
    was never meant to verify, so its rejection says nothing about our page. For
    every field carrying the partner's own data the same holds, and which fields
    are the other kind -- a device model, a bank code, an enum -- cannot be read
    off the bundle. So a person decides, in the file.

    **The finding is about us.** The partner sent what the page told them to,
    and a reply listing that among the things they must correct is false --
    they corrected nothing, they followed the documentation. `NOT_APPLICABLE`
    for that reason, which is the same status `SERVICE.ADVISORY` carries and
    for the same reason: nothing in their request is wrong.

    It does **not** refuse the draft on its own. `build_draft` refuses only
    where `PAYLOAD.KNOWN_VALUE` has not answered -- with an accepted value in
    hand the reply is "send this instead, and our page is wrong, we are fixing
    it", which implies no work nobody did and will not fail on retry. Without
    one there is nothing to tell them and the standing rule applies.
    """

    rule_id = "PAYLOAD.DOCUMENTED_EXAMPLE_REJECTED"
    category = IssueCategory.PAYLOAD
    authority = RuleAuthority.DOCUMENTATION

    def evaluate(self, context: DiagnosisContext) -> list[Issue]:
        response = context.response
        if response is None:
            return []
        reported = response.body_field("invalid_params")
        if not isinstance(reported, dict) or not reported:
            return []
        issues: list[Issue] = []
        for field_name in sorted(str(name) for name in reported):
            known = _accepted_values_for(context, field_name)
            if known is None or not known.documented_example_rejected:
                continue
            sent = context.request.body_field(field_name)
            provided = str(sent).strip() if sent is not None else ""
            if not provided:
                # The thread never showed us the value, so we cannot say they
                # used our example. `PAYLOAD.KNOWN_VALUE`'s own prose owns the
                # documentation defect on that shape of ticket.
                continue
            if provided.casefold() != known.documented_example_rejected.casefold():
                continue
            issues.append(
                Issue(
                    issue_code=IssueCode.DOCUMENTED_EXAMPLE_REJECTED,
                    category=self.category,
                    field_name=field_name,
                    # NOT_APPLICABLE: this is a defect in our documentation, not
                    # a fault in their request.
                    status=ValidationStatus.NOT_APPLICABLE,
                    rule_id=self.rule_id,
                    authority=self.authority,
                    confidence=Confidence.CONFIRMED,
                    evidence_reference=context.ref("response_body"),
                    provided_value=provided,
                    explanation=(
                        f"The API rejected {field_name}, and the value sent is the one "
                        f"our own documentation gives as its example. The documentation "
                        f"is wrong here, not the request."
                    ),
                    solution=(
                        "This is being corrected at our end; no change is required from "
                        "the partner for it."
                    ),
                )
            )
        return issues


class KnownStatusCauseRule(ValidationRule):
    """A known cause of the reported status that we could not check ourselves.

    `config/production_status_codes.json` says 461 corroborates nothing, and
    this rule does not change that: it never claims the cause. What it says is
    "this is a known cause of exactly this status on exactly this endpoint, and
    nothing in the thread let us check it" -- reported ``UNCONFIRMED`` so it
    renders under the things to verify rather than as a numbered correction.

    Three gates, and each removes a way of being wrong:

    * the partner must have reported **this** status on **this** endpoint;
    * ``owned_when`` must not be satisfied. Where the request shows us the
      field, `PAYLOAD.LOOKUP_ID` and `HEADER.CONTENT_TYPE` judge it properly
      and this must stay silent -- one symptom with two owners is how a reply
      says two different things about one field;
    * the entry must be reviewed, which `field_values.load` enforces.

    The status is read from ``status`` in the body, falling back to the reported
    HTTP status. Deliberately not `RESPONSE.TRANSACTION_STATUS`'s full
    resolution: that rule decides *what a code means*, which needs the
    documented tables and the success-code exclusions, and this asks the much
    narrower question *did the partner report this number at all* -- a code
    written in prose with no body arrives as `http_status`, and 461 is not a
    real HTTP status, so either field carrying it is the same fact.
    """

    rule_id = "PAYLOAD.ALSO_CHECK"
    category = IssueCategory.PAYLOAD
    authority = RuleAuthority.BUSINESS_RULE

    def evaluate(self, context: DiagnosisContext) -> list[Issue]:
        endpoint = context.endpoint
        response = context.response
        if endpoint is None or response is None:
            return []
        reported = _reported_codes(response)
        if not reported:
            return []
        issues: list[Issue] = []
        for status in sorted(reported):
            for check in context.registry.field_values.also_check(endpoint.path, status):
                if _is_owned(context, check.owned_when):
                    continue
                issues.append(
                    Issue(
                        issue_code=IssueCode.KNOWN_STATUS_CAUSE,
                        category=self.category,
                        field_name=check.field_name,
                        # UNCONFIRMED, not MISSING: we did not establish that
                        # this is wrong, only that we could not check it.
                        status=ValidationStatus.UNCONFIRMED,
                        rule_id=self.rule_id,
                        authority=self.authority,
                        confidence=Confidence.UNCONFIRMED,
                        evidence_reference=context.ref("response_body"),
                        explanation=check.stated,
                    )
                )
        return issues


def _reported_codes(response: Any) -> set[int]:
    """Every numeric outcome code the partner actually reported."""
    codes: set[int] = set()
    for raw in (response.body_field("status"), response.http_status):
        if raw is None:
            continue
        try:
            codes.add(int(str(raw).strip()))
        except (TypeError, ValueError):
            continue
    return codes


def _is_owned(context: DiagnosisContext, owned_when: tuple[str, ...]) -> bool:
    """Whether a real rule can judge this, so the note must stay silent."""
    for name in owned_when:
        if name.startswith("header:"):
            if context.request.has_header(name.split(":", 1)[1]):
                return True
        elif context.request.body_field(name) is not None:
            return True
    return False


def _accepted_values_for(context: DiagnosisContext, field_name: str):
    """Reviewed accepted values for this field of the resolved endpoint."""
    endpoint = context.endpoint
    if endpoint is None:
        return None
    return context.registry.field_values.accepted_for(endpoint.path, field_name)


def _rejected_field_solution(field_name: str, provided: str) -> str:
    """What to tell the partner about a field the API named.

    Two different sentences, because the two cases are genuinely different
    advice. With the value in front of us "please correct it" is actionable.
    Without it -- the ordinary shape of a ticket that pastes a response and no
    request -- the same sentence reads back the partner's own error message and
    asks them to fix a field we never saw, which is the whole substance of one
    real reply on this rule. Then the useful thing to say is that we cannot see
    the value and would like it.
    """
    if provided:
        return (
            f"Please correct {field_name} and retry. The response's invalid_params "
            "field names it directly."
        )
    return (
        f"The response names {field_name} directly, so that is the field to change. "
        f"This thread does not show us the {field_name} you are sending, so please "
        "share it if you would like us to check the value itself."
    )


class FieldShapeRule(ValidationRule):
    """A value whose *shape* the documentation states, and which does not match.

    Reads only reviewed entries from ``config/field_expectations.json`` -- see
    :mod:`app.apidocs.field_expectations` for why that gate exists and what it
    kept out. Three shapes, each narrow enough to be safe:

    * ``digits`` -- exactly N digits, where the docs state N *and* the example
      is all digits. A truncated Aadhaar or an 8-digit code pasted where a
      10-digit mobile belongs;
    * ``length`` -- exactly N characters, where the docs say exactly. A stated
      *maximum* is not this; ``PAYLOAD.CONSTRAINT`` owns those;
    * ``latlong`` -- two comma-separated decimals.

    ``lookup_id`` is deliberately **not** here: it is `LookupIdRule`'s, because
    it can also hand over the call that supplies the value.

    Never reports a field the partner did not send -- that is
    `RequiredFieldRule`'s finding, once -- and never reports a shape the
    documentation did not state.
    """

    rule_id = "PAYLOAD.FIELD_SHAPE"
    category = IssueCategory.PAYLOAD
    authority = RuleAuthority.DOCUMENTATION

    def evaluate(self, context: DiagnosisContext) -> list[Issue]:
        endpoint = context.endpoint
        if endpoint is None:
            return []
        issues: list[Issue] = []
        body = context.request.body_map()
        for expectation in context.registry.field_expectations.for_endpoint(endpoint.path):
            if expectation.shape == "lookup_id":
                continue
            value = _dig(body, expectation.path)
            if value is None or isinstance(value, dict | list):
                continue
            text = str(value).strip()
            if not text:
                continue
            identity = str(expectation.path[-1]).lower() in _IDENTITY_FIELDS
            if _MASKED.search(text):
                # Masking first, the order `secret-key` and the Aadhaar rule
                # learned: `XXXXXXXX9012` read as CONFIRMED "digits only" told a
                # partner who protected a customer's Aadhaar that it was wrong.
                issues.append(self._masked(context, expectation, identity))
                continue
            complaint = _shape_complaint(expectation, text)
            if complaint is None:
                continue
            issues.append(
                Issue(
                    issue_code=IssueCode.WRONG_FIELD_SHAPE,
                    category=self.category,
                    field_name=expectation.label,
                    status=ValidationStatus.INVALID,
                    rule_id=self.rule_id,
                    authority=self.authority,
                    confidence=Confidence.CONFIRMED,
                    evidence_reference=context.ref("body"),
                    # An identity number is described by its length only -- the
                    # complaint already says it -- and never printed back.
                    provided_value=None if identity else text,
                    explanation=f"{expectation.label} {complaint}",
                    solution=f"Please send {expectation.label} {_shape_wanted(expectation)}.",
                )
            )
        return issues

    def _masked(self, context: DiagnosisContext, expectation: Any, identity: bool) -> Issue:
        """A redaction: "could not check", never a fault, and no value quoted."""
        return Issue(
            issue_code=IssueCode.WRONG_FIELD_SHAPE,
            category=self.category,
            field_name=expectation.label,
            status=ValidationStatus.UNCONFIRMED,
            rule_id=self.rule_id,
            authority=self.authority,
            confidence=Confidence.UNCONFIRMED,
            evidence_reference=context.ref("body"),
            explanation=(
                f"{expectation.label} was masked in what was shared, so its format "
                "could not be checked."
            ),
            solution=(
                f"Please confirm that {expectation.label} is sent "
                f"{_shape_wanted(expectation)}."
                + (" Do not send us the number." if identity else "")
            ),
        )


def _shape_complaint(expectation: Any, text: str) -> str | None:
    """What is wrong with this value, or ``None`` if nothing is."""
    if expectation.shape == "digits":
        if not text.isdigit():
            return "should be digits only, but the value sent contains other characters."
        if expectation.length is not None and len(text) != expectation.length:
            return (
                f"is documented as {expectation.length} digits, "
                f"but the value sent is {len(text)}."
            )
        return None
    if expectation.shape == "length":
        if expectation.length is not None and len(text) != expectation.length:
            return (
                f"is documented as exactly {expectation.length} characters, "
                f"but the value sent is {len(text)}."
            )
        return None
    if expectation.shape == "latlong" and not _LATLONG.match(text):
        return "should be latitude and longitude separated by a comma."
    return None


def _shape_wanted(expectation: Any) -> str:
    if expectation.shape == "digits":
        return (
            f"as {expectation.length} digits"
            if expectation.length is not None
            else "as digits only"
        )
    if expectation.shape == "length":
        return f"as exactly {expectation.length} characters"
    return "as `latitude,longitude`, for example `28.6139,77.2090`"
