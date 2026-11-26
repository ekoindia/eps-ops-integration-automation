"""The environment gate.

One support mailbox carries both staging and production tickets, so the
environment is established from the request, never assumed. Getting this wrong
in the permissive direction means confidently telling a production partner to
use staging credentials.
"""

from __future__ import annotations

from app.diagnosis.engine import diagnose
from app.diagnosis.scope import classify_environment
from app.domain.enums import (
    Confidence,
    DetectedEnvironment,
    IssueCode,
    ValidationStatus,
)
from tests.conftest import (
    FIXTURE_CREDENTIALS,
    foreign_credentials,
    good_body,
    good_headers,
    make_context,
    make_request,
)

PROD_URL = "https://api.eko.in/ekoicici/v3/tools/kyc/pan-advanced"


_foreign_credentials = foreign_credentials


# -- classification ---------------------------------------------------------
def test_staging_host_is_staging(profile):
    verdict = classify_environment(make_request(), profile)
    assert verdict.detected is DetectedEnvironment.STAGING


def test_production_host_with_foreign_credentials_is_production(profile):
    headers, body = _foreign_credentials()
    verdict = classify_environment(
        make_request(url=PROD_URL, headers=headers, body=body), profile
    )
    assert verdict.detected is DetectedEnvironment.PRODUCTION
    assert "production host" in verdict.reason


def test_production_path_prefix_is_production(profile):
    headers, body = _foreign_credentials()
    verdict = classify_environment(
        make_request(
            url="https://gateway.example.com/ekoicici/v3/tools/kyc/pan-advanced",
            headers=headers,
            body=body,
        ),
        profile,
    )
    assert verdict.detected is DetectedEnvironment.PRODUCTION
    assert "production API prefix" in verdict.reason


def test_production_host_with_staging_credentials_is_a_wrong_host_mistake(profile):
    """The commonest real case: a staging partner sent their staging request to
    the production host. Refusing that would refuse the very mistake we exist
    to catch."""
    verdict = classify_environment(make_request(url=PROD_URL), profile)
    assert verdict.detected is DetectedEnvironment.STAGING
    assert "wrong host" in verdict.reason


def test_unrecognised_host_is_unknown(profile):
    """Foreign credentials, deliberately: with the fixed staging set present the
    credential rung would settle it, and this test is about the host."""
    headers, body = _foreign_credentials()
    verdict = classify_environment(
        make_request(
            url="https://someone-elses-proxy.example.com/ekoapi/v3/x",
            headers=headers,
            body=body,
        ),
        profile,
    )
    assert verdict.detected is DetectedEnvironment.UNKNOWN
    assert "fixed staging credential" in verdict.signals


def test_absent_url_is_unknown_when_nothing_else_identifies_it(profile):
    headers, body = _foreign_credentials()
    verdict = classify_environment(
        make_request(url=None, headers=headers, body=body), profile
    )
    assert verdict.detected is DetectedEnvironment.UNKNOWN
    assert verdict.signals == (
        "production host or path marker",
        "staging host",
        "platform port",
        "fixed staging credential",
        "stated environment",
    )


def test_a_fixed_staging_credential_settles_it_with_no_url_at_all(profile):
    """The rung that answers most refused tickets.

    43 `refused_environment_unknown` against 11 drafts ever created, with
    `URL.NO_URL` on 36 of them. The staging credentials are fixed constants
    shared by every UAT partner, so an exact match really does say "UAT": a
    production partner holds their own key and would never send the UAT one.

    Not a new kind of trust either -- the production-host rung already treats
    the same evidence as strong enough to *override* a production marker, which
    is a bolder claim than deciding a case with no host to contradict.
    """
    verdict = classify_environment(make_request(url=None), profile)
    assert verdict.detected is DetectedEnvironment.STAGING
    assert "only UAT uses" in verdict.reason


def test_the_loaded_profiles_own_port_settles_an_unrecognised_host(profile):
    """Read from the profile, never a hardcoded pair.

    A module constant `{25004: STAGING, 25002: PRODUCTION}` goes stale the
    moment `STAGING_BASE_PORT` is overridden -- the same divergence already
    recorded for `UrlPortRule` and `port_authority`. The cost is that a
    production port behind an unknown host is left UNKNOWN rather than guessed
    at, which is the cautious direction.
    """
    headers, body = _foreign_credentials()
    staging = classify_environment(
        make_request(
            url=f"https://gateway.partner.example.com:{profile.base_port}/x",
            headers=headers,
            body=body,
        ),
        profile,
    )
    assert staging.detected is DetectedEnvironment.STAGING
    assert str(profile.base_port) in staging.reason

    other = classify_environment(
        make_request(
            url="https://gateway.partner.example.com:25002/x", headers=headers, body=body
        ),
        profile,
    )
    assert other.detected is DetectedEnvironment.UNKNOWN


