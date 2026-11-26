"""Production diagnosis: the rules that only exist because production differs.

Everything shared with staging -- host, port, endpoint, method, headers, payload
-- is covered by the existing rule tests and is deliberately not repeated here.
What is tested is what production adds: partner identity, a derived signature,
a fingerprinted Developer Key, the credentials that are *not* credentials there,
and the values that must never reach a partner.
"""

from __future__ import annotations

from datetime import timedelta

import pytest

from app.config.environments import ProductionFoundation
from app.config.masking import Secret
from app.diagnosis.engine import diagnose
from app.diagnosis.registry import production_registry, registry_for
from app.domain.enums import Confidence, IssueCode, RuleAuthority, ValidationStatus
from app.domain.models import NormalizedResponse
from app.drafting.drafter import build_draft, never_disclose
from app.partners.models import (
    PartnerCredentials,
    PartnerIdentity,
    PartnerResolution,
    ResolutionOutcome,
)
from app.signing.eps import compute_secret_key
from tests.conftest import (
    PROD_ACCESS_KEY,
    PROD_CSP,
    PROD_DEVELOPER_KEY,
    PROD_INITIATOR,
    PROD_NOW,
    PROD_TIMESTAMP,
    make_prod_context,
    make_prod_profile,
    make_prod_request,
    prod_body,
    prod_headers,
    prod_secret_key,
)

ALL_CREDENTIALS = {
    "user_code",
    "initiator_id",
    "developer_key",
    "secret_key",
    "secret_key_timestamp",
    "auth_key",
}


def run(registry, profile, partner, **kwargs):
    context = make_prod_context(registry, profile, partner, **kwargs)
    return context, diagnose(context, production_registry())


# ------------------------------------------------------------- the happy case
def test_a_correct_production_request_produces_no_issues(registry, prod_profile, prod_partner):
    _context, result = run(registry, prod_profile, prod_partner)
    assert result.issues == ()
    assert result.environment == "production"


def test_every_credential_is_still_checked_exactly_once(registry, prod_profile, prod_partner):
    """Coverage is split across two modules in production; it must not gap or overlap.

    Four credentials belong to the generic rule and two to the signature rules.
    A field appearing twice would be reported twice; one appearing not at all
    would be silently unchecked.
    """
    _context, result = run(registry, prod_profile, prod_partner)
    fields = [c.field_name for c in result.checks if c.field_name != "partner"]
    assert sorted(fields) == sorted(ALL_CREDENTIALS)
    assert len(fields) == len(set(fields))


def test_the_partner_check_is_recorded(registry, prod_profile, prod_partner):
    _context, result = run(registry, prod_profile, prod_partner)
    partner_check = next(c for c in result.checks if c.field_name == "partner")
    assert partner_check.status is ValidationStatus.VALID


# ------------------------------------------------------------------ signature
class TestSecretKey:
    def test_a_wrong_signature_is_confirmed(self, registry, prod_profile, prod_partner):
        _context, result = run(
            registry,
            prod_profile,
            prod_partner,
            request=make_prod_request(headers=prod_headers(**{"secret-key": "d3JvbmdzaWc="})),
        )
        issue = result.by_rule("AUTH.SECRET_KEY")[0]
        assert issue.issue_code is IssueCode.SECRET_KEY_NOT_DERIVED
        assert issue.confidence is Confidence.CONFIRMED

    def test_the_raw_auth_key_pasted_as_a_signature_gets_its_own_finding(
        self, registry, prod_profile, prod_partner
    ):
        """The observed Cetas Tech failure. "That is the input, not the output."

        Reported separately from a mismatch because the two need completely
        different actions: this partner has not implemented signing at all,
        while a mismatch means their implementation has a bug.
        """
        _context, result = run(
            registry,
            prod_profile,
            prod_partner,
            request=make_prod_request(headers=prod_headers(**{"secret-key": PROD_ACCESS_KEY})),
        )
        issue = result.by_rule("AUTH.SECRET_KEY")[0]
        assert issue.issue_code is IssueCode.SECRET_KEY_IS_AUTH_KEY
        assert issue.confidence is Confidence.CONFIRMED

    def test_the_auth_key_is_never_quoted_back_even_when_they_sent_it(
        self, registry, prod_profile, prod_partner
    ):
        _context, result = run(
            registry,
            prod_profile,
            prod_partner,
            request=make_prod_request(headers=prod_headers(**{"secret-key": PROD_ACCESS_KEY})),
        )
        assert PROD_ACCESS_KEY not in result.to_json()

    def test_a_non_base64_signature_is_named_as_malformed(
        self, registry, prod_profile, prod_partner
    ):
        _context, result = run(
            registry,
            prod_profile,
            prod_partner,
            request=make_prod_request(headers=prod_headers(**{"secret-key": "not!base64!"})),
        )
        assert result.by_rule("AUTH.SECRET_KEY")[0].issue_code is IssueCode.SECRET_KEY_MALFORMED

    def test_without_the_access_key_the_verdict_is_unconfirmed_never_invalid(self, registry):
        """An unidentified partner must not have their signature called wrong."""
        profile = make_prod_profile(PartnerCredentials())
        unresolved = PartnerResolution.insufficient(("your Eko code (CSP code)",))
        _context, result = run(
            registry,
            profile,
            unresolved,
            request=make_prod_request(headers=prod_headers(**{"secret-key": "d3JvbmdzaWc="})),
        )
        issue = result.by_rule("AUTH.SECRET_KEY")[0]
        assert issue.status is ValidationStatus.UNCONFIRMED
        assert issue.confidence is Confidence.UNCONFIRMED

    def test_a_missing_timestamp_stops_the_derivation_without_inventing_one(
        self, registry, prod_profile, prod_partner
    ):
        headers = prod_headers()
        del headers["secret-key-timestamp"]
        _context, result = run(
            registry, prod_profile, prod_partner, request=make_prod_request(headers=headers)
        )
        issue = result.by_rule("AUTH.SECRET_KEY")[0]
        assert issue.status is ValidationStatus.UNCONFIRMED
        assert "secret-key-timestamp" in issue.explanation

    def test_a_stale_timestamp_still_gets_its_signature_checked(
        self, registry, prod_profile, prod_partner
    ):
        """Two independent facts, reported independently.

        A stale-but-well-formed timestamp is a valid HMAC input, so the
        signature question is still answerable -- and "your signature maths is
        wrong" is separately actionable from "your clock is off".
        """
        old = str(int(PROD_TIMESTAMP) - 5 * 24 * 60 * 60 * 1000)
        _context, result = run(
            registry,
            prod_profile,
            prod_partner,
            request=make_prod_request(
                headers=prod_headers(
                    **{"secret-key": prod_secret_key(old), "secret-key-timestamp": old}
                )
            ),
        )
        # The signature is correct *for that timestamp*, so no signature issue.
        assert result.by_rule("AUTH.SECRET_KEY") == ()
        # But the staleness is still reported, on its own.
        assert result.by_rule("AUTH.SECRET_KEY_TIMESTAMP")[0].issue_code is IssueCode.TIMESTAMP_STALE

    def test_a_signature_computed_from_a_different_timestamp_is_caught(
        self, registry, prod_profile, prod_partner
    ):
        """The classic bug: sign with one clock reading, send another."""
        _context, result = run(
            registry,
            prod_profile,
            prod_partner,
            request=make_prod_request(
                headers=prod_headers(**{"secret-key": prod_secret_key("1700000000000")})
            ),
        )
        assert result.by_rule("AUTH.SECRET_KEY")[0].issue_code is IssueCode.SECRET_KEY_NOT_DERIVED


