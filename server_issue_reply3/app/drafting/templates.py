"""Deterministic reply text.

This is the floor, not the ceiling: it runs with no LLM at all, and it is what
the system falls back to when the LLM is unavailable or its output fails the
fact guard. Every value here comes from the diagnosis, so the template can never
state something the rules did not establish.

The reply is organised the way a partner reads it, which is not the way the
engine produces it:

* **fixes**  -- things we can tell them to change, each with the exact value.
  A field they omitted belongs here too, not in a list of questions: if we know
  the correct value, asking them for it wastes a round trip;
* **checks** -- things we genuinely could not determine, phrased as a request to
  verify rather than an accusation;
* **asks**   -- information we do not have and cannot supply.

The HTTP status code is deliberately *not* a numbered fix. It is a symptom, not
an action, and listing "you got a 404" alongside four things to change reads as
though the partner is supposed to do something about it.
"""

from __future__ import annotations

from dataclasses import dataclass, replace

from app.curlgen.builder import SIGN_HERE, SIGN_PRODUCTION, STAMP_HERE, CurlPair
from app.diagnosis.models import DiagnosisResult, Issue
from app.diagnosis.rules.authentication import UNCONFIRMED_ENV, WITHHELD
from app.domain.enums import (
    Confidence,
    IssueCategory,
    IssueCode,
    ProbeVerdict,
    ValidationStatus,
)

GREETING = "Dear Partner,"
SIGN_OFF = "Regards,\nEko Support Team"

#: `topics.auth.docsUrl` in the pinned bundle -- the published page carrying the
#: derivation itself and a worked example per SDK.
#:
#: Still a constant, but no longer because the registry cannot answer:
#: `registry.topics.auth.docs_url` has served it since the topics layer landed.
#: What keeps it here is that this module is a **leaf** -- `render` is handed
#: findings and strings, never a registry -- and threading one through to reach
#: a value that is pinned twice over would be coupling bought for nothing.
#: `test_signature_help.py` and `test_docs_topics.py` both fail if the bundle
#: ever moves it, so the constant cannot drift from the documentation.
_AUTH_DOCS_URL = "https://eps.eko.in/docs/how-auth-works"

#: How to produce a `secret-key` and its timestamp, printed only when the
#: corrected command carries the instruction placeholders rather than values.
#:
#: **The derivation itself is deliberately not written here.** The standing
#: owner rule is that a reply states a literal credential and never the formula,
#: and `guard.FORBIDDEN` enforces it on `hmac` and `sha256` -- so spelling the
#: four steps out would not merely break the rule, it would reject every LLM
#: rewrite of every production reply that reaches this block, permanently, since
#: a faithful rewrite has to reproduce its own baseline.
#:
#: That rule assumes a literal exists, which is true of staging, where all six
#: credentials are fixed constants. Production has none: the signature is
#: computed per request from an Authenticator Key we do not hold, so "use this
#: value" is not an answer that can be given. What is left, and what this block
#: does, is name the two inputs, say what makes a pair invalid, and link the
#: page that carries the algorithm and ready-made code in five languages.
#:
#: Gating on the placeholders keeps the two worlds apart: the block cannot fire
#: on a reply that had a literal value to give.
_SIGNATURE_HELP = (
    "How to generate the secret-key and secret-key-timestamp",
    "",
    "Both are computed from your auth key -- the same value we shared with you as",
    "the Auth Key / Authenticator Key / Access Key. It is one value under several",
    "names, it is held on your server, and it is never sent in the request itself:",
    "the secret-key is what gets sent, and the auth key is what produces it.",
    "",
    "  - secret-key-timestamp: the current time in milliseconds, 13 digits.",
    "  - secret-key: that same timestamp signed with your auth key.",
    "",
    "Neither is a fixed value and neither is reusable. Generate a new pair for",
    "every request, and send the timestamp you signed. A pair is valid for 2",
    "minutes: an older timestamp, or one that does not match the signature, is",
    "refused with HTTP 401 exactly as a wrong key is. Generate both on your own",
    "server, never in a browser or a mobile app.",
    "",
    "One auth key belongs to one environment. The UAT auth key produces a",
    "secret-key that only staging.eko.in accepts; production needs the production",
    "auth key. Signing with the wrong one gives HTTP 401 on a request that is",
    "otherwise perfectly correct.",
    "",
    "The exact steps, with a worked example and ready-made code for Node.js,",
    f"Python, PHP, Go and Java, are here: {_AUTH_DOCS_URL}",
)