# -- the gate ---------------------------------------------------------------
def test_a_production_request_is_refused_not_diagnosed(registry, profile):
    headers, body = _foreign_credentials()
    result = diagnose(
        make_context(registry, profile, make_request(url=PROD_URL, headers=headers, body=body))
    )
    assert len(result.issues) == 1
    issue = result.issues[0]
    assert issue.issue_code is IssueCode.OUT_OF_SCOPE_ENVIRONMENT
    assert issue.status is ValidationStatus.NOT_APPLICABLE
    assert issue.rule_id == "ENGINE.ENVIRONMENT_SCOPE"


def test_a_refused_production_request_leaks_no_staging_values(registry, profile):
    """The whole reason the gate exists."""
    headers, body = _foreign_credentials()
    result = diagnose(
        make_context(registry, profile, make_request(url=PROD_URL, headers=headers, body=body))
    )
    blob = result.to_json()
    for value in FIXTURE_CREDENTIALS.values():
        assert value not in blob
    assert "25004" not in blob


def test_a_wrong_host_staging_request_is_still_fully_diagnosed(registry, profile):
    result = diagnose(make_context(registry, profile, make_request(url=PROD_URL)))
    assert result.has_rule("URL.HOST")
    assert not result.has_rule("ENGINE.ENVIRONMENT_SCOPE")
    assert result.by_rule("URL.HOST")[0].expected_value == "staging.eko.in"


def test_an_unconfirmed_environment_withholds_every_credential_value(registry, profile):
    """Not a secrecy question. If we cannot tell which environment they are on,
    *every* staging value is potentially the wrong answer -- including the ones
    that are not secret, like the initiator ID. Telling a partner who might be
    on production to use the staging initiator ID is bad advice regardless."""
    result = diagnose(
        make_context(
            registry,
            profile,
            make_request(
                url="https://unknown-proxy.example.com/ekoapi/v3/tools/kyc/pan-advanced",
                # Foreign credentials: with any fixed staging value present the
                # credential rung settles the environment, and then there is
                # nothing unconfirmed to withhold.
                headers=_foreign_credentials()[0],
                body=_foreign_credentials()[1],
            ),
        )
    )
    auth_issues = [i for i in result.issues if i.category == "AUTH"]
    assert auth_issues
    blob = result.to_json()
    for value in FIXTURE_CREDENTIALS.values():
        if value == "20810200":
            continue  # the published user code; checked separately below
        assert value not in blob, f"{value} leaked for an unconfirmed environment"
    for issue in auth_issues:
        assert "confirm which environment" in (issue.expected_value or "")
        assert "confirm whether you are integrating" in issue.solution
    # Even the non-sensitive user code is withheld.
    user_code = result.by_rule("AUTH.USER_CODE")[0]
    assert user_code.expected_value != "20810200"


def test_a_confirmed_staging_environment_still_states_the_value(registry, profile):
    result = diagnose(
        make_context(
            registry, profile, make_request(headers=good_headers(developer_key="wrong-value"))
        )
    )
    issue = result.by_rule("AUTH.DEVELOPER_KEY")[0]
    assert issue.expected_value == FIXTURE_CREDENTIALS["developer_key"]


def test_environment_classification_is_reproducible(registry, profile):
    ctx = make_context(registry, profile, make_request(url=PROD_URL))
    assert diagnose(ctx).to_json() == diagnose(ctx).to_json()


# -- refusing to draft ------------------------------------------------------
def test_an_unconfirmed_environment_produces_no_draft(registry, profile):
    """Learned from a live run: with no confirmed environment every corrected
    value is a placeholder, and the reply is a wall of "please confirm which
    environment" — no use to the partner, and a liability if sent unread."""
    from app.drafting.drafter import build_draft

    context = make_context(
        registry,
        profile,
        make_request(
            url="https://unknown-proxy.example.com/ekoapi/v3/tools/kyc/pan-advanced",
            headers=_foreign_credentials()[0],
            body=_foreign_credentials()[1],
        ),
    )
    draft = build_draft(context, diagnose(context), subject="Issue")
    assert not draft.should_create
    assert draft.refusal_code == "environment_unknown"
    assert draft.body == ""


