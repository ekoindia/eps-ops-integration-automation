"""The two-minute signature window, judged against the server's own ``Date``.

A ``secret-key-timestamp`` and the ``secret-key`` signed from it expire two
minutes after the timestamp (owner, 2026-10-08, from the backend team). The
email is no anchor for that -- partners write in minutes to days later -- but a
pasted response ``Date:`` header is the server's clock at the moment it
answered, and both numbers are then in the partner's own paste.

Built from Zenvora's 2026-10-08 ticket: a v3 BBPS call answering 401, whose
timestamp was 0.18 s before the server's ``Date`` (fresh) and whose secret-key
was signed with the raw Authenticator Key (wrong). The bot refused it as
"production 401 = ours"; it was theirs.
"""

from __future__ import annotations

import pytest

from app.diagnosis.engine import diagnose
from app.diagnosis.models import DiagnosisResult, Issue
from app.diagnosis.registry import production_registry
from app.domain.enums import (
    Confidence,
    IssueCategory,
    IssueCode,
    RuleAuthority,
    ValidationStatus,
)
from app.domain.models import EvidenceRef, Message, NormalizedResponse
from app.evidence.normalizer import normalize_messages
from app.pipeline import our_end, sendgate
from app.signing import eps
from tests.conftest import (
    PROD_TIMESTAMP,
    make_prod_context,
    make_prod_request,
    prod_headers,
    prod_secret_key,
)

STAMP = int(PROD_TIMESTAMP)


def _paste(timestamp: str, date_line: str) -> str:
    """Zenvora's paste, with the credentials swapped for test constants."""
    return f"""Here is the exact request and response log:

--- [REQUEST DETAILS] ---
URL: https://api.eko.in:25002/ekoicici/v3/customer/payment/bbps/categories?initiator_id=9876543210
HTTP Method: GET

Request Headers Sent:
GET /ekoicici/v3/customer/payment/bbps/categories?initiator_id=9876543210 HTTP/1.1
Host: api.eko.in:25002
developer_key: aaaabbbbccccddddeeeeffff00001111
secret-key: {prod_secret_key(timestamp)}
secret-key-timestamp: {timestamp}
content-type: application/json

--- [RESPONSE DETAILS] ---
HTTP Status Code: 401 Unauthorized

Response Headers:
HTTP/1.1 401 Unauthorized
{date_line}
Content-Type: application/json
server: Eko

Response Body:
Unauthorized
"""


def _normalize(*bodies: str):
    messages = [
        Message(message_id=f"m{i}", body=body, sender="p@example.com")
        for i, body in enumerate(bodies)
    ]
    return normalize_messages(messages)


def _run(registry, profile, partner, *, age_ms: int | None, timestamp: str = PROD_TIMESTAMP):
    """Diagnose a correct production request answered ``age_ms`` after its stamp."""
    response = NormalizedResponse.build(
        http_status=401,
        server_date_ms=None if age_ms is None else int(timestamp) + age_ms,
    )
    context = make_prod_context(
        registry,
        profile,
        partner,
        request=make_prod_request(
            headers=prod_headers(
                **{"secret-key": prod_secret_key(timestamp), "secret-key-timestamp": timestamp}
            )
        ),
        response=response,
    )
    return diagnose(context, production_registry())


# ===========================================================================
# reading the server's Date
# ===========================================================================
class TestTheServerDateIsRead:
    def test_zenvora_s_paste(self):
        _request, response = _normalize(
            _paste(PROD_TIMESTAMP, "Date: Thu, 08 Oct 2026 06:51:03 GMT")
        )
        assert response is not None
        assert response.http_status == 401
        assert response.server_date_ms == 1791442263000

    def test_a_postman_grid_row_with_no_colon(self):
        _request, response = _normalize(
            _paste(PROD_TIMESTAMP, "Date   Thu, 08 Oct 2026 06:51:03 GMT")
        )
        assert response is not None
        assert response.server_date_ms == 1791442263000

    def test_a_forwarded_mail_header_is_not_the_server(self):
        """A mail's own header block around a GMT date is the mail's time."""
        forwarded = """---------- Forwarded message ---------
From: Partner Dev <dev@example.com>
Date: Thu, 08 Oct 2026 06:51:03 GMT
Subject: 401 on categories
To: eps.support@eko.co.in

Response: HTTP 401 Unauthorized
"""
        _request, response = _normalize(forwarded)
        assert response is not None
        assert response.server_date_ms is None

    def test_a_mail_style_date_is_not_an_http_date(self):
        _request, response = _normalize(
            _paste(PROD_TIMESTAMP, "Date: Thu, 08 Oct 2026 12:21:03 +0530")
        )
        assert response is not None
        assert response.server_date_ms is None

    def test_two_dates_in_one_message_are_neither(self):
        """Two attempts in one paste: pairing either with the timestamp is a guess."""
        both = _paste(PROD_TIMESTAMP, "Date: Thu, 08 Oct 2026 06:51:03 GMT") + (
            "\nSecond attempt:\nHTTP/1.1 401 Unauthorized\nDate: Thu, 08 Oct 2026 07:10:00 GMT\n"
        )
        _request, response = _normalize(both)
        assert response is not None
        assert response.server_date_ms is None

    def test_a_later_message_s_date_wins(self):
        """The partner retried and wrote again: the latest call is the one judged."""
        first = _paste(PROD_TIMESTAMP, "Date: Thu, 08 Oct 2026 06:51:03 GMT")
        second = _paste(PROD_TIMESTAMP, "Date: Thu, 08 Oct 2026 07:10:00 GMT")
        _request, response = _normalize(first, second)
        assert response is not None
        assert response.server_date_ms == 1791443400000


