"""A request described by its parts' names, with every value withheld.

The live ticket (GSTIN Verification, thread ``1a07bbc4345e8b23``) listed

    - Method: POST
    - Request Content-Type: application/json
    - Body fields: initiator_id, gstin, business_name, source, client_ref_id
    - Authentication headers: developer_key, secret-key, secret-key-timestamp

and said no key was included. The replies told the partner the Content-Type
"was not present", the body "was not visible", and asked them to *send* their
developer key, secret-key and timestamp. They wrote back twice. This file pins
the three misreads shut.
"""

from __future__ import annotations

from dataclasses import replace

import pytest

from app.diagnosis.engine import diagnose
from app.diagnosis.registry import production_registry
from app.domain.enums import Confidence, ValidationStatus
from app.domain.models import Message, NormalizedResponse
from app.drafting.drafter import build_draft
from app.evidence.normalizer import _declared, normalize_messages
from app.evidence.request_statement import declared_request
from tests.conftest import (
    PROD_URL,
    make_prod_context,
    make_prod_request,
    prod_body,
    prod_headers,
    prod_secret_key,
)

DESCRIBED = """Hello EKO Support,

Latest diagnostic:

- Method: POST
- Endpoint: https://api.eko.in:25002/ekoicici/v3/tools/kyc/pan-advanced
- Request Content-Type: application/json
- Body fields: initiator_id, pan, name, client_ref_id
- Authentication headers: developer_key, secret-key, secret-key-timestamp
- Response: HTTP 204
- Response headers: Server: Eko; Date: Mon, 07 Sep 2026 11:55:37 GMT

No API keys or generated signature are included in this message.
"""


# ------------------------------------------------------------------ the parser
def test_the_described_lines_are_read():
    declared = declared_request(DESCRIBED)
    assert declared.body == ("initiator_id", "pan", "name", "client_ref_id")
    assert declared.headers == ("developer_key", "secret-key", "secret-key-timestamp")


def test_response_headers_are_not_the_request():
    assert declared_request("Response headers: Server, Date").headers == ()


@pytest.mark.parametrize(
    "line",
    [
        'Body: {"initiator_id": "9999999999", "pan": "ABCDE1234F"}',
        "Headers: we are sending all of them as documented",
        "Body fields: none",
        "we tried without the headers: developer_key, secret-key",
        # A format, not a field list.
        "Body: JSON",
        "Body: raw",
        "Request body: form-data",
        "Body: x-www-form-urlencoded",
        "Headers: default",
    ],
)
def test_a_line_that_is_not_a_list_of_names_declares_nothing(line: str):
    assert not declared_request(line)


def test_bullets_and_bold_labels_are_tolerated():
    declared = declared_request("* **Body fields:** initiator_id, pan and name")
    assert declared.body == ("initiator_id", "pan", "name")


# ------------------------------------------------------------------ extraction
def _message(body: str, *, outbound: bool = False) -> Message:
    return Message(message_id="m1", body=body, sender="support@partner.example",
                   outbound=outbound)


def test_the_normaliser_carries_the_names_and_the_content_type(registry):
    request, _response = normalize_messages([_message(DESCRIBED)], registry.endpoints())
    assert request.header("content-type") == "application/json"
    assert request.declares_body_field("pan")
    assert request.declares_header("secret_key_timestamp")
    # Names only: nothing declared becomes a value.
    assert request.body == ()
    assert request.header("developer_key") is None


def test_our_own_reply_declares_nothing(registry):
    request, _ = normalize_messages(
        [_message("Body fields: initiator_id, pan, name", outbound=True)],
        registry.endpoints(),
    )
    assert request.declared_body == ()


def test_a_quoted_list_declares_nothing(registry):
    body = (
        "Please check.\n\n"
        "On Tue, 8 Sep 2026 at 10:49, EPS Support <eps.support@eko.co.in> wrote:\n"
        "> Body fields: initiator_id, pan, name\n"
    )
    request, _ = normalize_messages([_message(body)], registry.endpoints())
    assert request.declared_body == ()


# ----------------------------------------------------------------------- rules
def _described_request(**declared):
    base = make_prod_request(headers={}, body={}, raw_body=None)
    return replace(
        base,
        declared_headers=declared.get(
            "headers", ("developer_key", "secret-key", "secret-key-timestamp", "content-type")
        ),
        declared_body=declared.get("body", ("initiator_id", "pan", "name")),
    )


def _run(registry, prod_profile, prod_partner, request):
    context = make_prod_context(
        registry, prod_profile, prod_partner, request=request,
        response=NormalizedResponse.build(http_status=204),
    )
    return context, diagnose(context, production_registry())


def _by_field(result):
    return {issue.field_name: issue for issue in result.issues}


def test_declared_credentials_are_unverified_not_missing(registry, prod_profile, prod_partner):
    _context, result = _run(registry, prod_profile, prod_partner, _described_request())
    issues = _by_field(result)
    for field in ("developer_key", "initiator_id", "secret_key", "secret_key_timestamp"):
        assert issues[field].status is ValidationStatus.UNCONFIRMED, field
        assert "not present" not in issues[field].explanation
    # A secret the partner kept back is never asked for.
    assert "do not send it" in issues["developer_key"].solution
    checks = {c.field_name: c.status for c in result.checks}
    assert checks["developer_key"] is ValidationStatus.UNCONFIRMED


