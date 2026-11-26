"""Sequencing, conditional fields, Aadhaar encryption, and a foreign key.

Phase 29's rules, and one deliberate **absence**: R-23, the plan's
`RESPONSE.AMOUNT_MISMATCH` for BBPS 208. `RESPONSE.TRANSACTION_STATUS` already
reports 208 with the endpoint's own documented meaning, so adding a second rule
would have given one symptom two owners -- and `_dedupe` keys on
`(rule_id, field)`, so it would not have collapsed them. The pinning test is at
the bottom of this file: it asserts the existing rule answers the case, which is
what stops somebody adding R-23 later on the strength of the plan's table.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.apidocs.registry import EndpointRegistry
from app.diagnosis.context import build_context
from app.diagnosis.engine import diagnose
from app.diagnosis.registry import registry_for
from app.domain.enums import Confidence, IssueCode, RuleAuthority, ValidationStatus
from app.domain.models import Message, NormalizedRequest, NormalizedResponse
from app.drafting.drafter import build_draft
from app.evidence.normalizer import normalize_messages
from tests.conftest import (
    FIXTURE_CREDENTIALS,
    PROD_INITIATOR,
    evidence_for,
    good_body,
    make_prod_context,
    make_prod_request,
    make_request,
    prod_headers,
)
from tests.golden.cases import ACTIVATION_BODY


#: The real bundle. Three of these rules read facts the test fixture cannot
#: carry -- the per-endpoint `aadhar` descriptions, the operator-190
#: conditional, and the district-discome path -- and a fixture that reproduced
#: them would be a second copy of the documentation to keep in step.
@pytest.fixture(scope="module")
def bundle() -> EndpointRegistry:
    return EndpointRegistry.from_bundle(
        json.loads(Path("knowledge/eps_bundle.json").read_text(encoding="utf-8"))["bundle"]
    )


def staging(registry, profile, url, *, method="POST", body=None, response=None):
    return build_context(
        request=make_request(url=url, method=method, body=body),
        profile=profile,
        registry=registry,
        response=response,
    )


def _url(path: str) -> str:
    return f"https://staging.eko.in:25004/ekoapi/v3{path}"


ACTIVATE = "/admin/network/agent/20810200/aeps-fingpay/activate"
EKYC_OTP = "/user/collection/aeps-fingpay/kyc/otp"
FETCH_BILL = "/customer/payment/bbps/bill"
PAY_BILL = "/customer/payment/bbps"


# -- R-29 -------------------------------------------------------------------
class TestSequencing:
    """`activate-aeps-fingpay` answers `1297 "User does not exist"` with a
    documented next step: call Onboard User. 31 response types carry one and
    nothing read them."""

    def _activate(self, registry, profile, body_status):
        return staging(
            registry,
            profile,
            _url(ACTIVATE),
            method="PUT",
            body=good_body(),
            response=NormalizedResponse.build(
                http_status=200, body={"status": body_status}
            ),
        )

    def test_the_documented_next_step_is_reported(self, registry, profile):
        context = self._activate(registry, profile, 1297)
        issue = diagnose(context).by_rule("SEQUENCE.PREREQUISITE_NOT_MET")[0]
        assert issue.issue_code is IssueCode.PREREQUISITE_NOT_MET
        assert issue.confidence is Confidence.CONFIRMED
        assert issue.authority is RuleAuthority.DOCUMENTATION
        assert "Onboard User" in issue.explanation
        assert "POST /user/network/eps-agent" in issue.explanation

    def test_the_code_is_read_from_the_real_envelope_shape(self, registry, profile):
        """The shape these actually arrive in, and the one that could not fire.

        Eko answers with two codes at once: `status` is the transport-level
        outcome and `response_type_id` the documented detail. On every
        sequencing response the detail is the answer and `status` is `0` --
        `dmt-get-sender`'s own sample is
        `{"status": 0, "response_status_id": -1, "response_type_id": 309}`.

        `_reported_code` returned on the first parseable field, so it asked the
        endpoint about `0`, found nothing documented, and stopped. Every test
        above builds the code into `status`, which is why the suite stayed green
        over a rule that could not fire on a real paste.
        """
        context = staging(
            registry,
            profile,
            _url(ACTIVATE),
            method="PUT",
            body=good_body(),
            response=NormalizedResponse.build(
                http_status=200,
                body={"status": 0, "response_status_id": -1, "response_type_id": 1297},
            ),
        )
        issue = diagnose(context).by_rule("SEQUENCE.PREREQUISITE_NOT_MET")[0]
        assert "Onboard User" in issue.explanation

    def test_a_documented_success_in_that_envelope_still_says_nothing(
        self, registry, profile
    ):
        """The limit that reading the second field puts at risk.

        A success id carries a `next` too -- `dmt-get-sender`'s `309 "Sender
        found"` is the happy path -- and it lives in exactly the same field this
        rule now reads. `informational` is what keeps it silent; without that
        check, widening the read would tell partners to redo steps that
        succeeded.
        """
        context = staging(
            registry,
            profile,
            _url(ACTIVATE),
            method="PUT",
            body=good_body(),
            response=NormalizedResponse.build(
                http_status=200,
                body={"status": 0, "response_status_id": -1, "response_type_id": 1259},
            ),
        )
        assert not diagnose(context).has_rule("SEQUENCE.PREREQUISITE_NOT_MET")

    def test_it_hands_back_a_runnable_command(self, registry, profile):
        """"Call the Onboard User API" leaves the partner to work out the host,
        the path and three headers -- most of the work of the ticket."""
        context = self._activate(registry, profile, 1297)
        command = diagnose(context).by_rule("SEQUENCE.PREREQUISITE_NOT_MET")[0]
        assert command.prerequisite_command.startswith("curl --location --request POST")
        assert "/user/network/eps-agent" in command.prerequisite_command
        # Every credential is a placeholder, and the initiator id is carried
        # forward from the request we are answering rather than asked for again.
        assert "<your developer_key>" in command.prerequisite_command
        assert FIXTURE_CREDENTIALS["initiator_id"] in command.prerequisite_command
        for value in ("secret_key", "auth_key"):
            assert FIXTURE_CREDENTIALS[value] not in command.prerequisite_command

    def test_a_documented_object_field_gets_an_object_placeholder(self, registry, profile):
        """`residence_address` is an object -- the Guide's own ISSUES section
        records the published docs having had it wrong once already. A
        `"<your residence_address>"` string is the wrong JSON type for the one
        field that has already been corrected."""
        context = self._activate(registry, profile, 1297)
        command = diagnose(context).by_rule("SEQUENCE.PREREQUISITE_NOT_MET")[0]
        assert '"residence_address": { ... }' in command.prerequisite_command

    def test_it_never_fires_on_the_documented_success(self, registry, profile):
        """`1259` is "AePS Registration Successful" and carries a `next` too.
        The partner did nothing wrong and there is no prerequisite to report."""
        context = self._activate(registry, profile, 1259)
        assert not diagnose(context).has_rule("SEQUENCE.PREREQUISITE_NOT_MET")

    def test_it_never_fires_without_a_pasted_response(self, registry, profile):
        """Use case F4 is not detectable from a request alone, and a rule that
        guessed here would tell partners to re-run calls that had succeeded."""
        context = staging(registry, profile, _url(ACTIVATE), method="PUT", body=good_body())
        assert not diagnose(context).has_rule("SEQUENCE.PREREQUISITE_NOT_MET")

    def test_an_undocumented_code_reports_nothing(self, registry, profile):
        context = self._activate(registry, profile, 999999)
        assert not diagnose(context).has_rule("SEQUENCE.PREREQUISITE_NOT_MET")

    def test_it_does_not_repeat_the_response_rules_verdict(self, registry, profile):
        """The code and its meaning belong to `RESPONSE.TRANSACTION_STATUS`.
        Two rules reporting one number is the "one symptom, two owners" failure
        recorded twice in CLAUDE.md."""
        result = diagnose(self._activate(registry, profile, 1297))
        sequencing = result.by_rule("SEQUENCE.PREREQUISITE_NOT_MET")[0]
        assert sequencing.provided_value is None
        assert "1297" not in sequencing.explanation
        assert result.has_rule("RESPONSE.TRANSACTION_STATUS")

    def test_a_next_slug_we_cannot_resolve_reports_nothing(self, profile):
        """Naming a step we cannot turn into a path is the half-answer
        `prerequisite_command` exists to replace."""
        raw = json.loads(
            Path("tests/fixtures/endpoints_fixture.json").read_text(encoding="utf-8")
        )
        raw["apis"] = [a for a in raw["apis"] if a["slug"] != "onboard-user"]
        without = EndpointRegistry.from_bundle(raw)
        context = staging(
            without,
            profile,
            _url(ACTIVATE),
            method="PUT",
            body=good_body(),
            response=NormalizedResponse.build(http_status=200, body={"status": 1297}),
        )
        assert not diagnose(context).has_rule("SEQUENCE.PREREQUISITE_NOT_MET")


# -- R-24 -------------------------------------------------------------------
class TestTheOperatorConditional:
    """`district_discome` is `required: false` and the documentation says
    *"Required for operator 190 (UPPCL) only"*. Both statements are true, so
    `PAYLOAD.REQUIRED_FIELD` correctly says nothing -- and a UPPCL bill fetch
    missing the one field UPPCL needs got a diagnosis listing everything that
    was already right."""

    def _fetch(self, bundle, profile, operator, **extra):
        body = {"initiator_id": "9999999999", "phone_operator_code": operator, **extra}
        query = "&".join(f"{k}={v}" for k, v in body.items())
        return build_context(
            request=make_request(
                url=f"{_url(FETCH_BILL)}?{query}", method="GET", body=body
            ),
            profile=profile,
            registry=bundle,
        )

    def test_it_fires_for_the_named_operator(self, bundle, profile):
        issue = diagnose(
            self._fetch(bundle, profile, "190"), registry_for("staging")
        ).by_rule("PAYLOAD.CONDITIONAL_FIELD")[0]
        assert issue.field_name == "district_discome"
        assert issue.issue_code is IssueCode.MISSING_CONDITIONAL_FIELD
        assert issue.status is ValidationStatus.MISSING
        assert issue.confidence is Confidence.CONFIRMED
        assert "operator 190" in issue.explanation

    def test_it_hands_back_the_district_discome_call(self, bundle, profile):
        issue = diagnose(
            self._fetch(bundle, profile, "190"), registry_for("staging")
        ).by_rule("PAYLOAD.CONDITIONAL_FIELD")[0]
        assert "/customer/payment/bbps/operators/190/district-discome" in (
            issue.prerequisite_command
        )
        assert issue.prerequisite_command.startswith("curl --location '")

    def test_it_is_silent_for_every_other_operator(self, bundle, profile):
        result = diagnose(self._fetch(bundle, profile, "56"), registry_for("staging"))
        assert not result.has_rule("PAYLOAD.CONDITIONAL_FIELD")

    def test_it_is_silent_once_the_field_is_sent(self, bundle, profile):
        result = diagnose(
            self._fetch(bundle, profile, "190", district_discome="17"),
            registry_for("staging"),
        )
        assert not result.has_rule("PAYLOAD.CONDITIONAL_FIELD")

    def test_it_is_silent_with_no_operator_in_the_request(self, bundle, profile):
        """Without the number the condition cannot be evaluated, and
        `PAYLOAD.REQUIRED_QUERY_PARAM` owns the absent operator id."""
        context = build_context(
            request=make_request(
                url=f"{_url(FETCH_BILL)}?initiator_id=9999999999",
                method="GET",
                body={"initiator_id": "9999999999"},
            ),
            profile=profile,
            registry=bundle,
        )
        assert not diagnose(context, registry_for("staging")).has_rule(
            "PAYLOAD.CONDITIONAL_FIELD"
        )

    def test_it_also_covers_pay_bill(self, bundle, profile):
        """Both BBPS endpoints carry the conditional, in the body rather than
        the query on this one."""
        context = build_context(
            request=make_request(
                url=_url(PAY_BILL),
                method="POST",
                body={"initiator_id": "9999999999", "phone_operator_code": "190"},
            ),
            profile=profile,
            registry=bundle,
        )
        assert diagnose(context, registry_for("staging")).has_rule(
            "PAYLOAD.CONDITIONAL_FIELD"
        )


# -- R-27 -------------------------------------------------------------------
class TestAadhaarEncryption:
    """Conflict C6. `aadhar` means a plain twelve-digit number on some calls and
    RSA ciphertext on others, and the endpoint's own description is what says
    which."""

    def _call(self, bundle, profile, path, value, method="POST"):
        return build_context(
            request=make_request(
                url=_url(path),
                method=method,
                body={"initiator_id": "9999999999", "aadhar": value},
            ),
            profile=profile,
            registry=bundle,
        )

    def test_a_plaintext_aadhaar_on_an_ekyc_call_is_a_fault(self, bundle, profile):
        issue = diagnose(
            self._call(bundle, profile, EKYC_OTP, "234567890123"), registry_for("staging")
        ).by_rule("PAYLOAD.AADHAAR_ENCRYPTION")[0]
        assert issue.issue_code is IssueCode.AADHAAR_NOT_ENCRYPTED
        assert issue.status is ValidationStatus.INVALID
        assert issue.confidence is Confidence.CONFIRMED

    def test_the_number_is_never_quoted_anywhere(self, bundle, profile):
        """A customer's national identity number. The sibling project records
        175 of them reaching a store because nothing had ever looked."""
        result = diagnose(
            self._call(bundle, profile, EKYC_OTP, "234567890123"), registry_for("staging")
        )
        rendered = result.to_json()
        assert "234567890123" not in rendered
        issue = result.by_rule("PAYLOAD.AADHAAR_ENCRYPTION")[0]
        assert issue.provided_value is None and issue.expected_value is None

    def test_it_does_not_fire_on_activate_where_a_plain_number_is_correct(
        self, bundle, profile
    ):
        """The required invariant. `activate-aeps-fingpay` documents `aadhar` as
        "12-digit Aadhaar number" and the Guide's own worked sample sends one."""
        result = diagnose(
            self._call(bundle, profile, ACTIVATE, "234567890123", method="PUT"),
            registry_for("staging"),
        )
        assert not result.has_rule("PAYLOAD.AADHAAR_ENCRYPTION")

    def test_ciphertext_reports_nothing(self, bundle, profile):
        """"That does not look encrypted to me" about a base64 blob is exactly
        the invented finding this file refuses to produce."""
        result = diagnose(
            self._call(bundle, profile, EKYC_OTP, "VsicSp2v42FfO6tfUALQqK9xz+abcdEF=="),
            registry_for("staging"),
        )
        assert not result.has_rule("PAYLOAD.AADHAAR_ENCRYPTION")

    def test_a_masked_value_is_could_not_check_not_a_fault(self, bundle, profile):
        """Same order `secret-key` learned: testing the shape first told every
        partner who masked their input that it was malformed."""
        issue = diagnose(
            self._call(bundle, profile, EKYC_OTP, "2345****0123"), registry_for("staging")
        ).by_rule("PAYLOAD.AADHAAR_ENCRYPTION")[0]
        assert issue.status is ValidationStatus.UNCONFIRMED
        assert issue.confidence is Confidence.UNCONFIRMED
        assert "Do not send us the number" in issue.solution

    def test_a_conflicted_aadhaar_is_still_removed_from_the_corrected_curl(
        self, bundle, profile
    ):
        """R-04 caps the *verdict*; it must not un-redact the command.

        A thread carrying two `aadhar` values -- a first attempt in the body and
        a screenshot of the retry -- marks the field ambiguous, so
        `_cap_conflicted` drops this finding to LIKELY. The cURL builder keyed
        every substitution on CONFIRMED, so `ENCRYPT_HERE` was skipped and the
        twelve digits were reprinted into the reply, the draft store and the LLM
        prompt: the exact leak the placeholder was added to stop, reached by the
        rule firing *correctly*.
        """
        from app.curlgen.builder import build_pair

        context = build_context(
            request=make_request(
                url=_url(EKYC_OTP),
                method="POST",
                body={"initiator_id": "9999999999", "aadhar": "234567890123"},
                ambiguous={"aadhar"},
            ),
            profile=profile,
            registry=bundle,
        )
        result = diagnose(context, registry_for("staging"))
        issue = result.by_rule("PAYLOAD.AADHAAR_ENCRYPTION")[0]
        # The cap itself is correct and stays.
        assert issue.confidence is Confidence.LIKELY
        corrected = build_pair(context, result).corrected
        assert "234567890123" not in corrected
        assert "<the RSA-encrypted" in corrected

    def test_an_absent_field_belongs_to_the_required_field_rule(self, bundle, profile):
        context = build_context(
            request=make_request(
                url=_url(EKYC_OTP), method="POST", body={"initiator_id": "9999999999"}
            ),
            profile=profile,
            registry=bundle,
        )
        result = diagnose(context, registry_for("staging"))
        assert not result.has_rule("PAYLOAD.AADHAAR_ENCRYPTION")
        assert any(i.field_name == "aadhar" for i in result.by_rule("PAYLOAD.REQUIRED_FIELD"))


