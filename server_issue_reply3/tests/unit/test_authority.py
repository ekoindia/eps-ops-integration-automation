"""Where every finding says its expectation came from.

`PRODUCTION_DIAGNOSIS_CASES.md` documents the vocabulary as the difference
between a fact and an assumption. Nothing pinned it, and the enum could express
only three of the labels the document used -- so a Guide-sourced expectation
(the port, the `wadh` value, the Guide's nine status codes) was stamped
`BUSINESS_RULE`, meaning "written down nowhere", and a value read live out of
`ekocsp` was stamped `CONFIGURATION`, as though it came from a `.env`.

The table below is the contract. A new rule fails this file until it is added,
which is the point: an authority nobody chose is an authority nobody can trust.
"""

from __future__ import annotations

import pytest

from app.diagnosis.engine import diagnose
from app.diagnosis.registry import registry_for
from app.domain.enums import RuleAuthority
from tests.conftest import (
    make_context,
    make_prod_context,
    make_prod_request,
    make_request,
    prod_headers,
)

#: rule_id -> the authority its class declares. A value may be a per-environment
#: mapping, because two rule ids are served by **different classes** in each
#: environment: on staging `AUTH.SECRET_KEY` and `AUTH.SECRET_KEY_TIMESTAMP` are
#: generic exact-match credential rules reading `.env` constants, while in
#: production they are the signature rules, which recompute the HMAC from the
#: formula the published documentation states and ships a test vector for.
#:
#: Where a *profile* narrows an authority rather than a class declaring it, the
#: narrowing is asserted in `TestTheProfileNarrowsIt` below.
DECLARED: dict[str, RuleAuthority | dict[str, RuleAuthority]] = {
    # -- URL: mostly this deployment's own configuration
    "URL.NO_URL": RuleAuthority.CONFIGURATION,
    "URL.MALFORMED": RuleAuthority.CONFIGURATION,
    "URL.NO_HOST": RuleAuthority.CONFIGURATION,
    "URL.HOST": RuleAuthority.CONFIGURATION,
    # profile-driven: BUSINESS_RULE on staging, GUIDE in production
    "URL.PORT": RuleAuthority.BUSINESS_RULE,
    # profile-driven: CONFIGURATION on staging, BUSINESS_RULE in production
    "URL.API_VERSION": RuleAuthority.CONFIGURATION,
    "URL.ENDPOINT": RuleAuthority.DOCUMENTATION,
    "METHOD.MATCH": RuleAuthority.DOCUMENTATION,
    # -- credentials: profile-driven, VERIFIED for the two production lookups
    "AUTH.USER_CODE": RuleAuthority.CONFIGURATION,
    "AUTH.INITIATOR_ID": RuleAuthority.CONFIGURATION,
    "AUTH.DEVELOPER_KEY": RuleAuthority.CONFIGURATION,
    # The UAT constants really are `.env` values, and that is the whole basis
    # for the finding: we know which environment we issued them for.
    "AUTH.SANDBOX_CREDENTIAL": RuleAuthority.CONFIGURATION,
    "AUTH.SECRET_KEY": {
        "staging": RuleAuthority.CONFIGURATION,
        "production": RuleAuthority.DOCUMENTATION,
    },
    "AUTH.SECRET_KEY_TIMESTAMP": {
        "staging": RuleAuthority.CONFIGURATION,
        "production": RuleAuthority.DOCUMENTATION,
    },
    "AUTH.AUTH_KEY": RuleAuthority.CONFIGURATION,
    # -- the signing key travelling in a header is true nowhere but production
    "AUTH.AUTH_KEY_EXPOSED": RuleAuthority.BUSINESS_RULE,
    # -- headers and payload: read from the endpoint registry
    "HEADER.REQUIRED": RuleAuthority.DOCUMENTATION,
    "HEADER.CONTENT_TYPE": RuleAuthority.DOCUMENTATION,
    "PAYLOAD.REQUIRED_FIELD": RuleAuthority.DOCUMENTATION,
    "PAYLOAD.REQUIRED_QUERY_PARAM": RuleAuthority.DOCUMENTATION,
    "PAYLOAD.REQUIRED_PATH_PARAM": RuleAuthority.DOCUMENTATION,
    "PAYLOAD.UNDOCUMENTED_FIELD": RuleAuthority.DOCUMENTATION,
    "PAYLOAD.TYPE": RuleAuthority.DOCUMENTATION,
    "PAYLOAD.LOOKUP_ID": RuleAuthority.DOCUMENTATION,
    # the condition and the operator number are both stated in the published
    # description; nothing here is a table we keep
    "PAYLOAD.CONDITIONAL_FIELD": RuleAuthority.DOCUMENTATION,
    # the endpoint's own description is what says this field carries ciphertext,
    # which is also what keeps it silent on the calls that take a plain number
    "PAYLOAD.AADHAAR_ENCRYPTION": RuleAuthority.DOCUMENTATION,
    # the bundle states "Parameters vary by operator" and documents the call
    # that supplies them; nothing here is inferred
    "PAYLOAD.PREREQUISITE_LOOKUP": RuleAuthority.DOCUMENTATION,
    "PAYLOAD.FIELD_SHAPE": RuleAuthority.DOCUMENTATION,
    "PAYLOAD.CONSTRAINT": RuleAuthority.DOCUMENTATION,
    # the API's own `invalid_params`: neither docs nor config said it
    "PAYLOAD.API_REJECTED_FIELD": RuleAuthority.BUSINESS_RULE,
    # an accepted value somebody observed working and wrote into
    # `config/endpoint_field_values.json`. **Not** DOCUMENTATION: the whole
    # premise of an entry is that the published page does not say this, and on
    # the first one it says the opposite -- citing the documentation for a value
    # it contradicts would be a false citation
    "PAYLOAD.KNOWN_VALUE": RuleAuthority.BUSINESS_RULE,
    "PAYLOAD.FIELD_NAME": RuleAuthority.BUSINESS_RULE,
    "PAYLOAD.FINO_DMT_WADH": RuleAuthority.BUSINESS_RULE,
    "RESPONSE.UAT_PATTERN_NUMBER": RuleAuthority.BUSINESS_RULE,
    # the endpoint spec's own `example`, compared against the value the API
    # refused. Read straight off the bundle, so DOCUMENTATION is exactly right
    # -- the finding *is* that our documentation is wrong
    "PAYLOAD.DOCUMENTED_EXAMPLE_REJECTED": RuleAuthority.DOCUMENTATION,
    # a known cause of one status on one endpoint, hand-written and reviewed.
    # Neither document states it, which is why it exists and why it is reported
    # UNCONFIRMED rather than as a correction
    "PAYLOAD.ALSO_CHECK": RuleAuthority.BUSINESS_RULE,
    # the Guide states the value twice and names it as the fix for the exact
    # failure reason partners report
    "PAYLOAD.WADH": RuleAuthority.DOCUMENTATION,
    "RESPONSE.HTTP_STATUS": RuleAuthority.DOCUMENTATION,
    "RESPONSE.TRANSACTION_STATUS": RuleAuthority.DOCUMENTATION,
    # `sampleSuccessResponse.data`, which 92 of the 101 endpoints carry. It
    # quotes what the documented example *shows* and never what it omits, so
    # the claim really is the documentation's -- and a Guide-sourced endpoint
    # downgrades itself through `spec_authority`, as the other spec-reading
    # rules do
    "RESPONSE.DATA_SHAPE": RuleAuthority.DOCUMENTATION,
    # 31 documented response types carry a `next` slug. The finding quotes that
    # graph rather than inferring a workflow, so it is DOCUMENTATION like the
    # response rules it sits beside
    "SEQUENCE.PREREQUISITE_NOT_MET": RuleAuthority.DOCUMENTATION,
    # -- production-only
    "PARTNER.RESOLUTION": RuleAuthority.CONFIGURATION,
    # a fingerprint from `server_creds_share`'s provisioning ledger is what says
    # the key is not this partner's, which is what VERIFIED means
    "PARTNER.FOREIGN_CREDENTIAL": RuleAuthority.VERIFIED,
    "ACCESS.IP_WHITELIST": RuleAuthority.BUSINESS_RULE,
    # -- hand-edited config, deliberately
    "SERVICE.ADVISORY": RuleAuthority.BUSINESS_RULE,
    # -- the Integration Guide's own Working / Not-working table. Not
    # DOCUMENTATION: there is no published page carrying it, which is exactly
    # the distinction `GUIDE` was added to express
}


