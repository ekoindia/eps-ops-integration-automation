"""Collect every rule's findings into one ordered, de-duplicated result."""

from __future__ import annotations

import re
from dataclasses import replace

from app.diagnosis.context import DiagnosisContext
from app.diagnosis.models import RULES_VERSION, CheckRecord, DiagnosisResult, Issue
from app.diagnosis.probe import assess as assess_probe
from app.diagnosis.probe import degradation as probe_degradation
from app.diagnosis.scope import PROFILE_DERIVED_VERDICT
from app.domain.enums import Confidence, IssueCategory, IssueCode, ValidationStatus


def aggregate(
    context: DiagnosisContext,
    issues: list[Issue],
    checks: list[CheckRecord] | None = None,
    degradations: tuple[str, ...] = (),
) -> DiagnosisResult:
    deduped = _collapse_undocumented(_drop_owned_undocumented(_dedupe(issues)))
    promoted = _promote_corroborated(deduped, context.profile.status_code_fields())
    conflicted = _conflicting_fields(context, promoted)
    capped = _cap_conflicted(promoted, conflicted)
    unproven = _cap_unproven_environment(context, capped)
    documented = _attach_docs(context, unproven)
    ordered = tuple(sorted(documented, key=lambda i: i.sort_key))
    probe = assess_probe(context)
    return DiagnosisResult(
        environment=context.profile.name,
        docs_version=context.docs_version,
        rules_version=RULES_VERSION,
        diagnosis_id=context.fingerprint(),
        issues=ordered,
        checks=tuple(sorted(checks or [], key=lambda c: c.sort_key)),
        missing_information=_missing_information(ordered),
        asks=_asks(context, ordered) + _conflict_asks(conflicted),
        # Evidence the normaliser set aside because it described a different
        # call is a degradation of this diagnosis, not of the run: it belongs
        # on the result a reviewer reads beside the findings. Merged here
        # rather than passed in, so no caller can forget it.
        degradations=(
            tuple(degradations)
            + context.request.set_aside_calls
            # A value fusion rewrote before any rule read it -- an OCR-mangled
            # API path segment snapped back onto a known one, or a near-miss
            # deliberately left alone. Merged here for the same reason
            # `set_aside_calls` is: the fix must not be silent, and a reviewer
            # reading the findings is who needs to know a string was not taken
            # at face value.
            + context.request.repairs
            + _conflict_degradations(conflicted)
            + _unproven_environment_degradations(context, ordered)
            + probe_degradation(probe)
        ),
        probe=probe,
    )


_UNDOCUMENTED = "PAYLOAD.UNDOCUMENTED_FIELD"

#: How many undocumented-field findings stay one bullet each. Past this they
#: become one finding naming them all.
UNDOCUMENTED_INDIVIDUALLY = 3

#: The `field_name` of the collapsed finding. A heading, not an API field, so
#: `_dedupe`'s `(rule_id, field)` key holds and the count stops driving the
#: shape of the reply.
UNDOCUMENTED_GROUP = "undocumented_fields"


def _drop_owned_undocumented(issues: list[Issue]) -> list[Issue]:
    """I2. A field another finding speaks for is not also "undocumented".

    One live reply said, as fix #1, *"Please use: wadh=E0jzJ/…"* and eleven
    lines later *"wadh -- wadh is not one of the parameters documented for this
    endpoint"*, about the field the partner had sent with exactly that value.
    The rule walks the body against `endpoint.params` and cannot see its
    siblings, which is why this lives here: computing "owned" needs the whole
    issue set. The general form of the `_CREDENTIAL_BODY_FIELDS` exclusion the
    rule already carries for the same reason.
    """
    owned = {i.field_name for i in issues if i.rule_id != _UNDOCUMENTED}
    # The parts of an object sent as separate fields (`office_address_city`)
    # are spoken for by the finding that names them, not undocumented strays.
    owned |= {
        part
        for i in issues
        if i.issue_code is IssueCode.WRONG_FIELD_SHAPE and i.rule_id == "PAYLOAD.REQUIRED_FIELD"
        for part in (i.provided_value or "").split(", ")
        if part
    }
    return [i for i in issues if not (i.rule_id == _UNDOCUMENTED and i.field_name in owned)]