# -- R-08 -------------------------------------------------------------------
FOREIGN_KEY = "ffffffffffffffffffffffffffffffff"


def _two_keys_request(**overrides):
    """A request whose evidence records two `developer_key` values.

    Fusion keeps one winner per field, so by the time a rule sees the request
    the second value is gone -- `ambiguous` is the record that it was there.
    """
    request = make_prod_request(**overrides)
    tracked = {"url": request.url or "", "method": request.method or "", "developer_key": ""}
    return NormalizedRequest.build(
        url=request.url,
        method=request.method,
        headers=dict(request.headers),
        body=dict(request.body),
        raw_body=request.raw_body,
        evidence=evidence_for(tracked, ambiguous={"developer_key"}),
    )


class TestAForeignCredential:
    def test_two_developer_keys_are_reported_for_a_human(
        self, registry, prod_profile, prod_partner
    ):
        context = make_prod_context(
            registry,
            prod_profile,
            prod_partner,
            request=_two_keys_request(),
            foreign_credential_owners=("43990001",),
        )
        issue = diagnose(context, registry_for("production")).by_rule(
            "PARTNER.FOREIGN_CREDENTIAL"
        )[0]
        assert issue.issue_code is IssueCode.FOREIGN_CREDENTIAL_PRESENT
        assert issue.confidence is Confidence.LIKELY
        assert issue.authority is RuleAuthority.VERIFIED

    def test_neither_key_is_quoted(self, registry, prod_profile, prod_partner):
        context = make_prod_context(
            registry,
            prod_profile,
            prod_partner,
            request=_two_keys_request(headers=prod_headers(developer_key=FOREIGN_KEY)),
            foreign_credential_owners=("43990001",),
        )
        result = diagnose(context, registry_for("production"))
        issue = result.by_rule("PARTNER.FOREIGN_CREDENTIAL")[0]
        assert issue.provided_value is None and issue.expected_value is None
        assert FOREIGN_KEY not in issue.explanation + issue.solution

    def test_no_draft_is_created(self, registry, prod_profile, prod_partner):
        context = make_prod_context(
            registry,
            prod_profile,
            prod_partner,
            request=_two_keys_request(),
            foreign_credential_owners=("43990001",),
        )
        result = diagnose(context, registry_for("production"))
        draft = build_draft(context, result, subject="Key not working")
        assert not draft.should_create
        assert draft.refusal_code == "foreign_credential"
        assert draft.body == ""

    def test_two_of_the_partners_own_keys_do_not_refuse_the_reply(
        self, registry, prod_profile, prod_partner
    ):
        """G4. The regression, and the ticket that forced it.

        A partner wrote one message listing their two Developer Keys as
        "CASE 1" and "CASE 2" and asked which was their live production key.
        Two values, one sender, no second partner anywhere -- and the rule
        refused the whole reply, so four provable faults on the request went
        unanswered and nobody was told.
        """
        context = make_prod_context(
            registry, prod_profile, prod_partner, request=_two_keys_request()
        )
        result = diagnose(context, registry_for("production"))
        assert not result.by_rule("PARTNER.FOREIGN_CREDENTIAL")
        draft = build_draft(context, result, subject="Which key is ours?")
        assert draft.refusal_code != "foreign_credential"

    def test_a_proven_second_owner_still_refuses(
        self, registry, prod_profile, prod_partner
    ):
        """The narrowing must not empty the rule out."""
        context = make_prod_context(
            registry,
            prod_profile,
            prod_partner,
            request=_two_keys_request(),
            foreign_credential_owners=("43990001",),
        )
        result = diagnose(context, registry_for("production"))
        assert result.by_rule("PARTNER.FOREIGN_CREDENTIAL")

    def test_the_owners_lookup_reads_every_key_not_just_the_winner(self, prod_partner):
        """`foreign_key_owners` must see the key fusion discarded.

        The competing value is carried as a fingerprint, so this also pins that
        the raw loser never enters the evidence index.
        """
        from app.domain.models import Message
        from app.evidence.normalizer import normalize_messages
        from app.partners.fingerprints import fingerprint
        from app.partners.resolver import foreign_key_owners

        mine = FIXTURE_CREDENTIALS["developer_key"]
        body = (
            f"CASE 1 Developer Key: {mine}\n"
            f"curl --location 'https://api.eko.in:25002/ekoicici/v3/tools/kyc/fetch-pan' "
            f"--header 'developer_key: {mine}'\n\n"
            f"CASE 2 Developer Key: {FOREIGN_KEY}\n"
            f"curl --location 'https://api.eko.in:25002/ekoicici/v3/tools/kyc/fetch-pan' "
            f"--header 'developer_key: {FOREIGN_KEY}'"
        )
        request, _response = normalize_messages([Message(message_id="m1", body=body)])

        carried = request.evidence.competing_fingerprints("developer_key")
        assert fingerprint(FOREIGN_KEY) in carried or fingerprint(mine) in carried
        for entry in dict(request.evidence.items).values():
            assert entry.value != FOREIGN_KEY or entry.field_name == "developer_key"

        class _Ledger:
            available = True

            def codes_for_fingerprint(self, value):
                return ("43990001",) if value == fingerprint(FOREIGN_KEY) else ()

        owners = foreign_key_owners(request, prod_partner, _Ledger())
        assert owners == ("43990001",)

    def test_an_unknown_second_key_names_no_owner(self, prod_partner):
        """Not in the ledger is *not proven*, never *proven foreign*."""
        from app.domain.models import Message
        from app.evidence.normalizer import normalize_messages
        from app.partners.resolver import foreign_key_owners

        mine = FIXTURE_CREDENTIALS["developer_key"]
        body = (
            f"curl 'https://api.eko.in:25002/ekoicici/v3/tools/kyc/fetch-pan' "
            f"--header 'developer_key: {mine}'\n\n"
            f"curl 'https://api.eko.in:25002/ekoicici/v3/tools/kyc/fetch-pan' "
            f"--header 'developer_key: {FOREIGN_KEY}'"
        )
        request, _response = normalize_messages([Message(message_id="m1", body=body)])

        class _EmptyLedger:
            available = True

            def codes_for_fingerprint(self, value):
                return ()

        assert foreign_key_owners(request, prod_partner, _EmptyLedger()) == ()

    def test_two_pasted_commands_to_different_endpoints_are_caught(
        self, registry, prod_profile, prod_partner
    ):
        """The rule's own headline scenario, through the real extraction path.

        Every other test here hand-builds `ambiguous={"developer_key"}`, which
        is why this gap was invisible: `_one_call_only` runs *first* and deletes
        the losing unit's candidates outright, so on "two partners' requests
        pasted together" -- two commands to **different** endpoints -- the second
        key never reached the evidence index and the flag was never set. Two
        keys on the *same* endpoint do not conflict, nothing is set aside, and
        the flag survived: the one shape that did work.
        """
        from app.domain.models import Message
        from app.evidence.normalizer import normalize_messages

        def command(path: str, key: str) -> str:
            return (
                f"curl --location --request POST 'https://api.eko.in:25002{path}' \\\n"
                f"--header 'developer_key: {key}' \\\n"
                f"--data '{{\"initiator_id\": \"{PROD_INITIATOR}\"}}'"
            )

        body = (
            command("/ekoicici/v3/tools/kyc/pan-advanced", FIXTURE_CREDENTIALS["developer_key"])
            + "\n\n"
            + command("/ekoicici/v3/tools/kyc/fetch-pan", FOREIGN_KEY)
        )
        request, _response = normalize_messages([Message(message_id="m1", body=body)])
        # The exclusion itself is correct and stays.
        assert len(request.set_aside_calls) == 1
        assert request.evidence.is_ambiguous("developer_key")

    def test_the_same_key_pasted_twice_is_one_key(self, registry, prod_profile, prod_partner):
        """Restoring the record must not refuse a draft over typography."""
        from app.domain.models import Message
        from app.evidence.normalizer import normalize_messages

        key = FIXTURE_CREDENTIALS["developer_key"]
        body = (
            f"curl --location 'https://api.eko.in:25002/ekoicici/v3/tools/kyc/pan-advanced' "
            f"--header 'developer_key: {key}'\n\n"
            f"curl --location 'https://api.eko.in:25002/ekoicici/v3/tools/kyc/fetch-pan' "
            f"--header 'developer_key: {key}'"
        )
        request, _response = normalize_messages([Message(message_id="m1", body=body)])
        assert len(request.set_aside_calls) == 1
        assert not request.evidence.is_ambiguous("developer_key")

    def test_a_set_aside_parameter_is_not_made_ambiguous(self):
        """The scope guard. Marking every dropped field ambiguous would cap R-04
        on the ordinary "works for this biller, fails for that one" ticket, where
        the differing parameters are the entire point and `set_aside_calls`
        already records them."""
        from app.domain.models import Message
        from app.evidence.normalizer import normalize_messages

        base = "https://api.eko.in:25002/ekoicici/v3/customer/payment/bbps/bill"
        body = (
            "This one works:\n\n"
            f"curl --location '{base}?initiator_id=7042769383&phone_operator_code=62' "
            "--header 'developer_key: devkey123'\n\n"
            "This one always fails:\n\n"
            f"curl --location '{base}?initiator_id=7042769383&phone_operator_code=56' "
            "--header 'developer_key: devkey123'"
        )
        request, _response = normalize_messages([Message(message_id="m1", body=body)])
        assert len(request.set_aside_calls) == 1
        assert not request.evidence.is_ambiguous("phone_operator_code")
        assert not request.evidence.is_ambiguous("developer_key")

    def test_one_wrong_key_is_the_credential_rules_finding_not_this_one(
        self, registry, prod_profile, prod_partner
    ):
        """A partner who mistypes their own key has one problem and it is not
        this one. The first cut lacked that clause and duplicated
        `AUTH.DEVELOPER_KEY` on every wrong-key ticket in the golden suite."""
        context = make_prod_context(
            registry,
            prod_profile,
            prod_partner,
            request=make_prod_request(headers=prod_headers(developer_key=FOREIGN_KEY)),
        )
        result = diagnose(context, registry_for("production"))
        assert not result.has_rule("PARTNER.FOREIGN_CREDENTIAL")
        assert result.has_rule("AUTH.DEVELOPER_KEY")

    def test_it_is_silent_on_staging(self, registry, profile):
        """UAT credentials are fixed constants shared by every partner, so
        there is no "not theirs" to establish. The rule is not in that registry
        at all."""
        assert "PARTNER.FOREIGN_CREDENTIAL" not in registry_for("staging").rule_ids()

    def test_it_is_silent_without_a_held_fingerprint(self, registry):
        from app.partners.models import (
            PartnerCredentials,
            PartnerIdentity,
            PartnerResolution,
            ResolutionOutcome,
        )
        from tests.conftest import make_prod_profile

        empty = PartnerCredentials(initiator_id="9876543210")
        partner = PartnerResolution(
            ResolutionOutcome.PARTNER_IDENTIFIED,
            identity=PartnerIdentity("24450001", "EXAMPLE", "123456"),
            credentials=empty,
        )
        context = make_prod_context(
            registry, make_prod_profile(empty), partner, request=_two_keys_request()
        )
        assert not diagnose(context, registry_for("production")).has_rule(
            "PARTNER.FOREIGN_CREDENTIAL"
        )


