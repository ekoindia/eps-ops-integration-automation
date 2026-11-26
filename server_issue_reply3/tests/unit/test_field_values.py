"""The reviewed accepted-value table, and the three rules that read it.

The ticket behind all of this is real and the reply that went out is the
specification in reverse. A partner wrote

    Subject: UAT Blocked: Getting 461 "Incorrect model name" for
             activate-aeps-fingpay

    We are currently integrating ... in your Sandbox/UAT environment ...
    {"invalid_params": {"modelname": "Incorrect model name"}, "status": 461}
    We have tried passing: "Morpho 1300E3", "Mantra MFS100", "MANTRA_MFS100",
    "Mantra MFS110" ... Could you please let us know the exact mock string for
    modelname that is currently whitelisted?

and the draft answered

    The API rejected modelname and said so in the response: "Incorrect model
    name". Provided:
    Please correct modelname and retry.
    ... whether this request is against the staging (UAT) environment or
    production

Four separate faults in eight lines: their own error message returned to them,
a `Provided:` label with nothing after it, an environment question they had
answered in the subject line, and no answer to the question they asked -- which
was known, and written down in `CLAUDE.md`, and not anywhere the drafter could
read. This file pins the parts of that which live in the value table.
"""

from __future__ import annotations

import json
from typing import ClassVar

import pytest

from app.apidocs.field_values import FieldValueTable, load
from app.apidocs.registry import EndpointRegistry
from app.diagnosis.engine import diagnose
from app.domain.enums import Confidence, ValidationStatus
from app.domain.models import NormalizedResponse
from tests.conftest import make_context, make_request

ENDPOINT = "/admin/network/agent/{user_code}/aeps-fingpay/activate"
URL = (
    "https://staging.eko.in:25004/ekoapi/v3/admin/network/agent/"
    "36855003/aeps-fingpay/activate"
)

#: The entry as it ships, trimmed to what these tests read.
SHIPPED = {
    "reviewed": True,
    "accepted": ["MANTRA"],
    "documented_example_rejected": "Morpho 1300E3",
    "explanation": "This endpoint takes the device brand on its own.",
    "solution": "Please send modelname as MANTRA.",
}


def write_table(tmp_path, endpoints):
    path = tmp_path / "endpoint_field_values.json"
    path.write_text(json.dumps({"endpoints": endpoints}), encoding="utf-8")
    return path


def _registry(table: FieldValueTable) -> EndpointRegistry:
    registry = EndpointRegistry.from_bundle(
        {
            "apis": [
                {
                    "slug": "activate-aeps-fingpay",
                    "name": "Activate AePS Fingpay for Agent",
                    "method": "PUT",
                    "path": ENDPOINT,
                    "requestParams": [
                        {
                            "name": "modelname",
                            "type": "string",
                            "required": False,
                            "example": "Morpho 1300E3",
                        },
                        {"name": "devicenumber", "type": "string", "required": False},
                        {"name": "office_address", "type": "object", "required": False},
                    ],
                }
            ]
        }
    )
    registry.field_values = table
    return registry


def _rejected(modelname: str | None = None, **body):
    """The context and the response for a 461 naming `modelname`."""
    if modelname is not None:
        body["modelname"] = modelname
    return make_request(url=URL, method="PUT", body=body), NormalizedResponse.build(
        http_status=200,
        body={
            "status": 461,
            "invalid_params": {"modelname": "Incorrect model name"},
            "message": "Failed!Please try after some time",
        },
    )


def _issues(table, profile, modelname=None, **body):
    request, response = _rejected(modelname, **body)
    context = make_context(
        _registry(table), profile, request=request, response=response
    )
    return {i.rule_id: i for i in diagnose(context).issues}


def _table(tmp_path, entry=None, also_check=None):
    endpoint: dict = {}
    if entry is not None:
        endpoint["fields"] = {"modelname": entry}
    if also_check is not None:
        endpoint["also_check"] = also_check
    return load(write_table(tmp_path, {ENDPOINT: endpoint}))


