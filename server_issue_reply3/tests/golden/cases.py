"""The fixed diagnosis cases -- the regression suite.

Each case is a named, hand-built request and, where the case is about one, a
response. The expected serialised ``DiagnosisResult`` is committed alongside, so
any change in engine output shows up as a reviewable diff rather than as a silent
behaviour change.

**A production case is not fully described by its request.** Production
credentials are per partner, so each carries the ``PartnerResolution`` it is
judged against and is diagnosed with the production rule set against a fixed
``PROD_NOW`` -- otherwise "the same request" would mean two different things
depending on whose account it is, and a timestamp verdict would change with the
calendar.

``expect_rules`` is the case's *declared intent* and is checked independently of
the snapshot by ``test_golden_case_intent``, so a wrongly regenerated file cannot
quietly redefine what a case is for. It is deliberately not exhaustive: several
rules are exercised by a case built for something else, which is why
``test_every_rule_that_can_fire_has_a_golden_case`` reads the committed **files**
rather than these declarations -- counting only the declarations understated
coverage by eleven rules and would have pushed each of them onto an exemption
list.

Deliberately not a count in this docstring: it said "thirteen" against a real
twenty-seven for long enough that the number stopped being read. ``ALL_CASES``
is the answer, and ``test_golden.py`` parametrises over it.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
from dataclasses import dataclass, field
from typing import Any

from app.config.masking import Secret
from app.domain.enums import EvidenceSource
from app.domain.models import (
    Attachment,
    Message,
    NormalizedRequest,
    NormalizedResponse,
)
from app.evidence.normalizer import normalize_messages
from app.evidence.repair import known_api_names
from app.partners.fingerprints import fingerprint
from app.partners.models import (
    PartnerCredentials,
    PartnerIdentity,
    PartnerResolution,
    ResolutionOutcome,
)
from tests.conftest import (
    FIXTURE_CREDENTIALS,
    GOOD_URL,
    PROD_ACCESS_KEY,
    PROD_CSP,
    PROD_DEVELOPER_KEY,
    PROD_INITIATOR,
    PROD_TIMESTAMP,
    PROD_URL,
    evidence_for,
    good_body,
    good_headers,
    make_prod_request,
    make_request,
    prod_body,
    prod_headers,
    prod_secret_key,
)

#: The partner every production golden case is judged against, except the two
#: that are about not having one.
PROD_PARTNER = PartnerResolution(
    ResolutionOutcome.PARTNER_IDENTIFIED,
    identity=PartnerIdentity(PROD_CSP, "EXAMPLE SERVICES", "123456"),
    credentials=PartnerCredentials(
        initiator_id=PROD_INITIATOR,
        access_key=Secret(PROD_ACCESS_KEY),
        developer_key_fingerprint=fingerprint(PROD_DEVELOPER_KEY),
    ),
    signal="CSP code stated in the thread",
)

_STALE = str(int(PROD_TIMESTAMP) - 5 * 24 * 60 * 60 * 1000)

#: A complete `activate-aeps-fingpay` body, in the shape the Integration
#: Guide's own corrected sample uses. Note `aadhar` is twelve plain digits and
#: that is **correct here** -- this endpoint documents a plain number, which is
#: the invariant `PAYLOAD.AADHAAR_ENCRYPTION` must respect, and this case is
#: also the proof that it does.
ACTIVATION_BODY: dict[str, Any] = {
    "initiator_id": PROD_INITIATOR,
    "devicenumber": "2525I056237",
    "modelname": "Morpho",
    "account": "38759149196",
    "ifsc": "SBIN0007515",
    "aadhar": "500000008278",
    "shop_type": "4215",
    "latlong": "28.7654,76.980",
    "address_as_per_proof": {
        "line": "Temi Tarku Secondary",
        "city": "Gurgaon",
        "state": "Haryana",
        "pincode": "122002",
        "state_id": "23",
    },
    "office_address": {
        "line": "Middle Tarku Near Secondary School",
        "city": "Singtam",
        "state": "Sikkim",
        "pincode": "122002",
        "state_id": "23",
    },
    "pan_card": "@/path/to/pan_card.jpg",
    "aadhar_front": "@/path/to/aadhar_front.jpg",
    "aadhar_back": "@/path/to/aadhar_back.jpg",
}


#: A request whose evidence records **two** `developer_key` values.
#:
#: Fusion keeps one winner per field, so by the time a rule sees the request the
#: second value is gone -- `ambiguous` is the record that it was there, and it is
#: the same flag that already downgrades a confidence when two values disagree.
#: There is deliberately no way to express "here are both values": the losing
#: one is not carried, precisely so it cannot reach a reply.
TWO_DEVELOPER_KEYS: NormalizedRequest = NormalizedRequest.build(
    url=PROD_URL,
    method="POST",
    headers=prod_headers(),
    body=prod_body(),
    raw_body=None,
    evidence=evidence_for(
        {"url": PROD_URL, "method": "POST", "developer_key": ""},
        ambiguous={"developer_key"},
    ),
)


@dataclass(frozen=True)
class GoldenCase:
    name: str
    request: NormalizedRequest
    response: NormalizedResponse | None = None
    #: Rule ids that must appear. Documents the case's intent in one place.
    expect_rules: tuple[str, ...] = ()
    expect_issue_count: int | None = None
    notes: str = ""
    extra: dict[str, Any] = field(default_factory=dict)
    #: "staging" or "production". Chooses the profile, the rule set and -- for
    #: production -- the partner the request is judged against.
    environment: str = "staging"
    #: Production only. ``None`` means the partner could not be identified,
    #: which is itself one of the cases below.
    partner: PartnerResolution | None = None
    #: Production only. CSP codes a key in the thread provably belongs to,
    #: other than this partner's -- what the provisioning ledger answered in
    #: `pipeline.environment.context_for`. Empty is the common case and means
    #: *not proven*, which is the whole distinction `prod_021` and `prod_046`
    #: are here to hold apart.
    foreign_credential_owners: tuple[str, ...] = ()


#: The API-name vocabulary the orchestrator supplies, for the cases below that
#: are built through real extraction.
OCR_PREFIXES = known_api_names("/ekoapi/v3", "/ekoicici/v3")


def from_ocr_thread(screenshot: str, typed: str = "") -> NormalizedRequest:
    """A request fused from a synthetic thread carrying one OCR'd screenshot.

    Every other case here hands `build_context` a hand-built `NormalizedRequest`
    and `tests/conftest.py`'s `evidence_for` stamps `EvidenceSource.EMAIL_BODY`
    on each reference -- so the whole golden suite was **blind** to anything
    keyed on provenance. `Evidence.ocr_only`, the path repair and the credential
    abstention are all unreachable from a fixture, which is why the two cases
    using this exist: without them the OCR work ships with no regression net.

    The inverse of the usual golden note, too. Churn from this change is ~nil
    precisely because coverage was ~nil.
    """
    messages = [
        Message(
            message_id="m1",
            body=typed,
            attachments=(
                Attachment(
                    attachment_id="a1",
                    filename="postman.png",
                    text=screenshot,
                    source=EvidenceSource.ATTACHMENT_OCR,
                ),
            ),
        )
    ]
    request, _response = normalize_messages(messages, (), OCR_PREFIXES)
    return request


#: A production Postman screenshot whose API path segment came back mangled --
#: `ekoicilc` for `ekoicici`, one lookalike glyph. Everything else in it is
#: correct.
MANGLED_PREFIX_SHOT = (
    f"POST https://api.eko.in:25002/ekoicilc/v3/tools/kyc/pan-advanced\n"
    f"developer_key: {PROD_DEVELOPER_KEY}\n"
    f"secret-key: {prod_secret_key()}\n"
    f"secret-key-timestamp: {PROD_TIMESTAMP}\n"
    f"content-type: application/json\n"
    f'{{"initiator_id": "{PROD_INITIATOR}", "pan": "ABCDE1234F", "name": "Rajesh Kumar"}}\n'
)

#: The same screenshot with the **Developer Key** one character short: 31 hex
#: rather than 32, which is what two of the four measured reads produced.
MISREAD_KEY_SHOT = (
    f"POST https://api.eko.in:25002/ekoicici/v3/tools/kyc/pan-advanced\n"
    f"developer_key: {PROD_DEVELOPER_KEY[:31]}\n"
    f"secret-key: {prod_secret_key()}\n"
    f"secret-key-timestamp: {PROD_TIMESTAMP}\n"
    f"content-type: application/json\n"
    f'{{"initiator_id": "{PROD_INITIATOR}", "pan": "ABCDE1234F", "name": "Rajesh Kumar"}}\n'
)


def _headers_without(name: str) -> dict[str, str]:
    headers = good_headers()
    headers.pop(name, None)
    return headers


CASES: tuple[GoldenCase, ...] = (
    GoldenCase(
        name="001_correct_request",
        request=make_request(),
        expect_rules=(),
        expect_issue_count=0,
        notes="A fully correct staging request must produce no issues at all.",
    ),
    GoldenCase(
        name="002_wrong_user_code",
        request=make_request(body=good_body(user_code="12345678")),
        expect_rules=("AUTH.USER_CODE",),
        expect_issue_count=1,
    ),
    GoldenCase(
        name="003_wrong_secret",
        request=make_request(headers=good_headers(**{"secret-key": "not-the-secret"})),
        expect_rules=("AUTH.SECRET_KEY",),
        expect_issue_count=1,
    ),
    GoldenCase(
        name="004_wrong_timestamp",
        request=make_request(headers=good_headers(**{"secret-key-timestamp": "1600000000000"})),
        expect_rules=("AUTH.SECRET_KEY_TIMESTAMP",),
        expect_issue_count=1,
        notes="Exact-match failure against a fixed constant, not an expiry.",
    ),
    GoldenCase(
        name="005_wrong_host",
        request=make_request(
            url="https://api.eko.in:25004/ekoapi/v3/tools/kyc/pan-advanced"
        ),
        expect_rules=("URL.HOST",),
        expect_issue_count=1,
    ),
    GoldenCase(
        name="006_wrong_port",
        request=make_request(url="https://staging.eko.in:443/ekoapi/v3/tools/kyc/pan-advanced"),
        expect_rules=("URL.PORT",),
        expect_issue_count=1,
    ),
    GoldenCase(
        name="007_wrong_version",
        request=make_request(
            url="https://staging.eko.in:25004/ekoapi/v2/tools/kyc/pan-advanced"
        ),
        expect_rules=("URL.API_VERSION",),
        expect_issue_count=1,
        notes=(
            "Only the version is wrong. The endpoint, method and payload are still "
            "resolved and confirmed, so the version error suppresses nothing."
        ),
    ),
    GoldenCase(
        name="008_wrong_method",
        request=make_request(method="GET"),
        expect_rules=("METHOD.MATCH",),
        expect_issue_count=1,
    ),
    GoldenCase(
        name="009_unknown_endpoint",
        request=make_request(
            url="https://staging.eko.in:25004/ekoapi/v3/tools/kyc/not-a-real-endpoint"
        ),
        expect_rules=("URL.ENDPOINT", "METHOD.MATCH", "PAYLOAD.REQUIRED_FIELD"),
        notes="Unknown endpoint is UNCONFIRMED, never 'wrong endpoint'.",
    ),
    GoldenCase(
        name="010_multiple_issues",
        request=make_request(
            url="https://api.eko.in:443/ekoapi/v3/tools/kyc/pan-advanced",
            method="GET",
            headers=_headers_without("content-type"),
            body=good_body(user_code="12345678"),
        ),
        expect_rules=(
            "URL.HOST",
            "URL.PORT",
            "METHOD.MATCH",
            "AUTH.USER_CODE",
            "HEADER.CONTENT_TYPE",
        ),
        expect_issue_count=5,
        notes=(
            "The headline requirement: five independently wrong things produce five "
            "findings. No rule suppresses another."
        ),
    ),
    GoldenCase(
        name="011_missing_url",
        request=make_request(url=None),
        expect_rules=("URL.NO_URL",),
        expect_issue_count=1,
        notes="Component URL rules stay silent; only the absence is reported.",
    ),
    GoldenCase(
        name="012_missing_headers",
        request=make_request(headers={}),
        expect_rules=(
            "AUTH.DEVELOPER_KEY",
            "AUTH.SECRET_KEY",
            "AUTH.SECRET_KEY_TIMESTAMP",
            "HEADER.CONTENT_TYPE",
        ),
        notes=(
            "Every absent credential is MISSING, never VALID -- except the "
            "Authenticator Key, which is checked and never reported. This case "
            "used to expect `AUTH.AUTH_KEY`, and the snapshot it accepted said "
            "'Please include the auth key in the request, using the staging "
            "value <it>'. No documented API takes that header and the value is "
            "what a secret-key is generated from. See "
            "`CredentialSpec.partner_facing`."
        ),
    ),
    GoldenCase(
        name="013_missing_payload",
        request=make_request(body={}, raw_body=None),
        expect_rules=(
            "AUTH.INITIATOR_ID",
            "PAYLOAD.REQUIRED_FIELD",
        ),
        notes=(
            "An empty body. `AUTH.USER_CODE` is deliberately NOT expected: "
            "`pan-advanced` does not document `user_code` as a request "
            "parameter, and only 15 of the 101 endpoints do, so asking for it "
            "here told a partner who had correctly omitted it to add it. "
            "`initiator_id` IS documented here and is still asked for, which "
            "is what makes this case the proof that the gate reads the "
            "endpoint rather than suppressing payload credentials as a class. "
            "See `CredentialSpec.payload_field`."
        ),
    ),
    GoldenCase(
        name="015_production_request_refused",
        request=make_request(
            url="https://api.eko.in/ekoicici/v3/tools/kyc/pan-advanced",
            headers=good_headers(
                developer_key="prod-developer-key-not-ours",
                **{
                    "secret-key": "prod-secret-not-ours",
                    "secret-key-timestamp": "1799999999999",
                    "auth-key": "11111111-1111-4111-8111-111111111111",
                },
            ),
            body=good_body(user_code="99887766", initiator_id="8888888888"),
        ),
        expect_rules=("ENGINE.ENVIRONMENT_SCOPE",),
        expect_issue_count=1,
        notes=(
            "A production ticket in the shared support mailbox is refused, not judged by "
            "staging rules. No staging credential or port may appear in the output."
        ),
    ),
    GoldenCase(
        name="014_response_corroborates",
        request=make_request(
            url="https://staging.eko.in:443/ekoapi/v3/tools/kyc/pan-advanced"
        ),
        response=NormalizedResponse.build(http_status=404),
        expect_rules=("URL.PORT", "RESPONSE.HTTP_STATUS"),
        expect_issue_count=2,
        notes="A 404 promotes the independently proven port finding's corroboration.",
    ),
    GoldenCase(
        name="018_a_documented_collection_came_back_empty",
        request=make_request(
            url=(
                "https://staging.eko.in:25004/ekoapi/v3/tools/kyc/pan/bulk/status"
                "?initiator_id=9962981729&reference_id=123456"
            ),
            method="GET",
            body={"initiator_id": "9962981729", "reference_id": "123456"},
        ),
        response=NormalizedResponse.build(
            body={
                "status": 0,
                "response_status_id": 0,
                "message": "Success",
                "response_type_id": 1388,
                "data": {"count": 0, "entries": []},
            }
        ),
        expect_rules=("RESPONSE.DATA_SHAPE",),
        notes=(
            "E5. `status: 0` with an empty `entries`, on a correct request. Every "
            "rule judges the request and the request is fine, so before this rule "
            "existed the reply fell through to a credential checklist -- use GET, "
            "add a Content-Type, send your Developer Key -- on a call that had "
            "succeeded, and never mentioned `entries` at all. The documentation "
            "shows that list carrying rows, which is what makes the emptiness a "
            "fact rather than a reading of the example."
        ),
    ),
    GoldenCase(
        name="019_an_undocumented_field_is_questioned",
        request=make_request(body=good_body(pan_holder_dob="1990-01-01")),
        expect_rules=("PAYLOAD.UNDOCUMENTED_FIELD",),
        expect_issue_count=1,
        notes=(
            "A correct request carrying one field the endpoint does not document. "
            "The rule's only golden coverage used to be an accident -- prod_022 sent a "
            "PID block to an endpoint with no `piddata` field -- so when that case was "
            "pointed at the right endpoint (C2) nothing showed what this finding reads "
            "like on its own. LIKELY, never CONFIRMED: the bundle is a snapshot, and "
            "'not documented' is a statement about it rather than about the request."
        ),
    ),
    GoldenCase(
        name="016_staging_accepts_form_encoded",
        request=make_request(
            headers=good_headers(**{"content-type": "application/x-www-form-urlencoded"})
        ),
        expect_rules=(),
        expect_issue_count=0,
        notes=(
            "Settled by measurement, not by reading. This case asserted one LIKELY "
            "finding while UAT was undocumented. Probed 2026-09-06 with "
            "`probe_staging.py --content-type form`: staging answered "
            "/tools/kyc/name-match and /tools/kyc/cin HTTP 200 / status 0 and echoed the "
            "submitted fields back, so it parsed the form body rather than reading an "
            "empty request. Every Guide sample cURL is form-encoded, so this is the shape "
            "partners copy -- the old finding pointed them at the one correct part of "
            "their request. Zero issues is the assertion."
        ),
    ),
    GoldenCase(
        name="017_staging_rejects_an_unaccepted_type",
        request=make_request(headers=good_headers(**{"content-type": "text/plain"})),
        expect_rules=("HEADER.CONTENT_TYPE",),
        expect_issue_count=1,
        notes=(
            "The guard on 016. Widening the accepted set by one member must not stop it "
            "judging at all; a type neither environment takes is still CONFIRMED."
        ),
    ),
    # -- the three MCP corrections, rules since 2026-10-11 ------------------
    GoldenCase(
        name="020_pan_advanced_reads_pan_number",
        request=make_request(),
        response=NormalizedResponse.build(
            body={"status": 1, "response_status_id": 1, "message": "pan_missing"}
        ),
        expect_rules=("PAYLOAD.FIELD_NAME",),
        notes=(
            "The docs name the PAN field `pan`; the API reads `pan_number` and "
            "answers `pan` with `pan_missing`. A composer house fact until the owner "
            "ruled (2026-10-11) that Claude answers only from the MCP."
        ),
    ),
    GoldenCase(
        name="021_uat_2137_for_a_pattern_mobile",
        request=make_request(body=good_body(mobile="9123456789")),
        response=NormalizedResponse.build(
            body={
                "status": 2137,
                "response_type_id": 2137,
                "message": "Suspicious Response Received",
            }
        ),
        expect_rules=("RESPONSE.UAT_PATTERN_NUMBER",),
        notes="UAT answers 2137 to a sequential test number, the docs' example included.",
    ),
    GoldenCase(
        name="022_fino_dmt_ekyc_needs_its_own_wadh",
        request=make_request(
            url="https://staging.eko.in:25004/ekoapi/v3/customer/payment/dmt-fino/sender/9962981729/otp",
            method="PUT",
            body=good_body(
                piddata=(
                    '<PidOptions ver="1.0"><Opts wadh="E0jzJ/P8UopUHAieZn8CKqS4WPMi5ZSYXgfnlfkWjrc=" '
                    'fCount="1"/></PidOptions>'
                ),
                aadhar="ENCRYPTED_PLACEHOLDER",
            ),
        ),
        expect_rules=("PAYLOAD.FINO_DMT_WADH",),
        notes="The AePS wadh on Fino DMT sender eKYC fails with 2135; Fino has its own.",
    ),
)

assert len({c.name for c in CASES}) == len(CASES), "golden case names must be unique"
assert GOOD_URL  # imported for the correct-request baseline


#: The production half. Numbered separately so the staging baseline keeps its
#: names, and each one is a case a real ticket has taken.
PRODUCTION_CASES: tuple[GoldenCase, ...] = (
    GoldenCase(
        name="prod_001_correct_request",
        environment="production",
        partner=PROD_PARTNER,
        request=make_prod_request(),
        expect_rules=(),
        expect_issue_count=0,
        notes="A fully correct production request, signature included, reports nothing.",
    ),
    GoldenCase(
        name="prod_002_wrong_developer_key",
        environment="production",
        partner=PROD_PARTNER,
        request=make_prod_request(headers=prod_headers(developer_key="ffff" * 8)),
        expect_rules=("AUTH.DEVELOPER_KEY",),
        expect_issue_count=1,
        notes=(
            "Caught by fingerprint. The correct key is never disclosed -- we do not hold it -- "
            "so the reply names the field and masks the value they sent."
        ),
    ),
    GoldenCase(
        name="prod_003_wrong_initiator_id",
        environment="production",
        partner=PROD_PARTNER,
        request=make_prod_request(body=prod_body(initiator_id="9000000000")),
        expect_rules=("AUTH.INITIATOR_ID",),
        expect_issue_count=1,
        notes="The partner's own mobile number, so the correct value is stated in full.",
    ),
    GoldenCase(
        name="prod_004_invalid_secret_key",
        environment="production",
        partner=PROD_PARTNER,
        request=make_prod_request(headers=prod_headers(**{"secret-key": "d3JvbmdzaWduYXR1cmU="})),
        expect_rules=("AUTH.SECRET_KEY",),
        expect_issue_count=1,
        notes="Recomputed from their own timestamp, so the verdict is CONFIRMED and clock-free.",
    ),
    GoldenCase(
        name="prod_005_raw_auth_key_as_secret_key",
        environment="production",
        partner=PROD_PARTNER,
        request=make_prod_request(headers=prod_headers(**{"secret-key": PROD_ACCESS_KEY})),
        expect_rules=("AUTH.SECRET_KEY",),
        expect_issue_count=1,
        notes=(
            "The observed Cetas Tech failure: the Authenticator Key sent where the signature "
            "belongs. Its own issue code, because the fix is nothing like a mismatch's. "
            "The key must not appear anywhere in the output."
        ),
    ),
    GoldenCase(
        name="prod_006_timestamp_signature_mismatch",
        environment="production",
        partner=PROD_PARTNER,
        request=make_prod_request(
            headers=prod_headers(**{"secret-key": prod_secret_key("1700000000000")})
        ),
        expect_rules=("AUTH.SECRET_KEY",),
        expect_issue_count=1,
        notes="Signed with one clock reading and sent with another -- the classic bug.",
    ),
    GoldenCase(
        name="prod_007_stale_timestamp",
        environment="production",
        partner=PROD_PARTNER,
        request=make_prod_request(
            headers=prod_headers(
                **{"secret-key": prod_secret_key(_STALE), "secret-key-timestamp": _STALE}
            )
        ),
        expect_rules=("AUTH.SECRET_KEY_TIMESTAMP",),
        expect_issue_count=1,
        notes=(
            "The signature is correct for that timestamp, so only the staleness is reported -- "
            "and only as LIKELY, because it is measured against when they emailed."
        ),
    ),
    GoldenCase(
        name="prod_008_missing_port",
        environment="production",
        partner=PROD_PARTNER,
        request=make_prod_request(url="https://api.eko.in/ekoicici/v3/tools/kyc/pan-advanced"),
        expect_rules=("URL.PORT",),
        expect_issue_count=1,
        notes="Port 25002 is a BUSINESS_RULE: the Integration Guide states it, the bundle omits it.",
    ),
    GoldenCase(
        name="prod_009_v1_is_advice_not_a_fault",
        environment="production",
        partner=PROD_PARTNER,
        request=make_prod_request(
            url="https://api.eko.in:25002/ekoicici/v1/tools/kyc/pan-advanced"
        ),
        expect_rules=("URL.API_VERSION",),
        notes=(
            "v1 is still served in production. Reported as LIKELY advice, never as a fault -- "
            "the corpus has live traffic on it."
        ),
    ),
    GoldenCase(
        name="prod_010_multiple_issues",
        environment="production",
        partner=PROD_PARTNER,
        request=make_prod_request(
            url="https://api.eko.in/ekoicici/v3/tools/kyc/pan-advanced",
            method="GET",
            headers=prod_headers(
                developer_key="ffff" * 8,
                **{"secret-key": "d3JvbmdzaWc=", "content-type": "text/plain"},
            ),
            body=prod_body(initiator_id="9000000000"),
        ),
        expect_rules=(
            "URL.PORT",
            "METHOD.MATCH",
            "AUTH.DEVELOPER_KEY",
            "AUTH.INITIATOR_ID",
            "AUTH.SECRET_KEY",
            "HEADER.CONTENT_TYPE",
        ),
        notes="Six independent problems, all reported in one reply. No rule suppresses another.",
    ),
    GoldenCase(
        name="prod_011_partner_not_identified",
        environment="production",
        partner=None,
        request=make_prod_request(headers=prod_headers(developer_key="ffff" * 8)),
        expect_rules=("PARTNER.RESOLUTION",),
        notes=(
            "No identifier reached us, so no credential may be judged -- but the request "
            "itself is still checked, and every credential verdict is UNCONFIRMED rather "
            "than a guess."
        ),
    ),
    GoldenCase(
        name="prod_030_sandbox_credentials_on_production",
        environment="production",
        partner=None,
        request=make_prod_request(
            headers=prod_headers(
                # Clipped by the column that displayed it, which is how this
                # evidence actually arrives -- and it keeps the whole fixture
                # constant out of the serialised result, which
                # `test_no_issue_leaks_a_configured_secret` is right to insist on.
                **{"secret-key": FIXTURE_CREDENTIALS["secret_key"][:28] + "..."},
            )
        ),
        response=NormalizedResponse.build(http_status=403),
        expect_rules=("AUTH.SANDBOX_CREDENTIAL",),
        notes=(
            "The production URL with the UAT credentials -- the commonest way a first "
            "production call fails, and one we cause ourselves whenever a support reply "
            "hands a partner a staging cURL and tells them to move to production. "
            "CONFIRMED with no partner identified, which is the point: the UAT values are "
            "fixed constants shared by every sandbox partner, so their provenance is "
            "provable without knowing whose request this is. The `secret-key` arrives "
            "clipped by the Postman column that displayed it, so the match is on the "
            "visible prefix -- an exact comparison would lose the finding on exactly the "
            "evidence that carries it."
        ),
    ),
    GoldenCase(
        name="prod_012_ip_not_whitelisted",
        environment="production",
        partner=PROD_PARTNER,
        request=make_prod_request(),
        response=NormalizedResponse.build(
            http_status=403,
            raw_body="<html><head><title>JBossWeb/2.0.1.GA - Error report</title></head></html>",
        ),
        expect_rules=("ACCESS.IP_WHITELIST",),
        notes=(
            "A gateway refusal rather than an API response. LIKELY only: we cannot read the "
            "account's Referrer Filters, so we name the candidate cause and ask for their IP."
        ),
    ),
    GoldenCase(
        name="prod_016_bbps_fetch_bill_missing_query_params",
        environment="production",
        partner=PROD_PARTNER,
        request=NormalizedRequest.build(
            # The live APEX TRADING ticket's shape: a rooted path with no host,
            # pasted from the partner's own notes, with three of the eight
            # documented query parameters present.
            url="/ekoicici/v1/customer/payment/bbps/bill"
            f"?initiator_id={PROD_INITIATOR}&phone_operator_code=164"
            "&utility_acc_no=3287820071",
            method="GET",
        ),
        expect_rules=("PAYLOAD.REQUIRED_QUERY_PARAM",),
        notes=(
            "Eight required parameters, every one of them a query parameter, on an endpoint "
            "reached by a host-less path. Before this the loader discarded all 88 documented "
            "query parameters, so the partner was told about none of the five they had "
            "missed -- and the path did not even resolve to an endpoint."
        ),
    ),
    GoldenCase(
        name="prod_013_form_encoded_is_correct",
        environment="production",
        partner=PROD_PARTNER,
        request=make_prod_request(
            headers=prod_headers(**{"content-type": "application/x-www-form-urlencoded"})
        ),
        expect_rules=(),
        expect_issue_count=0,
        notes=(
            "The form every sample cURL in the Integration Guide uses. The published bundle "
            "declares application/json required on 100 of its 101 endpoints, so this was "
            "reported INVALID/CONFIRMED -- telling a production partner that the notation "
            "Eko's own guide teaches them is wrong. The Guide says production accepts "
            "form-encoded or JSON, 'can use any of the both', so there is nothing to report."
        ),
    ),
    GoldenCase(
        name="prod_017_bbps_fetch_bill_operator_specific_parameters",
        environment="production",
        partner=PROD_PARTNER,
        request=NormalizedRequest.build(
            # Every documented parameter present and correct. The only thing
            # wrong with this request is a thing the documentation declines to
            # enumerate.
            url="https://api.eko.in:25002/ekoicici/v3/customer/payment/bbps/bill"
            f"?initiator_id={PROD_INITIATOR}&phone_operator_code=56"
            "&utility_acc_no=9876543210&confirmation_mobile_no=9903457748"
            "&sender_name=Ramesh&category=8&client_ref_id=20260904002"
            "&source_ip=182.50.60.4",
            method="GET",
            headers=prod_headers(),
        ),
        response=NormalizedResponse.build(
            body={"status": 1468, "response_status_id": 1, "message": "Bill fetch failed"}
        ),
        expect_rules=("PAYLOAD.PREREQUISITE_LOOKUP", "RESPONSE.TRANSACTION_STATUS"),
        notes=(
            "The live shape: bill fetch fails on every account for one biller while another "
            "works, same code and same credentials. Nothing in the request is wrong -- all "
            "eight documented parameters are present -- so before this the reply listed the "
            "credential checks and the response code and never mentioned the operator. The "
            "bundle says 'Parameters vary by operator' and documents Get Operator Parameters; "
            "that fact was loaded and read only as a guard against a false finding."
        ),
    ),
    GoldenCase(
        name="prod_018_uppcl_needs_district_discome",
        environment="production",
        partner=PROD_PARTNER,
        request=NormalizedRequest.build(
            # Every one of the eight documented required query parameters is
            # present. The only thing missing is the one the documentation
            # requires for this operator and no other.
            url="https://api.eko.in:25002/ekoicici/v3/customer/payment/bbps/bill"
            f"?initiator_id={PROD_INITIATOR}&phone_operator_code=190"
            "&utility_acc_no=1234567890&confirmation_mobile_no=9903457748"
            "&sender_name=Ramesh&category=8&client_ref_id=20260904003"
            "&source_ip=182.50.60.4",
            method="GET",
            headers=prod_headers(),
        ),
        expect_rules=("PAYLOAD.CONDITIONAL_FIELD",),
        notes=(
            "`district_discome` is `required: false` and the documentation says 'Required "
            "for operator 190 (UPPCL) only'. Both statements are true, so "
            "PAYLOAD.REQUIRED_QUERY_PARAM correctly says nothing -- and a UPPCL bill fetch "
            "missing the one field UPPCL needs got a diagnosis listing everything that was "
            "already right. The condition is read from the published description, so a "
            "hand-kept list of conditional fields is not a second place to forget."
        ),
    ),
    GoldenCase(
        name="prod_019_plaintext_aadhaar_on_an_ekyc_call",
        environment="production",
        partner=PROD_PARTNER,
        request=make_prod_request(
            url="https://api.eko.in:25002/ekoicici/v3/user/collection/aeps-fingpay/kyc/otp",
            body={
                "initiator_id": PROD_INITIATOR,
                "user_code": "37659001",
                # Twelve plain digits, where this endpoint documents
                # RSA-encrypted Base64. Never quoted back in the diagnosis.
                "aadhar": "234567890123",
                "customer_id": "9903457748",
                "latlong": "28.6139,77.2090",
            },
        ),
        expect_rules=("PAYLOAD.AADHAAR_ENCRYPTION",),
        notes=(
            "Conflict C6. `aadhar` is a plain twelve-digit number on activate-aeps-fingpay "
            "and the DMT/PPI OTP calls, and RSA-encrypted Base64 on the six AePS eKYC and "
            "transaction calls -- the endpoint's own description is what says which, which "
            "is why the rule needs no reviewed list of slugs and cannot fire on activate. "
            "The number is a customer's national identity number and appears nowhere in "
            "the serialised result."
        ),
    ),
    GoldenCase(
        name="prod_020_the_documented_next_step",
        environment="production",
        partner=PROD_PARTNER,
        request=make_prod_request(
            url="https://api.eko.in:25002/ekoicici/v3/admin/network/agent/37659001"
            "/aeps-fingpay/activate",
            method="PUT",
            # A complete, correct activation body. The point of this case is
            # the sequencing finding, and a placeholder body would bury it
            # under twelve missing-field findings that are about the fixture
            # rather than about the case.
            headers=prod_headers(**{"content-type": "multipart/form-data"}),
            body=ACTIVATION_BODY,
        ),
        response=NormalizedResponse.build(
            body={"status": 1297, "message": "User does not exist"}
        ),
        expect_rules=("SEQUENCE.PREREQUISITE_NOT_MET", "RESPONSE.TRANSACTION_STATUS"),
        notes=(
            "31 of the bundle's response types carry a documented `next` slug and nothing "
            "read them. 1297 on activate means the agent was never onboarded, and the "
            "documentation says to call Onboard User -- so the reply now carries that call "
            "as a runnable command instead of a code and its meaning. The response rule "
            "still owns the code; this finding states the step and never repeats the number."
        ),
    ),
    GoldenCase(
        name="prod_021_two_developer_keys_in_one_thread",
        environment="production",
        partner=PROD_PARTNER,
        request=TWO_DEVELOPER_KEYS,
        foreign_credential_owners=("43990001",),
        expect_rules=("PARTNER.FOREIGN_CREDENTIAL",),
        expect_issue_count=1,
        notes=(
            "Two Developer Key values in one thread, and the provisioning ledger says "
            "one of them was issued to a different CSP. No automated reply can be right: "
            "confirming a foreign key as valid, or quoting it, is a disclosure that "
            "cannot be taken back. The drafter refuses with `refused_foreign_credential` "
            "and neither value appears in the result. A single *wrong* key is "
            "AUTH.DEVELOPER_KEY's finding and stays that way. The proof of a second "
            "owner is what fires this: `prod_046` is the same two-key shape without it."
        ),
    ),
    GoldenCase(
        name="prod_046_two_of_the_partners_own_keys",
        environment="production",
        partner=PROD_PARTNER,
        request=TWO_DEVELOPER_KEYS,
        expect_rules=(),
        notes=(
            "The same two-key shape as `prod_021`, and the ledger recognises neither as "
            "anybody else's. This is the far commoner ticket: one partner, one message, "
            "their production key and their UAT key side by side, asking which of the "
            "two is live. Treating that as two partners refused the whole reply -- four "
            "provable faults on the real ticket went unanswered -- so proof of a second "
            "owner, not a second value, is now what fires PARTNER.FOREIGN_CREDENTIAL. "
            "What still guards the reply body is `app.drafting.outbound`."
        ),
    ),
    GoldenCase(
        name="prod_022_wrong_wadh_in_the_pid_block",
        environment="production",
        partner=PROD_PARTNER,
        request=make_prod_request(
            # Biometric eKYC, the one endpoint that documents this `wadh`. The case sent
            # its PID block to Send OTP (`/kyc/otp`) until 2026-09-22 -- an endpoint with
            # no `piddata` field -- so the frozen reply carried a CONFIRMED wrong-wadh
            # finding beside a LIKELY "piddata is not a documented parameter" one, and
            # the rule fired only because it never looked at the endpoint (C2).
            url="https://api.eko.in:25002/ekoicici/v3/user/collection/aeps-fingpay/kyc/biometric",
            method="PUT",
            body={
                "initiator_id": PROD_INITIATOR,
                "user_code": "37659001",
                "aadhar": "VsicSp2v42FfO6tfUALQqK9xz+abcdEFGH==",
                "customer_id": "9903457748",
                "latlong": "28.6139,77.2090",
                "bank_code": "HDFC",
                "otp_ref_id": "2465238",
                "reference_tid": "EKYKF4719702240123152147525I",
                # The device captured with a `wadh` that is not the published
                # one, which is the confirmed cause of a whole cluster of eKYC
                # failures. The block is a signed capture, so the fix is to
                # re-capture it -- the corrected command says so rather than
                # printing this one back.
                "piddata": (
                    '<PidData><Resp errCode="0" fCount="1" fType="2" '
                    'wadh="NOTTHEDOCUMENTEDWADHVALUE0000000000000000000=" '
                    'posh="UNKNOWN"/></PidData>'
                ),
            },
        ),
        expect_rules=("PAYLOAD.WADH",),
        notes=(
            "The eKYC `wadh` is a fixed published constant and the value **is** the "
            "answer, so the reply states it in full. This case exists because the rule "
            "had no golden case at all: `test_biometric.py` proves it fires, and only a "
            "golden file shows what the partner actually reads -- including that the "
            "corrected command replaces the block with a re-capture instruction rather "
            "than handing back the broken capture the finding just named."
        ),
    ),
    GoldenCase(
        name="prod_023_malformed_url",
        environment="production",
        partner=PROD_PARTNER,
        request=make_prod_request(url="htp:/api.eko.in:25002 ekoicici/v3/tools/kyc/pan-advanced"),
        expect_rules=("URL.MALFORMED",),
        notes=(
            "A URL that does not parse. The rule had no golden case, so nothing showed "
            "what the partner reads when the one thing we cannot work around is the "
            "address they gave us -- in particular that no endpoint, method or payload "
            "finding is asserted on a request we could not place."
        ),
    ),
    GoldenCase(
        name="prod_024_the_auth_key_is_travelling_in_a_header",
        environment="production",
        partner=PROD_PARTNER,
        request=make_prod_request(
            headers=prod_headers(**{"auth-key": PROD_ACCESS_KEY}),
        ),
        expect_rules=("AUTH.AUTH_KEY_EXPOSED",),
        notes=(
            "The Authenticator Key is the *input* to the signature and never travels in "
            "a request. Never fatal to the call and always worth telling them -- and the "
            "reply must state the fact without printing the key, which is what a golden "
            "file is for."
        ),
    ),
    GoldenCase(
        name="prod_025_a_documented_type_is_wrong",
        environment="production",
        partner=PROD_PARTNER,
        request=make_prod_request(
            url="https://api.eko.in:25002/ekoicici/v3/admin/network/agent/37659001"
            "/aeps-fingpay/activate",
            method="PUT",
            headers=prod_headers(**{"content-type": "multipart/form-data"}),
            body={
                **ACTIVATION_BODY,
                # Documented as a nested object. A partner sending the flattened
                # string gets 461 with an empty reason.
                "office_address": "Middle Tarku Near Secondary School, Singtam",
            },
        ),
        expect_rules=("PAYLOAD.TYPE",),
        notes=(
            "`office_address` is documented as an object and the Guide's own ISSUES "
            "section records the published docs having had this field's shape wrong "
            "once, so a partner following an older page sends a string. The type check "
            "existed and had never been read in a golden file."
        ),
    ),
    GoldenCase(
        name="prod_026_a_documented_maximum_is_exceeded",
        environment="production",
        partner=PROD_PARTNER,
        request=make_prod_request(
            body=prod_body(client_ref_id="ACT1788282800442944000000000000"),
        ),
        expect_rules=("PAYLOAD.CONSTRAINT",),
        notes=(
            "`client_ref_id` is documented `max 20 characters`. Only an explicitly "
            "stated constraint is enforced -- the derivation deliberately does **not** "
            "turn this into an exact length, which is one of the four wrong "
            "expectations the first field-expectation pass proposed."
        ),
    ),
    GoldenCase(
        name="prod_027_a_lookup_id_carries_a_name",
        environment="production",
        partner=PROD_PARTNER,
        request=make_prod_request(
            url="https://api.eko.in:25002/ekoicici/v3/admin/network/agent/37659001"
            "/aeps-fingpay/activate",
            method="PUT",
            headers=prod_headers(**{"content-type": "multipart/form-data"}),
            body={**ACTIVATION_BODY, "shop_type": "Kirana Store"},
        ),
        expect_rules=("PAYLOAD.LOOKUP_ID",),
        notes=(
            "The confirmed root cause of a real activation failure, in its other "
            "field: a name where the numeric id from Get Shop Types was wanted, "
            "answered by the API with 461 'Failed! Please try after some time', which "
            "names nothing. Six days. The reply says only that the value is not an id "
            "and hands back the lookup call -- we do not hold the table and a guessed "
            "code is worse than telling them where to fetch it."
        ),
    ),
    GoldenCase(
        name="prod_028_the_path_still_holds_a_placeholder",
        environment="production",
        partner=PROD_PARTNER,
        request=make_prod_request(
            url="https://api.eko.in:25002/ekoicici/v3/admin/network/agent/{user_code}"
            "/aeps-fingpay/activate",
            method="PUT",
            headers=prod_headers(**{"content-type": "multipart/form-data"}),
            body=ACTIVATION_BODY,
        ),
        expect_rules=("PAYLOAD.REQUIRED_PATH_PARAM",),
        notes=(
            "43 of the 101 documented paths carry a `{param}`, and the registry matches "
            "by template -- so a path pasted straight from the documentation *resolves* "
            "and nothing noticed the value was `{user_code}` rather than an agent code. "
            "The corrected command marks it rather than reprinting the template."
        ),
    ),
    GoldenCase(
        name="prod_029_the_api_named_its_own_broken_field",
        environment="production",
        partner=PROD_PARTNER,
        request=make_prod_request(),
        response=NormalizedResponse.build(
            body={
                "status": 461,
                "message": "Failed! Please try after some time",
                # The platform naming its own broken field, in the shape it
                # actually sends: a map of field to message. The partner's HTTP
                # client dropped this key before logging, so neither they nor we
                # ever saw the answer the API was giving on every attempt.
                "invalid_params": {"pan": "The pan format is invalid."},
            }
        ),
        expect_rules=("PAYLOAD.API_REJECTED_FIELD",),
        notes=(
            "`production_status_codes.json` had said since day one that 461's real cause "
            "lives in `invalid_params`, and nothing read it. This is the platform "
            "speaking, quoted verbatim, at CONFIRMED -- and the corrected command "
            "replaces the field it named rather than printing it back."
        ),
    ),
)

#: The two cases built through `normalize_messages` rather than by hand.
#: Separate from `PRODUCTION_CASES` only so the reason they exist is readable in
#: one place; `ALL_CASES` treats them identically.
OCR_CASES: tuple[GoldenCase, ...] = (
    GoldenCase(
        name="prod_030_a_misread_api_prefix_is_repaired",
        environment="production",
        partner=PROD_PARTNER,
        request=from_ocr_thread(MANGLED_PREFIX_SHOT),
        expect_rules=(),
        expect_issue_count=0,
        notes=(
            "G2. `ekoicici` read as `ekoicilc` -- one lookalike glyph -- used to cost "
            "two things at once: `URL.API_VERSION` fired against the partner for a URL "
            "they had written correctly, and the corrected cURL reprinted the mangled "
            "prefix, so the command we handed back 404'd. The request here is otherwise "
            "entirely correct, so **zero** issues is the whole assertion: any finding at "
            "all means the repair stopped working. The snap is recorded in "
            "`degradations`, because a repair is never silent."
        ),
    ),
    GoldenCase(
        name="prod_031_a_misread_developer_key_is_abstained_on",
        environment="production",
        partner=PROD_PARTNER,
        request=from_ocr_thread(MISREAD_KEY_SHOT),
        expect_rules=("AUTH.DEVELOPER_KEY",),
        notes=(
            "G3. A 31-character read of a 32-hex Developer Key fails the fingerprint "
            "comparison exactly as a genuinely wrong key does, and `_invalid` stamped "
            "**CONFIRMED** on \"The developer key being used is incorrect.\" for a key the "
            "partner had written correctly. The finding is still made -- silence would "
            "leave them with no idea why we could not check it -- but at UNCONFIRMED, "
            "saying the value was read from a screenshot and asking for it as text. "
            "A misread key can never be repaired: production holds only a "
            "`sha256[:16]` fingerprint, so the real key never enters this process."
        ),
    ),
)

def _signed_with_the_raw_key(timestamp: str) -> str:
    """A secret-key keyed by the Authenticator Key itself, skipping its base64
    step -- Zenvora's real mistake on 2026-10-08, reproduced exactly."""
    digest = hmac.new(PROD_ACCESS_KEY.encode(), timestamp.encode(), hashlib.sha256).digest()
    return base64.b64encode(digest).decode()