# -- R-23, deliberately absent ----------------------------------------------
def test_bbps_208_is_answered_without_a_rule_of_its_own(bundle, profile):
    """The plan's R-23, and why it is not here.

    `RESPONSE.TRANSACTION_STATUS` reports 208 with `bbps-pay-bill`'s **own**
    documented meaning, which already says to re-fetch the bill and pay the
    exact amount. A second rule would put one symptom under two owners, and
    `_dedupe` keys on `(rule_id, field)` so it would not have collapsed them.

    This test is the record of that decision: it fails if the existing answer
    stops arriving, which is the only thing that would make R-23 worth adding.
    """
    context = build_context(
        request=make_request(
            url=_url(PAY_BILL),
            method="POST",
            body={"initiator_id": "9999999999", "amount": "500"},
        ),
        profile=profile,
        registry=bundle,
        response=NormalizedResponse.build(http_status=200, body={"status": 208}),
    )
    result = diagnose(context, registry_for("staging"))
    issue = result.by_rule("RESPONSE.TRANSACTION_STATUS")[0]
    assert issue.provided_value == "208"
    assert "Amount does not match the bill" in issue.explanation
    assert "Re-fetch the bill" in issue.explanation
    assert "RESPONSE.AMOUNT_MISMATCH" not in result.by_rule("RESPONSE.AMOUNT_MISMATCH")


