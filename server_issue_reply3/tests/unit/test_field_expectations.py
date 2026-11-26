"""The reviewed field-expectation table, and the rule that reads it.

The gate is the design: a derivation from prose and example values is exactly
how an invented constraint reaches a partner. These tests pin that an entry is
inert until a human has said otherwise, and that the shapes stay narrow.
"""

from __future__ import annotations

import json

import pytest

from app.apidocs.field_expectations import FieldExpectation, FieldExpectationTable, load
from app.apidocs.registry import EndpointRegistry
from app.diagnosis.engine import diagnose
from app.domain.enums import Confidence
from tests.conftest import good_headers, make_context, make_request

ENDPOINT = "/admin/network/agent/{user_code}/aeps-fingpay/activate"
URL = "https://staging.eko.in:25004/ekoapi/v3/admin/network/agent/36855003/aeps-fingpay/activate"


def write_table(tmp_path, entries):
    path = tmp_path / "field_expectations.json"
    path.write_text(json.dumps({"fields": entries}), encoding="utf-8")
    return path


class TestTheReviewGate:
    def test_an_unreviewed_entry_is_inert(self, tmp_path):
        path = write_table(
            tmp_path,
            [
                {
                    "endpoint": ENDPOINT,
                    "field": "shop_type",
                    "path": ["shop_type"],
                    "shape": "lookup_id",
                    "lookup_api": "Get Shop Types",
                    "reviewed": False,
                }
            ],
        )
        assert len(load(path)) == 0

    def test_a_reviewed_entry_loads(self, tmp_path):
        path = write_table(
            tmp_path,
            [
                {
                    "endpoint": ENDPOINT,
                    "field": "shop_type",
                    "path": ["shop_type"],
                    "shape": "lookup_id",
                    "lookup_api": "Get Shop Types",
                    "reviewed": True,
                }
            ],
        )
        table = load(path)
        assert len(table) == 1
        assert table.for_endpoint(ENDPOINT)[0].label == "shop_type"

    def test_a_missing_file_degrades_rather_than_raising(self, tmp_path):
        assert len(load(tmp_path / "absent.json")) == 0

    def test_an_unreadable_file_degrades(self, tmp_path):
        path = tmp_path / "broken.json"
        path.write_text("{not json", encoding="utf-8")
        assert len(load(path)) == 0

    @pytest.mark.parametrize(
        "entry",
        [
            # A length of zero reached the real file once, from a pattern that
            # matched the `0` inside "max 100 characters".
            {"shape": "length", "length": 0},
            {"shape": "length", "length": -1},
            {"shape": "nonsense"},
            {"shape": "lookup_id"},  # names no API, so no call to hand over
        ],
    )
    def test_a_malformed_entry_is_dropped_not_trusted(self, tmp_path, entry):
        path = write_table(
            tmp_path,
            [{"endpoint": ENDPOINT, "path": ["x"], "reviewed": True, **entry}],
        )
        assert len(load(path)) == 0

    def test_the_shipped_table_has_been_reviewed(self):
        """Not a style check: an unreviewed table means the whole feature is
        silently off, and nothing else would say so."""
        table = load()
        assert len(table) > 0
        assert any(e.shape == "lookup_id" for e in table.expectations)