def test_a_production_refusal_is_reported_separately(registry, profile):
    from app.drafting.drafter import build_draft

    context = make_context(
        registry,
        profile,
        make_request(
            url=PROD_URL,
            headers=good_headers(
                developer_key="theirs",
                **{
                    "secret-key": "theirs",
                    "secret-key-timestamp": "1799999999999",
                    "auth-key": "11111111-1111-4111-8111-111111111111",
                },
            ),
            body=good_body(user_code="99887766", initiator_id="8888888888"),
        ),
    )
    draft = build_draft(context, diagnose(context), subject="Issue")
    assert draft.refusal_code == "production"


class TestAPathOnlyRequestClassifies:
    """`/ekoicici/` settles the environment with no host beside it.

    Live thread ``1a05c7c63de1155f``: the partner pasted a rooted path and
    never repeated the base URL they configured months ago. `parsed_url`
    returns None without a hostname, so classification returned UNKNOWN and the
    drafter refused -- on a request whose own path names the environment.
    """

    PROD_PATH = "/ekoicici/v1/customer/payment/bbps/bill?initiator_id=6000030224"

    def test_the_production_prefix_decides_it(self, profile):
        headers, body = _foreign_credentials()
        verdict = classify_environment(
            make_request(url=self.PROD_PATH, method="GET", headers=headers, body=body),
            profile,
        )
        assert verdict.detected is DetectedEnvironment.PRODUCTION
        assert verdict.signal == "/ekoicici/"

    def test_a_path_with_no_marker_stays_unknown(self, profile):
        """The staging prefix `/ekoapi/` is deliberately **not** a rung.

        It is as much a staging marker as `/ekoicici/` is a production one, and
        the symmetry is tempting -- but the costs are not. Classifying a
        production partner's ticket as staging hands them UAT credentials as the
        "correct" values, because staging sharing is on. A prefix they may have
        copied from the docs is not worth that.
        """
        headers, body = _foreign_credentials()
        verdict = classify_environment(
            make_request(url="/ekoapi/v3/tools/kyc/pan-advanced", method="GET",
                         headers=headers, body=body),
            profile,
        )
        assert verdict.detected is DetectedEnvironment.UNKNOWN

    def test_a_staging_path_plus_a_fixed_credential_does_settle_it(self, profile):
        """Where the prefix is corroborated, the credential rung has decided
        already -- which is why the prefix needs no rung of its own."""
        verdict = classify_environment(
            make_request(url="/ekoapi/v3/tools/kyc/pan-advanced", method="GET"), profile
        )
        assert verdict.detected is DetectedEnvironment.STAGING

    def test_no_url_at_all_still_stays_unknown(self, profile):
        headers, body = _foreign_credentials()
        verdict = classify_environment(
            make_request(url="", method="GET", headers=headers, body=body), profile
        )
        assert verdict.detected is DetectedEnvironment.UNKNOWN