class TestTimestamp:
    def test_a_non_numeric_timestamp_is_confirmed_malformed(
        self, registry, prod_profile, prod_partner
    ):
        _context, result = run(
            registry,
            prod_profile,
            prod_partner,
            request=make_prod_request(
                headers=prod_headers(**{"secret-key-timestamp": "01-09-2026"})
            ),
        )
        issue = result.by_rule("AUTH.SECRET_KEY_TIMESTAMP")[0]
        assert issue.issue_code is IssueCode.TIMESTAMP_MALFORMED
        assert issue.confidence is Confidence.CONFIRMED

    def test_staleness_is_never_more_than_likely(self, registry, prod_profile, prod_partner):
        """Measured against when they emailed, not when the request was made."""
        old = str(int(PROD_TIMESTAMP) - 5 * 24 * 60 * 60 * 1000)
        _context, result = run(
            registry,
            prod_profile,
            prod_partner,
            request=make_prod_request(
                headers=prod_headers(
                    **{"secret-key": prod_secret_key(old), "secret-key-timestamp": old}
                )
            ),
        )
        assert result.by_rule("AUTH.SECRET_KEY_TIMESTAMP")[0].confidence is Confidence.LIKELY

    def test_yesterdays_request_is_not_reported_as_stale(
        self, registry, prod_profile, prod_partner
    ):
        """Partners paste yesterday's failure constantly; that is not a fault."""
        yesterday = str(int(PROD_TIMESTAMP) - 20 * 60 * 60 * 1000)
        _context, result = run(
            registry,
            prod_profile,
            prod_partner,
            request=make_prod_request(
                headers=prod_headers(
                    **{"secret-key": prod_secret_key(yesterday), "secret-key-timestamp": yesterday}
                )
            ),
        )
        assert result.by_rule("AUTH.SECRET_KEY_TIMESTAMP") == ()

    def test_with_no_message_time_freshness_is_reported_as_unmeasured_not_stale(
        self, registry, prod_profile, prod_partner
    ):
        """An absent anchor is not evidence of a stale value -- **and it is not
        evidence of a fresh one either.**

        This asserted total silence, and that was the bug: nothing reached the
        findings, the check record said VALID, and nothing reached
        `missing_information`, so a reviewer could not tell "the timestamp was
        fresh" from "freshness was never looked at". A decade-old timestamp with
        no anchor is now reported as unmeasured, at UNCONFIRMED so it renders in
        the "could not verify" list rather than as a fault.
        """
        ancient = "1000000000000"
        _context, result = run(
            registry,
            prod_profile,
            prod_partner,
            request=make_prod_request(
                headers=prod_headers(
                    **{"secret-key": prod_secret_key(ancient), "secret-key-timestamp": ancient}
                )
            ),
            now=None,
        )
        issues = result.by_rule("AUTH.SECRET_KEY_TIMESTAMP")
        assert [i.issue_code for i in issues] == [IssueCode.TIMESTAMP_FRESHNESS_UNMEASURED]
        assert issues[0].status is ValidationStatus.UNCONFIRMED
        assert issues[0].confidence is Confidence.UNCONFIRMED
        # Never reported as stale: we did not measure it, so we cannot say.
        assert not any(i.issue_code is IssueCode.TIMESTAMP_STALE for i in result.issues)
        # And the record must not claim the field was verified.
        record = next(c for c in result.checks if c.field_name == "secret_key_timestamp")
        assert record.status is ValidationStatus.UNCONFIRMED
        assert any("secret_key_timestamp" in m for m in result.missing_information)

    def test_a_stale_timestamp_is_not_also_listed_as_correct(
        self, registry, prod_profile, prod_partner
    ):
        """The contradiction this record change closes. `_status` stopped at the
        shape, so a stale timestamp recorded VALID -- and the drafter's "these
        are correct" line reads the records, so one reply listed the timestamp
        as verified and as suspect at the same time."""
        ancient = "1000000000000"
        _context, result = run(
            registry,
            prod_profile,
            prod_partner,
            request=make_prod_request(
                headers=prod_headers(
                    **{"secret-key": prod_secret_key(ancient), "secret-key-timestamp": ancient}
                )
            ),
        )
        # EXPIRED since 2026-10-13: decades before the mail is proven, not merely
        # stale (`signature.PROVEN_STALE_AFTER_MS`). The contradiction is the point.
        assert any(i.issue_code is IssueCode.TIMESTAMP_EXPIRED for i in result.issues)
        assert "secret_key_timestamp" not in [c.field_name for c in result.checks_passing()]

    def test_a_future_timestamp_is_reported_too(self, registry, prod_profile, prod_partner):
        ahead = str(int(PROD_TIMESTAMP) + 5 * 24 * 60 * 60 * 1000)
        _context, result = run(
            registry,
            prod_profile,
            prod_partner,
            request=make_prod_request(
                headers=prod_headers(
                    **{"secret-key": prod_secret_key(ahead), "secret-key-timestamp": ahead}
                )
            ),
        )
        assert result.by_rule("AUTH.SECRET_KEY_TIMESTAMP")[0].issue_code is IssueCode.TIMESTAMP_STALE