def _expected(rule_id: str, profile_name: str) -> RuleAuthority:
    entry = DECLARED[rule_id]
    return entry[profile_name] if isinstance(entry, dict) else entry


@pytest.mark.parametrize("profile_name", ["staging", "production"])
def test_every_registered_rule_declares_a_reviewed_authority(profile_name):
    for rule in registry_for(profile_name).ordered_rules():
        assert rule.rule_id in DECLARED, (
            f"{rule.rule_id} has no entry in this file's table. Decide where its "
            "expectation comes from and record it here."
        )
        assert rule.authority is _expected(rule.rule_id, profile_name), rule.rule_id


def test_the_table_has_no_rules_that_no_longer_exist():
    live = set(registry_for("staging").rule_ids()) | set(registry_for("production").rule_ids())
    assert set(DECLARED) == live


def test_no_rule_claims_unresolved():
    """`UNRESOLVED` exists so the taxonomy is complete where documentation is
    described. A rule claiming it would be a verdict built on nothing -- an
    unresolved expectation is reported as needing a human instead."""
    for name in ("staging", "production"):
        for rule in registry_for(name).ordered_rules():
            assert rule.authority is not RuleAuthority.UNRESOLVED, rule.rule_id


class TestTheProfileNarrowsIt:
    """Three rules learn their expectation from different places in each
    environment, and the profile is the one place that knows which."""

    def test_the_port(self, registry, profile, prod_profile, prod_partner):
        staging = diagnose(
            make_context(
                registry,
                profile,
                make_request(url="https://staging.eko.in:443/ekoapi/v3/tools/kyc/pan-advanced"),
            )
        )
        assert staging.by_rule("URL.PORT")[0].authority is RuleAuthority.BUSINESS_RULE

        production = diagnose(
            make_prod_context(
                registry,
                prod_profile,
                prod_partner,
                request=make_prod_request(
                    url="https://api.eko.in/ekoicici/v3/tools/kyc/pan-advanced"
                ),
            ),
            registry_for("production"),
        )
        assert production.by_rule("URL.PORT")[0].authority is RuleAuthority.BUSINESS_RULE

    def test_the_production_lookups_are_verified_not_configuration(
        self, registry, prod_profile, prod_partner
    ):
        result = diagnose(
            make_prod_context(
                registry,
                prod_profile,
                prod_partner,
                request=make_prod_request(
                    headers=prod_headers(developer_key="ffff" * 8),
                    body={"initiator_id": "9000000000", "pan_number": "ABCDE1234F"},
                ),
            ),
            registry_for("production"),
        )
        for rule_id in ("AUTH.DEVELOPER_KEY", "AUTH.INITIATOR_ID"):
            issue = result.by_rule(rule_id)[0]
            assert issue.authority is RuleAuthority.VERIFIED, rule_id

    def test_a_staging_credential_stays_configuration(self, registry, profile):
        result = diagnose(
            make_context(
                registry, profile, make_request(body={"user_code": "12345678"})
            )
        )
        issue = result.by_rule("AUTH.USER_CODE")[0]
        assert issue.authority is RuleAuthority.CONFIGURATION