class TestAnUnknownEnvironmentStillAnswersWhatItCan:
    """The largest outcome in the operator log was `refused_environment_unknown`
    -- 43 of them, against 11 drafts the system has ever created, with
    `URL.NO_URL` firing on 36. Refusing whenever the environment was unknown
    threw away every finding that did not depend on it.

    A wrong HTTP method, a required field the documentation names, a `wadh` the
    Guide states, a field the API's own `invalid_params` rejected: all true
    whichever environment the partner meant. The engine's own comment says so
    -- and this gate discarded them anyway.
    """

    @staticmethod
    def _unknown(registry, profile, **kwargs):
        headers, body = foreign_credentials()
        return make_context(
            registry,
            profile,
            make_request(
                url="https://gw.partner.example.com/tools/kyc/pan-advanced",
                headers=headers,
                body=body,
                **kwargs,
            ),
        )

    def test_a_provable_fault_is_drafted(self, registry, profile):
        from app.drafting.drafter import build_draft

        context = self._unknown(registry, profile, method="GET")
        assert not context.environment_confirmed
        draft = build_draft(context, diagnose(context), subject="Issue")
        assert draft.should_create
        assert "POST" in draft.body

    def test_nothing_environment_dependent_is_stated(self, registry, profile):
        """Withholding the credential *values* is not enough, and that was the
        trap: the URL rules state concrete constants, so a first cut of this
        drafted "please use staging.eko.in" and "port 25004" to a partner who
        might be live on production."""
        from app.drafting.drafter import build_draft

        context = self._unknown(registry, profile, method="GET")
        draft = build_draft(context, diagnose(context), subject="Issue")
        for constant in ("staging.eko.in", "25004", "/ekoapi/v3"):
            assert constant not in draft.body, constant
            assert constant not in (draft.curls.corrected or ""), constant
        for value in FIXTURE_CREDENTIALS.values():
            assert value not in draft.body, value

    def test_the_reply_asks_which_environment_and_says_why(self, registry, profile):
        from app.drafting.drafter import build_draft

        context = self._unknown(registry, profile, method="GET")
        draft = build_draft(context, diagnose(context), subject="Issue")
        assert "staging (UAT) environment or production" in draft.body
        assert "we have not commented on those above" in draft.body

    def test_the_stored_diagnosis_still_records_everything(self, registry, profile):
        """The reply is filtered; the audit record is not. A diagnosis that
        forgot what it compared could not answer "why did you report this?"."""
        context = self._unknown(registry, profile, method="GET")
        result = diagnose(context)
        assert result.has_rule("URL.HOST")
        assert result.has_rule("AUTH.DEVELOPER_KEY")
        assert result.has_rule("METHOD.MATCH")

    def test_with_nothing_provable_it_still_refuses(self, registry, profile):
        """The wall-of-placeholders case the refusal was written for is
        unchanged: no environment, and nothing that stands without one."""
        from app.drafting.drafter import build_draft

        context = self._unknown(registry, profile)  # method matches the docs
        result = diagnose(context)
        assert not any(i.rule_id.startswith("METHOD.") for i in result.issues)
        draft = build_draft(context, result, subject="Issue")
        assert not draft.should_create
        assert draft.refusal_code == "environment_unknown"

    def test_only_confirmed_findings_carry_a_reply(self, registry, profile):
        """A `LIKELY` or `UNCONFIRMED` finding is not enough on its own -- a
        reply built from hedges, under an environment we could not establish,
        is the wall of hedges the refusal exists to prevent."""
        from app.drafting.drafter import _stands_without_the_environment

        context = self._unknown(registry, profile)
        result = diagnose(context)
        unconfirmed = [
            i for i in result.issues if i.rule_id.startswith(("HEADER.", "PAYLOAD."))
        ]
        assert all(i.confidence is not Confidence.CONFIRMED for i in unconfirmed)
        assert not _stands_without_the_environment(result)


class TestOnlyASecretCredentialProvesAnEnvironment:
    """Found in review. Rung 4 accepted any of the six credentials matching a
    staging constant, and two of them are not secrets: this project's own notes
    say `user_code` "is **not** a production credential" -- it comes back from
    Onboard User per network -- and `initiator_id` is the partner's own mobile
    number.

    So a request with a foreign production `developer_key` and the published
    UAT `user_code` classified STAGING, with the reason *"the fixed staging
    user_code, which only UAT uses"*, which is false. And a wrong STAGING
    verdict is the expensive direction: staging sharing is on, so it hands the
    partner UAT credentials as the correct ones.
    """

    def test_the_published_user_code_alone_proves_nothing(self, profile):
        verdict = classify_environment(
            make_request(
                url=None,
                headers=good_headers(
                    developer_key="prod-developer-key-not-ours",
                    **{
                        "secret-key": "prod-secret-not-ours",
                        "secret-key-timestamp": "1712345678901",
                        "auth-key": "11111111-1111-4111-8111-111111111111",
                    },
                ),
                body=good_body(user_code="20810200", initiator_id="8888888888"),
            ),
            profile,
        )
        assert verdict.detected is DetectedEnvironment.UNKNOWN

    def test_a_real_staging_key_still_proves_it(self, profile):
        verdict = classify_environment(make_request(url=None), profile)
        assert verdict.detected is DetectedEnvironment.STAGING
        assert verdict.signal in ("developer_key", "secret_key", "auth_key")