def _signature_help(curls: CurlPair | None) -> list[str]:
    """The generation steps, when the command asks them to generate something."""
    if not curls or not curls.corrected:
        return []
    # `SIGN_PRODUCTION` counts too, and is the case that needs it most: a
    # partner who signed with the sandbox key is holding two Authenticator Keys
    # and has just been told to use the other one.
    if not any(
        marker in curls.corrected
        for marker in (SIGN_HERE, SIGN_PRODUCTION, STAMP_HERE)
    ):
        return []
    return ["", *_SIGNATURE_HELP]


_ACK = (
    "Thank you for writing in. We have reviewed the complete thread along with the "
    "request details shared"
)
#: State and nothing else: the answer is that it is already done.
_STATE_ONLY = (
    "Thank you for writing in. We have reviewed the complete thread along with the "
    "request details shared."
)
#: No environment is named, here or in the advisory sentence below. Both said
#: "the expected staging configuration" unconditionally, so a production
#: partner was told their request matched staging -- and with the environment
#: unknown the loaded profile is staging anyway, so naming `result.environment`
#: would repeat the same claim about an environment nobody established.
_NOTHING_FOUND = (
    "Thank you for writing in. We have reviewed the complete thread along with the "
    "request details shared. Based on what we can see, the request matches the expected "
    "configuration, so we could not identify the problem from the details available."
)

#: Field name -> how a support engineer would write it.
_LABELS = {
    "url": "API URL",
    "host": "API Host",
    "port": "API URL (port)",
    "api_version": "API Version",
    "endpoint": "API Endpoint",
    "http_method": "HTTP Method",
    "user_code": "User Code",
    "initiator_id": "Initiator ID",
    "developer_key": "Developer Key",
    "secret_key": "Secret Key",
    "secret_key_timestamp": "Secret Key Timestamp",
    "auth_key": "Auth Key",
    "content-type": "Content-Type",
    "http_status": "API Response",
    "status": "API Response",
    "request_body": "Request Body",
    # Not an API field name but a heading, so it is styled rather than
    # quoted verbatim: the finding is about the operator's parameter set,
    # which no request carries under that name.
    "operator_parameters": "Operator-Specific Parameters",
    # Also a heading rather than a field name -- the finding is about the whole
    # credential set, not one header -- so it must not render as
    # "1. sandbox_credential". Same failure `sequence` above records.
    "sandbox_credential": "Credentials for the Wrong Environment",
    # Also a heading rather than a field name. `SEQUENCE.PREREQUISITE_NOT_MET`
    # is not about anything in the request -- the request was well-formed and
    # a different call had to succeed first -- so the numbered item read
    # "1. sequence", which is our vocabulary leaking into a partner's reply.
    "sequence": "Required Previous Step",
    # I3's collapsed finding: a heading over a list, not an API field.
    "undocumented_fields": "Parameters Not in the Documentation",
}


