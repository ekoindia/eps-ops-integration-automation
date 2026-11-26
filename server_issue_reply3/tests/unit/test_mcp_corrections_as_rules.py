"""Three corrections to the eps docs, kept answered by the rule engine (2026-10-11).

The owner ruled that Claude answers only from the MCP, so the hand-written
"house facts" left the composer. Five were already rules; these three were
not, and now are -- deterministic, `BUSINESS_RULE`, registered in
`config/business_rules.json`:

* `PAYLOAD.FIELD_NAME`: pan-advanced reads ``pan_number``, not the documented
  ``pan`` (the sample cURL uses the real name too);
* `RESPONSE.UAT_PATTERN_NUMBER`: UAT answers 2137 to a pattern test number;
* `PAYLOAD.FINO_DMT_WADH`: Fino DMT eKYC has its own wadh.
"""

from __future__ import annotations

import pytest

from app.apidocs.registry import EndpointRegistry
from app.diagnosis.rules.biometric import FINO_DMT_WADH, FinoDmtWadhRule
from app.diagnosis.rules.payload import RenamedFieldRule, RequiredFieldRule, UndocumentedFieldRule
from app.diagnosis.rules.response import UatPatternNumberRule, is_pattern_mobile
from app.domain.enums import Confidence, IssueCode
from app.domain.models import NormalizedResponse
from tests.conftest import make_context, make_request

BUNDLE = EndpointRegistry.load("knowledge/eps_bundle.json")
STAGING = "https://staging.eko.in:25004/ekoapi/v3"


def _context(profile, path: str, body: dict, response: dict | None = None, method="POST"):
    return make_context(
        BUNDLE,
        profile,
        request=make_request(url=f"{STAGING}{path}", method=method, body=body),
        response=NormalizedResponse(http_status=200, body=tuple(response.items())) if response else None,
    )


# -- pan_number ------------------------------------------------------------------
PAN = "/tools/kyc/pan-advanced"
MISSING = {"status": 1, "message": "pan_missing", "response_status_id": 1}


def test_pan_answered_pan_missing_is_told_to_send_pan_number(profile):
    context = _context(profile, PAN, {"pan": "ABCDE1234F", "initiator_id": "9962981729"}, MISSING)
    (issue,) = RenamedFieldRule().evaluate(context)
    assert issue.issue_code is IssueCode.WRONG_FIELD_NAME
    assert issue.confidence is Confidence.CONFIRMED
    assert issue.expected_value == "pan_number"
    assert "pan_number" in issue.solution


def test_no_failure_shown_means_no_finding(profile):
    # A request alone proves nothing, and another failure has its own owner.
    plain = _context(profile, PAN, {"pan": "ABCDE1234F"})
    other = _context(profile, PAN, {"pan": "ABCDE1234F"}, {"status": 463, "message": "User not found"})
    assert RenamedFieldRule().evaluate(plain) == []
    assert RenamedFieldRule().evaluate(other) == []


def test_sending_pan_number_is_neither_missing_pan_nor_undocumented(profile):
    context = _context(profile, PAN, {"pan_number": "ABCDE1234F", "name": "R K", "initiator_id": "9962981729"})
    assert RenamedFieldRule().evaluate(context) == []
    assert not [i for i in RequiredFieldRule().evaluate(context) if i.field_name == "pan"]
    assert not [i for i in UndocumentedFieldRule().evaluate(context) if i.field_name == "pan_number"]


def test_the_sample_curl_sends_pan_number(profile):
    from app.config.settings import Settings
    from app.curlgen.reference import build_reference_curl

    spec = next(s for s in BUNDLE.endpoints() if s.slug == "pan-advanced")
    command = build_reference_curl(spec, Settings.load(".env").staging_profile())
    assert '"pan_number"' in command and '"pan":' not in command


# -- UAT 2137 ----------------------------------------------------------------------
@pytest.mark.parametrize(
    ("number", "pattern"),
    [("9123456789", True), ("9876543210", True), ("9999999999", True),
     ("9962981729", False), ("8000061729", False), ("123", False)],
)
def test_pattern_numbers(number, pattern):
    assert is_pattern_mobile(number) is pattern


def test_uat_2137_with_a_pattern_number_is_explained(profile):
    context = _context(
        profile, "/customer/payment/dmt/sender", {"customer_id": "9123456789"},
        {"status": 2137, "response_type_id": 2137, "message": "Suspicious Response Received"},
    )
    (issue,) = UatPatternNumberRule().evaluate(context)
    assert issue.provided_value == "9123456789"
    assert "real-looking" in issue.solution


def test_2137_with_a_real_number_or_another_status_says_nothing(profile):
    real = _context(profile, "/x", {"customer_id": "9962981729"}, {"status": 2137})
    other = _context(profile, "/x", {"customer_id": "9123456789"}, {"status": 463})
    assert UatPatternNumberRule().evaluate(real) == []
    assert UatPatternNumberRule().evaluate(other) == []


# -- Fino DMT wadh -------------------------------------------------------------------
FINO = "/customer/payment/dmt-fino/sender/9962981729/ekyc"


def _pid(wadh: str) -> str:
    return f'<?xml version="1.0"?><PidOptions ver="1.0"><Opts wadh="{wadh}" fCount="1"/></PidOptions>'


def test_the_fino_wadh_passes_and_the_aeps_one_is_wrong_there(profile):
    from app.diagnosis.rules.biometric import DOCUMENTED_WADH

    endpoint = next(s for s in BUNDLE.endpoints() if s.slug == "dmt-fino-sender-ekyc")
    good = _context(profile, endpoint.path.replace("{customer_id}", "9962981729"), {"piddata": _pid(FINO_DMT_WADH)})
    bad = _context(profile, endpoint.path.replace("{customer_id}", "9962981729"), {"piddata": _pid(DOCUMENTED_WADH)})
    assert good.endpoint is not None and good.endpoint.slug == "dmt-fino-sender-ekyc"
    assert FinoDmtWadhRule().evaluate(good) == []
    (issue,) = FinoDmtWadhRule().evaluate(bad)
    assert issue.expected_value == FINO_DMT_WADH
    assert FINO_DMT_WADH in issue.solution