class TestAStatusCodeCarriesItsOwnAuthority:
    """The bundle documents sixteen codes; the Integration Guide documents nine
    more that production tickets are actually about, transcribed by hand into
    `config/production_status_codes.json`.

    That file's own `_authority` key has said "GUIDE" since it was written --
    "Eko's own document but not a published doc page we can link a partner to".
    Nothing read it, so a 461, 1295 or 1714 finding cited `DOCUMENTATION` and
    implied a page that does not carry the code.
    """

    def test_a_bundle_code_is_documentation(self):
        from app.apidocs.registry import EndpointRegistry

        table = EndpointRegistry.load("knowledge/eps_bundle.json").error_codes
        assert table.http(403).authority is RuleAuthority.DOCUMENTATION
        assert table.transaction(463).authority is RuleAuthority.DOCUMENTATION

    def test_a_guide_code_is_guide(self):
        from app.apidocs.status_codes import load

        for code in load().codes:
            assert code.authority is RuleAuthority.BUSINESS_RULE, code.code

    def test_a_finding_built_on_a_guide_code_says_guide(
        self, registry, prod_profile, prod_partner
    ):
        from app.domain.models import NormalizedResponse

        result = diagnose(
            make_prod_context(
                registry,
                prod_profile,
                prod_partner,
                response=NormalizedResponse.build(
                    http_status=200,
                    body={"status": 1714, "message": "KYC Fail"},
                ),
            ),
            registry_for("production"),
        )
        issue = result.by_rule("RESPONSE.TRANSACTION_STATUS")[0]
        assert issue.authority is RuleAuthority.BUSINESS_RULE

    def test_a_finding_built_on_a_bundle_code_still_says_documentation(
        self, registry, prod_profile, prod_partner
    ):
        from app.domain.models import NormalizedResponse

        result = diagnose(
            make_prod_context(
                registry,
                prod_profile,
                prod_partner,
                response=NormalizedResponse.build(http_status=405),
            ),
            registry_for("production"),
        )
        issue = result.by_rule("RESPONSE.HTTP_STATUS")[0]
        assert issue.authority is RuleAuthority.DOCUMENTATION