#: The two-minute window, judged against the server's own response `Date`.
TIMESTAMP_CASES: tuple[GoldenCase, ...] = (
    GoldenCase(
        name="prod_032_expired_by_the_server_s_own_date",
        environment="production",
        partner=PROD_PARTNER,
        request=make_prod_request(),
        response=NormalizedResponse.build(
            http_status=401, server_date_ms=int(PROD_TIMESTAMP) + 3 * 60_000 + 12_000
        ),
        expect_rules=("AUTH.SECRET_KEY_TIMESTAMP", "RESPONSE.HTTP_STATUS"),
        expect_issue_count=2,
        notes=(
            "The signature is correct for its timestamp, but the server's `Date` shows the "
            "request arrived 3 min 12 s later -- past the two-minute window (owner, "
            "2026-10-08). CONFIRMED and BUSINESS_RULE: both numbers are in the paste, and "
            "the window is on no published page."
        ),
    ),
    GoldenCase(
        name="prod_033_fresh_timestamp_wrong_signature_on_a_401",
        environment="production",
        partner=PROD_PARTNER,
        request=make_prod_request(
            headers=prod_headers(**{"secret-key": _signed_with_the_raw_key(PROD_TIMESTAMP)})
        ),
        response=NormalizedResponse.build(
            http_status=401, server_date_ms=int(PROD_TIMESTAMP) - 180
        ),
        expect_rules=("AUTH.SECRET_KEY", "RESPONSE.HTTP_STATUS"),
        expect_issue_count=2,
        notes=(
            "Zenvora, 2026-10-08. The timestamp was 0.18 s before the server's `Date` "
            "(the header rounds down), so it is fresh and the record says so; the "
            "signature was keyed by the raw Authenticator Key. The pipeline used to refuse "
            "this as 'production 401 = ours'; a proven signing fault now lifts that."
        ),
    ),
)

ALL_CASES: tuple[GoldenCase, ...] = CASES + PRODUCTION_CASES + OCR_CASES + TIMESTAMP_CASES