# ===========================================================================
# the rule
# ===========================================================================
class TestTheTwoMinuteWindow:
    def test_past_two_minutes_is_a_confirmed_expiry(self, registry, prod_profile, prod_partner):
        result = _run(registry, prod_profile, prod_partner, age_ms=150_000)
        (issue,) = result.by_rule("AUTH.SECRET_KEY_TIMESTAMP")
        assert issue.issue_code is IssueCode.TIMESTAMP_EXPIRED
        assert issue.status is ValidationStatus.INVALID
        assert issue.confidence is Confidence.CONFIRMED
        # Not on any published page -- the window is a business rule.
        assert issue.authority is RuleAuthority.BUSINESS_RULE
        # Both times in words, and the gap, so nobody needs an epoch converter.
        assert eps.describe_epoch_ms(STAMP) in issue.explanation
        assert eps.describe_epoch_ms(STAMP + 150_000) in issue.explanation
        assert "2 min 30 s" in issue.explanation
        assert "2 minutes" in issue.explanation
        record = next(c for c in result.checks if c.field_name == "secret_key_timestamp")
        assert record.status is ValidationStatus.INVALID

    def test_zenvora_s_fresh_timestamp_is_fresh(self, registry, prod_profile, prod_partner):
        """0.18 s *before* the server's Date: the header rounds down to the second."""
        result = _run(registry, prod_profile, prod_partner, age_ms=-180)
        assert result.by_rule("AUTH.SECRET_KEY_TIMESTAMP") == ()
        record = next(c for c in result.checks if c.field_name == "secret_key_timestamp")
        assert record.status is ValidationStatus.VALID

    def test_the_second_the_date_header_rounds_away_is_allowed(
        self, registry, prod_profile, prod_partner
    ):
        result = _run(registry, prod_profile, prod_partner, age_ms=120_900)
        assert result.by_rule("AUTH.SECRET_KEY_TIMESTAMP") == ()

    def test_a_timestamp_ahead_of_the_server_is_only_likely(
        self, registry, prod_profile, prod_partner
    ):
        """The rule we were given is about expiry; a future stamp is a clock suspicion."""
        result = _run(registry, prod_profile, prod_partner, age_ms=-5 * 60_000)
        (issue,) = result.by_rule("AUTH.SECRET_KEY_TIMESTAMP")
        assert issue.issue_code is IssueCode.TIMESTAMP_STALE
        assert issue.confidence is Confidence.LIKELY
        assert "ahead" in issue.explanation

    def test_with_no_server_date_nothing_changes(self, registry, prod_profile, prod_partner):
        """No Date pasted: the email-anchored 24-hour check, exactly as before."""
        result = _run(registry, prod_profile, prod_partner, age_ms=None)
        assert result.by_rule("AUTH.SECRET_KEY_TIMESTAMP") == ()

    def test_a_server_date_beats_the_email_anchor(self, registry, prod_profile, prod_partner):
        """Ten minutes old by the server is expired, though the email is 'now'."""
        result = _run(registry, prod_profile, prod_partner, age_ms=10 * 60_000)
        assert [i.issue_code for i in result.by_rule("AUTH.SECRET_KEY_TIMESTAMP")] == [
            IssueCode.TIMESTAMP_EXPIRED
        ]

    def test_a_seconds_timestamp_is_still_only_the_wrong_unit(
        self, registry, prod_profile, prod_partner
    ):
        """Read as milliseconds a seconds epoch is in 1970 -- the unit is the fix."""
        seconds = PROD_TIMESTAMP[:10]
        response = NormalizedResponse.build(http_status=401, server_date_ms=STAMP)
        context = make_prod_context(
            registry,
            prod_profile,
            prod_partner,
            request=make_prod_request(
                headers=prod_headers(
                    **{"secret-key": prod_secret_key(seconds), "secret-key-timestamp": seconds}
                )
            ),
            response=response,
        )
        result = diagnose(context, production_registry())
        assert [i.issue_code for i in result.by_rule("AUTH.SECRET_KEY_TIMESTAMP")] == [
            IssueCode.TIMESTAMP_WRONG_UNIT
        ]

    def test_the_signature_is_still_checked_on_an_expired_timestamp(
        self, registry, prod_profile, prod_partner
    ):
        """Two independent facts: expired, and signed with the wrong key."""
        response = NormalizedResponse.build(http_status=401, server_date_ms=STAMP + 300_000)
        context = make_prod_context(
            registry,
            prod_profile,
            prod_partner,
            request=make_prod_request(
                headers=prod_headers(
                    **{
                        "secret-key": eps.compute_secret_key("not-their-key", PROD_TIMESTAMP),
                        "secret-key-timestamp": PROD_TIMESTAMP,
                    }
                )
            ),
            response=response,
        )
        result = diagnose(context, production_registry())
        codes = {i.issue_code for i in result.issues}
        assert {IssueCode.TIMESTAMP_EXPIRED, IssueCode.SECRET_KEY_NOT_DERIVED} <= codes