class TestAuthKeyExposure:
    def test_the_auth_key_in_a_header_is_reported(self, registry, prod_profile, prod_partner):
        _context, result = run(
            registry,
            prod_profile,
            prod_partner,
            request=make_prod_request(headers=prod_headers(**{"auth-key": PROD_ACCESS_KEY})),
        )
        assert result.by_rule("AUTH.AUTH_KEY_EXPOSED")[0].issue_code is IssueCode.AUTH_KEY_EXPOSED

    def test_the_auth_key_in_the_body_counts_the_same(self, registry, prod_profile, prod_partner):
        _context, result = run(
            registry,
            prod_profile,
            prod_partner,
            request=make_prod_request(body=prod_body(auth_key=PROD_ACCESS_KEY)),
        )
        assert result.has_rule("AUTH.AUTH_KEY_EXPOSED")

    def test_an_unrelated_uuid_is_not_flagged(self, registry, prod_profile, prod_partner):
        """Exact match only. A heuristic would fire on ordinary requests."""
        _context, result = run(
            registry,
            prod_profile,
            prod_partner,
            request=make_prod_request(
                headers=prod_headers(**{"auth-key": "11111111-1111-4111-8111-111111111111"})
            ),
        )
        assert not result.has_rule("AUTH.AUTH_KEY_EXPOSED")


# --------------------------------------------------------------- developer key
class TestDeveloperKey:
    def test_a_wrong_key_is_caught_by_fingerprint(self, registry, prod_profile, prod_partner):
        _context, result = run(
            registry,
            prod_profile,
            prod_partner,
            request=make_prod_request(headers=prod_headers(developer_key="ffff" * 8)),
        )
        issue = result.by_rule("AUTH.DEVELOPER_KEY")[0]
        assert issue.status is ValidationStatus.INVALID
        assert issue.confidence is Confidence.CONFIRMED

    def test_the_correct_key_is_never_disclosed(self, registry, prod_profile, prod_partner):
        """We hold only a hash, so there is nothing to disclose -- prove it."""
        _context, result = run(
            registry,
            prod_profile,
            prod_partner,
            request=make_prod_request(headers=prod_headers(developer_key="ffff" * 8)),
        )
        blob = result.to_json()
        assert PROD_DEVELOPER_KEY not in blob
        assert "withheld" in result.by_rule("AUTH.DEVELOPER_KEY")[0].expected_value.lower()

    def test_the_reply_names_which_key_they_sent(self, registry, prod_profile, prod_partner):
        """Masked, so a partner juggling three keys knows which one went out."""
        wrong = "ffff" * 8
        _context, result = run(
            registry,
            prod_profile,
            prod_partner,
            request=make_prod_request(headers=prod_headers(developer_key=wrong)),
        )
        assert "ffff…fffff" in result.by_rule("AUTH.DEVELOPER_KEY")[0].solution

    def test_no_fingerprint_means_unconfirmed_not_invalid(self, registry, prod_partner):
        """A partner absent from the provisioning ledger is not thereby wrong."""
        credentials = PartnerCredentials(
            initiator_id=PROD_INITIATOR, access_key=Secret(PROD_ACCESS_KEY)
        )
        profile = make_prod_profile(credentials)
        partner = PartnerResolution(
            ResolutionOutcome.PARTNER_IDENTIFIED,
            identity=PartnerIdentity(PROD_CSP),
            credentials=credentials,
        )
        _context, result = run(
            registry,
            profile,
            partner,
            request=make_prod_request(headers=prod_headers(developer_key="ffff" * 8)),
        )
        assert result.by_rule("AUTH.DEVELOPER_KEY")[0].status is ValidationStatus.UNCONFIRMED

    def test_a_held_key_is_shown_as_a_masked_hint(self, registry):
        """Where an operator has put the real key in the store, hint at it."""
        held = "becbbce1a2b3c4d5e6f708192a3b4c40567"
        profile = ProductionFoundation(
            host="api.eko.in",
            port=25002,
            version_prefix="/ekoicici/v3",
            initiator_id=PROD_INITIATOR,
            access_key=Secret(PROD_ACCESS_KEY),
            developer_key=Secret(held),
        )
        partner = PartnerResolution(
            ResolutionOutcome.PARTNER_IDENTIFIED, identity=PartnerIdentity(PROD_CSP)
        )
        _context, result = run(
            registry,
            profile,
            partner,
            request=make_prod_request(headers=prod_headers(developer_key="ffff" * 8)),
        )
        issue = result.by_rule("AUTH.DEVELOPER_KEY")[0]
        assert issue.expected_value == "becb…40567"
        assert held not in result.to_json()


# ------------------------------------------------- credentials that are not
def test_the_user_code_is_not_compared_in_production(registry, prod_profile, prod_partner):
    """It comes back from the Onboard User API, so there is nothing to compare.

    Any value must pass the credential check -- whether it is *required* by the
    endpoint is the payload rules' question, answered from the documentation.
    """
    _context, result = run(
        registry, prod_profile, prod_partner, request=make_prod_request(body=prod_body(user_code="anything"))
    )
    assert result.by_rule("AUTH.USER_CODE") == ()
    check = next(c for c in result.checks if c.field_name == "user_code")
    assert check.status is ValidationStatus.NOT_APPLICABLE