def render(
    result: DiagnosisResult,
    curls: CurlPair | None,
    *,
    endpoint_name: str | None = None,
    docs_url: str | None = None,
    advisory=None,
) -> str:
    # I5, enforced where the text is made, so no caller can forget it.
    result = result.partner_facing()
    fixes, checks, response_notes, state_notes = _partition(result)
    parts: list[str] = [GREETING, ""]



    if advisory is not None:
        # First, before anything they are asked to change: they have been
        # waiting, and the reason is on our side.
        parts.extend(
            [
                (
                    f"Thank you for your patience, and apologies for the delay. "
                    f"{advisory.summary} Our team is working on it, and we will confirm "
                    f"here as soon as it is available."
                ),
                "",
                # The commonest advisory thread is a partner whose request is
                # *correct* and who is writing in because the endpoint does not
                # work -- which is what the advisory says. This sentence used to
                # be unconditional, so that partner was told "the following will
                # need to be corrected", then given an empty list, then handed
                # their own command back under the heading "Corrected request",
                # then asked to make the changes above. Four false statements in
                # a reply whose entire subject is a fault at our end.
                (
                    "In the meantime, we reviewed the request you shared. The following "
                    "will need to be corrected before it will work:"
                )
                if fixes
                else (
                    "In the meantime, we reviewed the request you shared. It matches the "
                    "expected configuration, so there is nothing you need to change at "
                    "your end -- the failure is the one described above, and it is with us."
                ),
                # Kept only where numbered fixes follow it. With none, the tail
                # supplies its own leading blank and this one doubles it.
                *([""] if fixes else []),
            ]
        )
        if advisory.has_fallback:
            # After the paragraph that explains why, not before it. At index 2
            # the workaround landed above its own reason, so the reply opened by
            # telling the partner to move to production and only then said that
            # staging was down.
            parts[4:4] = [
                (
                    f"Please test this API directly in the production environment "
                    f"instead, using the {advisory.fallback_name or 'corresponding'} "
                    f"endpoint documented in {advisory.fallback_reference}:"
                ),
                "",
                # The command where the config carries one, the bare method and
                # URL where it does not. Not both: the command already states
                # the method and the URL, and printing the pair above it reads
                # as a second, different instruction.
                advisory.fallback_curl or f"{advisory.fallback_method} {advisory.fallback_url}",
                "",
                advisory.fallback_note,
                "",
            ]
        advisory_commands: set[str] = set()
        for number, issue in enumerate(fixes, start=1):
            parts.append(_render_fix(number, issue, advisory_commands))
        # `corrections=False` with no fixes: the tail's "Corrected request" and
        # "Please make the changes above" are both claims that something is
        # wrong with what they sent, and nothing is. The docs link and the
        # production-fallback line still belong, so the tail is still shared.
        return _finish(
            parts,
            result,
            curls,
            endpoint_name,
            docs_url,
            advisory,
            corrections=bool(fixes),
        )

    if not fixes and not checks:
        parts.append(_STATE_ONLY if state_notes else _NOTHING_FOUND)
    else:
        opening = _ACK
        if response_notes:
            opening += f", including the {response_notes[0]}"
        opening += (
            ", and found the following issue:" if len(fixes) == 1 and not checks
            else ", and found the following:"
        )
        if state_notes:
            # The state comes first and the corrections are framed around it:
            # if the thing they asked for is already done, the rest is for
            # their next attempt, not a list of things blocking them today.
            opening = _ACK + "."
        parts.append(opening)

    if state_notes:
        # After the acknowledgement, before any correction.
        for note in state_notes:
            parts.extend(["", note])
        if fixes or checks:
            parts.extend(
                ["", "If you are testing this API again, please note the following:"]
            )

    # What the code the partner reported actually means.
    #
    # `response_notes` fed only the opening clause -- "including the response
    # status 461 you reported" -- and the explanation behind it was computed and
    # then thrown away. That cost little while every 461 was answered from a
    # global table saying "a generic failure, try after some time"; it costs a
    # great deal now that the endpoint's own documentation is read, because on
    # the biometric eKYC call the same code means *"OTP steps skipped -- Send
    # OTP and Verify OTP must both succeed first"*, which is the most
    # actionable sentence on the whole ticket.
    meanings = _response_meanings(result)
    if meanings:
        parts.append("")
        parts.append("What the API reported:")
        for meaning in meanings:
            parts.append(f"  {meaning}")

    if fixes:
        parts.append("")
        seen_commands: set[str] = set()
        for number, issue in enumerate(fixes, start=1):
            parts.append(_render_fix(number, issue, seen_commands))

    passing = _verified_labels(result)
    # `fixes or checks` -- not `fixes` alone. A ticket where nothing is provably
    # wrong still has a body (the "could not verify" list), and suppressing this
    # line there tells a partner we could confirm nothing on a request whose
    # signature we had just recomputed and matched. That is the exact shape of
    # the Biometric eKYC reply the owner rejected.
    if passing and (fixes or checks):
        parts.extend(
            [
                "",
                f"We checked every {result.environment} credential in your request. The "
                "following are correct and need no change: " + ", ".join(passing) + ".",
            ]
        )

    # "Not in what you sent" and "we could not confirm it" need different
    # sentences. Collapsing them into one "please confirm at your end" was a
    # real defect: a partner who shared no request at all was told we could not
    # verify five things, and never actually asked to send them.
    absent = [i for i in checks if i.status is ValidationStatus.MISSING]
    unconfirmed = [i for i in checks if i.status is not ValidationStatus.MISSING]
    # A secret the partner did not paste is not asked for. "Please send them"
    # under a list naming the developer key and secret-key went to every
    # partner who kept their keys out of the mail, and each one wrote back
    # that they would not email a production secret -- rightly. What we can
    # say is that the request must carry it.
    unshown_secrets = [i for i in absent if i.field_name in _SECRET_FIELDS]
    absent = [i for i in absent if i.field_name not in _SECRET_FIELDS]

    if unshown_secrets:
        parts.extend(["", _unshown_secrets_line(unshown_secrets)])

    if absent:
        parts.extend(
            [
                "",
                (
                    "The following were not present in what you shared. Please send them so "
                    "we can validate the request:"
                ),
                "",
            ]
        )
        parts.extend(f"- {_render_ask(issue)}" for issue in absent)

    if unconfirmed:
        parts.extend(
            [
                "",
                (
                    "We could not verify the following from the details shared — "
                    "please confirm them at your end:"
                ),
                "",
            ]
        )
        parts.extend(f"- {_render_check(issue)}" for issue in unconfirmed)

    if curls and curls.corrected:
        parts.extend(["", "Corrected request:", "", curls.corrected])
        if curls.placeholders:
            unique = list(dict.fromkeys(curls.placeholders))
            parts.extend(
                [
                    "",
                    "Please substitute the following before running the command above: "
                    + ", ".join(unique)
                    + ".",
                ]
            )
        parts.extend(_signature_help(curls))
        parts.extend(probe_lines(result.probe, command_above=True))
    else:
        parts.extend(probe_lines(result.probe, command_above=False))

    if fixes:
        # With a known problem at our end, "retry" would be a promise we cannot
        # keep: the corrections are still needed, but they will not make the
        # call succeed today.
        parts.extend(
            ["", "Please make the changes above so the request is ready to go."]
            if advisory is not None
            else ["", "Please apply the changes above and retry the request."]
        )

    asks = _asks(result, fixes, checks) + list(result.asks)
    if asks:
        parts.extend(["", "To help us investigate further, please share:", ""])
        parts.extend(f"- {ask}" for ask in asks)

    if docs_url:
        label = endpoint_name or "this API"
        parts.extend(
            ["", f"The full specification for {label} is documented here: {docs_url}"]
        )
    parts.extend(_related_docs(result.issues, docs_url))

    parts.extend(["", SIGN_OFF])
    return "\n".join(parts).strip() + "\n"


