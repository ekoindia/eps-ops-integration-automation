"""The environment the partner says they are on, and what it may not unlock.

`refused_environment_unknown` was the largest outcome in the operator log --
43 against 11 drafts ever created -- and the ticket that forced this rung had
answered the question in its own subject line:

    Subject: UAT Blocked: Getting 461 "Incorrect model name" for
             activate-aeps-fingpay
    We are currently integrating ... in your Sandbox/UAT environment ...

The reply asked *"whether this request is against the staging (UAT) environment
or production"*.

Two properties are load-bearing and both are asserted here: a statement is the
**last** rung, so anything the request itself proves outranks it; and a verdict
reached this way does **not** unlock credential sharing, because classifying a
production ticket as staging hands the partner UAT credentials as the correct
values.
"""

from __future__ import annotations

import pytest

from app.diagnosis.engine import diagnose
from app.diagnosis.rules.authentication import WITHHELD
from app.diagnosis.scope import classify_environment
from app.domain.enums import DetectedEnvironment
from app.domain.models import Message
from app.evidence.environment_statement import (
    PRODUCTION,
    STAGING,
    stated_environment,
    stated_environment_in,
)
from app.evidence.normalizer import normalize_messages
from tests.conftest import make_context
from tests.conftest import make_request as _make_request


def make_request(**kwargs):
    """A request carrying **no** credentials.

    The shared fixture supplies `good_headers()`, whose `developer_key` is the
    fixed staging constant -- so rung 4 settles every one of these threads
    before the statement rung is reached, and a test meaning to exercise the
    last rung would silently be exercising the fourth.
    """
    kwargs.setdefault("headers", {})
    kwargs.setdefault("body", {})
    return _make_request(**kwargs)


TICKET = (
    'UAT Blocked: Getting 461 "Incorrect model name" for activate-aeps-fingpay\n'
    "We are currently integrating the AePS Fingpay Agent Onboarding API in your\n"
    "Sandbox/UAT environment. Could you let us know the exact mock string for\n"
    "modelname that is currently whitelisted in your Staging environment?\n"
    "Looking forward to your quick help so we can unblock this and move towards\n"
    "production."
)


class TestReadingTheStatement:
    def test_the_real_ticket_reads_as_staging(self):
        """It names production too, in the last line. That mention is a plan,
        and reading it as a fact would classify a UAT ticket as production."""
        found = stated_environment(TICKET)
        assert found is not None
        assert found.environment == STAGING

    @pytest.mark.parametrize(
        ("text", "expected"),
        [
            ("We are integrating in your Sandbox/UAT environment.", STAGING),
            ("Getting 461 in UAT.", STAGING),
            ("Our staging calls fail with 403.", STAGING),
            ("Our production integration is failing with 403.", PRODUCTION),
            # "live on production" is a statement of fact about a running
            # integration. Treating bare `live` as a word of intent discarded it
            # along with "going live", which is why `go`/`going` carry that.
            ("We are live on production and the API returns 461.", PRODUCTION),
        ],
    )
    def test_a_plain_statement_is_read(self, text, expected):
        found = stated_environment(text)
        assert found is not None and found.environment == expected

    @pytest.mark.parametrize(
        ("text", "why"),
        [
            ("Please share the BBPS commission structure.", "names neither"),
            ("The product catalogue is missing plans.", "`prod` is not a word here"),
            (
                "We plan to go to production next week; right now UAT works.",
                "production is a plan, and UAT sits in the same intent clause",
            ),
            (
                "We tested in UAT before going to production.",
                "one sentence, both named, both inside the intent",
            ),
            (
                "This works on UAT but fails on production.",
                "genuinely about both -- a person has to read it",
            ),
        ],
    )
    def test_an_unclear_thread_stays_unknown(self, text, why):
        assert stated_environment(text) is None, why

    def test_the_excerpt_is_the_partners_own_line(self):
        found = stated_environment(TICKET)
        assert found is not None
        assert found.excerpt.startswith("UAT Blocked")


class TestTheRungIsLast:
    def test_a_statement_settles_a_thread_with_no_url(self, profile):
        verdict = classify_environment(
            make_request(url=None, stated_environment=STAGING), profile
        )
        assert verdict.detected is DetectedEnvironment.STAGING
        assert verdict.from_statement is True
        assert "stated environment" in verdict.signals

    def test_the_request_outranks_what_they_say_about_it(self, profile):
        """A production host with a `production` statement is production either
        way -- the point is that the *host* is what the verdict cites, so a
        wrong statement cannot move a verdict the request already settles."""
        verdict = classify_environment(
            make_request(
                url="https://api.eko.in:25002/ekoicici/v3/tools/kyc/pan-advanced",
                stated_environment=STAGING,
            ),
            profile,
        )
        assert verdict.detected is DetectedEnvironment.PRODUCTION
        assert verdict.from_statement is False

    def test_the_staging_host_outranks_it_too(self, profile):
        verdict = classify_environment(
            make_request(
                url="https://staging.eko.in:25004/ekoapi/v3/tools/kyc/pan-advanced",
                stated_environment=PRODUCTION,
            ),
            profile,
        )
        assert verdict.detected is DetectedEnvironment.STAGING
        assert verdict.from_statement is False

    def test_saying_nothing_leaves_it_unknown(self, profile):
        verdict = classify_environment(make_request(url=None), profile)
        assert verdict.detected is DetectedEnvironment.UNKNOWN
        assert verdict.from_statement is False