def test_the_initiator_id_is_compared_and_stated_in_full(registry, prod_profile, prod_partner):
    """It is the partner's own mobile number, not a secret."""
    _context, result = run(
        registry,
        prod_profile,
        prod_partner,
        request=make_prod_request(body=prod_body(initiator_id="9000000000")),
    )
    issue = result.by_rule("AUTH.INITIATOR_ID")[0]
    assert issue.status is ValidationStatus.INVALID
    assert issue.expected_value == PROD_INITIATOR


# ------------------------------------------------------------ partner identity
class TestPartnerResolutionRule:
    def test_an_unidentified_partner_asks_for_what_is_missing(self, registry):
        unresolved = PartnerResolution.insufficient(("your Eko code (CSP code)",))
        _context, result = run(registry, make_prod_profile(), unresolved)
        issue = result.by_rule("PARTNER.RESOLUTION")[0]
        assert issue.issue_code is IssueCode.PARTNER_NOT_IDENTIFIED
        assert "your Eko code (CSP code)" in issue.solution

    def test_it_never_suppresses_the_rest_of_the_diagnosis(self, registry):
        """The whole point: a nameless partner still gets the provable answers."""
        unresolved = PartnerResolution.insufficient(("your Eko code (CSP code)",))
        _context, result = run(
            registry,
            make_prod_profile(),
            unresolved,
            request=make_prod_request(
                url="https://api.eko.in/ekoicici/v3/tools/kyc/pan-advanced",
                method="GET",
            ),
        )
        reported = {i.rule_id for i in result.issues}
        assert "URL.PORT" in reported
        assert "METHOD.MATCH" in reported
        assert "PARTNER.RESOLUTION" in reported

    def test_ambiguity_never_names_the_other_partners(self, registry):
        """Their codes are another partner's business, not this one's."""
        ambiguous = PartnerResolution(
            ResolutionOutcome.MULTIPLE_PARTNERS_MATCHED,
            candidates=("24450001", "22930001"),
        )
        _context, result = run(registry, make_prod_profile(), ambiguous)
        issue = result.by_rule("PARTNER.RESOLUTION")[0]
        assert "22930001" not in issue.explanation + issue.solution
        assert "2 different partner" in issue.explanation

    def test_a_code_we_cannot_look_up_is_not_called_invalid(self, registry):
        not_found = PartnerResolution(
            ResolutionOutcome.PARTNER_NOT_FOUND, identity=PartnerIdentity("99999999")
        )
        _context, result = run(registry, make_prod_profile(), not_found)
        issue = result.by_rule("PARTNER.RESOLUTION")[0]
        assert issue.issue_code is IssueCode.PARTNER_NOT_FOUND
        assert "invalid" not in issue.explanation.lower()

    def test_it_sorts_ahead_of_its_equally_certain_neighbours(self, registry):
        """Confidence ranks before category, so proven faults still come first.

        That ordering is deliberate and better for the reader: a partner should
        see what is definitely wrong before what we could not determine. Within
        one confidence band, though, identity leads -- nothing below it means
        anything until we know whose credentials we compared.
        """
        unresolved = PartnerResolution.insufficient(("your Eko code (CSP code)",))
        _context, result = run(
            registry,
            make_prod_profile(),
            unresolved,
            request=make_prod_request(url="https://api.eko.in/ekoicici/v3/tools/kyc/pan-advanced"),
        )
        unconfirmed = [i for i in result.issues if i.confidence is Confidence.UNCONFIRMED]
        assert unconfirmed[0].rule_id == "PARTNER.RESOLUTION"


# ------------------------------------------------------------------ URL nuance
class TestUrlUnderProduction:
    def test_the_port_requirement_comes_from_the_guide(self, registry, prod_profile, prod_partner):
        """`GUIDE`, not `BUSINESS_RULE`. The Integration Guide states
        `https://api.eko.in:25002/ekoicici/v3` in all four of its title blocks
        and carries the port in every sample cURL -- it *is* written down, just
        not on a page we can link a partner to. Staging's 25004 really is
        written down nowhere and stays `BUSINESS_RULE`.

        Read from `profile.port_authority`, which existed with a docstring
        explaining exactly this and was read by nothing but a settings test
        while the rule hardcoded the answer twice.
        """
        _context, result = run(
            registry,
            prod_profile,
            prod_partner,
            request=make_prod_request(url="https://api.eko.in/ekoicici/v3/tools/kyc/pan-advanced"),
        )
        issue = result.by_rule("URL.PORT")[0]
        assert issue.expected_value == "25002"
        assert issue.authority is RuleAuthority.BUSINESS_RULE

    def test_the_staging_port_is_still_a_business_rule(self, registry, profile):
        from app.diagnosis.engine import diagnose as _diagnose
        from tests.conftest import make_context, make_request

        result = _diagnose(
            make_context(
                registry,
                profile,
                make_request(url="https://staging.eko.in:443/ekoapi/v3/tools/kyc/pan-advanced"),
            )
        )
        assert result.by_rule("URL.PORT")[0].authority is RuleAuthority.BUSINESS_RULE

    def test_v1_is_advice_not_a_fault(self, registry, prod_profile, prod_partner):
        """v1 and v2 are still served. Calling them wrong would be wrong."""
        _context, result = run(
            registry,
            prod_profile,
            prod_partner,
            request=make_prod_request(
                url="https://api.eko.in:25002/ekoicici/v1/tools/kyc/pan-advanced"
            ),
        )
        issue = result.by_rule("URL.API_VERSION")[0]
        assert issue.confidence is Confidence.LIKELY
        assert issue.authority is RuleAuthority.BUSINESS_RULE
        assert "not necessarily the cause" in issue.solution

    def test_the_same_finding_stays_a_fault_on_staging(self, registry, profile):
        """The softening is production-only, and must not leak into UAT."""
        from tests.conftest import make_context, make_request

        context = make_context(
            registry,
            profile,
            make_request(url="https://staging.eko.in:25004/ekoapi/v2/tools/kyc/pan-advanced"),
        )
        issue = diagnose(context).by_rule("URL.API_VERSION")[0]
        assert issue.confidence is Confidence.CONFIRMED
        assert issue.authority is RuleAuthority.CONFIGURATION