def _collapse_undocumented(issues: list[Issue]) -> list[Issue]:
    """I3. Past a few, one finding names the fields instead of one each.

    A partner reusing their onboarding payload for a KYC call got thirteen
    `LIKELY` bullets -- `account`, `email`, `ifsc`, `modelname`… -- each at the
    weight of the real cause, burying a two-line diagnosis. Worth one sentence.
    `LIKELY`, never `CONFIRMED`, exactly as each member was: the bundle is
    demonstrably incomplete, so this is a statement about our snapshot.
    """
    undocumented = [i for i in issues if i.rule_id == _UNDOCUMENTED]
    if len(undocumented) <= UNDOCUMENTED_INDIVIDUALLY:
        return issues
    names = sorted({i.field_name for i in undocumented})
    listed = ", ".join(names)
    first = min(undocumented, key=lambda i: i.field_name)
    group = replace(
        first,
        field_name=UNDOCUMENTED_GROUP,
        provided_value=listed,
        expected_value=None,
        confidence=Confidence.LIKELY,
        explanation=(
            f"These {len(names)} fields are not in the documented parameter set for this "
            f"endpoint: {listed}."
        ),
        solution=(
            "Please confirm whether your integration needs them. If one is required, tell "
            "us which and we will check the documentation."
        ),
    )
    return [i for i in issues if i.rule_id != _UNDOCUMENTED] + [group]


#: Conflicting evidence: R-04.
#:
#: **Deliberately not a rule.** A rule cannot change another rule's verdict, and
#: what this has to guarantee is that *no* finding about a field with two values
#: in the thread reaches `CONFIRMED` -- the phase's acceptance criterion, and one
#: only the aggregation step can meet. Several rules already downgrade
#: themselves on `is_ambiguous` (the method rule, the credential rules); this
#: makes the guarantee universal instead of per-rule, so a new rule cannot be
#: written without it.
#:
#: The fields are the ones the evidence index marked `ambiguous` -- two values
#: for one field in one message, which fusion resolved by precedence. That
#: resolution may well be right; what it cannot be is *certain*, and a
#: `CONFIRMED` verdict on a value we chose between is the shape of confident
#: wrongness this codebase keeps recording.
def _conflicting_fields(context: DiagnosisContext, issues: list[Issue]) -> tuple[str, ...]:
    """Fields carrying two values, restricted to ones a finding is about.

    Restricted deliberately. An ambiguous field nothing reported on is noise --
    a partner who pasted two `client_ref_id`s in a thread where neither is
    wrong does not need a question about it, and an ask nobody can act on is
    how an ask stops being read.
    """
    reported = {issue.field_name for issue in issues}
    return tuple(
        sorted(
            name
            for name, evidence in context.request.evidence.items
            if evidence.ambiguous and name in reported
        )
    )


def _cap_conflicted(issues: list[Issue], conflicted: tuple[str, ...]) -> list[Issue]:
    if not conflicted:
        return issues
    capped: list[Issue] = []
    for issue in issues:
        if issue.field_name in conflicted and issue.confidence is Confidence.CONFIRMED:
            capped.append(replace(issue, confidence=Confidence.LIKELY))
        else:
            capped.append(issue)
    return capped


def _conflict_asks(conflicted: tuple[str, ...]) -> tuple[str, ...]:
    """One question per conflicted field, naming the field and **no value**.

    Quoting either value would print a credential into a reply -- and would
    also assert which of the two we believe, which is the thing we cannot
    establish. The partner knows their own values; what they have to tell us is
    which call actually failed.
    """
    return tuple(
        f"which value of {name} the failing call actually used — this thread contains "
        "more than one"
        for name in conflicted
    )