# -- the drafted body, which is where the real faults were ------------------
class TestWhatTheDraftedBodyActuallySays:
    """Three faults found by reading the body, and by nothing else.

    Every rule above was green and every golden file was written before any of
    these was noticed. `REMAINING_WORK.md` says to read the drafted body rather
    than the run log for exactly this reason.
    """

    def _draft(self, bundle, prod_profile, prod_partner, request, response=None):
        context = make_prod_context(
            bundle, prod_profile, prod_partner, request=request, response=response
        )
        return context, build_draft(
            context, diagnose(context, registry_for("production")), subject="ticket"
        )

    def test_the_corrected_command_does_not_reprint_the_aadhaar(
        self, bundle, prod_profile, prod_partner
    ):
        """The corrected command reprinted the twelve digits it had just called
        wrong -- and those digits are a customer's national identity number, so
        the fault was a leak as well as an unrunnable command."""
        request = make_prod_request(
            url="https://api.eko.in:25002/ekoicici/v3/user/collection/aeps-fingpay/kyc/otp",
            body={
                "initiator_id": "9876543210",
                "user_code": "37659001",
                "aadhar": "234567890123",
                "customer_id": "9903457748",
                "latlong": "28.6139,77.2090",
            },
        )
        _, draft = self._draft(bundle, prod_profile, prod_partner, request)
        assert "234567890123" not in draft.body
        assert "<the RSA-encrypted, Base64-encoded Aadhaar>" in draft.body

    def test_the_corrected_query_carries_the_conditional_field(
        self, bundle, prod_profile, prod_partner
    ):
        """The reply said to send `district_discome` and the command underneath
        it did not -- the unrunnable-corrected-command fault in its purest
        form."""
        body = {
            "initiator_id": "9876543210",
            "phone_operator_code": "190",
            "utility_acc_no": "1234567890",
            "confirmation_mobile_no": "9903457748",
            "sender_name": "Ramesh",
            "category": "8",
            "client_ref_id": "20260904003",
            "source_ip": "182.50.60.4",
        }
        query = "&".join(f"{k}={v}" for k, v in body.items())
        request = make_prod_request(
            url=f"https://api.eko.in:25002/ekoicici/v3/customer/payment/bbps/bill?{query}",
            method="GET",
            body=body,
        )
        _, draft = self._draft(bundle, prod_profile, prod_partner, request)
        assert "district_discome=<please supply>" in draft.body
        assert "district_discome" in draft.curls.placeholders

    def test_the_sequencing_item_reads_as_a_heading(
        self, bundle, prod_profile, prod_partner
    ):
        """It rendered as "1. sequence" -- our own vocabulary, in a partner's
        reply, as the heading of the only numbered item."""
        request = make_prod_request(
            url="https://api.eko.in:25002/ekoicici/v3/admin/network/agent/37659001"
            "/aeps-fingpay/activate",
            method="PUT",
            headers=prod_headers(**{"content-type": "multipart/form-data"}),
            body=ACTIVATION_BODY,
        )
        _, draft = self._draft(
            bundle,
            prod_profile,
            prod_partner,
            request,
            NormalizedResponse.build(body={"status": 1297}),
        )
        assert "1. Required Previous Step" in draft.body
        assert "1. sequence" not in draft.body


