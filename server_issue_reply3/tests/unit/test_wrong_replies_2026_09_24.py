"""The wrong replies of 2026-09-10..24, each reproduced and pinned.

Every automatic reply the rack sent between arming (2026-09-10) and this date was
read against the partner's own thread: 29 replies on 21 threads, and 20 of those
threads received at least one that was wrong or useless. Eleven partners wrote
back to say so. Each test here is one of those failures, rebuilt from the shape
of the real mail with made-up values -- no partner's key, number or name.

They fall into two halves:

* **the gate** -- replies that should never have been sent unattended: the
  fault was ours, the endpoint could not be placed, there was nothing to
  correct, the partner had asked a question, or we had said it already;
* **the text** -- replies that said something false: a placeholder read as a
  value, a word of an error message read as a credential, a label read as a
  header, a corrected command with no path or with a used signature in it.
"""

from __future__ import annotations

from dataclasses import replace

import pytest

from app.apidocs.registry import EndpointRegistry
from app.curlgen.builder import SIGN_HERE, STAMP_HERE, build_pair
from app.diagnosis.engine import diagnose
from app.domain.enums import Confidence
from app.domain.models import Message, NormalizedResponse
from app.drafting.drafter import build_draft, never_disclose
from app.drafting.outbound import validate
from app.emailing.filesystem import FilesystemProvider
from app.evidence.extractor import extract_from_thread
from app.evidence.normalizer import is_placeholder, normalize_messages
from app.llm.base import NullLLMProvider
from app.pipeline import our_end
from app.pipeline.orchestrator import Orchestrator
from app.pipeline.recipient import RecipientDecision, RecipientOutcome
from app.pipeline.sendgate import SendDecision, should_send
from app.storage.state import StateStore
from tests.conftest import make_context, make_request
from tests.unit.probe_support import STAGING_CREDS, staging_profile

BUNDLE = EndpointRegistry.load("knowledge/eps_bundle.json")


def _resolved() -> RecipientDecision:
    return RecipientDecision(
        RecipientOutcome.RESOLVED,
        address="dev@partner.example.com",
        in_reply_to="<p-1@partner.example.com>",
        thread_id="T1",
        source_message_id="m1",
    )


def _gate(context, result, **facts):
    draft = build_draft(context, result, subject="failing")
    return should_send(
        context=context,
        result=result,
        draft=draft,
        recipient=_resolved(),
        validation=validate(draft.body, never_disclose=never_disclose(context)),
        **facts,
    )


# ===========================================================================
# the gate
# ===========================================================================
class TestTheGate:
    def test_a_reply_with_nothing_to_correct_is_not_sent(self, registry, profile):
        """Payout, operator params, prod credentials: only "not shown" and
        "could not verify" lines. Nothing a partner can act on."""
        context = make_context(registry, profile)
        decision = _gate(context, diagnose(context))
        assert decision.decision is SendDecision.SEND_BLOCKED_NOTHING_TO_CORRECT

    def test_a_proven_fault_is_still_sent(self, registry, profile):
        context = make_context(registry, profile, request=make_request(method="GET"))
        assert _gate(context, diagnose(context)).allowed

    def test_a_path_no_endpoint_matches_is_not_sent(self, profile):
        """`/v2/billpayments/operators/5325`, `/user/payment/fund-transfer`."""
        context = make_context(
            BUNDLE,
            profile,
            request=make_request(
                url="https://staging.eko.in:443/ekoapi/v3/no/such/endpoint", method="GET"
            ),
        )
        assert context.endpoint is None
        decision = _gate(context, diagnose(context))
        assert decision.decision is SendDecision.SEND_BLOCKED_ENDPOINT_UNPLACED

    def test_a_reply_we_already_sent_is_not_sent_again(self, registry, profile):
        """The SSL-certificate thread got one reply twice, two hours apart."""
        context = make_context(registry, profile, request=make_request(method="GET"))
        result = diagnose(context)
        body = build_draft(context, result, subject="failing").body
        quoted = "Dear Partner,\n" + body.replace("\n", " \n") + "\n\nOn Tue, Partner wrote:\n> hi"
        decision = _gate(context, result, prior_replies=(quoted,))
        assert decision.decision is SendDecision.SEND_BLOCKED_REPEAT_REPLY

    def test_a_different_earlier_reply_does_not_block(self, registry, profile):
        context = make_context(registry, profile, request=make_request(method="GET"))
        decision = _gate(
            context, diagnose(context), prior_replies=("Please send us the request.",)
        )
        assert decision.allowed

    def test_the_same_diagnosis_on_a_second_thread_is_not_sent(self, registry, profile):
        """One partner mailed the same ticket twice; both got the same reply."""
        context = make_context(registry, profile, request=make_request(method="GET"))
        decision = _gate(context, diagnose(context), sent_on_thread="T0")
        assert decision.decision is SendDecision.SEND_BLOCKED_REPEAT_REPLY

    def test_a_follow_up_with_nothing_new_is_not_sent(self, registry, profile):
        context = make_context(registry, profile, request=make_request(method="GET"))
        decision = _gate(context, diagnose(context), no_new_evidence=True)
        assert decision.decision is SendDecision.SEND_BLOCKED_NO_NEW_EVIDENCE

    def test_a_type_difference_alone_does_not_carry_a_reply(self, registry, profile):
        """AePS cash withdrawal: "user_code is documented as string" stood in for
        an answer to the question the partner had asked."""
        from app.pipeline.sendgate import _is_a_correction

        context = make_context(registry, profile, request=make_request(method="GET"))
        method = diagnose(context).by_rule("METHOD.MATCH")[0]
        assert _is_a_correction(method, context)
        assert not _is_a_correction(replace(method, rule_id="PAYLOAD.TYPE"), context)