class TestTheReviewGate:
    def test_an_unreviewed_entry_is_inert(self, tmp_path):
        assert len(_table(tmp_path, {**SHIPPED, "reviewed": False})) == 0

    def test_a_reviewed_entry_loads(self, tmp_path):
        table = _table(tmp_path, SHIPPED)
        known = table.accepted_for(ENDPOINT, "modelname")
        assert known is not None
        assert known.accepted == ("MANTRA",)
        assert known.stated == "MANTRA"

    def test_a_missing_file_degrades_rather_than_raising(self, tmp_path):
        assert len(load(tmp_path / "absent.json")) == 0

    def test_an_unreadable_file_degrades(self, tmp_path):
        path = tmp_path / "broken.json"
        path.write_text("{not json", encoding="utf-8")
        assert len(load(path)) == 0

    @pytest.mark.parametrize(
        ("entry", "why"),
        [
            ({"reviewed": True}, "neither half: nothing for either rule to say"),
            (
                {"reviewed": True, "accepted": ["MANTRA"]},
                (
                    "an accepted value with no prose -- neither sentence can be "
                    "generated without inventing the reason it is the answer"
                ),
            ),
            (
                {**SHIPPED, "accepted": [""]},
                "a blank accepted value would print an empty 'Please use:'",
            ),
        ],
    )
    def test_a_malformed_entry_is_dropped_not_trusted(self, tmp_path, entry, why):
        assert len(_table(tmp_path, entry)) == 0, why

    def test_a_rejected_example_alone_is_a_complete_entry(self, tmp_path):
        """The state that makes the our-end refusal reachable: we know our page
        is wrong and cannot say what works. Not an unfinished entry."""
        table = _table(
            tmp_path,
            {"reviewed": True, "documented_example_rejected": "Morpho 1300E3"},
        )
        known = table.accepted_for(ENDPOINT, "modelname")
        assert known is not None and not known.accepted

    def test_the_shipped_table_has_been_reviewed(self):
        """Not a style check: an unreviewed table means the feature is silently
        off, and nothing else would say so."""
        table = load()
        assert len(table) > 0
        known = table.accepted_for(ENDPOINT, "modelname")
        assert known is not None, "the modelname entry is what the file opened with"
        assert "MANTRA" in known.accepted


class TestTheAnswerTheTicketAsked:
    def test_the_accepted_value_is_stated(self, tmp_path, profile):
        issues = _issues(_table(tmp_path, SHIPPED), profile, modelname="Mantra MFS110")
        found = issues["PAYLOAD.KNOWN_VALUE"]
        assert found.expected_value == "MANTRA"
        assert found.confidence is Confidence.CONFIRMED
        assert found.provided_value == "Mantra MFS110"

    def test_it_answers_even_when_the_request_was_never_pasted(self, tmp_path, profile):
        """The shape of the real ticket: a response and no request.

        This is the whole reason the finding is not gated on seeing their value.
        The API named the field; what it accepts does not depend on what they
        sent.
        """
        issues = _issues(_table(tmp_path, SHIPPED), profile)
        assert issues["PAYLOAD.KNOWN_VALUE"].expected_value == "MANTRA"
        assert issues["PAYLOAD.KNOWN_VALUE"].provided_value is None

    def test_the_generic_rule_stands_down(self, tmp_path, profile):
        """One symptom, one owner. `PAYLOAD.API_REJECTED_FIELD` reports the same
        field and can say nothing more about it, and `_dedupe` keys on
        `(rule_id, field)` so it would not have collapsed the pair."""
        issues = _issues(_table(tmp_path, SHIPPED), profile, modelname="Mantra MFS110")
        assert "PAYLOAD.API_REJECTED_FIELD" not in issues

    def test_the_generic_rule_still_owns_a_field_the_table_cannot_answer(
        self, tmp_path, profile
    ):
        issues = _issues(FieldValueTable(), profile, modelname="Mantra MFS110")
        assert "PAYLOAD.KNOWN_VALUE" not in issues
        assert issues["PAYLOAD.API_REJECTED_FIELD"].provided_value == "Mantra MFS110"

    def test_an_accepted_value_is_not_reported_as_wrong(self, tmp_path, profile):
        """`MANTRA` is on record as working, so a 461 naming `modelname` on a
        request carrying it is about something else. Reporting it would tell a
        partner to change a value we know works -- and `CLAUDE.md` records
        `modelname: "MANTRA"` as accepted, twice, with 'do not "fix" it'."""
        issues = _issues(_table(tmp_path, SHIPPED), profile, modelname="MANTRA")
        assert "PAYLOAD.KNOWN_VALUE" not in issues
        assert "PAYLOAD.API_REJECTED_FIELD" not in issues

    def test_case_is_not_the_mistake_this_reports(self, tmp_path, profile):
        issues = _issues(_table(tmp_path, SHIPPED), profile, modelname="Mantra")
        assert "PAYLOAD.KNOWN_VALUE" not in issues


class TestWhenOurOwnExampleIsRefused:
    def test_the_finding_is_about_us_not_the_request(self, tmp_path, profile):
        issues = _issues(_table(tmp_path, SHIPPED), profile, modelname="Morpho 1300E3")
        found = issues["PAYLOAD.DOCUMENTED_EXAMPLE_REJECTED"]
        # NOT_APPLICABLE: nothing in their request is wrong, they followed the
        # page. Same status `SERVICE.ADVISORY` carries, for the same reason.
        assert found.status is ValidationStatus.NOT_APPLICABLE
        assert found.provided_value == "Morpho 1300E3"

    def test_it_is_silent_where_no_reviewer_recorded_the_defect(self, tmp_path, profile):
        """The `prod_029` regression, and the reason this rule is not derived.

        The first cut compared the rejected value against the endpoint spec's
        own `example` for every field on every endpoint. `pan: ABCDE1234F` is
        the documented example of a PAN and is nobody's PAN, so the
        PAN-verification API rejecting it says nothing about our documentation
        -- and the rule reported our page as broken on a real golden case. Here
        the same *shape* of input, with no reviewed entry behind it, says
        nothing.
        """
        entry = {"reviewed": True, "accepted": ["MANTRA"], **SHIPPED}
        del entry["documented_example_rejected"]
        issues = _issues(_table(tmp_path, entry), profile, modelname="Morpho 1300E3")
        assert "PAYLOAD.DOCUMENTED_EXAMPLE_REJECTED" not in issues

    def test_it_is_silent_when_their_value_was_never_shown_to_us(
        self, tmp_path, profile
    ):
        issues = _issues(_table(tmp_path, SHIPPED), profile)
        assert "PAYLOAD.DOCUMENTED_EXAMPLE_REJECTED" not in issues


