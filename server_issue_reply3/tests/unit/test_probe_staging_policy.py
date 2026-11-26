"""BUG-API-002: the manual staging survey obeys the execution policy.

`scripts/probe_staging.py` used to carry its own seven "unsafe" paths plus
`/admin/`. It now reads `config/execution_policy.json` and surveys only
`side_effect: NONE`. These tests hold that the survey never became less safe
than the list it replaced, and still does its job.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from app.domain.enums import BillingClass, SideEffect
from app.execution.policy import load
from tests.unit.probe_support import REGISTRY

sys.path.insert(0, str(Path("scripts").resolve()))
import probe_staging

#: The list the script carried before, verbatim. Every one must still be skipped.
RETIRED_UNSAFE_PATHS = (
    "/tools/kyc/mobile/otp",
    "/tools/kyc/pan/bulk",
    "/tools/kyc/bank-account/bulk",
    "/tools/kyc/digilocker",
    "/user/network/eps-agent",
    "/customer/payment/refund/{tid}",
    "/customer/payment/refund/{tid}/otp",
)


def _spec(path: str):
    return next(s for s in REGISTRY.endpoints() if s.path == path)


@pytest.mark.parametrize("path", RETIRED_UNSAFE_PATHS)
def test_every_path_the_old_list_skipped_is_still_skipped(path):
    assert probe_staging.survey_skip_reason(_spec(path)) is not None


def test_every_admin_endpoint_is_still_skipped():
    admin = [s for s in REGISTRY.endpoints() if s.path.startswith("/admin/")]
    assert admin
    for spec in admin:
        assert probe_staging.survey_skip_reason(spec) is not None, spec.path


@pytest.mark.parametrize(
    "path",
    [
        "/customer/payment/dmt-fino",          # money transfer
        "/customer/payment/bbps",              # bill payment
        "/tools/kyc/bank-account/sync",        # penny drop: moves Rs 1
        "/user/collection/aeps-fingpay/kyc/otp",  # OTP to a real phone
        "/customer/collection/aeps-fingpay/cash-withdrawl/{customer_id}",
    ],
)
def test_money_movers_and_message_senders_are_skipped(path):
    """Tighter than before: the old list let these through."""
    assert probe_staging.survey_skip_reason(_spec(path)) is not None


def test_a_paid_read_only_verification_is_still_surveyed():
    """The survey's job: CHARGED verifications, on UAT, by an owner."""
    assert probe_staging.survey_skip_reason(_spec("/tools/kyc/pan-lite")) is None


def test_an_endpoint_the_policy_does_not_list_is_skipped():
    from app.execution.policy import ExecutionPolicy

    empty = ExecutionPolicy.empty()
    assert probe_staging.survey_skip_reason(_spec("/tools/kyc/pan-lite"), empty) is not None


def test_the_script_keeps_no_list_of_its_own():
    source = Path("scripts/probe_staging.py").read_text(encoding="utf-8")
    assert "UNSAFE_PATHS" not in source and "UNSAFE_PREFIXES" not in source


def test_every_charged_otp_or_batch_call_is_marked_as_doing_something():
    """The review BUG-API-002 needed: CHARGED entries record their real effect."""
    policy = load()
    for key, entry in policy.entries.items():
        if entry.billing is not BillingClass.CHARGED:
            continue
        if "/otp" in entry.path or "/bulk" in entry.path or entry.path.endswith("/digilocker"):
            assert entry.side_effect is not SideEffect.NONE, key


def test_the_script_loads_the_repository_policy_from_any_directory():
    assert probe_staging.POLICY.counts()["entries"] == 75