class TestFieldShapes:
    @staticmethod
    def _registry(expectations):
        registry = EndpointRegistry.from_bundle(
            {
                "apis": [
                    {
                        "slug": "activate",
                        "method": "PUT",
                        "path": ENDPOINT,
                        "requestParams": [
                            {"name": "aadhar", "type": "string", "required": False},
                            {"name": "ifsc", "type": "string", "required": False},
                            {"name": "latlong", "type": "string", "required": False},
                            {"name": "office_address", "type": "object", "required": False},
                        ],
                    }
                ]
            }
        )
        registry.field_expectations = FieldExpectationTable.of(expectations)
        return registry

    def _run(self, profile, expectations, body):
        context = make_context(
            self._registry(expectations),
            profile,
            make_request(url=URL, method="PUT", headers=good_headers(), body=body),
        )
        return diagnose(context)

    DIGITS = (
        FieldExpectation(endpoint=ENDPOINT, path=("aadhar",), shape="digits", length=12),
    )
    LENGTH = (FieldExpectation(endpoint=ENDPOINT, path=("ifsc",), shape="length", length=11),)
    LATLONG = (FieldExpectation(endpoint=ENDPOINT, path=("latlong",), shape="latlong"),)

    def test_a_short_digit_value_is_confirmed_wrong(self, profile):
        issue = self._run(profile, self.DIGITS, {"aadhar": "27314627805"}).by_rule(
            "PAYLOAD.FIELD_SHAPE"
        )[0]
        assert issue.confidence is Confidence.CONFIRMED
        assert "12 digits" in issue.explanation
        assert "11" in issue.explanation

    def test_a_correct_digit_value_passes(self, profile):
        assert not self._run(profile, self.DIGITS, {"aadhar": "200000008057"}).has_rule(
            "PAYLOAD.FIELD_SHAPE"
        )

    def test_letters_where_digits_are_documented(self, profile):
        issue = self._run(profile, self.DIGITS, {"aadhar": "ABCD12345678"}).by_rule(
            "PAYLOAD.FIELD_SHAPE"
        )[0]
        assert "digits only" in issue.explanation

    def test_an_exact_length(self, profile):
        assert self._run(profile, self.LENGTH, {"ifsc": "KKBK000596"}).has_rule(
            "PAYLOAD.FIELD_SHAPE"
        )
        assert not self._run(profile, self.LENGTH, {"ifsc": "KKBK0005960"}).has_rule(
            "PAYLOAD.FIELD_SHAPE"
        )

    @pytest.mark.parametrize(
        ("value", "wrong"),
        [
            ("26.2318,78.2207", False),
            ("26.2318, 78.2207", False),  # a map viewer adds the space
            ("-26.2318,78.2207", False),
            ("26.2318 78.2207", True),  # no comma
            ("Gwalior", True),
        ],
    )
    def test_latlong(self, profile, value, wrong):
        result = self._run(profile, self.LATLONG, {"latlong": value})
        assert result.has_rule("PAYLOAD.FIELD_SHAPE") is wrong

    def test_a_field_that_was_not_sent_is_not_reported_here(self, profile):
        """That is RequiredFieldRule's finding, and it makes it once."""
        assert not self._run(profile, self.DIGITS, {"ifsc": "KKBK0005960"}).has_rule(
            "PAYLOAD.FIELD_SHAPE"
        )

    def test_an_endpoint_with_no_reviewed_entries_says_nothing(self, profile):
        assert not self._run(profile, (), {"aadhar": "1"}).has_rule("PAYLOAD.FIELD_SHAPE")

    def test_a_nested_leaf_is_reachable(self, profile):
        expectations = (
            FieldExpectation(
                endpoint=ENDPOINT, path=("office_address", "pincode"), shape="digits", length=6
            ),
        )
        issue = self._run(
            profile, expectations, {"office_address": {"pincode": "4740"}}
        ).by_rule("PAYLOAD.FIELD_SHAPE")[0]
        assert issue.field_name == "office_address.pincode"

    def test_an_object_is_never_judged_as_a_scalar(self, profile):
        """The expectation belongs to a leaf; handed the whole object it must
        say nothing rather than stringify it."""
        expectations = (
            FieldExpectation(
                endpoint=ENDPOINT, path=("office_address",), shape="digits", length=6
            ),
        )
        assert not self._run(
            profile, expectations, {"office_address": {"pincode": "474006"}}
        ).has_rule("PAYLOAD.FIELD_SHAPE")

    def test_lookup_id_is_left_to_its_own_rule(self, profile):
        """One finding per fault: `LookupIdRule` also supplies the call to make."""
        expectations = (
            FieldExpectation(
                endpoint=ENDPOINT,
                path=("office_address", "state_id"),
                shape="lookup_id",
                lookup_api="Get States",
            ),
        )
        result = self._run(
            profile, expectations, {"office_address": {"state_id": "Madhya Pradesh"}}
        )
        assert not result.has_rule("PAYLOAD.FIELD_SHAPE")
        assert result.has_rule("PAYLOAD.LOOKUP_ID")