# ===========================================================================
# the fault is ours
# ===========================================================================
class TestOurEnd:
    @pytest.mark.parametrize(
        "response,production,reason",
        [
            (NormalizedResponse.build(http_status=500), True, "HTTP 500"),
            (NormalizedResponse.build(http_status=502), False, "HTTP 502"),
            (NormalizedResponse.build(http_status=204), True, "204"),
            (NormalizedResponse.build(http_status=401), True, "401"),
            (NormalizedResponse.build(body={"status": 1320}), True, "not activated"),
            (
                NormalizedResponse.build(
                    body={"message": "Service not activated for the user", "status": 9}
                ),
                True,
                "not activated",
            ),
            (
                NormalizedResponse.build(
                    body={
                        "status": 97,
                        "invalid_params": {"initiator_id": "Please provide the value {2} {3}"},
                    }
                ),
                False,
                "unrendered",
            ),
            (
                NormalizedResponse.build(
                    body={"status": 1468, "data": {"reason": "HGPay/Biller server is down!!!"}}
                ),
                True,
                "down",
            ),
            (NormalizedResponse.build(raw_body="No Mapping Rule matched"), True, "route"),
        ],
    )
    def test_the_signals(self, response, production, reason):
        assert reason in our_end.signal(response, "", production=production)

    def test_a_staging_401_is_the_partner_s(self):
        """Staging answers a missing developer_key with 401 -- that one is theirs."""
        response = NormalizedResponse.build(http_status=401)
        assert our_end.signal(response, "", production=False) == ""

    def test_a_staging_204_is_left_to_the_rules(self):
        response = NormalizedResponse.build(http_status=204)
        assert our_end.signal(response, "", production=False) == ""

    def test_an_expired_certificate_in_the_mail(self):
        text = "TLS verification is failing: CERT_HAS_EXPIRED on staging.eko.in:25004"
        assert "certificate" in our_end.signal(None, text, production=False)

    def test_an_ordinary_failure_is_not_ours(self):
        response = NormalizedResponse.build(
            body={"status": 463, "message": "Invalid user code"}
        )
        assert our_end.signal(response, "please help", production=True) == ""


# ===========================================================================
# the pipeline
# ===========================================================================
def _orchestrator(tmp_path, *threads: tuple[str, str]) -> Orchestrator:
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    for name, text in threads:
        (inbox / f"{name}.txt").write_text(text, encoding="utf-8")
    return Orchestrator(
        provider=FilesystemProvider(inbox, sent=tmp_path / "sent"),
        registry=BUNDLE,
        profile=staging_profile(),
        llm=NullLLMProvider(),
        send_replies=True,
        state=StateStore(tmp_path / "state.sqlite3"),
    )


