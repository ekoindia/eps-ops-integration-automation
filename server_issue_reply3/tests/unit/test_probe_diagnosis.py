"""What our own call means, what the reply says about it, and what a model may not change.

Business meaning is judged against the endpoint's own documented table, the
same one that reads a response the partner pasted. HTTP 200 is never success on
its own, and an envelope nobody documents produces no claim at all.
"""

from __future__ import annotations

from dataclasses import replace

import pytest

from app.diagnosis.engine import diagnose
from app.domain.enums import ProbeVerdict
from app.domain.models import NormalizedResponse, ProbeEvidence
from app.drafting.drafter import build_draft
from app.drafting.guard import check
from app.drafting.templates import NOT_EXECUTED_NOTE, PROBE_SENT
from app.execution.outcome import shown
from tests.unit.probe_support import SUCCESS, context_for, ifsc_request


def _evidence(body=None, *, http_status=200, transport="RESPONDED", decision="EXECUTED",
              executed=True):
    body = SUCCESS if body is None else body
    return ProbeEvidence(
        slug="get-ifsc-details",
        method="GET",
        path_template="/tools/reference/banks/ifsc/{ifsc}",
        environment="staging",
        billing="FREE",
        side_effect="NONE",
        decision=decision,
        executed=executed,
        http_status=http_status,
        body=tuple(sorted(body.items())),
        transport_class=transport,
        request_fingerprint="f" * 32,
        executed_at="2026-09-23T10:00:00+00:00",
        curl="curl --location --request GET 'https://staging.eko.in:25004/x'",
        shown_response=shown(body),
    )


def _verdict(evidence, **context):
    return diagnose(replace(context_for(ifsc_request(), **context), probe=evidence)).probe


# -- 7 / 10: success and business failure ---------------------------------------
def test_status_zero_with_the_documented_success_id_is_success():
    finding = _verdict(_evidence())
    assert finding.verdict is ProbeVerdict.SUCCESS and finding.shows_response


def test_response_status_id_minus_one_does_not_make_a_success_a_failure():
    """The IFSC lookup documents -1 on success; it is never read as the outcome."""
    assert SUCCESS["response_status_id"] == -1
    assert _verdict(_evidence()).verdict is ProbeVerdict.SUCCESS


def test_http_200_is_not_success_when_the_envelope_reports_a_documented_failure():
    finding = _verdict(_evidence({"status": 463, "response_type_id": -1,
                                  "message": "User not found"}))
    assert finding.verdict is ProbeVerdict.DOCUMENTED_FAILURE
    assert finding.code == 463 and finding.meaning


def test_status_zero_with_another_type_id_is_not_success():
    finding = _verdict(_evidence({**SUCCESS, "response_type_id": 99999}))
    assert finding.verdict is not ProbeVerdict.SUCCESS


# -- 12: an undocumented envelope makes no claim --------------------------------
def test_an_undocumented_code_is_undocumented_and_not_shown():
    finding = _verdict(_evidence({"status": 88888, "response_type_id": 77777, "message": "?"}))
    assert finding.verdict is ProbeVerdict.UNDOCUMENTED and not finding.shows_response


# -- 8 / 9 / 11: a failed call is inconclusive, never evidence ------------------
@pytest.mark.parametrize(
    "transport",
    ["TIMEOUT", "HTTP_ERROR", "EMPTY", "NOT_JSON", "HTTP_AUTH_REFUSED", "UPSTREAM_DEGRADED",
     "TLS_ERROR", "UNEXPECTED_SHAPE", "INCONCLUSIVE"],
)
def test_a_call_that_failed_or_failed_on_our_side_is_inconclusive(transport):
    result = diagnose(replace(context_for(ifsc_request()),
                              probe=_evidence({}, transport=transport)))
    assert result.probe.verdict is ProbeVerdict.INCONCLUSIVE
    assert not result.probe.shows_response
    assert any("not used as evidence" in note for note in result.degradations)