def test_a_declared_body_is_held_against_the_documentation(
    registry, prod_profile, prod_partner
):
    _c, complete = _run(registry, prod_profile, prod_partner, _described_request())
    assert "request_body" not in _by_field(complete)
    assert "pan" not in _by_field(complete)

    _c, short = _run(
        registry, prod_profile, prod_partner, _described_request(body=("initiator_id", "pan"))
    )
    missing = _by_field(short)["name"]
    assert missing.status is ValidationStatus.MISSING
    assert missing.confidence is Confidence.LIKELY


def test_a_declared_content_type_is_not_called_absent(registry, prod_profile, prod_partner):
    _c, result = _run(registry, prod_profile, prod_partner, _described_request())
    issue = _by_field(result)["content-type"]
    assert issue.status is ValidationStatus.UNCONFIRMED
    assert "not present" not in issue.explanation


def test_nothing_declared_still_reports_absence(registry, prod_profile, prod_partner):
    """The control: the old answer is still right when nothing was described."""
    _c, result = _run(
        registry, prod_profile, prod_partner, _described_request(headers=(), body=())
    )
    issues = _by_field(result)
    assert issues["developer_key"].status is ValidationStatus.MISSING
    assert issues["request_body"].status is ValidationStatus.MISSING


def test_the_draft_asks_for_no_secret_and_claims_nothing_absent(
    registry, prod_profile, prod_partner
):
    context, result = _run(registry, prod_profile, prod_partner, _described_request())
    draft = build_draft(context, result, subject="GST 204")
    body = draft.body
    assert draft.refused_reason is None
    assert "we could not check it" in body
    assert "was not present" not in body
    assert "was not visible" not in body
    assert "Please send them" not in body


# ------------------------------------------------- what a list may not overrule
def test_a_response_content_type_is_not_the_request(registry):
    body = (
        "curl -X POST 'https://api.eko.in:25002/ekoicici/v3/tools/kyc/pan-advanced' "
        "-d '{\"initiator_id\": \"9999999999\"}'\n\n"
        "Response:\nHTTP/1.1 403 Forbidden\nContent-Type: text/html\n"
    )
    request, _ = normalize_messages([_message(body)], registry.endpoints())
    assert request.header("content-type") is None


def test_a_pasted_curl_is_not_overruled_by_a_list(registry):
    """The cURL shows only secret-key. That developer_key is absent is the fault."""
    listed = _message("Headers: developer_key, secret-key, secret-key-timestamp")
    pasted = Message(
        message_id="m2",
        sender="support@partner.example",
        body=(
            f"curl -X POST '{PROD_URL}' -H 'secret-key: abc' "
            "-d '{\"initiator_id\": \"9999999999\"}'"
        ),
    )
    request, _ = normalize_messages([listed, pasted], registry.endpoints())
    assert request.declared_headers == ()
    assert not request.declares_header("developer_key")


def test_a_list_is_not_read_beside_a_second_call():
    """Which of two calls a list of names describes is not something we can tell."""
    assert _declared([_message("Body fields: initiator_id, pan")], [], 2) == (
        declared_request("")
    )
    assert _declared([_message("Body fields: initiator_id, pan")], [], 1).body == (
        "initiator_id",
        "pan",
    )


def test_a_visible_body_is_judged_on_its_own(registry, prod_profile, prod_partner):
    """A list in another message never excuses a field the visible body lacks."""
    without_pan = {k: v for k, v in prod_body().items() if k != "pan"}
    request = replace(
        make_prod_request(body=without_pan),
        declared_body=("initiator_id", "pan", "name"),
    )
    _c, result = _run(registry, prod_profile, prod_partner, request)
    missing = _by_field(result)["pan"]
    assert missing.status is ValidationStatus.MISSING
    assert missing.confidence is Confidence.CONFIRMED


def test_declared_body_names_ignore_case(registry, prod_profile, prod_partner):
    _c, result = _run(
        registry, prod_profile, prod_partner,
        _described_request(body=("Initiator_ID", "PAN", "Name")),
    )
    assert "pan" not in _by_field(result)
    assert "name" not in _by_field(result)


def test_a_shown_secret_key_with_a_listed_timestamp_asks_nothing(
    registry, prod_profile, prod_partner
):
    headers = prod_headers()
    del headers["secret-key-timestamp"]
    headers["secret-key"] = prod_secret_key()
    request = replace(
        make_prod_request(headers=headers),
        declared_headers=("secret-key-timestamp",),
    )
    _c, result = _run(registry, prod_profile, prod_partner, request)
    issue = _by_field(result)["secret_key"]
    assert issue.status is ValidationStatus.UNCONFIRMED
    assert "Please share" not in issue.solution


def test_a_curl_content_type_is_one_header_not_two(registry):
    """The prose scan also reads a cURL's own `--header 'Content-Type: …'` line."""
    body = (
        f"curl --location --request POST '{PROD_URL}' "
        "--header 'Content-Type: application/json' "
        "--data '{\"initiator_id\": \"9999999999\"}'"
    )
    request, _ = normalize_messages([_message(body)], registry.endpoints())
    content_types = [n for n, _v in request.headers if n.lower() == "content-type"]
    assert content_types == ["Content-Type"]


def test_the_latest_spelling_of_a_header_wins(registry):
    """A key fixed in a later message is judged, not the one it replaced."""
    first = _message(f"curl -X POST '{PROD_URL}' -H 'Developer-Key: oldkey'")
    second = Message(
        message_id="m2",
        sender="support@partner.example",
        body=f"We corrected it:\ncurl -X POST '{PROD_URL}' -H 'developer_key: newkey'",
    )
    request, _ = normalize_messages([first, second], registry.endpoints())
    assert request.header("developer_key") == "newkey"
    assert len([n for n, _v in request.headers if "developer" in n.lower()]) == 1