_STAGING_CURL = f"""curl --location --request GET 'https://staging.eko.in/ekoapi/v3/customer/payment/bbps/operators?initiator_id=9999999999' \\
--header 'developer_key: {STAGING_CREDS["developer_key"]}' \\
--header 'secret-key: {STAGING_CREDS["secret_key"]}' \\
--header 'secret-key-timestamp: {STAGING_CREDS["secret_key_timestamp"]}'"""


def test_an_http_500_is_refused_as_ours(tmp_path):
    thread = f"""From: partner@example.com
Message-ID: <p-500@partner.example.com>
Subject: operator params failing

{_STAGING_CURL}

Response: HTTP 500 Internal Server Error
"""
    outcome = _orchestrator(tmp_path, ("T1", thread)).process("T1")
    assert outcome.outcome == "refused_our_end"
    assert not (tmp_path / "sent").exists() or not list((tmp_path / "sent").iterdir())


def test_a_please_update_after_our_reply_is_left_to_a_person(tmp_path):
    """Our reply, then "PLEASE PROVIDE ME THE USER CODE?" -- no request in it."""
    thread = f"""From: partner@example.com
Message-ID: <p-1@partner.example.com>
Subject: recharge operators for activate-aeps-fingpay

{_STAGING_CURL}

-----
[support]
From: eps.support@eko.co.in
Message-ID: <us-1@eko.co.in>

Dear Partner, please use GET.

-----
From: partner@example.com
Message-ID: <p-2@partner.example.com>

PLEASE PROVIDE ME THE USER CODE?
"""
    orchestrator = _orchestrator(tmp_path, ("T1", thread))
    assert orchestrator._no_new_evidence(orchestrator.provider.get_thread("T1"))


def test_a_new_request_after_our_reply_is_new_evidence(tmp_path):
    thread = f"""From: partner@example.com
Message-ID: <p-1@partner.example.com>
Subject: failing

hello

-----
[support]
From: eps.support@eko.co.in
Message-ID: <us-1@eko.co.in>

Please send the request.

-----
From: partner@example.com
Message-ID: <p-2@partner.example.com>

{_STAGING_CURL}
"""
    orchestrator = _orchestrator(tmp_path, ("T1", thread))
    assert not orchestrator._no_new_evidence(orchestrator.provider.get_thread("T1"))


def test_a_credentials_mail_that_opens_the_thread_is_not_a_reply(tmp_path):
    """The thread opened with *our* credentials mail; the partner's first
    question is not a follow-up to a reply."""
    thread = """[support]
From: eps.support@eko.co.in
Message-ID: <us-0@eko.co.in>
Subject: Production Credentials

Here are your credentials.

-----
From: partner@example.com
Message-ID: <p-1@partner.example.com>

Which URL do we use?
"""
    orchestrator = _orchestrator(tmp_path, ("T1", thread))
    assert not orchestrator._no_new_evidence(orchestrator.provider.get_thread("T1"))


# ===========================================================================
# the text: placeholders, labels, error words
# ===========================================================================
@pytest.mark.parametrize(
    "value",
    [
        "[production initiator ID configured]",
        "[production",
        "[GENERATED_HMAC_SHA256_SIGNATURE]",
        "<masked>",
        "<epoch",
        "<epoch ms>",
        "<test reg no>",
        "{CUSTOMER_MOBILE}",
        "<VALID_MANTRA_L1_PIDDATA>",
    ],
)
def test_a_placeholder_is_recognised(value):
    assert is_placeholder(value)


@pytest.mark.parametrize(
    "value",
    [
        "9999999999",
        "MANTRA",
        "IDFB",
        '<?xml version="1.0"?><PidData>',
        '<PidOptions ver="1.0"/>',
        "1234567890abcdef1234567890abcdef",
        "[{\"a\": 1}]",
        12,
    ],
)
def test_a_value_is_not_a_placeholder(value):
    assert not is_placeholder(value)


def _normalise(body: str):
    return normalize_messages([Message(message_id="m", body=body)], BUNDLE.endpoints())


def test_a_bracketed_placeholder_is_declared_not_valued():
    """Vehicle RC: "Provided: [production" went to the partner."""
    request, _ = _normalise(
        "Method: POST\n"
        "URL: https://api.eko.in:25002/ekoicici/v3/tools/kyc/vehicle-rc\n"
        "initiator_id: [production initiator ID configured]\n"
    )
    assert request.body_field("initiator_id") is None
    assert request.declares_body_field("initiator_id")