class TestWhatAStatementDoesNotUnlock:
    """The asymmetry `scope` weighs when it keeps the staging path prefix off
    the ladder: a wrong STAGING verdict hands a production partner UAT
    credentials as the correct values."""

    def test_a_stated_environment_does_not_share_secrets(self, registry, profile):
        context = make_context(
            registry,
            profile,
            # No URL: the default fixture's is the staging host, which rung 2
            # settles before the statement rung.
            request=make_request(url=None, stated_environment=STAGING),
        )
        assert context.environment_confirmed is True
        assert context.may_share_secrets() is False

    def test_a_host_proven_environment_still_does(self, registry, profile):
        context = make_context(
            registry,
            profile,
            request=make_request(
                url="https://staging.eko.in:25004/ekoapi/v3/tools/kyc/pan-advanced"
            ),
        )
        assert context.may_share_secrets() is True

    def test_no_profile_constant_is_quoted_back_as_the_value_to_use(
        self, registry, profile
    ):
        """Found on the ticket itself, after the statement rung landed.

        Confirming the environment unlocked every credential rule's
        `expected_value`, so a response-only mail that had pasted no request at
        all came back with four numbered instructions quoting the UAT
        `initiator_id`, `user_code` and a **fixed** `secret-key-timestamp`.
        The last one is bad advice in either environment: it is computed per
        request. A statement is good enough to judge and to stop asking; it is
        not good enough to hand back a constant.
        """
        result = diagnose(
            make_context(
                registry,
                profile,
                request=make_request(url=None, stated_environment=STAGING),
            )
        )
        quoted = [
            issue.expected_value
            for issue in result.issues
            if issue.rule_id.startswith("AUTH.")
        ]
        assert quoted, "the credential rules should still report"
        assert all(v in (None, WITHHELD) for v in quoted), quoted

    def test_a_proven_environment_still_states_them(self, registry, profile):
        result = diagnose(
            make_context(
                registry,
                profile,
                request=make_request(
                    url="https://staging.eko.in:25004/ekoapi/v3/tools/kyc/pan-advanced",
                    headers={},
                    body={},
                ),
            )
        )
        quoted = [
            issue.expected_value
            for issue in result.issues
            if issue.rule_id == "AUTH.INITIATOR_ID"
        ]
        assert quoted and quoted[0] not in (None, WITHHELD)

    def test_the_verdict_records_which_it_was(self, profile):
        """The operator log reads this. "We could not establish it" and "they
        told us" need to be different answers."""
        verdict = classify_environment(
            make_request(url=None, stated_environment=STAGING), profile
        )
        assert verdict.to_json_obj()["from_statement"] is True


class TestLiveAndTheLatestWord:
    """Rack, 2026-10-06: 56 threads refused as `environment unknown`, at least
    five of which said where they were in plain words."""

    @pytest.mark.parametrize(
        "text",
        [
            "LIVE BBPS payment failing for customer",
            "We are getting 401 on the live API.",
            "The issue is on live, UAT was fine last month.\nPlease check on live.",
            "Our live credentials return 403.",
        ],
    )
    def test_live_naming_the_environment_is_production(self, text):
        if "UAT" in text:
            # names both: a person has to read it
            assert stated_environment(text) is None
            return
        found = stated_environment(text)
        assert found is not None and found.environment == PRODUCTION

    @pytest.mark.parametrize(
        "text",
        [
            "Our live app shows an error.",
            "This is a live issue for our customers.",
            "We want to go live next week.",
            "The service went live yesterday",
        ],
    )
    def test_live_as_ordinary_english_says_nothing(self, text):
        assert stated_environment(text) is None

    def test_asking_for_activation_is_not_a_statement(self):
        found = stated_environment(
            "BBPS Credit Card Bill Payment - UAT integration help & production activation"
        )
        assert found is not None and found.environment == STAGING

    def test_the_latest_message_settles_it(self):
        found = stated_environment_in(["UAT works fine.", "Now production is failing with 403."])
        assert found is not None and found.environment == PRODUCTION

    def test_a_latest_message_naming_both_is_unknown(self):
        assert stated_environment_in(["UAT is fine.", "Works on UAT but fails on production."]) is None

    def test_a_silent_latest_message_defers_to_the_one_before(self):
        found = stated_environment_in(["We are testing on UAT.", "Any update please?"])
        assert found is not None and found.environment == STAGING

    def test_our_quoted_mail_does_not_cancel_their_words(self):
        """`1a0bbec2af435d69`: the partner wrote UAT above our quoted
        credentials mail, which says Production. The quote is not theirs."""
        body = (
            "Hi team, the V3 UAT API returns 403 for us.\n\n"
            "On Mon, 1 Sep 2026 at 10:00, EPS Support <eps.support@eko.co.in> wrote:\n"
            "> Production Base URL: https://api.eko.in:25002/ekoicici/v3\n"
        )
        request, _ = normalize_messages(
            [Message(message_id="m1", body=body, sender="dev@partner.in", subject="V3 UAT API")]
        )
        assert request.stated_environment == STAGING