class TestVerifiedMeansSomethingWasLookedUp:
    """Found in review. `credential_authority` returned `VERIFIED` for
    `initiator_id`/`developer_key` unconditionally, so on an unidentified
    partner two findings whose own text reads *"No expected developer key is
    configured for production, so it could not be checked"* were stamped
    `VERIFIED` -- which the enum documents as a live `ekocsp` lookup or a
    fingerprint against the provisioning ledger. Nothing was looked up.

    The same class of dishonest label this whole change set exists to remove.
    A label is only worth having if it can be false.
    """

    def test_an_identified_partner_is_verified(self, prod_profile):
        assert prod_profile.credential_authority("initiator_id") is RuleAuthority.VERIFIED
        assert prod_profile.credential_authority("developer_key") is RuleAuthority.VERIFIED

    def test_an_unidentified_partner_is_not(self):
        from app.partners.models import PartnerCredentials
        from tests.conftest import make_prod_profile

        empty = make_prod_profile(PartnerCredentials())
        assert empty.credential_authority("initiator_id") is RuleAuthority.CONFIGURATION
        assert empty.credential_authority("developer_key") is RuleAuthority.CONFIGURATION

    def test_a_finding_that_could_not_be_checked_does_not_claim_verified(self, registry):
        from app.partners.models import PartnerCredentials, PartnerResolution
        from tests.conftest import make_prod_profile

        profile = make_prod_profile(PartnerCredentials())
        result = diagnose(
            make_prod_context(
                registry,
                profile,
                PartnerResolution.insufficient(("your Eko code (CSP code)",)),
                request=make_prod_request(),
            ),
            registry_for("production"),
        )
        for rule_id in ("AUTH.DEVELOPER_KEY", "AUTH.INITIATOR_ID"):
            issue = result.by_rule(rule_id)[0]
            assert "could not be checked" in issue.explanation, rule_id
            assert issue.authority is RuleAuthority.CONFIGURATION, rule_id