def test_a_masked_header_is_declared_not_valued():
    """Unimisk: `secret-key: <masked>` was called "not a base64 value"."""
    request, _ = _normalise(
        "POST https://api.eko.in/ekoicici/v3/tools/kyc/vehicle-rc\n"
        "secret-key: <masked>\n"
        "secret-key-timestamp: <epoch ms>\n"
    )
    assert request.header("secret-key") is None
    assert request.declares_header("secret-key")


def test_labels_are_not_headers():
    """`--header 'Body: {...}'` went out inside a corrected command."""
    request, _ = _normalise(
        "Request (secret-key masked):\n"
        "POST https://api.eko.in/ekoicici/v3/tools/kyc/vehicle-rc\n"
        "Headers: developer_key: fedcba0987654321fedcba0987654321, Content-Type: application/json\n"
        'Body: {"initiator_id":"9000000000"}\n'
        "Response: HTTP/1.1 204 No Content\n"
    )
    names = {name.lower() for name, _ in request.headers}
    assert not names & {"headers", "body", "response"}


def test_a_word_of_an_error_message_is_not_a_credential():
    """Juvido: "Provided: Merchant" -- from `initiator_id - Merchant does not exist`."""
    for body in (
        "Invalid Parameter: initiator_id - Merchant does not exist in system.",
        "initiator_id: Merchant does not exist in system.",
    ):
        fields = {c.field_name: c.value for c in extract_from_thread([Message(message_id="m", body=body)])}
        assert "body:initiator_id" not in fields


def test_a_real_value_followed_by_words_is_kept():
    body = "Developer Key: 1234567890abcdef1234567890abcdef is being used"
    fields = {c.field_name: c.value for c in extract_from_thread([Message(message_id="m", body=body)])}
    assert fields["header:developer_key"] == "1234567890abcdef1234567890abcdef"


def test_a_wrapped_url_is_joined():
    """AePS cash withdrawal: the customer id wrapped onto its own line."""
    body = (
        "API Endpoint:\n"
        "https://api.eko.in:25002/ekoicici/v3/customer/collection/aeps-fingpay/cash-withdrawl/\n"
        "9000000001\n\nWhile processing a withdrawal"
    )
    urls = [c.value for c in extract_from_thread([Message(message_id="m", body=body)]) if c.field_name == "url"]
    assert urls and all(u.endswith("/cash-withdrawl/9000000001") for u in urls)


def test_a_url_above_a_sign_off_is_not_joined():
    body = "see https://api.eko.in:25002/ekoicici/v3/tools/\nThanks"
    urls = [c.value for c in extract_from_thread([Message(message_id="m", body=body)]) if c.field_name == "url"]
    assert urls == ["https://api.eko.in:25002/ekoicici/v3/tools/"]


def test_a_logged_request_envelope_is_read():
    """PAN Fetch: the three auth headers sat in `request.headers`, and the reply
    said the secret-key "was not present"."""
    body = """{
  "request": {
    "url": "https://api.eko.in/ekoicici/v3/tools/kyc/fetch-pan",
    "payload": {"initiator_id": "9000000000", "pan_number": "ABCDE1234F"},
    "headers": {"developer_key": "aaaabbbbccccddddeeeeffff00001111",
                "secret-key": "c2lnbmF0dXJlLXZhbHVlLWZvci10ZXN0cy1vbmx5",
                "secret-key-timestamp": "1789974918059"}
  },
  "http_code": 204
}"""
    request, response = _normalise(body)
    assert request.header("secret-key")
    assert request.header("secret-key-timestamp") == "1789974918059"
    assert request.body_field("pan_number") == "ABCDE1234F"
    assert response is not None and response.http_status == 204


# ===========================================================================
# the text: the diagnosis
# ===========================================================================
def test_a_missing_staging_port_is_not_a_fault(profile):
    context = make_context(
        BUNDLE,
        profile,
        request=make_request(url="https://staging.eko.in/ekoapi/v3/tools/kyc/pan-advanced"),
    )
    assert not diagnose(context).has_rule("URL.PORT")


def test_a_partner_s_own_path_placeholder_is_not_a_fault(profile):
    """DGLYF: `{CUSTOMER_MOBILE}` where the docs say `{customer_id}`."""
    request = make_request(
        url="https://staging.eko.in/ekoapi/v3/customer/payment/dmt-fino/sender/{CUSTOMER_MOBILE}/otp",
        method="PUT",
    )
    context = make_context(BUNDLE, profile, request=request)
    assert context.endpoint is not None
    assert not diagnose(context).has_rule("PAYLOAD.REQUIRED_PATH_PARAM")