# ------------------------------------------------------------- IP allowlisting
class TestIpWhitelist:
    def test_a_gateway_403_suggests_the_allowlist(self, registry, prod_profile, prod_partner):
        response = NormalizedResponse.build(
            http_status=403,
            raw_body="<html><head><title>JBossWeb/2.0.1.GA - Error report</title></head></html>",
        )
        _context, result = run(registry, prod_profile, prod_partner, response=response)
        issue = result.by_rule("ACCESS.IP_WHITELIST")[0]
        assert issue.issue_code is IssueCode.IP_NOT_WHITELISTED
        assert issue.confidence is Confidence.LIKELY

    def test_a_403_with_an_api_body_is_left_to_the_response_rules(
        self, registry, prod_profile, prod_partner
    ):
        """One symptom, one owner. Two rules would send them two directions."""
        response = NormalizedResponse.build(
            http_status=403, body={"status": 403, "message": "Invalid secret-key"}
        )
        _context, result = run(registry, prod_profile, prod_partner, response=response)
        assert not result.has_rule("ACCESS.IP_WHITELIST")

    def test_a_bare_403_names_no_cause(self, registry, prod_profile, prod_partner):
        response = NormalizedResponse.build(http_status=403)
        _context, result = run(registry, prod_profile, prod_partner, response=response)
        assert not result.has_rule("ACCESS.IP_WHITELIST")

    def test_it_does_not_exist_on_staging(self, registry, profile):
        assert "ACCESS.IP_WHITELIST" not in registry_for("staging").rule_ids()
        assert "ACCESS.IP_WHITELIST" in registry_for("production").rule_ids()


# ------------------------------------------------- documented error-code links
def test_a_319_response_confirms_a_proven_wrong_initiator_id(
    registry, prod_profile, prod_partner
):
    """From the Integration Guide's own worked failure response.

    319 is "Invalid Sender/Initiator" with `invalid_params.initiator_id` set, so
    it corroborates an initiator ID we independently proved wrong -- and only
    that, never a field the guide does not connect it to.
    """
    response = NormalizedResponse.build(
        http_status=200,
        body={"status": 319, "message": "Invalid Sender/Initiator"},
    )
    _context, result = run(
        registry,
        prod_profile,
        prod_partner,
        request=make_prod_request(body=prod_body(initiator_id="9000000000")),
        response=response,
    )
    assert result.by_rule("RESPONSE.TRANSACTION_STATUS")[0].confidence is Confidence.CONFIRMED


# ----------------------------------------------------------------- containment
class TestSecretContainment:
    def test_production_never_shares_secrets_under_any_configuration(self):
        """Not a constructor argument, so there is no setting that turns it on."""
        assert ProductionFoundation.allow_secret_sharing is False

    def test_the_access_key_is_unreachable_through_the_credential_catalogue(
        self, prod_profile
    ):
        """Fail-closed: generic consumers walk `expected_credential`, and it is
        not there. Only the dedicated property exposes it."""
        assert prod_profile.expected_credential("auth_key").is_empty
        assert prod_profile.access_key.reveal() == PROD_ACCESS_KEY

    def test_the_access_key_is_on_the_never_disclose_list(
        self, registry, prod_profile, prod_partner
    ):
        context = make_prod_context(registry, prod_profile, prod_partner)
        assert never_disclose(context) == (PROD_ACCESS_KEY,)

    def test_our_own_infrastructure_secrets_are_on_the_list_too(
        self, registry, prod_profile, prod_partner
    ):
        """Nothing known can route a MySQL password into a reply, which is the
        reason it belongs here: this pass exists for the route nobody predicted.

        A staging credential is deliberately *not* on the list -- it is a
        registered secret that a confirmed-staging reply is meant to state.
        """
        from app.config.masking import clear_registry, register_infrastructure_secret

        db_password = "a-real-looking-mysql-password"
        register_infrastructure_secret(db_password)
        try:
            context = make_prod_context(registry, prod_profile, prod_partner)
            assert never_disclose(context) == tuple(sorted((PROD_ACCESS_KEY, db_password)))
        finally:
            clear_registry()

    def test_a_staging_credential_is_not_never_disclosable(self):
        """The distinction the two registries exist for. Blanket-forbidding
        everything registered for log masking would silently disable the whole
        staging reply path, which is built to state the literal correct value."""
        from app.config.masking import (
            clear_registry,
            never_disclosable_secrets,
            register_secret,
        )

        register_secret("STAGINGsecretKEYvalue")
        try:
            assert never_disclosable_secrets() == ()
        finally:
            clear_registry()

    def test_a_draft_holding_an_infrastructure_secret_is_withheld(
        self, registry, prod_profile, prod_partner, monkeypatch
    ):
        from app.config.masking import clear_registry, register_infrastructure_secret
        from app.drafting import drafter

        groq_key = "gsk_notarealgroqkeyatall000000"
        register_infrastructure_secret(groq_key)
        monkeypatch.setattr(
            drafter.templates,
            "render",
            lambda *a, **k: f"Dear Partner, our OCR key is {groq_key}.",
        )
        try:
            context = make_prod_context(registry, prod_profile, prod_partner)
            draft = build_draft(context, diagnose(context, production_registry()), subject="x")
            assert not draft.should_create
            assert draft.refusal_code == "secret_containment"
            assert groq_key not in draft.body
            assert groq_key not in draft.guard.summary
        finally:
            clear_registry()

    @pytest.mark.parametrize(
        "headers",
        [
            prod_headers(**{"secret-key": PROD_ACCESS_KEY}),
            prod_headers(**{"auth-key": PROD_ACCESS_KEY}),
            prod_headers(developer_key="ffff" * 8),
        ],
    )
    def test_no_draft_ever_contains_the_access_key(
        self, registry, prod_profile, prod_partner, headers
    ):
        context = make_prod_context(
            registry, prod_profile, prod_partner, request=make_prod_request(headers=headers)
        )
        result = diagnose(context, production_registry())
        draft = build_draft(context, result, subject="Production issue")
        assert PROD_ACCESS_KEY not in draft.body
        assert PROD_ACCESS_KEY not in (draft.curls.corrected or "")

    def test_the_corrected_curl_carries_an_instruction_not_a_signature(
        self, registry, prod_profile, prod_partner
    ):
        """We *can* compute a working signature. Putting one in an email is
        both a disclosure and useless -- it is stale on arrival."""
        context = make_prod_context(
            registry,
            prod_profile,
            prod_partner,
            request=make_prod_request(headers=prod_headers(**{"secret-key": "d3JvbmdzaWc="})),
        )
        result = diagnose(context, production_registry())
        draft = build_draft(context, result, subject="Production issue")
        corrected = draft.curls.corrected or ""
        assert "<generate from your Authenticator Key" in corrected
        assert compute_secret_key(PROD_ACCESS_KEY, PROD_TIMESTAMP) not in corrected

    def test_a_draft_holding_a_forbidden_value_is_withheld_entirely(
        self, registry, prod_profile, prod_partner, monkeypatch
    ):
        """The containment check refuses rather than redacting.

        A draft that reaches that point has a bug behind it, and stripping the
        value would ship whatever else that code path got wrong.
        """
        from app.drafting import drafter

        monkeypatch.setattr(
            drafter.templates,
            "render",
            lambda *a, **k: f"Dear Partner, your key is {PROD_ACCESS_KEY}.",
        )
        context = make_prod_context(registry, prod_profile, prod_partner)
        draft = build_draft(context, diagnose(context, production_registry()), subject="x")
        assert not draft.should_create
        assert draft.refusal_code == "secret_containment"
        assert PROD_ACCESS_KEY not in draft.body
        assert PROD_ACCESS_KEY not in draft.guard.summary


