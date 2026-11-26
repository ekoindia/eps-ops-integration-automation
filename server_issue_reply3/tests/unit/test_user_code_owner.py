"""H2 — production `user_code` had no owner.

The AUTH rule returns nothing on `NOT_APPLICABLE` ("whether the field is
present is the payload rules' question") and the payload rules skipped every
credential-named field ("handled by the AUTH rules"). Each deferred to the
other, so on production nothing reported `user_code` absent on the 15
endpoints that require it -- and the corrected command quietly left it out.
"""

from __future__ import annotations

from app.diagnosis.engine import diagnose
from app.diagnosis.registry import registry_for
from tests.conftest import (
    make_context,
    make_prod_context,
    make_prod_request,
    make_request,
    prod_body,
)

OTP = "https://api.eko.in:25002/ekoicici/v3/user/collection/aeps-fingpay/kyc/otp"
OTP_STAGING = "https://staging.eko.in:25004/ekoapi/v3/user/collection/aeps-fingpay/kyc/otp"


def _otp_body(**drop) -> dict:
    body = prod_body(aadhar="234567890123", customer_id="9876543210", latlong="28.6,77.2")
    body.pop("pan"), body.pop("name")
    for name in drop:
        body.pop(name)
    return body


def _diagnose_prod(registry, profile, partner, body):
    context = make_prod_context(
        registry, profile, partner, request=make_prod_request(url=OTP, method="POST", body=body)
    )
    return diagnose(context, registry_for("production"))


def test_a_missing_user_code_is_reported_on_production(registry, prod_profile, prod_partner):
    result = _diagnose_prod(registry, prod_profile, prod_partner, _otp_body(user_code=True))
    owners = [i.rule_id for i in result.issues if i.field_name == "user_code"]
    assert owners == ["PAYLOAD.REQUIRED_FIELD"], owners


def test_a_present_user_code_says_nothing(registry, prod_profile, prod_partner):
    result = _diagnose_prod(registry, prod_profile, prod_partner, _otp_body())
    assert not [i for i in result.issues if i.field_name == "user_code"]


def test_initiator_id_keeps_its_auth_owner_on_production(registry, prod_profile, prod_partner):
    """Read live from `ekocsp.CellNumber` on production, so its status is not
    NOT_APPLICABLE -- and it must not gain a second owner."""
    result = _diagnose_prod(registry, prod_profile, prod_partner, _otp_body(initiator_id=True))
    owners = {i.rule_id for i in result.issues if i.field_name == "initiator_id"}
    assert "PAYLOAD.REQUIRED_FIELD" not in owners


def test_staging_is_unchanged(registry, profile):
    """On staging the AUTH rule reports a missing `user_code` itself, so the
    payload rule must keep stepping aside -- one symptom, one owner."""
    body = _otp_body(user_code=True)
    context = make_context(registry, profile, make_request(url=OTP_STAGING, body=body))
    owners = [i.rule_id for i in diagnose(context).issues if i.field_name == "user_code"]
    assert owners == ["AUTH.USER_CODE"], owners