def test_the_documented_placeholder_is_still_a_fault(profile):
    request = make_request(
        url="https://staging.eko.in/ekoapi/v3/customer/payment/dmt-fino/sender/{customer_id}/otp",
        method="PUT",
    )
    context = make_context(BUNDLE, profile, request=request)
    assert diagnose(context).has_rule("PAYLOAD.REQUIRED_PATH_PARAM")


def test_a_successful_call_cannot_have_had_a_literal_placeholder(profile):
    """ezpay: `{customer_mobile}` beside a `status: 0` response."""
    request = make_request(
        url="https://staging.eko.in/ekoapi/v3/customer/payment/dmt-fino/sender/{customer_id}/otp",
        method="PUT",
    )
    context = make_context(
        BUNDLE, profile, request=request, response=NormalizedResponse.build(body={"status": 0})
    )
    assert not diagnose(context).has_rule("PAYLOAD.REQUIRED_PATH_PARAM")


def test_a_field_pasted_with_a_placeholder_value_is_present(profile):
    """`"piddata": "<VALID_MANTRA_L1_PIDDATA>"` was reported missing."""
    request = replace(
        make_request(
            url="https://staging.eko.in/ekoapi/v3/customer/payment/dmt-fino/sender/9000000000/otp",
            method="PUT",
            body={"initiator_id": "9999999999", "client_ref_id": "r1", "aadhar": "999999999999"},
        ),
        withheld_body=("piddata",),
    )
    context = make_context(BUNDLE, profile, request=request)
    fields = {i.field_name for i in diagnose(context).by_rule("PAYLOAD.REQUIRED_FIELD")}
    assert "piddata" not in fields


def test_a_body_without_headers_is_an_excerpt(profile):
    request = make_request(
        url="https://staging.eko.in/ekoapi/v3/customer/payment/dmt-fino/sender/9000000000/otp",
        method="PUT",
        headers={},
        body={"initiator_id": "9999999999"},
    )
    context = make_context(BUNDLE, profile, request=request)
    missing = diagnose(context).by_rule("PAYLOAD.REQUIRED_FIELD")
    assert missing and all(i.confidence is Confidence.LIKELY for i in missing)


# ===========================================================================
# the text: the corrected command and the wording
# ===========================================================================
def test_a_corrected_command_without_an_endpoint_path_is_not_offered(profile):
    """Four replies carried `curl 'https://api.eko.in:25002/ekoicici'`."""
    context = make_context(
        BUNDLE,
        profile,
        request=make_request(url="https://staging.eko.in:443/ekoapi/v3", method="GET"),
    )
    assert build_pair(context, diagnose(context)).corrected is None


def test_a_production_signature_is_never_reprinted(registry, prod_profile, prod_partner):
    """Payout and Daily KYC: the partner's used secret-key and timestamp went
    back inside the corrected command, stale the moment it was run. A wrong
    method makes the command worth offering; the signature is otherwise fine."""
    from tests.conftest import make_prod_context, make_prod_request

    request = make_prod_request(method="GET")
    context = make_prod_context(registry, prod_profile, prod_partner, request=request)
    result = diagnose(context)
    assert not result.has_rule("AUTH.SECRET_KEY"), "premise: the signature is correct"
    corrected = build_pair(context, result).corrected or ""
    assert corrected, "premise: a correction is offered"
    assert request.header("secret-key") not in corrected
    assert request.header("secret-key-timestamp") not in corrected
    assert SIGN_HERE in corrected and STAMP_HERE in corrected


def test_secrets_are_never_asked_for_by_email(registry, prod_profile, prod_partner):
    """Every partner who kept their keys out of the mail was asked to send them,
    and each wrote back that they would not."""
    from tests.conftest import make_prod_context, make_prod_request

    request = make_prod_request(method="GET", headers={"content-type": "application/json"})
    context = make_prod_context(registry, prod_profile, prod_partner, request=request)
    body = build_draft(context, diagnose(context), subject="x").body
    assert "no need to email us" in body
    asked = body.split("Please send them", 1)[1] if "Please send them" in body else ""
    assert "Developer Key" not in asked and "Secret Key" not in asked