#: The only sentences in the system that say the API was called, and the only
#: one that says it was not. Constants, so the fact guard can hold a rewrite to
#: them verbatim -- see `guard._probe_statements_match`. Nothing else may claim
#: a test was run; the guard rejects a rewrite that does.
PROBE_SENT = (
    "We sent the request above to the {environment} API on {date} and received the "
    "following response:"
)
#: When there is no corrected command above -- the partner's request needed
#: no correction -- the command we ran is printed with its own lead-in.
PROBE_SENT_BELOW = "We sent the request below to the {environment} API on {date}:"
PROBE_RECEIVED = "It returned the following response:"
PROBE_MEANING = "What this response means:"
NOT_EXECUTED_NOTE = (
    "We have not run this request ourselves; it is provided for you to run at your end."
)


def probe_lines(finding, *, command_above: bool) -> list[str]:
    """What the reply says about our own call. Decided upstream, never here.

    * a response we can place: the sentence, the response, and -- for a
      documented failure -- what the documentation says it means;
    * a call the gate refused: one sentence saying we did not run it, so the
      reply can never be read as a tested result;
    * a call that was made and could not be used: nothing. It is neither a
      tested result nor an untested one we should describe.
    """
    if finding is None:
        return []
    date = finding.executed_at[:10]
    if finding.shows_response:
        if command_above:
            lines = [
                "",
                PROBE_SENT.format(environment=finding.environment, date=date),
                "",
                finding.response,
            ]
        else:
            lines = [
                "",
                PROBE_SENT_BELOW.format(environment=finding.environment, date=date),
                "",
                finding.curl,
                "",
                PROBE_RECEIVED,
                "",
                finding.response,
            ]
        if finding.verdict is ProbeVerdict.DOCUMENTED_FAILURE and finding.meaning:
            lines.extend(["", f"{PROBE_MEANING} {finding.meaning}"])
        return lines
    # "Not run" describes a command, so it is said only beside one.
    if finding.verdict is ProbeVerdict.NOT_EXECUTED and command_above:
        return ["", NOT_EXECUTED_NOTE]
    return []


def _finish(
    parts, result, curls, endpoint_name, docs_url, advisory, *, corrections: bool = True
) -> str:
    """Tail shared by the advisory path and the ordinary one.

    ``corrections=False`` where the reply asks for no change at all. The
    corrected command is generated from the diagnosis, so with nothing found it
    is a normalised copy of the partner's own request -- printing it under that
    heading tells them their correct request was wrong.
    """
    if curls and curls.corrected:
        # The heading carries the claim, not the command. With findings it is a
        # correction; with none it is an echo of what they already sent, and
        # calling that "Corrected request" told a partner their correct request
        # was wrong. Printing nothing at all was the other extreme -- it left
        # the reply with no reference command in it whatsoever.
        heading = (
            "Corrected request:"
            if corrections
            else "For reference, the request as we expect it:"
        )
        parts.extend(["", heading, "", curls.corrected])
        parts.extend(_signature_help(curls))
    if corrections:
        parts.extend(
            ["", "Please make the changes above so the request is ready to go."]
        )
    if advisory is not None and advisory.has_fallback:
        parts.extend(
            ["", "If you run into any issues while testing in production, please let us know."]
        )
    if docs_url:
        label = endpoint_name or "this API"
        parts.extend(["", f"The full specification for {label} is documented here: {docs_url}"])
    parts.extend(_related_docs(result.issues, docs_url))
    parts.extend(["", SIGN_OFF])
    return "\n".join(parts).strip() + "\n"