def _conflict_degradations(conflicted: tuple[str, ...]) -> tuple[str, ...]:
    return tuple(
        f"two values for {name} appear in this thread; every finding about it is "
        "capped at LIKELY"
        for name in conflicted
    )


def _dedupe(issues: list[Issue]) -> list[Issue]:
    """Keep the first issue per (rule_id, field). Rules are independent, so a
    genuine duplicate means one rule fired twice on the same field."""
    seen: set[tuple[str, str]] = set()
    kept: list[Issue] = []
    for issue in issues:
        key = (issue.rule_id, issue.field_name)
        if key in seen:
            continue
        seen.add(key)
        kept.append(issue)
    return kept


def _promote_corroborated(
    issues: list[Issue], extra_fields: dict[int, set[str]] | None = None
) -> list[Issue]:
    """A response status code corroborates findings it is consistent with.

    The status code never *originates* a cause -- it only raises the confidence
    of something an independent rule already proved.

    Matching is by **field**, not by category. HTTP 403 is documented as
    "incorrect secret-key or timestamp", so a proven wrong *user code* is not
    corroboration for it: both are credentials, but the documentation does not
    connect that code to that field, and treating them as interchangeable would
    dress up a guess as a confirmed finding.
    """
    proven = {
        issue.field_name
        for issue in issues
        if issue.confidence is Confidence.CONFIRMED
        and issue.category is not IssueCategory.RESPONSE
    }
    # The environment may document codes the published table does not, and say
    # which field each names. Merged rather than replaced: the published
    # connections still hold.
    corroboration = {**_CORROBORATION}
    for code, fields in (extra_fields or {}).items():
        corroboration[code] = corroboration.get(code, set()) | fields
    promoted: list[Issue] = []
    for issue in issues:
        if (
            issue.category is IssueCategory.RESPONSE
            and issue.confidence is Confidence.LIKELY
            and _corroborates(issue, proven, corroboration)
        ):
            promoted.append(
                Issue(
                    **{
                        **{
                            f: getattr(issue, f)
                            for f in (
                                "issue_code",
                                "category",
                                "field_name",
                                "status",
                                "rule_id",
                                "authority",
                                "evidence_reference",
                                "provided_value",
                                "expected_value",
                                "explanation",
                                "solution",
                            )
                        },
                        "confidence": Confidence.CONFIRMED,
                    }
                )
            )
        else:
            promoted.append(issue)
    return promoted


#: Which independently proven *fields* each response code is consistent with,
#: taken straight from the published error-code table:
#:   403 Forbidden               -- incorrect secret-key or timestamp
#:   404 Not Found               -- wrong request URL
#:   405 Method Not Allowed      -- incorrect HTTP method
#:   415 Unsupported Media Type  -- wrong Content-Type header
#:   500 Internal Server Error   -- connectivity or URL misconfiguration
_CORROBORATION: dict[int, set[str]] = {
    403: {"secret_key", "secret_key_timestamp"},
    404: {"host", "port", "api_version", "endpoint", "url"},
    405: {"http_method"},
    415: {"content-type"},
    500: {"host", "port", "url"},
}

#: Transaction-scope production codes are deliberately NOT listed here. They come
#: from the Production API Integration Guide rather than the published error
#: table, so they live in `config/production_status_codes.json` beside their
#: meanings and reach this function through `profile.status_code_fields()` --
#: one file to edit when the Guide changes, not two.


def _corroborates(
    issue: Issue, proven: set[str], table: dict[int, set[str]] | None = None
) -> bool:
    try:
        code = int(issue.provided_value or "")
    except ValueError:
        return False
    return bool((table if table is not None else _CORROBORATION).get(code, set()) & proven)


#: What to ask for when a generic code's cause is inside a response we cannot
#: see. Deliberately says **raw**: "the full response" is what was asked for
#: last time, and the partner believed they had sent it -- their client had
#: silently dropped `invalid_params` and rewritten `response_type_id`.
RAW_RESPONSE_ASK = (
    "the raw response body exactly as the API returned it, including the "
    "invalid_params field -- some HTTP clients drop it before logging"
)


