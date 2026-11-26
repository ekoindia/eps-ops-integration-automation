"""Loose evidence follows the call stated before it, across messages.

A long thread discussed an eKYC call, then weeks later an activation. The
activation was answered with the eKYC call's response and a corrected command
carrying fields from the older call: a response or a JSON body names no URL,
so it merged into whichever call won.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from app.apidocs.registry import EndpointRegistry
from app.domain.models import Message, Thread
from app.evidence.normalizer import normalize

BASE = "https://api.eko.in:25002/ekoicici/v3"
OTP = (
    f"curl --location --request POST '{BASE}/user/collection/aeps-fingpay/kyc/otp' "
    "--header 'developer_key: abc' "
    '--data \'{"initiator_id":"9999999999","aadhar":"234567890123"}\''
)
ACTIVATE = (
    f"curl --location --request PUT '{BASE}/admin/network/agent/42200006/aeps-fingpay/activate' "
    "--header 'developer_key: abc' "
    '--data \'{"initiator_id":"9999999999","modelname":"MANTRA"}\''
)
OTP_RESPONSE = (
    '{"status": 97, "message": "Invalid params", '
    '"invalid_params": {"aadhar": "Invalid Aadhaar encryption"}}'
)


@pytest.fixture(scope="module")
def endpoints():
    return EndpointRegistry.load(Path("knowledge/eps_bundle.json")).endpoints()


def _normalize(endpoints, *bodies):
    messages = tuple(Message(message_id=f"m{n}", body=b) for n, b in enumerate(bodies, 1))
    return normalize(Thread(thread_id="t", messages=messages), endpoints)


def test_an_older_calls_response_does_not_answer_the_newer_call(endpoints):
    request, response = _normalize(
        endpoints,
        f"eKYC OTP failing:\n{OTP}",
        f"The response was:\n{OTP_RESPONSE}\n"
        '{"bank_code": "SBIN", "otp_ref_id": "abc123"}',
        f"Now activation fails:\n{ACTIVATE}",
    )
    assert "activate" in request.url
    assert "bank_code" not in dict(request.body)
    assert "otp_ref_id" not in dict(request.body)
    assert response is None or response.body_field("status") != 97


def test_a_response_pasted_after_the_answered_call_still_belongs_to_it(endpoints):
    request, response = _normalize(
        endpoints,
        f"eKYC OTP failing:\n{OTP}",
        f"Now activation fails:\n{ACTIVATE}",
        'The activation response:\n{"status": 461, "message": "Please correct modelname"}',
    )
    assert "activate" in request.url
    assert response is not None and response.body_field("status") == 461


def test_typed_values_before_any_call_still_merge(endpoints):
    request, _response = _normalize(
        endpoints,
        "Our user_code: 42200006",
        f"eKYC OTP failing:\n{OTP}",
        f"Now activation fails:\n{ACTIVATE}",
    )
    assert request.field_anywhere("user_code") == "42200006"


def test_a_single_call_thread_is_untouched(endpoints):
    request, response = _normalize(
        endpoints,
        f"Activation fails:\n{ACTIVATE}",
        '{"status": 461, "message": "Please correct modelname"}\nOur user_code: 42200006',
    )
    assert request.field_anywhere("user_code") == "42200006"
    assert response is not None and response.body_field("status") == 461