def _verified_labels(result: DiagnosisResult) -> list[str]:
    """Credentials we checked and found correct.

    Telling a partner which values are already right is as useful as telling
    them which are wrong: without it, someone facing four corrections tends to
    regenerate all six and introduce a new error.
    """
    return [_titlecase(check.label) for check in result.checks_passing()]


def _titlecase(label: str) -> str:
    return " ".join(
        word if word.isupper() else word.capitalize() for word in label.split()
    )


#: Credentials a reply never asks a partner to email.
_SECRET_FIELDS = frozenset({"developer_key", "secret_key", "secret_key_timestamp", "auth_key"})


def _unshown_secrets_line(issues: list[Issue]) -> str:
    """One sentence for the secrets a request did not show, asking for none of them."""
    names = [_label(issue) for issue in issues]
    listed = names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]
    one = len(names) == 1
    return (
        f"The request you shared did not show the {listed}. Please make sure "
        + ("it is" if one else "each is")
        + " sent on every request — there is no need to email us "
        + ("its value." if one else "their values.")
    )


def _partition(
    result: DiagnosisResult,
) -> tuple[list[Issue], list[Issue], list[str], list[str]]:
    """Split findings into actionable fixes, things to verify, symptoms, and state.

    **State is its own bucket, checked before the NOT_APPLICABLE skip.** A code
    like `1295 "This service already exist for the user code"` is not a symptom
    of anything and not a fault to correct -- it is the answer. Folded into the
    symptom line it read as "including the response status 1295 you reported",
    which frames a working service as the problem being investigated.
    """
    fixes: list[Issue] = []
    checks: list[Issue] = []
    notes: list[str] = []
    state: list[str] = []

    for issue in result.issues:
        if issue.issue_code is IssueCode.TRANSACTION_STATE:
            if issue.explanation:
                state.append(issue.explanation.strip())
            continue
        if issue.status is ValidationStatus.NOT_APPLICABLE:
            continue
        if issue.category is IssueCategory.RESPONSE:
            notes.append(_response_note(issue))
            continue

        # A proven fault is a fix, whether or not we can state the correct
        # value. Requiring `expected_value` filed production's signature
        # findings under "we could not verify" -- we can verify it perfectly
        # well, we simply must not print a working signature into an email.
        # A partner reading "could not verify" does not go and fix their code.
        actionable = issue.status in (ValidationStatus.INVALID, ValidationStatus.MISSING) and (
            issue.expected_value is not None or issue.confidence is Confidence.CONFIRMED
        )
        if actionable and issue.confidence is not Confidence.LIKELY:
            fixes.append(issue)
        else:
            checks.append(issue)
    return fixes, checks, notes, state


def _response_meanings(result: DiagnosisResult) -> list[str]:
    """The documented meaning of each response code, once each.

    Only where the documentation actually says something: an undocumented code
    explains itself as "not documented", and printing that under a heading
    reading "What the API reported" would be noise dressed as an answer.
    """
    seen: set[str] = set()
    meanings: list[str] = []
    for issue in result.issues:
        if issue.category is not IssueCategory.RESPONSE:
            continue
        if issue.issue_code is IssueCode.TRANSACTION_STATE:
            # Already rendered, right after the greeting, by the `state`
            # partition -- and printing it again under this heading put the
            # same sentence in one reply twice.
            continue
        detail = (issue.explanation or "").strip()
        if not detail or "not documented" in detail or detail in seen:
            continue
        seen.add(detail)
        meanings.append(detail)
    return meanings


def _response_note(issue: Issue) -> str:
    detail = (issue.explanation or "").strip()
    if issue.field_name == "http_status":
        return f"HTTP {issue.provided_value} you reported"
    if issue.field_name == "data":
        # `RESPONSE.DATA_SHAPE`. Its `provided_value` describes a payload
        # ("empty", "entries: empty", "HTTP 204"), not a status code, so the
        # status wording below would splice it into a sentence reading
        # "including the response status empty you reported".
        return "response you shared"
    return f"response status {issue.provided_value} you reported" if detail else "response"