# ===========================================================================
# a proven signing fault beats "production 401 = ours" (owner, 2026-10-08)
# ===========================================================================
def _result(*issues: Issue) -> DiagnosisResult:
    return DiagnosisResult(
        environment="production",
        docs_version="test",
        rules_version="test",
        diagnosis_id="test",
        issues=issues,
    )


def _issue(code: IssueCode, *, status=ValidationStatus.INVALID, confidence=Confidence.CONFIRMED):
    return Issue(
        issue_code=code,
        category=IssueCategory.AUTH,
        field_name="secret_key",
        status=status,
        rule_id="AUTH.SECRET_KEY",
        authority=RuleAuthority.DOCUMENTATION,
        confidence=confidence,
        evidence_reference=EvidenceRef.absent(),
        provided_value=None,
        explanation="x",
        solution="y",
    )


class TestAProvenFaultBeatsTheProduction401:
    @pytest.mark.parametrize(
        "code", [IssueCode.SECRET_KEY_NOT_DERIVED, IssueCode.TIMESTAMP_EXPIRED]
    )
    def test_a_proven_signing_fault_is_recognised(self, code):
        assert our_end.signing_fault_proven(_result(_issue(code)))

    @pytest.mark.parametrize(
        "issue",
        [
            _issue(IssueCode.TIMESTAMP_STALE, confidence=Confidence.LIKELY),
            _issue(IssueCode.SECRET_KEY_NOT_DERIVED, confidence=Confidence.LIKELY),
            _issue(IssueCode.TIMESTAMP_FRESHNESS_UNMEASURED, status=ValidationStatus.UNCONFIRMED),
            _issue(IssueCode.WRONG_DEVELOPER_KEY),
        ],
    )
    def test_a_suspicion_or_another_fault_is_not(self, issue):
        assert not our_end.signing_fault_proven(_result(issue))

    def test_the_401_is_no_longer_ours(self):
        response = NormalizedResponse.build(http_status=401)
        assert our_end.signal(response, "", production=True, signing_fault_proven=True) == ""

    def test_without_proof_the_401_is_still_ours(self):
        response = NormalizedResponse.build(http_status=401)
        assert "401" in our_end.signal(response, "", production=True)

    def test_a_5xx_is_still_ours_whatever_the_signature(self):
        response = NormalizedResponse.build(http_status=502)
        assert "502" in our_end.signal(response, "", production=True, signing_fault_proven=True)

    def test_a_not_activated_service_is_still_ours(self):
        response = NormalizedResponse.build(
            http_status=401, body={"status": 1320, "message": "Service not activated"}
        )
        assert our_end.signal(response, "", production=True, signing_fault_proven=True)


def test_an_expiry_needs_no_resolved_partner():
    """Proven from the request and the response alone -- no record is read."""
    assert "AUTH.SECRET_KEY_TIMESTAMP" in sendgate._PARTNER_INDEPENDENT_AUTH


# ===========================================================================
# days older than the mail is proven, server Date or not (owner, 2026-10-13)
# ===========================================================================
DAY_MS = 24 * 60 * 60 * 1000