def test_a_refused_call_is_not_executed():
    finding = _verdict(_evidence({}, decision="BILLING_CHARGED", executed=False,
                                 transport="", http_status=None))
    assert finding.verdict is ProbeVerdict.NOT_EXECUTED


# -- 6: the partner's own evidence is untouched ---------------------------------
def test_a_partner_response_is_kept_beside_ours_and_never_overwritten():
    theirs = NormalizedResponse.build(http_status=200, body={"status": 463, "message": "theirs"})
    context = replace(context_for(ifsc_request(), response=theirs), probe=_evidence())
    result = diagnose(context)
    assert context.response is theirs and context.response.body_field("message") == "theirs"
    assert result.probe.verdict is ProbeVerdict.SUCCESS
    # And the partner's 463 is still diagnosed by the response rules.
    assert result.has_rule("RESPONSE.TRANSACTION_STATUS")


def test_a_disarmed_run_has_no_probe_and_an_unchanged_fingerprint():
    context = context_for(ifsc_request())
    assert context.probe is None and diagnose(context).probe is None
    assert "probe" not in diagnose(context).to_json_obj()
    blocked = replace(context, probe=_evidence({}, decision="BILLING_CHARGED", executed=False))
    assert blocked.fingerprint() == context.fingerprint()


# -- the reply --------------------------------------------------------------------
def _draft(evidence):
    context = replace(context_for(ifsc_request()), probe=evidence)
    return build_draft(context, diagnose(context), subject="IFSC lookup")


def test_a_tested_reply_carries_the_command_and_the_response_it_got():
    body = _draft(_evidence()).body
    assert PROBE_SENT.format(environment="staging", date="2026-09-23") in body
    assert '"response_type_id": 414' in body
    assert "curl --location --request GET 'https://staging.eko.in:25004/x'" in body


def test_an_untested_reply_says_so_and_claims_nothing():
    body = _draft(_evidence({}, decision="BILLING_CHARGED", executed=False)).body
    assert NOT_EXECUTED_NOTE in body
    assert "We sent the request" not in body


def test_an_inconclusive_call_is_neither_claimed_nor_denied():
    body = _draft(_evidence({}, transport="TIMEOUT")).body
    assert "We sent the request" not in body and NOT_EXECUTED_NOTE not in body


def test_a_disarmed_reply_is_byte_identical_to_one_without_the_feature():
    context = context_for(ifsc_request())
    assert context.probe is None
    plain = build_draft(context, diagnose(context), subject="IFSC lookup").body
    assert NOT_EXECUTED_NOTE not in plain and "We sent the request" not in plain


# -- 16: the model cannot claim, drop or reword a test --------------------------
def _result_and_baseline(evidence):
    context = replace(context_for(ifsc_request()), probe=evidence)
    result = diagnose(context)
    return result, build_draft(context, result, subject="s").body


def test_a_rewrite_that_drops_the_response_is_rejected():
    result, baseline = _result_and_baseline(_evidence())
    candidate = baseline.replace('"response_type_id": 414', '"response_type_id": 415')
    assert not check(candidate, baseline, result).ok


def test_a_rewrite_that_claims_an_untested_call_was_tested_is_rejected():
    result, baseline = _result_and_baseline(
        _evidence({}, decision="BILLING_CHARGED", executed=False)
    )
    candidate = baseline.replace(NOT_EXECUTED_NOTE, "We tested this request and it works.")
    verdict = check(candidate, baseline, result)
    assert not verdict.ok
    assert any("API call" in v for v in verdict.violations)


def test_a_rewrite_that_adds_a_test_claim_to_a_plain_reply_is_rejected():
    context = context_for(ifsc_request())
    result = diagnose(context)
    baseline = build_draft(context, result, subject="s").body
    candidate = baseline.replace("Regards,", "We ran this request on our side.\n\nRegards,")
    assert not check(candidate, baseline, result).ok


def test_the_unchanged_baseline_passes_the_guard():
    for evidence in (_evidence(), _evidence({}, decision="BILLING_CHARGED", executed=False)):
        result, baseline = _result_and_baseline(evidence)
        assert check(baseline, baseline, result).ok