#: Placeholders a rule puts in `expected_value` to mean "we are not stating
#: this". They are not values, so rendering one after "Please use:" tells the
#: partner to send the literal text `<withheld ...>`. The rule's `solution`
#: carries the real instruction in both cases.
_SENTINELS = frozenset({WITHHELD, UNCONFIRMED_ENV})


def _render_fix(number: int, issue: Issue, seen_commands: set[str] | None = None) -> str:
    """One numbered correction.

    ``seen_commands`` suppresses a prerequisite command already printed above.
    Both `state_id` fields are supplied by the same Get States call, so without
    it the identical four-line command appeared twice in one reply -- which
    reads as two different calls to make.
    """
    lines = [f"{number}. {_label(issue)}", f"   {issue.explanation}"]
    # Blank is not a value. A rule that could not read what the partner sent
    # leaves `provided_value` empty, and printing the label anyway gave a real
    # reply the line "Provided:" with nothing after it. A rule reporting an
    # *absent* field says so in its explanation instead.
    if issue.provided_value is not None and issue.provided_value.strip():
        lines.append(f"   Provided: {issue.provided_value}")
    if issue.expected_value is not None and issue.expected_value not in _SENTINELS:
        lines.append(f"   Please use: {issue.expected_value}")
    elif issue.solution:
        # No correct value to quote -- a derived signature, or a credential we
        # hold only a fingerprint of. The rule's own solution says what to do
        # instead, and without it the entry would name a problem and no action.
        lines.append(f"   {issue.solution}")
    command = issue.prerequisite_command
    if command and (seen_commands is None or command not in seen_commands):
        if seen_commands is not None:
            seen_commands.add(command)
        lines.extend(["", command, ""])
    return "\n".join(lines) + "\n"


def _render_ask(issue: Issue) -> str:
    """A field we did not receive: name it, and say what it should be if we know.

    Where the correct value is a shared constant we may state, telling them
    saves a round trip -- asking a partner what their secret-key timestamp is,
    when the answer is a value we already know, helps nobody.
    """
    label = _label(issue)
    if issue.expected_value is not None and issue.expected_value not in _SENTINELS:
        return f"{label} — should be: {issue.expected_value}"
    return f"{label} — {(issue.explanation or '').strip()}"


def _render_check(issue: Issue) -> str:
    detail = (issue.explanation or "").strip()
    suffix = (
        f" Expected: {issue.expected_value}"
        if issue.expected_value and issue.expected_value not in _SENTINELS
        else ""
    )
    return f"{_label(issue)} — {detail}{suffix}"


def _asks(result: DiagnosisResult, fixes: list[Issue], checks: list[Issue]) -> list[str]:
    """Only ask for what we could not supply or verify ourselves."""
    covered = {issue.field_name for issue in fixes} | {issue.field_name for issue in checks}
    asks: list[str] = []
    for note in result.missing_information:
        field_name, _, _reason = note.partition(":")
        field_name = field_name.strip()
        if field_name in covered:
            continue
        asks.append(f"the {_label_for(field_name).lower()} you are using")
    return list(dict.fromkeys(asks))


def _label(issue: Issue) -> str:
    return _label_for(issue.field_name)


#: Fields whose name in the API *is* the label. Title-casing them produced
#: "Otp Ref Id" and "Latlong" -- which reads as though we do not know our own
#: field names, and is not what the partner will type into their code.
def _label_for(field_name: str) -> str:
    """A heading for a finding about this field.

    Title case only for the fields this file has a name for, or a hyphenated
    header. **Anything else is quoted verbatim**, because it is the partner's
    own identifier and we do not get to restyle it: `devicenumber` came back as
    "Devicenumber" beside `service_code` left alone, which reads as two
    different kinds of thing and misspells one of them. A field name is a
    literal, and the underscore test was only ever a proxy for that.
    """
    if field_name in _LABELS:
        return _LABELS[field_name]
    if "-" in field_name and field_name.replace("-", "_") not in _LABELS:
        return field_name.replace("-", " ").title()
    return field_name


@dataclass(frozen=True, slots=True)
class Section:
    """One call's answer inside a multi-call reply."""

    heading: str
    result: DiagnosisResult
    curls: CurlPair | None
    endpoint_name: str | None = None
    docs_url: str | None = None


