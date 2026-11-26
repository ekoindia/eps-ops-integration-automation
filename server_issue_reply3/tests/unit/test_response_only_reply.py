"""A mail pasting only the API's response.

One reply listed all six credentials and the body as numbered items "not
present in the request you shared" -- about a request nobody had pasted --
and buried the answer the partner asked for as item 1 of 8. Four of those
items said "Please share the secret key you are sending", asking for a
secret by email.
"""

from __future__ import annotations

from pathlib import Path

from app.apidocs.registry import EndpointRegistry
from app.diagnosis.context import build_context
from app.diagnosis.engine import diagnose
from app.domain.models import Message
from app.drafting.drafter import build_draft
from app.evidence.normalizer import normalize_messages

THREAD = (
    "Hi team, we are integrating in your UAT environment. activate-aeps-fingpay "
    "keeps failing with this response:\n\n"
    '{"status": 461, "response_status_id": -1, "message": "Please correct modelname '
    'and retry", "invalid_params": {"modelname": "Please correct modelname and retry"}}\n'
)


def _run(profile):
    registry = EndpointRegistry.load(Path("knowledge/eps_bundle.json"))
    request, response = normalize_messages(
        [Message(message_id="m1", body=THREAD, subject="UAT Blocked: activate-aeps-fingpay")],
        registry.endpoints(),
    )
    context = build_context(request=request, profile=profile, registry=registry, response=response)
    return context, diagnose(context)


def test_premise_no_request_was_shared(profile):
    context, _result = _run(profile)
    assert context.no_request_was_shared


def test_no_credential_or_method_is_called_missing(profile):
    _context, result = _run(profile)
    missing = [
        i.rule_id
        for i in result.issues
        if i.rule_id.startswith(("AUTH.", "METHOD.")) and i.status == "MISSING"
    ]
    assert missing == []


def test_the_reply_never_asks_for_a_secret(profile):
    context, result = _run(profile)
    body = build_draft(context, result, subject="UAT Blocked").body.lower()
    for secret in ("secret key you are sending", "developer key you are sending"):
        assert secret not in body


def test_a_missing_secret_is_never_asked_for_by_email(registry, profile):
    """The general case, with a request shown: the finding stays, the ask goes."""
    from tests.conftest import good_headers, make_context, make_request

    headers = good_headers()
    headers.pop("developer_key", None)
    context = make_context(registry, profile, make_request(headers=headers))
    for issue in diagnose(context).by_rule("AUTH.DEVELOPER_KEY"):
        assert "share the developer key" not in issue.solution.lower()