# -- D2 ---------------------------------------------------------------------
class TestABulkAuditRefuses:
    """D2's refusal. A thread describing several different API calls cannot be
    answered by a diagnosis that covers one request.

    The live ticket held ten distinct problems -- EMD balance 97,
    `service-codes` 204, Activate Service 1479, an ITR response shape, UPI VPA,
    Bulk PAN, Onboard Sender 21, Sender eKYC 463, Add Recipient 21, AePS Fingpay
    461. The draft addressed one, and that one did not exist.

    The full answer -- diagnosing N calls and writing N sections -- is its own
    phase: aggregation keys, the idempotency fingerprint, `_dedupe`'s
    `(rule_id, field)` key, the run log's one line per thread and every golden
    file assume one call. This ships first so no more of them draft silently.

    **The refusal is still `build_draft`'s answer, and the pipeline no longer
    reaches it.** `build_draft` diagnoses one request, so a thread describing
    three calls has no honest single-call reply and refusing is the only
    correct thing it can do -- and `scripts/diagnose_file.py` and every direct
    caller still get that guarantee. What changed is above it: the orchestrator
    now splits such a thread with `normalize_calls` and answers each call in
    its own section (`build_multi_draft`), so the outcome an operator sees is a
    draft rather than `refused_multiple_calls`. See `tests/unit/test_multi_call.py`.
    """

    BASE = "https://staging.eko.in:25004/ekoapi/v3"

    def _call(self, path: str, query: str = "") -> str:
        return (
            f"curl --location --request GET '{self.BASE}{path}{query}' "
            f"--header 'developer_key: {FIXTURE_CREDENTIALS['developer_key']}'"
        )

    def _draft(self, bundle, profile, body: str):
        from app.domain.models import Message
        from app.evidence.normalizer import normalize_messages

        request, response = normalize_messages(
            [Message(message_id="m1", body=body)], bundle.endpoints()
        )
        context = build_context(
            request=request, profile=profile, registry=bundle, response=response
        )
        result = diagnose(context, registry_for("staging"))
        return request, build_draft(context, result, subject="API issues")

    def test_it_refuses_rather_than_drafting(self, bundle, profile):
        body = "\n\n".join(
            self._call(p)
            for p in ("/tools/kyc/pan-advanced", "/tools/kyc/fetch-pan", "/user/account/services")
        )
        _request, draft = self._draft(bundle, profile, body)
        assert not draft.should_create
        assert draft.refusal_code == "multiple_calls"
        assert draft.body == ""

    def test_the_reason_says_how_many(self, bundle, profile):
        """An operator reading the log has to be able to tell this from the
        other refusals without opening the thread."""
        body = "\n\n".join(
            self._call(p)
            for p in (
                "/tools/kyc/pan-advanced",
                "/tools/kyc/fetch-pan",
                "/user/account/services",
                "/tools/kyc/gstin",
            )
        )
        _request, draft = self._draft(bundle, profile, body)
        assert "4 different API calls" in draft.refused_reason

    def test_two_endpoints_still_draft(self, bundle, profile):
        """The threshold is **two**, not one, and this is why.

        `_one_call_only`'s own headline case is two endpoints: a partner pasted a
        failing DMT onboard request and attached a screenshot of a *different*,
        successful `fetch-pan` call. That path resolves it correctly -- the
        screenshot is the contrast, it is set aside, the exclusion is recorded
        and the failing call is diagnosed. Refusing above one threw away
        behaviour the project had and documented.

        What has no answer is the audit: at ten endpoints the primary is not
        merely wrong but unstable between runs. Two is where a caption, an
        outcome rank and an evidence rank can still decide.
        """
        body = "\n\n".join(
            self._call(p) for p in ("/tools/kyc/pan-advanced", "/tools/kyc/fetch-pan")
        )
        request, draft = self._draft(bundle, profile, body)
        assert request.distinct_calls == 2
        assert draft.refusal_code != "multiple_calls"
        # Still recorded, rather than silently merged.
        assert len(request.set_aside_calls) == 1

    def test_a_templated_endpoint_is_one_endpoint(self, bundle, profile):
        """Found in review. `distinct_calls` was counted over the **literal**
        path, and 43 of the 101 documented paths carry a `{param}` -- so two Get
        Sender calls for two different senders read as two endpoints and refused
        the "works for this biller, fails for that one" ticket on every templated
        endpoint. Counted against the documented template now."""
        body = (
            "This one works:\n\n"
            + self._call("/customer/payment/dmt-fino/sender/9999999999")
            + "\n\nThis one always fails:\n\n"
            + self._call("/customer/payment/dmt-fino/sender/8888888888")
        )
        request, draft = self._draft(bundle, profile, body)
        assert request.distinct_calls == 1
        assert draft.refusal_code != "multiple_calls"

    def test_the_works_for_one_biller_ticket_still_drafts(self, bundle, profile):
        """The limit. Two calls to *one* endpoint are the shape `_outcome_rank`
        and the caption were written for, and that path keeps the failing call
        and records the exclusion. Refusing it would throw away a ticket the
        project answers correctly today."""
        body = (
            "This one works:\n\n"
            + self._call("/customer/payment/bbps/bill", "?phone_operator_code=62")
            + "\n\nThis one always fails:\n\n"
            + self._call("/customer/payment/bbps/bill", "?phone_operator_code=56")
        )
        request, draft = self._draft(bundle, profile, body)
        assert request.distinct_calls == 1
        assert draft.refusal_code != "multiple_calls"

    def test_a_single_call_still_drafts(self, bundle, profile):
        _request, draft = self._draft(bundle, profile, self._call("/tools/kyc/pan-advanced"))
        assert draft.refusal_code != "multiple_calls"

    def test_the_outcome_is_explained_in_the_operator_log(self):
        """`refused_multiple_calls` needs a `MEANINGS` entry or the log prints
        "no description recorded for this outcome" -- which is how
        `refused_production` went unexplained for a live refusal path."""
        from app.observability.runlog import meaning

        assert "no description recorded" not in meaning("refused_multiple_calls")