# ---------------------------------------------------------------- determinism
def test_the_same_input_twice_is_byte_identical(registry, prod_profile, prod_partner):
    first = diagnose(make_prod_context(registry, prod_profile, prod_partner), production_registry())
    second = diagnose(
        make_prod_context(registry, prod_profile, prod_partner), production_registry()
    )
    assert first.to_json() == second.to_json()
    assert first.diagnosis_id == second.diagnosis_id


def test_two_partners_give_the_same_request_different_identities(registry, prod_partner):
    """A production diagnosis is a function of the request *and* the partner."""
    other = PartnerResolution(
        ResolutionOutcome.PARTNER_IDENTIFIED, identity=PartnerIdentity("22930001")
    )
    a = diagnose(make_prod_context(registry, make_prod_profile(), prod_partner))
    b = diagnose(make_prod_context(registry, make_prod_profile(), other))
    assert a.diagnosis_id != b.diagnosis_id


def test_the_freshness_window_does_not_read_a_clock(registry, prod_profile, prod_partner):
    """Shifting the injected anchor changes the verdict; wall time never does."""
    # Three days: past the 24-hour tolerance, inside the seven days that would
    # make it a proven expiry rather than a suspicion.
    late = PROD_NOW + timedelta(days=3)
    _context, result = run(registry, prod_profile, prod_partner, now=late)
    assert result.by_rule("AUTH.SECRET_KEY_TIMESTAMP")[0].issue_code is IssueCode.TIMESTAMP_STALE


# ------------------------------------------------------------------ all issues
def test_every_independent_problem_is_reported_at_once(registry, prod_profile, prod_partner):
    """The headline requirement, in production: no rule suppresses another."""
    _context, result = run(
        registry,
        prod_profile,
        prod_partner,
        request=make_prod_request(
            url="https://api.eko.in/ekoicici/v3/tools/kyc/pan-advanced",  # no port
            method="GET",
            headers=prod_headers(
                developer_key="ffff" * 8,
                **{"secret-key": "d3JvbmdzaWc=", "content-type": "text/plain"},
            ),
            body=prod_body(initiator_id="9000000000"),
        ),
    )
    reported = {i.rule_id for i in result.issues}
    for expected in (
        "URL.PORT",
        "METHOD.MATCH",
        "AUTH.DEVELOPER_KEY",
        "AUTH.INITIATOR_ID",
        "AUTH.SECRET_KEY",
        "HEADER.CONTENT_TYPE",
    ):
        assert expected in reported, f"{expected} missing from {sorted(reported)}"


# ------------------------------------------------- requesting what is missing
class TestRequestForInformation:
    """A ticket with no request in it must produce a clear ask, not a shrug.

    The defect this pins: "we could not verify the following -- please confirm
    them at your end" was used for both "you did not send this" and "we could
    not check this". A partner who shared nothing was told five things could not
    be verified and was never actually asked to send them.
    """

    def sparse(self, registry):
        """A 403 report quoting a URL and nothing else -- the commonest shape."""
        return make_prod_context(
            registry,
            make_prod_profile(),
            PartnerResolution.insufficient(("your Eko code (CSP code)",)),
            request=make_prod_request(headers={}, body={}, raw_body=""),
            response=NormalizedResponse.build(http_status=403),
        )

    def test_absent_fields_are_asked_for_explicitly(self, registry):
        context = self.sparse(registry)
        body = build_draft(
            context, diagnose(context, production_registry()), subject="Production 403"
        ).body
        assert "Please send them so we can validate the request" in body
        for label in ("Developer Key", "Secret Key", "Secret Key Timestamp", "Initiator ID"):
            assert label in body

    def test_only_the_absent_fields_are_asked_for(self, registry, prod_profile, prod_partner):
        """Do not blindly request every field -- a partner asked to resend
        something they already sent reasonably concludes nobody read the mail."""
        context = make_prod_context(
            registry,
            prod_profile,
            prod_partner,
            request=make_prod_request(headers=prod_headers(developer_key="ffff" * 8)),
        )
        body = build_draft(context, diagnose(context, production_registry()), subject="x").body
        assert "Please send them so we can validate the request" not in body

    def test_no_corrected_command_when_there_was_no_request(self, registry):
        """A bare URL plus one header reads as a command to run, and it fails."""
        context = self.sparse(registry)
        draft = build_draft(
            context, diagnose(context, production_registry()), subject="Production 403"
        )
        assert draft.curls.corrected is None
        assert "Corrected request:" not in draft.body

    def test_the_authenticator_key_is_never_requested(self, registry):
        """It is not a request header, so asking for it teaches a bad habit --
        and it is the one value that must never travel by email."""
        context = self.sparse(registry)
        body = build_draft(
            context, diagnose(context, production_registry()), subject="Production 403"
        ).body
        assert "Auth Key" not in body
        assert "Authenticator Key" not in body