#: The opening of a bulk-audit reply. It says up front that each call is
#: answered separately, because the alternative -- N sets of numbered
#: corrections under one greeting -- reads as one enormous list of things wrong
#: with one request, which is exactly the misreading this whole path exists to
#: prevent.
_MULTI_ACK = (
    "Thank you for writing in. We have reviewed the complete thread along with the "
    "request details shared. Your message describes {count} separate API calls, so we "
    "have answered each of them on its own below."
)

_RULE = "-" * 68

#: Said in a section where the request checks out and no rule explains what came
#: back. The single-call path refuses the whole thread on this shape (E3), which
#: is right when it is the whole ticket and wrong here: silently dropping one
#: call from a numbered list of ten is worse than saying plainly that we could
#: not find anything wrong with it.
_SECTION_NOTHING_FOUND = (
    "We could not identify a problem with this call from the details available."
)


#: Introduces the findings that are true of every call in the thread.
_SHARED_INTRO = (
    "The following apply to all of the calls below — they are the same in every "
    "request you shared, so they are listed once here rather than repeated under "
    "each one:"
)

#: What a section says when everything it had to report was hoisted above it.
_SECTION_ONLY_SHARED = (
    "Nothing further specific to this call — the points listed at the top apply."
)


def _issue_key(issue: Issue) -> tuple:
    """What makes two findings on two calls *the same* finding.

    Every field a partner reads. `rule_id` and `field_name` alone are not
    enough: `AUTH.INITIATOR_ID` firing on two calls with two different provided
    values is two different corrections, and hoisting them as one would state a
    value that belongs to only one of the calls.
    """
    return (
        issue.rule_id,
        issue.field_name,
        issue.provided_value,
        issue.expected_value,
        issue.explanation,
        issue.solution,
        issue.prerequisite_command,
    )


def _shared_issues(sections: list[Section]) -> list[Issue]:
    """Findings that fire identically on **every** call.

    A bulk audit pastes the same credential headers under each call, so without
    this the reply repeats an identical seven-item correction list under all ten
    of them -- which is how a reader stops reading. Nothing is dropped; it moves
    to one block above the sections.

    Requires *every* section, not most: a correction stated once at the top has
    to be true of every call underneath it, or a partner fixing call 3 applies
    something that was only ever wrong on call 1.
    """
    if len(sections) < 2:
        return []
    common = {_issue_key(i) for i in sections[0].result.issues}
    for section in sections[1:]:
        common &= {_issue_key(i) for i in section.result.issues}
    if not common:
        return []
    seen: set[tuple] = set()
    shared: list[Issue] = []
    for issue in sections[0].result.issues:
        key = _issue_key(issue)
        if key in common and key not in seen:
            seen.add(key)
            shared.append(issue)
    return shared


def _shared_verified(sections: list[Section]) -> list[str]:
    """Credentials checked and found correct on every call."""
    if len(sections) < 2:
        return []
    common = set(_verified_labels(sections[0].result))
    for section in sections[1:]:
        common &= set(_verified_labels(section.result))
    return sorted(common)


def render_sections(sections: list[Section]) -> str:
    """A reply answering several calls, one section each.

    D2. Everything below the greeting is per call: its own findings, its own
    "these are correct" line, its own asks and its own corrected command. That
    separation is the deliverable -- on the live ticket this was written for,
    one fused diagnosis reported a balance-API error against the activate
    endpoint and asked the partner to remove four fields that are correct on
    their own endpoints.

    Deliberately **not** routed through the LLM rewrite. The fact guard
    compares a candidate against one `DiagnosisResult`, and a reply spanning
    several would need it to know which section each number came from --
    without that it cannot tell a fact moved between sections from a fact left
    alone, which is the one thing it exists to catch. A template reply that is
    correct beats a rewritten one nothing can check.
    """
    parts: list[str] = [GREETING, "", _MULTI_ACK.format(count=len(sections))]

    shared = _shared_issues(sections)
    if shared:
        shared_fixes, shared_checks, _notes, _state = _partition(
            replace(sections[0].result, issues=tuple(shared))
        )
        if shared_fixes or shared_checks:
            parts.extend(["", _SHARED_INTRO])
        if shared_fixes:
            parts.append("")
            seen_commands: set[str] = set()
            for number, issue in enumerate(shared_fixes, start=1):
                parts.append(_render_fix(number, issue, seen_commands))
        parts.extend(_ask_and_verify_block(shared_checks))

    verified = _shared_verified(sections)
    if verified:
        parts.extend(
            [
                "",
                f"We checked every {sections[0].result.environment} credential in your "
                "requests. The following are correct on all of them and need no change: "
                + ", ".join(verified)
                + ".",
            ]
        )

    hoisted = {_issue_key(issue) for issue in shared}
    for number, section in enumerate(sections, start=1):
        parts.extend(["", _RULE, "", f"{number}. {section.heading}"])
        parts.extend(_section_body(section, hoisted))
    parts.extend(["", _RULE, "", SIGN_OFF])
    return "\n".join(parts).strip() + "\n"