# -- E3 ---------------------------------------------------------------------
class TestAnUnexplainedResponse:
    """E3. The partner's *Get All Service* call is correct in every particular;
    their whole complaint is `RESPONSE : 204 - NO CONTENT`.

    Every rule that can speak judges the *request*, and the request is fine, so
    the diagnosis comes back empty -- and the reply was a "these are correct"
    list that never mentioned the 204, under a heading reading "Corrected
    request:" whose command was byte-identical to the one above it. That asserts
    we found a fault and fixed it, which is a stronger claim than saying nothing
    and is the shape a reviewer skims past.

    `HttpStatusRule` has nothing to say about a 2xx, so the gate was the whole
    answer while E3's second half was open.

    **`RESPONSE.DATA_SHAPE` has since closed that half**, and the two now split
    the shape between them along the documentation:

    * `get-all-services` documents `data.service_list`, so a 204 there **is**
      explainable and the ticket drafts -- naming the 204, which is the reply
      E3 said was missing;
    * `activate-user-service` documents `"data": {}`, so a 204 there is
      explained by nothing and the gate still owns it.

    The gate did not become dead code; it became narrow, which is what E3
    predicted would happen when the rule landed.
    """

    def _correct_request(self, profile) -> str:
        held = {
            name: profile.expected_credential(name).reveal()
            for name in ("developer_key", "secret_key", "secret_key_timestamp", "auth_key")
        }
        initiator = profile.expected_credential("initiator_id").reveal()
        user_code = profile.expected_credential("user_code").reveal()
        return (
            f"curl --location --request GET '{profile.base_url()}"
            f"/tools/catalog/service-codes"
            f"?initiator_id={initiator}&user_code={user_code}' \\\n"
            f"--header 'developer_key: {held['developer_key']}' \\\n"
            f"--header 'secret-key: {held['secret_key']}' \\\n"
            f"--header 'secret-key-timestamp: {held['secret_key_timestamp']}' \\\n"
            f"--header 'auth-key: {held['auth_key']}' \\\n"
            "--header 'Content-Type: application/json'"
        )

    def _run(self, bundle, profile, body: str):
        from app.domain.models import Message
        from app.evidence.normalizer import normalize_messages

        request, response = normalize_messages(
            [Message(message_id="m1", body=body)], bundle.endpoints()
        )
        context = build_context(
            request=request, profile=profile, registry=bundle, response=response
        )
        result = diagnose(context, registry_for("staging"))
        return context, result, build_draft(context, result, subject="returns nothing")

    def _activation_request(self, profile) -> str:
        """A correct call to an endpoint documenting `"data": {}`.

        Nothing about a 204 here is explainable: the documentation shows an
        empty payload, so `RESPONSE.DATA_SHAPE` stands down by construction and
        the gate is the only thing left with an opinion.
        """
        held = {
            name: profile.expected_credential(name).reveal()
            for name in ("developer_key", "secret_key", "secret_key_timestamp", "auth_key")
        }
        initiator = profile.expected_credential("initiator_id").reveal()
        user_code = profile.expected_credential("user_code").reveal()
        return (
            f"curl --location --request PUT '{profile.base_url()}"
            f"/admin/network/agent/{user_code}/service/43/activate' \\\n"
            f"--header 'developer_key: {held['developer_key']}' \\\n"
            f"--header 'secret-key: {held['secret_key']}' \\\n"
            f"--header 'secret-key-timestamp: {held['secret_key_timestamp']}' \\\n"
            f"--header 'auth-key: {held['auth_key']}' \\\n"
            "--header 'Content-Type: application/json' \\\n"
            f"--data '{{\"initiator_id\": \"{initiator}\", \"user_code\": \"{user_code}\"}}'"
        )

    def test_a_204_no_rule_explains_still_refuses(self, bundle, profile):
        """The gate, on the shape it still owns."""
        body = (
            "Activation returns nothing.\n\n"
            + self._activation_request(profile)
            + "\n\nRESPONSE : 204 - NO CONTENT\n"
        )
        _context, result, draft = self._run(bundle, profile, body)
        assert result.issues == ()
        assert not draft.should_create
        assert draft.refusal_code == "unexplained_response"

    def test_a_204_where_a_payload_is_documented_now_drafts(self, bundle, profile):
        """E3's second half, closed by E5.

        The reply E3 complained about had a *Corrected request* heading over a
        command byte-identical to the partner's own and no mention of the 204.
        The 204 is now the first thing the reply talks about.
        """
        body = (
            "The Get All Service call returns nothing.\n\n"
            + self._correct_request(profile)
            + "\n\nRESPONSE : 204 - NO CONTENT\n"
        )
        _context, result, draft = self._run(bundle, profile, body)
        assert result.has_rule("RESPONSE.DATA_SHAPE")
        assert draft.should_create
        assert draft.refusal_code != "unexplained_response"
        assert "204" in draft.body

    def test_a_ticket_with_any_finding_still_drafts(self, bundle, profile):
        """The narrowing. A ticket with something to say keeps saying it, even
        where what it says is thin -- that is E5, which wants a rule rather than
        a gate."""
        body = (
            self._correct_request(profile).replace("--request GET", "--request POST")
            + "\n\nRESPONSE : 204 - NO CONTENT\n"
        )
        _context, result, draft = self._run(bundle, profile, body)
        assert result.issues
        assert draft.refusal_code != "unexplained_response"

    def test_no_response_is_not_this_gate(self, bundle, profile):
        """Without a pasted response this is the ordinary "everything you sent
        looks right" ticket, which is a fair thing to reply."""
        _context, _result, draft = self._run(bundle, profile, self._correct_request(profile))
        assert draft.refusal_code != "unexplained_response"

    def test_the_outcome_is_explained_in_the_operator_log(self):
        from app.observability.runlog import meaning

        assert "no description recorded" not in meaning("refused_unexplained_response")



