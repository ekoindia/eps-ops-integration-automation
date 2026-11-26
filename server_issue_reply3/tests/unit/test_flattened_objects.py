"""An object parameter sent as separate fields is not "missing".

A PHP wrapper sent `office_address` as `office_address_line`,
`office_address_city`, ... and the reply told the partner both address objects
were missing -- every part of which they had sent, on a call that had got past
validation to a bank-name error.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from app.apidocs.registry import EndpointRegistry
from app.curlgen.builder import build_pair
from app.diagnosis.context import build_context
from app.diagnosis.engine import diagnose
from app.domain.enums import Confidence, IssueCode
from tests.conftest import FIXTURE_CREDENTIALS, good_headers, make_request

URL = "https://staging.eko.in:25004/ekoapi/v3/admin/network/agent/20810200/aeps-fingpay/activate"


@pytest.fixture(scope="module")
def bundle():
    return EndpointRegistry.load(Path("knowledge/eps_bundle.json"))


def _context(bundle, profile, parts):
    body = {k: FIXTURE_CREDENTIALS[k] for k in ("initiator_id", "user_code")}
    for prefix in ("office_address", "address_as_per_proof"):
        body.update({f"{prefix}_{key}": "x" for key in parts})
    request = make_request(url=URL, method="PUT", headers=good_headers(), body=body)
    return build_context(request=request, profile=profile, registry=bundle)


ALL_PARTS = ("line", "city", "state", "state_id", "pincode")


def test_sent_as_parts_is_a_shape_note_not_missing(bundle, profile):
    result = diagnose(_context(bundle, profile, ALL_PARTS))
    found = [i for i in result.issues if i.field_name == "office_address"]
    assert [i.issue_code for i in found] == [IssueCode.WRONG_FIELD_SHAPE]
    assert found[0].confidence is Confidence.LIKELY


def test_the_parts_are_not_also_called_undocumented(bundle, profile):
    result = diagnose(_context(bundle, profile, ALL_PARTS))
    for issue in result.by_rule("PAYLOAD.UNDOCUMENTED_FIELD"):
        assert "office_address_" not in (issue.provided_value or "")
        assert not issue.field_name.startswith("office_address_")


def test_two_stray_parts_are_not_an_address(bundle, profile):
    """At least half the documented keys must be present."""
    result = diagnose(_context(bundle, profile, ("city", "pincode")))
    codes = [i.issue_code for i in result.issues if i.field_name == "office_address"]
    assert codes == [IssueCode.MISSING_REQUIRED_FIELD]


def test_the_corrected_command_does_not_call_it_absent(bundle, profile):
    context = _context(bundle, profile, ALL_PARTS)
    pair = build_pair(context, diagnose(context))
    assert "office_address added (required by the documentation)" not in pair.changes
    assert "address_as_per_proof added (required by the documentation)" not in pair.changes