def _ask_and_verify_block(checks: list[Issue]) -> list[str]:
    """The "not present" and "could not verify" lists, shared by both callers."""
    parts: list[str] = []
    absent = [i for i in checks if i.status is ValidationStatus.MISSING]
    unconfirmed = [i for i in checks if i.status is not ValidationStatus.MISSING]
    unshown_secrets = [i for i in absent if i.field_name in _SECRET_FIELDS]
    absent = [i for i in absent if i.field_name not in _SECRET_FIELDS]
    if unshown_secrets:
        parts.extend(["", _unshown_secrets_line(unshown_secrets)])
    if absent:
        parts.extend(["", "Not present in what you shared — please send them:", ""])
        parts.extend(f"- {_render_ask(issue)}" for issue in absent)
    if unconfirmed:
        parts.extend(["", "We could not verify the following:", ""])
        parts.extend(f"- {_render_check(issue)}" for issue in unconfirmed)
    return parts


def _section_body(section: Section, hoisted: set[tuple] = frozenset()) -> list[str]:
    """One call's findings, in the same order the single-call reply uses.

    `hoisted` names the findings already stated once above every section. They
    are removed here rather than never computed, so each call's diagnosis stays
    a complete, independently auditable record -- only the *rendering* is
    deduplicated.
    """
    result = replace(
        section.result,
        issues=tuple(i for i in section.result.issues if _issue_key(i) not in hoisted),
    )
    fixes, checks, _response_notes, state_notes = _partition(result)
    # Coverage for `_asks` is computed from the **unfiltered** diagnosis, and
    # that is the point of doing it separately. `_asks` suppresses a question
    # about a field some finding already speaks for -- so with the hoisted
    # findings removed, every section asked again for the auth key, secret key
    # and timestamp that the block above it had just supplied the values for.
    # The findings moved; what the reply knows about them did not.
    all_fixes, all_checks, _n, _s = _partition(section.result)
    parts: list[str] = []

    for note in state_notes:
        parts.extend(["", note])

    meanings = _response_meanings(result)
    if meanings:
        parts.extend(["", "What the API reported:"])
        parts.extend(f"  {meaning}" for meaning in meanings)

    if fixes:
        parts.append("")
        seen_commands: set[str] = set()
        for number, issue in enumerate(fixes, start=1):
            parts.append(_render_fix(number, issue, seen_commands))

    parts.extend(_ask_and_verify_block(checks))

    if section.curls and section.curls.corrected:
        parts.extend(["", "Corrected request:", "", section.curls.corrected])
        if section.curls.placeholders:
            unique = list(dict.fromkeys(section.curls.placeholders))
            parts.extend(
                [
                    "",
                    "Please substitute the following before running the command above: "
                    + ", ".join(unique)
                    + ".",
                ]
            )
        parts.extend(_signature_help(section.curls))

    asks = _asks(section.result, all_fixes, all_checks) + list(result.asks)
    if asks:
        parts.extend(["", "For this call, please also share:", ""])
        parts.extend(f"- {ask}" for ask in asks)

    if section.docs_url:
        label = section.endpoint_name or "this API"
        parts.extend(["", f"{label} is documented here: {section.docs_url}"])
    parts.extend(_related_docs(result.issues, section.docs_url))

    if not any(part.strip() for part in parts):
        parts.extend(["", _SECTION_ONLY_SHARED if hoisted else _SECTION_NOTHING_FOUND])
    return parts


def _related_docs(issues, endpoint_docs_url: str | None) -> list[str]:
    """The pages explaining this reply's findings, each once, after the endpoint's.

    Owner request 2026-10-07: link the exact page for the partner's issue. Each
    finding carries its page from `aggregation._attach_docs`; four credential
    findings share the authentication page, so it is listed once.
    """
    seen = {endpoint_docs_url} if endpoint_docs_url else set()
    lines: list[str] = []
    for issue in issues:
        if issue.docs_url and issue.docs_url not in seen:
            seen.add(issue.docs_url)
            lines.append(f"- {issue.docs_title or 'Documentation'}: {issue.docs_url}")
    return ["", "Also relevant to the points above:", *lines] if lines else []