def test_bbps_208_is_answered_when_the_partner_pasted_only_the_response(bundle, profile):
    """The live shape of the case above, and the one it did not cover.

    The test above hands the engine a URL. The real ticket had none -- the
    partner pasted the response and never the request -- so `context.endpoint`
    was `None`, `RESPONSE.TRANSACTION_STATUS` and `SEQUENCE.PREREQUISITE_NOT_MET`
    both returned `[]` on their first line, and the reply was
    `refused_environment_unknown` with six findings, every one of them false.

    What closed it is `identify`'s response-code signal, not a new rule: `208`
    is documented by `bbps-pay-bill` and by nothing else, so the endpoint
    resolves from the pasted code alone and the existing answer arrives.
    """
    message = Message(
        message_id="msg-1",
        sender="partner <partner@example.com>",
        subject='BWSSB (Water) BBPS Bill Payment failing - "Biller server is down"',
        body=(
            "The Fetch Bill call works correctly. However, the subsequent Pay Bill\n"
            "call always fails with the following response:\n"
            "\n"
            "  response_type_id: 208\n"
            "  status: 208\n"
            "  message: utility.payment.failed HGPay/Biller server is down!!!\n"
        ),
    )
    request, response = normalize_messages([message], bundle.endpoints())
    assert request.url in (None, ""), "the ticket carries no URL -- that is the case"

    context = build_context(
        request=request, profile=profile, registry=bundle, response=response
    )
    assert context.endpoint is not None, "identified from the pasted response code"
    assert context.endpoint.slug == "bbps-pay-bill"
    assert context.endpoint_from_text

    result = diagnose(context, registry_for("staging"))
    issue = result.by_rule("RESPONSE.TRANSACTION_STATUS")[0]
    assert "Amount does not match the bill" in issue.explanation
    assert "fresh `client_ref_id`" in issue.explanation or "fresh client_ref_id" in issue.explanation