class TestTheOurEndRefusal:
    """Where our documentation misled them and we cannot say what works.

    The standing owner rule applies in full: there is nothing to tell the
    partner to change, and a reply listing corrections would be false with the
    authority of support.
    """

    @staticmethod
    def _draft(table, profile, modelname):
        from app.drafting.drafter import build_draft

        request, response = _rejected(modelname)
        context = make_context(
            _registry(table), profile, request=request, response=response
        )
        return build_draft(context, diagnose(context), subject="Re: 461")

    def test_it_refuses_when_no_accepted_value_is_on_record(self, tmp_path, profile):
        table = _table(
            tmp_path,
            {"reviewed": True, "documented_example_rejected": "Morpho 1300E3"},
        )
        draft = self._draft(table, profile, "Morpho 1300E3")
        assert draft.refusal_code == "our_end"
        assert draft.body == ""

    def test_it_answers_when_one_is(self, tmp_path, profile):
        """The narrow reading of the standing rule, and the reason for it.

        "Send this instead; our page is wrong and we are correcting it" implies
        no work nobody did, and will not fail on retry -- so neither half of the
        rule's own justification holds. `CLAUDE.md` argues the same way about
        this very endpoint: a blanket our-end advisory on it was reviewed
        **false** because it "would remove the project's highest-value drafting
        path".
        """
        draft = self._draft(_table(tmp_path, SHIPPED), profile, "Morpho 1300E3")
        assert draft.refusal_code == ""
        assert "MANTRA" in draft.body


class TestOtherKnownCauses:
    ENTRY: ClassVar[dict] = {
        "reviewed": True,
        "status": 461,
        "field": "office_address.state_id",
        "owned_when": ["office_address"],
        "summary": "state_id must be the numeric id from the Get States API.",
        "detail": "It was the confirmed cause of an earlier 461 here.",
    }

    def test_it_is_offered_when_we_cannot_check_it(self, tmp_path, profile):
        issues = _issues(_table(tmp_path, also_check=[self.ENTRY]), profile)
        found = issues["PAYLOAD.ALSO_CHECK"]
        # UNCONFIRMED, not a correction: `production_status_codes.json` says 461
        # corroborates nothing, and this never claims the cause.
        assert found.status is ValidationStatus.UNCONFIRMED
        assert found.confidence is Confidence.UNCONFIRMED
        assert "Get States" in found.explanation

    def test_it_stays_silent_where_a_real_rule_can_judge_it(self, tmp_path, profile):
        """`PAYLOAD.LOOKUP_ID` owns a `state_id` it can actually see. One symptom
        with two owners is how a reply says two different things about one
        field."""
        issues = _issues(
            _table(tmp_path, also_check=[self.ENTRY]),
            profile,
            office_address={"state_id": "14"},
        )
        assert "PAYLOAD.ALSO_CHECK" not in issues

    def test_a_header_owner_is_recognised(self, tmp_path, profile):
        entry = {
            **self.ENTRY,
            "field": "form-data",
            "owned_when": ["header:content-type"],
        }
        table = _table(tmp_path, also_check=[entry])
        request, response = _rejected()
        from dataclasses import replace

        with_header = replace(
            request, headers=(("content-type", "application/json"),)
        )
        context = make_context(
            _registry(table), profile, request=with_header, response=response
        )
        assert not any(
            i.rule_id == "PAYLOAD.ALSO_CHECK" for i in diagnose(context).issues
        )

    def test_it_is_silent_on_a_status_the_partner_did_not_report(
        self, tmp_path, profile
    ):
        entry = {**self.ENTRY, "status": 1297}
        issues = _issues(_table(tmp_path, also_check=[entry]), profile)
        assert "PAYLOAD.ALSO_CHECK" not in issues

    def test_it_is_not_listed_as_something_the_partner_must_send(
        self, tmp_path, profile
    ):
        """It names no artefact anybody could send. Listed under missing
        information it read "form-data: could not be confirmed from available
        evidence", which is a question nobody can act on."""
        request, response = _rejected()
        context = make_context(
            _registry(_table(tmp_path, also_check=[self.ENTRY])),
            profile,
            request=request,
            response=response,
        )
        result = diagnose(context)
        assert not any("state_id" in note for note in result.missing_information)