def _asks(context: DiagnosisContext, issues: tuple[Issue, ...]) -> tuple[str, ...]:
    """Asks that are not about a named field.

    Fires on a generic code whose cause lives inside the response, whenever
    that response's `invalid_params` is absent from what the partner pasted --
    **even beside confirmed findings**. Gating it on "no other finding" was
    tried and was wrong: a missing `Content-Type` is worth correcting and does
    not explain a 461 whose `reason` is empty, so the gate suppressed the ask
    on exactly the ticket it was written for. One extra bullet costs little;
    not asking cost six days.

    It is never an ask for something already sent. They did send a response --
    what we have not seen is the *raw* one, and the wording says so.
    """
    response = context.response
    if response is None:
        return ()
    if response.body_field("invalid_params"):
        return ()
    reported = response.body_field("status")
    if reported is None:
        # The same fallback `TransactionStatusRule` takes. A partner who wrote
        # `Response: 461` in prose and pasted no body gave us the code as
        # `http_status`, and reading only the body meant `cause_in_response`
        # never fired for that shape -- so the one ask that would have named
        # the real cause was silently absent on the very ticket it exists for.
        reported = response.http_status
    try:
        code = int(str(reported or "").strip())
    except ValueError:
        return ()
    documented = context.registry.error_codes.transaction(code)
    if documented is None:
        documented = context.profile.extra_status_codes().transaction(code)
    if documented is not None and documented.cause_in_response:
        return (RAW_RESPONSE_ASK,)
    return ()


def _missing_information(issues: tuple[Issue, ...]) -> tuple[str, ...]:
    """What the partner still needs to tell us, in stable order."""
    notes: list[str] = []
    for issue in issues:
        if issue.issue_code is IssueCode.KNOWN_STATUS_CAUSE:
            # Not a thing the partner has to tell us. It is a known cause of
            # the code they reported, offered for them to check -- and listed
            # here it read "form-data: could not be confirmed from available
            # evidence", which names no artefact anybody could send.
            continue
        if issue.status is ValidationStatus.MISSING:
            notes.append(f"{issue.field_name}: not provided in the thread or any attachment")
        elif issue.status is ValidationStatus.UNCONFIRMED:
            notes.append(f"{issue.field_name}: could not be confirmed from available evidence")
    return tuple(dict.fromkeys(notes))


#: Verdicts computed against a profile the engine never established: E6.
#:
#: Feed the engine a bare request body with no URL -- the shape three of one live
#: ticket's issues had -- and the environment is `UNKNOWN`, so the *staging*
#: profile loads. Staging credentials are fixed constants, so a partner's
#: production `initiator_id` was compared against a UAT constant and recorded
#: `CONFIRMED` INVALID: a confirmed wrong-credential finding about a partner
#: whose credential is almost certainly fine.
#:
#: `_environment_independent_view` drops it from the *reply* and the thread
#: refuses, so nothing goes out -- that part works. What was wrong is the
#: **stored** result, and that is the audit record an operator reads.
#:
#: Two reasons this is worth capping rather than shrugging at. The safety of the
#: reply rests entirely on `AUTH.` staying out of `ENVIRONMENT_INDEPENDENT` --
#: one line away, and a line somebody could move for good reasons about
#: `AUTH.REQUIRED`. And a verdict computed against a profile the engine has
#: already judged unproven is not worth keeping at full confidence:
#: `ENGINE.ENVIRONMENT_SCOPE` exists precisely because judging a request against
#: the wrong profile is a refusal, and this is that, one layer down.
#:
#: The confidence drops; the `status` does not. "We compared it and it did not
#: match, and we could not confirm which environment's values to compare it
#: against" is the honest record, and it is what the audit trail is for.
def _cap_unproven_environment(context: DiagnosisContext, issues: list[Issue]) -> list[Issue]:
    if context.environment_confirmed:
        return issues
    return [
        replace(issue, confidence=Confidence.UNCONFIRMED)
        if _depends_on_environment(issue) and issue.confidence is Confidence.CONFIRMED
        else issue
        for issue in issues
    ]