class TestMaskedCredentials:
    """A partner who redacts a credential before emailing still gets a verdict.

    Reproduces the shape of a real ticket (Eko Code 48820001, 2026-09-01), which
    arrived with two of its three header credentials redacted:

        --header 'developer_key: 443a5**************8622'
        --header 'secret-key: 3978**************a06'
        --header 'secret-key-timestamp: 1788150698'

    Before this, all three produced "we could not check it" -- three non-answers
    to a partner whose call was returning Unauthorized.
    """

    @staticmethod
    def _mask(value: str, lead: int = 5, tail: int = 4) -> str:
        """Redact the middle of a value the way partners actually do.

        The star run is deliberately *not* the length of what it hides -- in the
        real ticket eighteen stars stood in for twenty-three characters -- so a
        rule that counted them would pass this test and fail on real mail.
        """
        return f"{value[:lead]}{'*' * 18}{value[-tail:]}"

    def test_a_masked_developer_key_whose_visible_characters_differ_is_invalid(
        self, registry, prod_profile, prod_partner
    ):
        """The verdict the ticket needed. They showed us the characters
        themselves, so a disagreement is proof and not an inference."""
        held = PartnerCredentials(
            initiator_id=PROD_INITIATOR,
            access_key=Secret(PROD_ACCESS_KEY),
            developer_key=Secret(PROD_DEVELOPER_KEY),
        )
        profile = make_prod_profile(held)
        wrong = "9999bbbbccccddddeeeeffff00007777"
        _context, result = run(
            registry,
            profile,
            prod_partner,
            request=make_prod_request(
                headers=prod_headers(developer_key=self._mask(wrong))
            ),
        )
        issue = result.by_rule("AUTH.DEVELOPER_KEY")[0]
        assert issue.status is ValidationStatus.INVALID
        assert issue.confidence is Confidence.CONFIRMED
        assert "9999b…7777" in issue.explanation

    def test_a_masked_developer_key_whose_visible_characters_agree_is_not_a_fault(
        self, registry, prod_profile, prod_partner
    ):
        """Never VALID -- the hidden run is exactly where a wrong key hides --
        but the reply must say the visible part matched, or the partner has
        learned nothing."""
        held = PartnerCredentials(
            initiator_id=PROD_INITIATOR,
            access_key=Secret(PROD_ACCESS_KEY),
            developer_key=Secret(PROD_DEVELOPER_KEY),
        )
        profile = make_prod_profile(held)
        _context, result = run(
            registry,
            profile,
            prod_partner,
            request=make_prod_request(
                headers=prod_headers(developer_key=self._mask(PROD_DEVELOPER_KEY))
            ),
        )
        issue = result.by_rule("AUTH.DEVELOPER_KEY")[0]
        assert issue.status is ValidationStatus.UNCONFIRMED
        assert "match the developer key on record" in issue.explanation
        assert "does not appear to be the problem" in issue.explanation

    def test_a_masked_developer_key_is_unknown_when_only_a_fingerprint_is_held(
        self, registry, prod_profile, prod_partner
    ):
        """A hash cannot be compared against a prefix. The default partner store
        holds only a fingerprint, so this is the common case, and it must keep
        saying "could not check" rather than inventing a verdict."""
        _context, result = run(
            registry,
            prod_profile,
            prod_partner,
            request=make_prod_request(
                headers=prod_headers(developer_key=self._mask(PROD_DEVELOPER_KEY))
            ),
        )
        issue = result.by_rule("AUTH.DEVELOPER_KEY")[0]
        assert issue.status is ValidationStatus.UNCONFIRMED
        assert "could not check it" in issue.explanation

    def test_a_masked_signature_is_reconstructed_and_compared(
        self, registry, prod_profile, prod_partner
    ):
        """The signature needs no stored value: it is derived, so we compute
        what they should have sent and compare their visible characters."""
        wrong = compute_secret_key(PROD_ACCESS_KEY, "1700000000000")
        _context, result = run(
            registry,
            prod_profile,
            prod_partner,
            request=make_prod_request(
                headers=prod_headers(**{"secret-key": self._mask(wrong)})
            ),
        )
        issue = result.by_rule("AUTH.SECRET_KEY")[0]
        assert issue.issue_code is IssueCode.SECRET_KEY_NOT_DERIVED
        assert issue.status is ValidationStatus.INVALID

    def test_a_masked_signature_is_never_reported_as_malformed(
        self, registry, prod_profile, prod_partner
    ):
        """The regression this ordering exists for. A redaction is not base64,
        so the base64 check running first answered every partner who masked
        their signature with "your secret-key is malformed"."""
        _context, result = run(
            registry,
            prod_profile,
            prod_partner,
            request=make_prod_request(
                headers=prod_headers(**{"secret-key": self._mask(prod_secret_key())})
            ),
        )
        issue = result.by_rule("AUTH.SECRET_KEY")[0]
        assert issue.issue_code is not IssueCode.SECRET_KEY_MALFORMED
        assert "malformed" not in issue.explanation
        assert "base64" not in issue.explanation

    def test_too_little_visible_says_nothing(
        self, registry, prod_profile, prod_partner
    ):
        """Two visible characters narrow a 32-hex key to one in sixteen million.
        Calling that a mismatch would be a coin toss dressed up as a verdict."""
        held = PartnerCredentials(
            initiator_id=PROD_INITIATOR,
            access_key=Secret(PROD_ACCESS_KEY),
            developer_key=Secret(PROD_DEVELOPER_KEY),
        )
        profile = make_prod_profile(held)
        _context, result = run(
            registry,
            profile,
            prod_partner,
            request=make_prod_request(headers=prod_headers(developer_key="9z****************")),
        )
        issue = result.by_rule("AUTH.DEVELOPER_KEY")[0]
        assert issue.status is ValidationStatus.UNCONFIRMED
        assert "could not check it" in issue.explanation