def _against_the_mail(registry, profile, partner, timestamp: str):
    """A production 401 with no server ``Date``: only the mail's time to go on."""
    secret = prod_secret_key(timestamp) if "*" not in timestamp else "abc****xyz="
    context = make_prod_context(
        registry,
        profile,
        partner,
        request=make_prod_request(
            headers=prod_headers(
                **{"secret-key": secret, "secret-key-timestamp": timestamp}
            )
        ),
        response=NormalizedResponse.build(http_status=401),
    )
    return diagnose(context, production_registry())


class TestProvenStaleBeforeTheMail:
    def test_eight_days_before_the_mail_is_a_confirmed_expiry(
        self, registry, prod_profile, prod_partner
    ):
        old = str(STAMP - 8 * DAY_MS)
        result = _against_the_mail(registry, prod_profile, prod_partner, old)
        (issue,) = result.by_rule("AUTH.SECRET_KEY_TIMESTAMP")
        assert issue.issue_code is IssueCode.TIMESTAMP_EXPIRED
        assert issue.status is ValidationStatus.INVALID
        assert issue.confidence is Confidence.CONFIRMED
        assert issue.authority is RuleAuthority.BUSINESS_RULE
        assert eps.describe_epoch_ms(int(old)) in issue.explanation
        assert "8 days 0 h" in issue.explanation
        record = next(c for c in result.checks if c.field_name == "secret_key_timestamp")
        assert record.status is ValidationStatus.INVALID
        # And that is what lets the bot answer a production 401 at all.
        assert our_end.signing_fault_proven(result)

    def test_six_days_is_still_only_likely(self, registry, prod_profile, prod_partner):
        """Inside the seven days a partner may be pasting last week's failure."""
        result = _against_the_mail(
            registry, prod_profile, prod_partner, str(STAMP - 6 * DAY_MS)
        )
        (issue,) = result.by_rule("AUTH.SECRET_KEY_TIMESTAMP")
        assert issue.issue_code is IssueCode.TIMESTAMP_STALE
        assert issue.confidence is Confidence.LIKELY
        assert not our_end.signing_fault_proven(result)

    def test_far_ahead_of_the_mail_is_never_expired(self, registry, prod_profile, prod_partner):
        result = _against_the_mail(
            registry, prod_profile, prod_partner, str(STAMP + 30 * DAY_MS)
        )
        (issue,) = result.by_rule("AUTH.SECRET_KEY_TIMESTAMP")
        assert issue.issue_code is IssueCode.TIMESTAMP_STALE
        assert not our_end.signing_fault_proven(result)

    def test_a_masked_lead_that_settles_it(self, registry, prod_profile, prod_partner):
        """`1755…` is at the latest 1755999999999, eight days before the mail."""
        result = _against_the_mail(registry, prod_profile, prod_partner, "1755****15166")
        (issue,) = result.by_rule("AUTH.SECRET_KEY_TIMESTAMP")
        assert issue.issue_code is IssueCode.TIMESTAMP_EXPIRED
        assert issue.confidence is Confidence.CONFIRMED
        assert "starts with 1755" in issue.explanation
        assert eps.describe_epoch_ms(1755999999999) in issue.explanation
        assert "at least 8 days" in issue.explanation
        # The redaction is echoed as they sent it, not filled in.
        assert "1755…15166" in issue.explanation
        record = next(c for c in result.checks if c.field_name == "secret_key_timestamp")
        assert record.status is ValidationStatus.INVALID
        assert our_end.signing_fault_proven(result)

    @pytest.mark.parametrize(
        "masked",
        [
            "1756****15166",  # could be the very moment of the mail
            "17****66",       # a lead this short could be 2027
            "****15166",      # no lead at all
        ],
    )
    def test_a_masked_lead_that_cannot_settle_it_still_asks(
        self, registry, prod_profile, prod_partner, masked
    ):
        result = _against_the_mail(registry, prod_profile, prod_partner, masked)
        (issue,) = result.by_rule("AUTH.SECRET_KEY_TIMESTAMP")
        assert issue.issue_code is IssueCode.MISSING_CREDENTIAL
        assert not our_end.signing_fault_proven(result)


@pytest.mark.parametrize(
    ("gap_ms", "words"),
    [
        (45_000, "45 s"),
        (125_000, "2 min 5 s"),
        (2 * 3600_000 + 300_000, "2 h 5 min"),
        (DAY_MS + 3600_000, "1 day 1 h"),
        (178 * DAY_MS + 4 * 3600_000, "178 days 4 h"),
    ],
)
def test_a_gap_reads_in_days_past_a_day(gap_ms, words):
    assert eps.describe_gap_ms(gap_ms) == words