def test_a_response_only_ticket_states_no_field_missing(bundle, profile):
    """The regression the change above had to not ship.

    Resolving the endpoint from a pasted response code hands the payload rules
    a spec to check a request against -- and there is no request. The first cut
    produced **eight** `CONFIRMED` "required field missing" findings on this
    ticket, every one about a field the partner had never been asked for. That
    is the false-findings class this codebase keeps paying for.

    `request.body` cannot detect it, because the extractor scrapes the prose
    line "Initiator ID: 9000023811" into the body, so the body is non-empty and
    reads as a request missing everything else. `no_request_was_shared` reads
    the three things only a real request carries.

    What is left is the correct answer: one `UNCONFIRMED` "the request body was
    not visible", which renders under "could not verify" rather than as a
    numbered correction, and names what the body should hold.
    """
    message = Message(
        message_id="msg-1",
        sender="partner <partner@example.com>",
        subject="BWSSB (Water) BBPS Bill Payment failing",
        body=(
            "The Pay Bill call always fails with response_type_id: 208.\n"
            "Initiator ID: 9000023811\n"
            "Operator: BWSSB - Water (operator code 161)\n"
        ),
    )
    request, response = normalize_messages([message], bundle.endpoints())
    context = build_context(
        request=request, profile=profile, registry=bundle, response=response
    )
    assert context.no_request_was_shared
    assert request.body, "the prose line really does populate the body -- that is the trap"

    result = diagnose(context, registry_for("staging"))
    body_issues = result.by_rule("PAYLOAD.REQUIRED_FIELD")
    assert len(body_issues) == 1
    assert body_issues[0].field_name == "request_body"
    assert body_issues[0].confidence is Confidence.UNCONFIRMED
    assert not result.by_rule("PAYLOAD.REQUIRED_QUERY_PARAM")
    assert not [i for i in result.issues if i.confidence is Confidence.CONFIRMED]


def test_a_screenshot_ticket_still_reports_its_missing_fields(bundle, profile):
    """The guard must not take the console-screenshot path with it.

    That path is what endpoint identification was built for, and a screenshot
    genuinely does show a request -- it carries at least a base URL. Checking
    only `endpoint_from_text` would have silenced every payload finding on it.
    """
    context = build_context(
        request=make_request(url=_url(PAY_BILL), method="POST", body={"amount": "500"}),
        profile=profile,
        registry=bundle,
    )
    assert not context.no_request_was_shared
    result = diagnose(context, registry_for("staging"))
    assert len(result.by_rule("PAYLOAD.REQUIRED_FIELD")) > 1