class TestNothingEnvironmentDependentEscapesThroughAPrerequisite:
    """Found in review, and verbatim the failure the block's own comment claims
    to prevent.

    `PAYLOAD.LOOKUP_ID` is genuinely environment-independent -- a state name
    where a numeric id belongs is wrong everywhere -- so it both unlocked the
    draft and printed its `prerequisite_command`, which is built from
    `profile.base_url()`. With the environment unknown the loaded profile is
    staging, so the reply carried
    `curl 'https://staging.eko.in:25004/ekoapi/v3/...get-states'` twice.
    """

    def test_the_prerequisite_command_is_stripped(self, registry, profile):
        from app.apidocs.registry import EndpointRegistry
        from app.diagnosis.context import build_context
        from app.drafting.drafter import build_draft

        headers, body = foreign_credentials()
        body = dict(body)
        body.update(
            {
                "state_id": "Madhya Pradesh",
                "office_address": {"state_id": "Madhya Pradesh"},
            }
        )
        context = build_context(
            request=make_request(
                url="https://gw.partner.example.com/admin/network/agent/36855003"
                "/aeps-fingpay/activate",
                method="PUT",
                headers=headers,
                body=body,
            ),
            profile=profile,
            registry=EndpointRegistry.load("knowledge/eps_bundle.json"),
        )
        assert not context.environment_confirmed
        result = diagnose(context)
        assert result.by_rule("PAYLOAD.LOOKUP_ID"), "premise: the lookup finding fires"
        draft = build_draft(context, result, subject="Activation failing")
        assert draft.should_create
        for constant in ("staging.eko.in", "25004", "/ekoapi/v3"):
            assert constant not in draft.body, constant

    def test_a_content_type_claim_is_not_made_either(self, registry, profile):
        """`HEADER.CONTENT_TYPE` judges against `accepted_content_types`, which
        differs by environment on purpose -- production accepts form-encoded
        and staging calls it `LIKELY` wrong. Listing the `HEADER.` prefix told a
        partner who might be live on production that the form-encoded body
        Eko's own Integration Guide teaches them is wrong."""
        from app.drafting.drafter import build_draft

        headers, body = foreign_credentials()
        headers = dict(headers)
        headers["content-type"] = "application/x-www-form-urlencoded"
        context = make_context(
            registry,
            profile,
            make_request(
                url="https://gw.partner.example.com/tools/kyc/pan-advanced",
                method="GET",
                headers=headers,
                body=body,
            ),
        )
        draft = build_draft(context, diagnose(context), subject="Issue")
        assert draft.should_create, "the method finding still carries the reply"
        assert "Content-Type" not in draft.body


class TestVerdictsUnderAnUnprovenProfile:
    """E6. With the environment unknown the *staging* profile still loads, and
    staging credentials are fixed constants -- so a partner's production
    `initiator_id` was compared against a UAT constant and stored `CONFIRMED`
    INVALID. Nothing went out (the reply drops it and the thread refuses), but
    the stored result is the audit record an operator reads.
    """

    @staticmethod
    def _unknown_environment(registry, profile, **kwargs):
        headers, body = foreign_credentials()
        return make_context(
            registry,
            profile,
            make_request(
                url="https://gw.partner.example.com/tools/kyc/pan-advanced",
                headers=headers,
                body=body,
                **kwargs,
            ),
        )

    def test_a_credential_verdict_is_not_confirmed(self, registry, profile):
        context = self._unknown_environment(registry, profile, method="GET")
        assert not context.environment_confirmed
        result = diagnose(context)
        auth = [i for i in result.issues if i.rule_id.startswith("AUTH.")]
        assert auth, "premise: the credential rules compared something"
        assert all(i.confidence is not Confidence.CONFIRMED for i in auth), (
            "a credential judged against a profile we could not establish "
            "must not be recorded CONFIRMED"
        )

    def test_the_reason_is_recorded_and_names_no_value(self, registry, profile):
        context = self._unknown_environment(registry, profile, method="GET")
        result = diagnose(context)
        sentence = [d for d in result.degradations if "could not be established" in d]
        assert sentence, "the downgrade must not be silent"
        for value in FIXTURE_CREDENTIALS.values():
            assert value not in sentence[0]

    def test_a_malformed_url_stays_confirmed(self, registry, profile):
        """The regression that broke golden `prod_023`.

        The first cut of the cap inverted `ENVIRONMENT_INDEPENDENT`, so every
        rule id not on that list was read as "decided by the profile".
        `URL.MALFORMED` is not: it fires because the string will not parse,
        which is true in both environments, and it only *quotes*
        `profile.base_url()` in the correction it offers. Downgrading it
        recorded "we could not confirm this URL is malformed" about a string
        that cannot be a URL anywhere.
        """
        headers, body = foreign_credentials()
        context = make_context(
            registry,
            profile,
            make_request(
                url="htp:/api.eko.in:25002 ekoicici/v3/tools/kyc/pan-advanced",
                headers=headers,
                body=body,
            ),
        )
        assert not context.environment_confirmed, "premise: the environment is unknown"
        malformed = diagnose(context).by_rule("URL.MALFORMED")
        assert malformed, "premise: the URL will not parse"
        assert malformed[0].confidence is Confidence.CONFIRMED

    def test_a_confirmed_environment_caps_nothing(self, registry, profile):
        headers, body = foreign_credentials()
        context = make_context(
            registry,
            profile,
            make_request(method="GET", headers=headers, body=body),
        )
        assert context.environment_confirmed, "premise: the staging host settles it"
        result = diagnose(context)
        assert not [d for d in result.degradations if "could not be established" in d]