def _depends_on_environment(issue: Issue) -> bool:
    """Whether this verdict came from the loaded profile rather than the docs.

    Reads `PROFILE_DERIVED_VERDICT`, **not** `ENVIRONMENT_INDEPENDENT` inverted.
    The first cut of this did invert that list, on the reasonable-sounding
    ground that one list beats two -- and it downgraded `URL.MALFORMED` on
    golden `prod_023`, recording "could not be confirmed" about a URL that will
    not parse in any environment. The list it borrowed excludes a finding for
    *stating* a profile constant; the question here is whether one **decided**
    the verdict. See the two docstrings in `scope`.
    """
    return issue.rule_id.startswith(PROFILE_DERIVED_VERDICT)


def _unproven_environment_degradations(
    context: DiagnosisContext, issues: tuple[Issue, ...]
) -> tuple[str, ...]:
    """One sentence, naming the fields and no value."""
    if context.environment_confirmed:
        return ()
    fields = sorted(
        {
            issue.field_name
            for issue in issues
            if _depends_on_environment(issue) and issue.confidence is Confidence.UNCONFIRMED
        }
    )
    if not fields:
        return ()
    named = ", ".join(fields)
    sentence = (
        "the environment could not be established, so every verdict that depends on it "
        f"is recorded as unconfirmed: {named}"
    )
    return (sentence,)


_COMMAND_URL = re.compile(r"curl\s+--location\s+(?:--request\s+(\w+)\s+)?'([^']+)'")
_RESPONSE_CODE_RULES = {"RESPONSE.HTTP_STATUS": "http", "RESPONSE.TRANSACTION_STATUS": "transaction"}


def _attach_docs(context: DiagnosisContext, issues: list[Issue]) -> list[Issue]:
    """Give each finding the published page that explains it.

    Owner request 2026-10-07: every reply should point at the exact page for
    the partner's issue. The endpoint's own page is already linked at the end of
    every reply, so only findings explained somewhere **else** get a page here:

    * a call the partner must make first (`prerequisite_command`) -- that API's
      own page, resolved from the command's path, which is built from the
      documented template and so resolves exactly;
    * a credential or signature finding -- the authentication page;
    * a response code the endpoint does not document itself -- the error-code
      page.

    Nothing is guessed: a page that does not resolve is simply not linked.
    """
    topics = context.registry.topics
    auth_url = topics.auth.docs_url
    errors_url = topics.errors_docs_url
    endpoint_url = context.endpoint.docs_url if context.endpoint else ""
    out: list[Issue] = []
    for issue in issues:
        url, title = _page_for(context, issue, auth_url, errors_url)
        if url and url != endpoint_url and not issue.docs_url:
            issue = replace(issue, docs_url=url, docs_title=title)
        out.append(issue)
    return out


def _page_for(
    context: DiagnosisContext, issue: Issue, auth_url: str, errors_url: str
) -> tuple[str, str]:
    if issue.prerequisite_command:
        match = _COMMAND_URL.search(issue.prerequisite_command)
        base = context.profile.base_url()
        if match and match.group(2).startswith(base):
            path = match.group(2)[len(base):].split("?", 1)[0]
            spec = context.registry.lookup(path, match.group(1) or "GET")
            if spec is not None and spec.docs_url:
                return spec.docs_url, spec.name
        return "", ""
    if issue.rule_id.startswith("AUTH.") and auth_url:
        return auth_url, "How authentication works"
    scope = _RESPONSE_CODE_RULES.get(issue.rule_id)
    if scope and errors_url:
        try:
            code = int(str(issue.provided_value or "").strip())
        except ValueError:
            return "", ""
        endpoint = context.endpoint
        if endpoint is not None and endpoint.status_code(code, scope=scope) is not None:
            return "", ""
        return errors_url, "Error and response codes"
    return "", ""