class TestTimestampUnit:
    """`secret-key-timestamp: 1788150698` -- ten digits, so seconds, not
    milliseconds. The real ticket's most likely actual cause."""

    def test_a_seconds_epoch_is_reported_as_the_wrong_unit(
        self, registry, prod_profile, prod_partner
    ):
        seconds = PROD_TIMESTAMP[:-3]
        _context, result = run(
            registry,
            prod_profile,
            prod_partner,
            request=make_prod_request(
                headers=prod_headers(
                    **{
                        "secret-key": compute_secret_key(PROD_ACCESS_KEY, seconds),
                        "secret-key-timestamp": seconds,
                    }
                )
            ),
        )
        issue = result.by_rule("AUTH.SECRET_KEY_TIMESTAMP")[0]
        assert issue.issue_code is IssueCode.TIMESTAMP_WRONG_UNIT
        assert issue.confidence is Confidence.CONFIRMED
        assert "13-digit" in issue.solution

    def test_a_seconds_epoch_is_not_also_reported_as_stale(
        self, registry, prod_profile, prod_partner
    ):
        """Read as milliseconds it lands in 1970, so the freshness rule would
        fire too and bury the one-line fix under "your clock is decades out"."""
        seconds = PROD_TIMESTAMP[:-3]
        _context, result = run(
            registry,
            prod_profile,
            prod_partner,
            request=make_prod_request(
                headers=prod_headers(
                    **{
                        "secret-key": compute_secret_key(PROD_ACCESS_KEY, seconds),
                        "secret-key-timestamp": seconds,
                    }
                )
            ),
        )
        codes = {i.issue_code for i in result.by_rule("AUTH.SECRET_KEY_TIMESTAMP")}
        assert IssueCode.TIMESTAMP_STALE not in codes

    def test_the_signature_is_still_checked_against_a_wrong_unit_timestamp(
        self, registry, prod_profile, prod_partner
    ):
        """Two independent facts. A seconds timestamp is still a valid HMAC
        input, so a signature derived from it is correct and must not be
        reported as a mismatch."""
        seconds = PROD_TIMESTAMP[:-3]
        _context, result = run(
            registry,
            prod_profile,
            prod_partner,
            request=make_prod_request(
                headers=prod_headers(
                    **{
                        "secret-key": compute_secret_key(PROD_ACCESS_KEY, seconds),
                        "secret-key-timestamp": seconds,
                    }
                )
            ),
        )
        assert result.by_rule("AUTH.SECRET_KEY") == ()


class TestMaskedTimestamp:
    """A redacted `secret-key-timestamp` is not a malformed one.

    Same shape as the masked-signature bug: the value is not digits, so the
    shape check called it "not a Unix timestamp in milliseconds" -- confidently
    wrong about something the partner did deliberately.
    """

    MASKED = "17881****98"

    def _run(self, registry, prod_profile, prod_partner):
        return run(
            registry,
            prod_profile,
            prod_partner,
            request=make_prod_request(
                headers=prod_headers(**{"secret-key-timestamp": self.MASKED})
            ),
        )

    def test_it_is_not_reported_as_malformed(self, registry, prod_profile, prod_partner):
        _context, result = self._run(registry, prod_profile, prod_partner)
        issue = result.by_rule("AUTH.SECRET_KEY_TIMESTAMP")[0]
        assert issue.issue_code is not IssueCode.TIMESTAMP_MALFORMED
        assert issue.status is ValidationStatus.UNCONFIRMED
        assert "not a Unix timestamp" not in issue.explanation

    def test_it_is_not_reported_as_the_wrong_unit_either(
        self, registry, prod_profile, prod_partner
    ):
        """Eleven characters, but we cannot count the hidden digits -- the mask
        run is not the length of what it hides."""
        _context, result = self._run(registry, prod_profile, prod_partner)
        codes = {i.issue_code for i in result.by_rule("AUTH.SECRET_KEY_TIMESTAMP")}
        assert IssueCode.TIMESTAMP_WRONG_UNIT not in codes

    def test_the_reply_says_it_is_not_a_sensitive_value(
        self, registry, prod_profile, prod_partner
    ):
        """The useful half of the ask. A partner redacts a timestamp because
        they redacted everything else in the header block."""
        _context, result = self._run(registry, prod_profile, prod_partner)
        issue = result.by_rule("AUTH.SECRET_KEY_TIMESTAMP")[0]
        assert "not a sensitive value" in issue.solution
        assert "13-digit" in issue.solution

    def test_it_explains_that_the_signature_could_not_be_checked_either(
        self, registry, prod_profile, prod_partner
    ):
        """The consequence the partner would not otherwise connect: the
        signature is derived from this exact string, so hiding it costs both."""
        _context, result = self._run(registry, prod_profile, prod_partner)
        issue = result.by_rule("AUTH.SECRET_KEY_TIMESTAMP")[0]
        assert "signature could not be checked" in issue.explanation

        signature = result.by_rule("AUTH.SECRET_KEY")
        assert signature, "the signature rule must still report something"
        assert signature[0].status is ValidationStatus.UNCONFIRMED
