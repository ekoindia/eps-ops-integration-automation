"""Staff notices for partners who got no reply (2026-10-01).

Organised by the promise each test keeps:

* every outcome is either escalated under a named issue or excluded for a
  stated reason -- none can fall through to silence;
* only real tickets are escalated, and a bare "thanks" is not a follow-up;
* nothing secret leaves in an excerpt;
* one notice per thread, per partner message, per issue -- and a new message
  that is still unanswered is news;
* a notice can only reach configured `@eko.co.in` staff, never a partner, and
  never lands on a partner's thread;
* an unarmed run tells nobody anything;
* the digest goes once per IST day, from the digest hour.
"""

from __future__ import annotations

import io
import json
from datetime import UTC, datetime

import pytest

from app.diagnosis.models import CheckRecord, DiagnosisResult
from app.diagnosis.models import Issue as Finding
from app.domain.enums import (
    Confidence,
    EvidenceSource,
    IssueCategory,
    IssueCode,
    RuleAuthority,
    ValidationStatus,
)
from app.domain.errors import ProviderError
from app.domain.models import Attachment, EvidenceRef, Message, Thread
from app.emailing.base import (
    INTERNAL_NOTICE_TAG,
    ChainUnavailable,
    check_internal_recipients,
    notice_chain_headers,
)
from app.emailing.filesystem import FilesystemProvider
from app.emailing.gmail import GmailProvider
from app.llm.base import NullLLMProvider
from app.observability.runlog import MEANINGS
from app.pipeline import escalation, escalation_facts
from app.pipeline.escalation import Issue, issue_for, notice_for, scrub
from app.pipeline.orchestrator import Orchestrator
from app.storage.state import SendState, StateStore
from tests.conftest import PROD_TIMESTAMP
from tests.unit.test_timestamp_expiry import _paste

STAFF = ("ops.engineer@eko.co.in", "priya.mehta@eko.co.in")

TICKET = """From: partner@example.com
Message-ID: <ticket@partner.example.com>
Subject: PAN Advanced failing on UAT

curl --location --request GET 'https://staging.eko.in/ekoapi/v3/tools/kyc/pan-advanced' \\
--header 'developer_key: wrong-key' \\
--data '{"initiator_id":"9999999999","user_code":"12345678","pan":"ABCDE1234F","name":"R K"}'

We get 404 Not Found.
"""

REMINDER = """From: partner@example.com
Message-ID: <reminder@partner.example.com>

Gentle reminder: any update on this? We are still waiting.
"""


def thread(*bodies: str, subject: str = "API failing", outbound: tuple[int, ...] = ()) -> Thread:
    return Thread(
        thread_id="T1",
        subject=subject,
        messages=tuple(
            Message(
                message_id=f"m{index}",
                body=body,
                sender="Dev <dev@partner.example.com>" if index not in outbound else "",
                outbound=index in outbound,
                timestamp="2026-10-01T10:00:00+05:30",
            )
            for index, body in enumerate(bodies)
        ),
    )


# -- every outcome has a fate -----------------------------------------------
def test_every_outcome_is_escalated_or_excluded_by_name():
    unaccounted = [
        code
        for code in MEANINGS
        if code not in escalation.ISSUE_OF and code not in escalation.NOT_ESCALATED
    ]
    assert unaccounted == []


def test_no_outcome_is_both_escalated_and_excluded():
    assert set(escalation.ISSUE_OF) & escalation.NOT_ESCALATED == set()


def test_an_unlisted_refusal_or_withhold_still_escalates():
    assert issue_for("refused_something_new") is Issue.POLICY
    assert issue_for("withheld_something_new") is Issue.REPLY_HELD
    assert issue_for("sent") is None


def test_every_issue_has_a_title_a_reason_and_an_action():
    for issue in Issue:
        assert escalation.TITLE[issue] and escalation.WHY[issue] and escalation.ACTION[issue]


def test_the_notice_speaks_plainly_above_the_tech_section():
    """Owner, 2026-10-06: the notice is read in easy words. Codes go last."""
    notice = notice_for("refused_our_end", thread("activate fails with 401"), run_id="r1")
    assert notice is not None
    plain, _, tech = notice.body.partition("For the tech team:")
    assert "refused_our_end" not in plain and "refused_our_end" in tech
    assert escalation.WHY[Issue.OUR_END] in plain
    assert "01 Oct 2026, 10:00 IST" in plain


# -- only real tickets --------------------------------------------------------
def test_a_newsletter_is_not_escalated():
    mail = thread("Join our webinar on growing your business this festive season!")
    assert notice_for("skipped_not_actionable", mail) is None


def test_an_api_mail_the_bot_could_not_understand_is_escalated():
    """The Zauber/Sound & Vision ticket: no request shown, only 'Unauthorized'."""
    mail = thread(
        "We are now receiving an Unauthorized error when making the API request "
        "to fetch vendor bank details. This was working previously."
    )
    notice = notice_for("skipped_not_actionable", mail)
    assert notice is not None and notice.issue is Issue.NOT_UNDERSTOOD


def test_a_bare_thanks_after_our_reply_is_not_a_follow_up():
    mail = thread(
        "The API returns error 461 on activate.",
        "Please use state_id 14.",
        "Thanks, noted.\n\nRegards, Asha",
        outbound=(1,),
    )
    assert notice_for("withheld_no_new_evidence", mail) is None


def test_a_reminder_after_our_reply_is_a_follow_up():
    mail = thread(
        "The API returns error 461 on activate.",
        "Please use state_id 14.",
        "Gentle reminder: please share the status of the failed transaction.",
        outbound=(1,),
    )
    notice = notice_for("withheld_no_new_evidence", mail)
    assert notice is not None and notice.issue is Issue.FOLLOW_UP
    assert notice.trigger_message_id == "m2"


def test_a_diagnosed_outcome_skips_the_relevance_check():
    """It passed the pipeline's own gates already; a second filter only drops tickets."""
    assert notice_for("send_failed", thread("hello")) is not None
    assert notice_for("refused_our_end", thread("error 461 on activate")) is not None


def test_our_own_notice_thread_is_never_escalated():
    mail = thread("on it", subject=f"Re: {INTERNAL_NOTICE_TAG} Not replied · x")
    assert escalation.is_internal_notice(mail)
    assert notice_for("withheld_nothing_to_correct", mail) is None


# -- nothing secret leaves ----------------------------------------------------
@pytest.mark.parametrize(
    "secret",
    [
        "810b90eb9283bcf53a2f60090e5da813",
        "7GaM2BqEAd84Yb3pCbDRPhYCs5fs9tk61H/5cgsuEBk=",
        "123456789012",
        "1234 5678 9012",
    ],
)
def test_the_scrubber_masks_what_partners_paste(secret):
    text = f"developer_key: x\nvalue {secret} here and_{secret}_glued"
    cleaned = scrub(text)
    assert secret not in cleaned
    assert secret.replace(" ", "")[-4:] in cleaned


def test_a_pid_block_is_removed_whole():
    pid = '<PidData><Resp errCode="0"/><Data type="X">QUJD</Data><Hmac>abc</Hmac></PidData>'
    assert scrub(f"piddata: {pid}") == "piddata: [PID block removed]"


def test_a_pasted_key_appears_only_in_the_credentials_section():
    """Until 2026-10-06 no key reached the notice at all. The owner asked for
    the partner's credentials in full, so the staff reading it can search the
    logs -- in their own section and in the log-search list. The excerpt and
    the tech lines stay scrubbed."""
    mail = thread(
        "Our API call fails with 403. Headers:\n"
        "developer_key: 810b90eb9283bcf53a2f60090e5da813\n"
        "secret-key: 7GaM2BqEAd84Yb3pCbDRPhYCs5fs9tk61H/5cgsuEBk="
    )
    notice = notice_for(
        "withheld_partner_unresolved", mail, detail="key 810b90eb9283bcf53a2f60090e5da813"
    )
    assert notice is not None
    head, rest = notice.body.split("Their credentials (taken from")
    creds, excerpt_and_tech = rest.split("The partner's last message")
    top = head.split("Check our server logs")[0]
    for key in ("810b90eb9283bcf53a2f60090e5da813", "7GaM2BqEAd84Yb3pCbDRPhYCs5fs9tk61H"):
        assert key in creds
        assert key not in top and key not in excerpt_and_tech
    assert "dev@partner.example.com" in notice.body
    assert notice.subject.startswith(INTERNAL_NOTICE_TAG)


# -- only staff, never on a partner's thread ---------------------------------
def test_a_partner_address_is_refused():
    with pytest.raises(ProviderError, match="not in ESCALATION_RECIPIENTS"):
        check_internal_recipients(["dev@partner.example.com"], STAFF)


def test_an_allowlisted_address_off_our_domain_is_still_refused():
    with pytest.raises(ProviderError, match="eko.co.in"):
        check_internal_recipients(["ops@gmail.com"], ("ops@gmail.com",))


def test_gmail_posts_the_notice_on_no_thread(tmp_path):
    posted: list[dict] = []

    class _Response(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    def opener(request, timeout=None):
        if "oauth2" in request.full_url:
            return _Response(json.dumps({"access_token": "tok"}).encode())
        posted.append(json.loads(request.data))
        return _Response(json.dumps({"id": "N1", "threadId": "NEW"}).encode())

    provider = GmailProvider(
        client_id="i",
        client_secret="s",
        refresh_token="r",
        internal_recipients=STAFF,
        opener=opener,
    )
    receipt = provider.send_internal("[reply3] x", "body", to=STAFF[0], cc=STAFF[1:])
    assert receipt.ok and receipt.message_id == "N1"
    assert posted and "threadId" not in posted[0]


def test_gmail_refuses_a_partner_before_any_request():
    def opener(request, timeout=None):  # pragma: no cover - must not be reached
        raise AssertionError("a request was made")

    provider = GmailProvider(
        client_id="i", client_secret="s", refresh_token="r",
        internal_recipients=STAFF, opener=opener,
    )
    with pytest.raises(ProviderError):
        provider.send_internal("x", "y", to="dev@partner.example.com")


# -- end to end through the orchestrator --------------------------------------
def _runner(tmp_path, profile, registry, state, **overrides) -> Orchestrator:
    fields = {
        "provider": FilesystemProvider(
            tmp_path / "inbox", sent=tmp_path / "sent", internal_recipients=STAFF
        ),
        "registry": registry,
        "profile": profile,
        "llm": NullLLMProvider(),
        "send_replies": True,
        "send_escalations": True,
        "escalation_recipients": STAFF,
        "state": state,
    }
    fields.update(overrides)
    return Orchestrator(**fields)


def _write(tmp_path, *chunks: str) -> None:
    inbox = tmp_path / "inbox"
    inbox.mkdir(exist_ok=True)
    (inbox / "T1.txt").write_text("\n-----\n".join(chunks), encoding="utf-8")


def _notices(tmp_path) -> list[str]:
    return sorted(p.read_text() for p in (tmp_path / "sent").glob("internal-*.txt"))


MORNING = datetime(2026, 10, 1, 5, 0, tzinfo=UTC)  # 10:30 IST, before the digest hour


def _followed_up(tmp_path, profile, registry, state) -> Orchestrator:
    """A thread we answered, where the partner then chased: withheld_no_new_evidence."""
    _write(tmp_path, TICKET)
    first = _runner(tmp_path, profile, registry, state).process("T1")
    assert first.outcome == "sent"
    reply = "[support]\nTo: partner@example.com\n\n" + first.draft.body
    _write(tmp_path, TICKET, reply, REMINDER)
    return _runner(tmp_path, profile, registry, state)


def test_a_chasing_partner_produces_one_notice(tmp_path, profile, registry):
    state = StateStore(tmp_path / "state.sqlite3")
    runner = _followed_up(tmp_path, profile, registry, state)
    outcome = runner.process("T1")
    assert outcome.outcome == "withheld_no_new_evidence"

    lines = runner.escalate([outcome], now=MORNING)
    assert lines == ["notified  T1  FOLLOW_UP"]
    [notice] = _notices(tmp_path)
    assert f"To: {STAFF[0]}" in notice and f"Cc: {STAFF[1]}" in notice
    assert escalation.TITLE[Issue.FOLLOW_UP] in notice
    assert "partner@example.com" in notice

    # The next hourly run: same thread, same message -> nobody is told twice.
    again = runner.process("T1")
    assert runner.escalate([again], now=MORNING) == []
    assert len(_notices(tmp_path)) == 1


def test_a_new_unanswered_message_is_news(tmp_path, profile, registry):
    state = StateStore(tmp_path / "state.sqlite3")
    runner = _followed_up(tmp_path, profile, registry, state)
    runner.escalate([runner.process("T1")], now=MORNING)

    first = _runner(tmp_path, profile, registry, StateStore(tmp_path / "probe.sqlite3"))
    _write(tmp_path, TICKET)
    body = first.process("T1").draft.body
    second_reminder = REMINDER.replace("<reminder@", "<reminder-2@").replace(
        "Gentle reminder", "Second reminder"
    )
    _write(
        tmp_path, TICKET, "[support]\nTo: partner@example.com\n\n" + body, REMINDER,
        second_reminder,
    )
    outcome = runner.process("T1")
    assert runner.escalate([outcome], now=MORNING) == ["notified in chain  T1  FOLLOW_UP"]
    first_notice, second_notice = (
        (tmp_path / "sent" / f"internal-{n}.txt").read_text() for n in (1, 2)
    )
    # The second is a reply in the first one's chain, not a new mail.
    first_subject = next(
        line for line in first_notice.splitlines() if line.startswith("Subject: ")
    ).removeprefix("Subject: ")
    assert "Chain: chain-1" in first_notice and "Chain: chain-1" in second_notice
    assert f"Subject: Re: {first_subject}" in second_notice


def test_an_unarmed_run_tells_nobody_and_claims_nothing(tmp_path, profile, registry):
    state = StateStore(tmp_path / "state.sqlite3")
    runner = _followed_up(tmp_path, profile, registry, state)
    outcome = runner.process("T1")
    quiet = _runner(tmp_path, profile, registry, state, send_escalations=False)
    quiet._seen.update(runner._seen)

    assert quiet.escalate([outcome], now=MORNING) == ["would notify  T1  FOLLOW_UP"]
    assert _notices(tmp_path) == []
    # Arming later is not answered with silence.
    assert runner.escalate([outcome], now=MORNING) == ["notified  T1  FOLLOW_UP"]


def test_a_failed_notice_is_retried_once_and_an_ambiguous_one_never(tmp_path):
    state = StateStore(tmp_path / "s.sqlite3")
    key = ("T1", "m1", "OUR_END")
    assert state.claim_escalation(*key)
    state.finish_escalation(*key, SendState.FAILED, detail="503")
    assert state.claim_escalation(*key)  # the one retry
    state.finish_escalation(*key, SendState.FAILED, detail="503")
    assert not state.claim_escalation(*key)  # attempts spent

    other = ("T2", "m1", "OUR_END")
    assert state.claim_escalation(*other)
    state.finish_escalation(*other, SendState.AMBIGUOUS, detail="timeout")
    assert not state.claim_escalation(*other)


def test_a_reply_to_a_notice_is_skipped_by_the_pipeline(tmp_path, profile, registry):
    state = StateStore(tmp_path / "state.sqlite3")
    _write(
        tmp_path,
        f"From: priya.mehta@eko.co.in\nSubject: Re: {INTERNAL_NOTICE_TAG} Not replied · x\n\n"
        "On it, will call the partner.",
    )
    outcome = _runner(tmp_path, profile, registry, state).process("T1")
    assert outcome.outcome == "skipped_internal_notice"



def test_an_onboarding_approval_is_left_to_phase_one(tmp_path, profile, registry):
    """TRADELINKS, 2026-10-12: Phase 1 shared the credentials, and 3 minutes
    later reply3 read the same approval as account mail and told staff a partner
    was waiting. An approval is Phase 1's: counted, never diagnosed or escalated."""
    state = StateStore(tmp_path / "state.sqlite3")
    _write(
        tmp_path,
        "From: Onboarding <onboarding.teamsupport@eko.co.in>\n"
        "To: partner@example.com\n"
        "Subject: TRADELINKS PRIVATE LIMITED_57520001\n\n"
        "Approved. Please share the live API keys and whitelist IP 10.0.0.1.",
    )
    runner = _runner(tmp_path, profile, registry, state)
    outcome = runner.process("T1")
    assert outcome.outcome == "skipped_approval_mail"
    assert runner.escalate([outcome], now=MORNING) == []
    assert _notices(tmp_path) == []
    assert not list((tmp_path / "sent").glob("*"))  # no ask, no reply either


# -- the daily digest ---------------------------------------------------------
EVENING = datetime(2026, 10, 1, 14, 0, tzinfo=UTC)  # 19:30 IST


def test_the_digest_goes_once_per_day_from_the_digest_hour(tmp_path, profile, registry):
    state = StateStore(tmp_path / "state.sqlite3")
    runner = _followed_up(tmp_path, profile, registry, state)
    outcome = runner.process("T1")
    runner.escalate([outcome], now=MORNING)
    assert not any("Daily" in n for n in _notices(tmp_path))

    lines = runner.escalate([], now=EVENING)
    assert lines == ["digest sent  2026-10-01  (1 threads)"]
    digest = next(n for n in _notices(tmp_path) if "Daily" in n)
    assert f"{escalation.TITLE[Issue.FOLLOW_UP]} (1)" in digest
    assert "mail.google.com" in digest

    assert runner.escalate([], now=EVENING) == []  # once per day


def test_no_digest_when_nobody_is_waiting(tmp_path, profile, registry):
    state = StateStore(tmp_path / "state.sqlite3")
    _write(tmp_path, TICKET)
    runner = _runner(tmp_path, profile, registry, state)
    assert runner.process("T1").outcome == "sent"
    assert runner.escalate([], now=EVENING) == []
    assert _notices(tmp_path) == []


def test_an_unarmed_ask_is_filed_under_the_reason_the_reply_was_blocked():
    mail = thread("The BBPS API returns error 403 for this initiator.")
    notice = notice_for(
        "information_request_not_armed",
        mail,
        detail="an information request was composed and not sent (asks: csp_code) "
        "(reply blocked: withheld_partner_unresolved)",
    )
    assert notice is not None and notice.issue is Issue.PARTNER_OR_ENV_UNKNOWN


# -- the partner's own case (owner, 2026-10-06) -------------------------------
#
# The notice names the exact problem, says whether our logs are worth reading
# and by what, and lists every credential the partner wrote -- in full, because
# the people reading it search the logs with them. Only the excerpt is scrubbed.

LIVE_TICKET = """Hi team, Activate fails on production. CSP code: 33100001
curl --location --request PUT 'https://api.eko.in:25002/ekoicici/v3/tools/kyc/pan-lite' \\
--header 'developer_key: 443a5c0e9f1b2d3a4c5e6f7a8b9c8622' \\
--header 'secret-key: MC6dKW8rOLrPwI3HEk7c8zvkUzFoYvMyQ9pHKYc5QuE=' \\
--header 'secret-key-timestamp: 1759651200000' \\
--data '{"initiator_id":"9962981729","client_ref_id":"ACT178812"}'

Response: {"status":461,"message":"Failed! Please try after some time"}
"""


def _finding(field: str, *, confirmed: bool = True) -> Finding:
    return Finding(
        issue_code=IssueCode.WRONG_HOST,
        category=IssueCategory.URL,
        field_name=field,
        status=ValidationStatus.INVALID,
        rule_id="AUTH.DEVELOPER_KEY",
        authority=RuleAuthority.CONFIGURATION,
        confidence=Confidence.CONFIRMED if confirmed else Confidence.LIKELY,
        evidence_reference=EvidenceRef.absent(),
        provided_value="443a5c0e9f1b2d3a4c5e6f7a8b9c8622",
        expected_value="the key issued to this partner",
        explanation="The developer_key does not match the key we issued.",
    )


def _diagnosis(*issues: Finding, checks: tuple[CheckRecord, ...] = ()) -> DiagnosisResult:
    return DiagnosisResult(
        environment="PRODUCTION",
        docs_version="d",
        rules_version="r",
        diagnosis_id="x",
        issues=issues,
        checks=checks,
    )


def test_the_problem_line_names_the_api_the_environment_and_the_answer(registry):
    notice = notice_for(
        "refused_our_end", thread(LIVE_TICKET), environment="PRODUCTION", registry=registry
    )
    assert notice is not None
    problem = next(line for line in notice.body.splitlines() if line.startswith("Problem:"))
    assert "PAN Lite" in problem
    assert "live (production)" in problem
    assert 'status 461 "Failed! Please try after some time"' in problem


def test_every_credential_in_the_thread_is_listed_in_full(registry):
    """Across the whole chain, not only the latest message."""
    later = "Still failing. initiator_id: 9876543210"
    notice = notice_for("refused_our_end", thread(LIVE_TICKET, later), registry=registry)
    assert notice is not None
    creds = notice.body.split("Their credentials (taken from")[1].split("The partner's last")[0]
    for value in (
        "443a5c0e9f1b2d3a4c5e6f7a8b9c8622",
        "MC6dKW8rOLrPwI3HEk7c8zvkUzFoYvMyQ9pHKYc5QuE=",
        "1759651200000",
        "9962981729",
        "9876543210",
        "ACT178812",
    ):
        assert value in creds
    assert "CSP code(s) in their mail: 33100001" in notice.body


def test_the_excerpt_stays_scrubbed_even_though_the_credentials_are_shown(registry):
    notice = notice_for("refused_our_end", thread(LIVE_TICKET), registry=registry)
    assert notice is not None
    excerpt_part = notice.body.split("The partner's last message")[1].split("For the tech")[0]
    assert "443a5c0e9f1b2d3a4c5e6f7a8b9c8622" not in excerpt_part
    assert "https://api.eko.in:25002/ekoicici/v3/tools/kyc/pan-lite" in excerpt_part


def test_masked_and_placeholder_values_are_not_credentials():
    mail = thread("developer_key: 443a5****8622\ninitiator_id: [your initiator id]\nerror 461")
    facts = escalation_facts.gather(
        mail, issue="OUR_END", diagnosis=None, environment="", partner_label="", registry=None
    )
    assert facts.credentials == ()


def test_a_value_read_only_from_a_screenshot_is_flagged():
    shot = Attachment(
        attachment_id="a1",
        filename="shot.png",
        content_type="image/png",
        text="developer_key 443a5c0e9f1b2d3a4c5e6f7a8b9c8622",
        source=EvidenceSource.ATTACHMENT_OCR,
    )
    mail = Thread(
        thread_id="T1",
        subject="API failing",
        messages=(
            Message(
                message_id="m0",
                body="please see screenshot, error 461",
                sender="Dev <dev@partner.example.com>",
                attachments=(shot,),
            ),
        ),
    )
    facts = escalation_facts.gather(
        mail, issue="OUR_END", diagnosis=None, environment="", partner_label="", registry=None
    )
    key = next(c for c in facts.credentials if c.label == "developer_key")
    assert key.from_screenshot


def test_the_bot_verdict_rides_beside_each_credential(registry):
    passing = CheckRecord(
        rule_id="AUTH.INITIATOR_ID",
        field_name="initiator_id",
        label="initiator_id",
        status=ValidationStatus.VALID,
    )
    notice = notice_for(
        "withheld_nothing_to_correct",
        thread(LIVE_TICKET),
        diagnosis=_diagnosis(_finding("developer_key"), checks=(passing,)),
        registry=registry,
    )
    assert notice is not None
    creds = notice.body.split("Their credentials (taken from")[1].splitlines()
    assert "bot says: wrong" in next(line for line in creds if "developer_key:" in line)
    assert "bot says: correct" in next(line for line in creds if "initiator_id:" in line)


class TestCheckOurLogs:
    def _line(self, body: str) -> str:
        return next(line for line in body.splitlines() if line.startswith("Check our server"))

    def test_yes_when_the_fault_is_ours_and_it_says_what_to_search_by(self, registry):
        notice = notice_for("refused_our_end", thread(LIVE_TICKET), registry=registry)
        assert notice is not None
        assert "YES" in self._line(notice.body)
        assert "client_ref_id = ACT178812" in notice.body
        assert "IST (from their secret-key-timestamp)" in notice.body

    def test_not_needed_when_the_mistake_is_in_their_request(self, registry):
        notice = notice_for(
            "withheld_fact_guard",
            thread(LIVE_TICKET),
            diagnosis=_diagnosis(_finding("developer_key")),
            registry=registry,
        )
        assert notice is not None
        assert "not needed" in self._line(notice.body)
        assert "Search by:" not in notice.body

    def test_yes_when_the_request_looks_right_but_fails(self, registry):
        notice = notice_for("withheld_nothing_to_correct", thread(LIVE_TICKET), registry=registry)
        assert notice is not None
        assert "YES" in self._line(notice.body)


def test_a_case_that_cannot_be_read_still_sends_the_notice(monkeypatch):
    def boom(*args, **kwargs):
        raise RuntimeError("shape nobody anticipated")

    monkeypatch.setattr(escalation_facts, "gather", boom)
    notice = notice_for("refused_our_end", thread(LIVE_TICKET))
    assert notice is not None
    assert f"Problem:     {escalation.TITLE[Issue.OUR_END]}" in notice.body


def test_a_bounce_of_our_own_mail_is_not_a_partner():
    """Found on real mail: a Gmail "inbox full" bounce of an Eko broadcast about
    "Unauthorized Transaction Errors" passed the relevance filter."""
    bounce = Thread(
        thread_id="T1",
        subject="Important: Guidelines for Handling Unauthorized Transaction Errors",
        messages=(
            Message(
                message_id="m0",
                body="Recipient inbox full. The API returned 401 Unauthorized on the transaction.",
                sender="Mail Delivery Subsystem <mailer-daemon@googlemail.com>",
            ),
        ),
    )
    assert notice_for("skipped_not_actionable", bounce) is None
    assert notice_for("refused_our_end", bounce) is None


# -- one staff email chain per partner thread (owner, 2026-10-06) -------------


def _chain_message(index: int, sender: str, subject: str, outbound: bool = False) -> Message:
    return Message(
        message_id=f"c{index}",
        rfc822_id=f"<c{index}@mail.gmail.com>",
        body="x",
        sender=sender,
        subject=subject,
        outbound=outbound,
    )


def test_a_chain_of_notices_and_staff_replies_is_replied_to_at_its_end():
    chain = [
        _chain_message(0, "eps.support@eko.co.in", "[reply3] Not replied · x", outbound=True),
        _chain_message(1, "Priya <priya.mehta@eko.co.in>", "Re: [reply3] Not replied · x"),
    ]
    in_reply_to, references = notice_chain_headers(chain)
    assert in_reply_to == "<c1@mail.gmail.com>"
    assert references == "<c0@mail.gmail.com> <c1@mail.gmail.com>"


@pytest.mark.parametrize(
    ("sender", "subject"),
    [
        ("Dev <dev@partner.example.com>", "Re: [reply3] Not replied · x"),  # a partner
        ("priya.mehta@eko.co.in", "API failing"),  # not a notice
    ],
)
def test_a_chain_that_is_not_ours_is_refused(sender, subject):
    chain = [
        _chain_message(0, "eps.support@eko.co.in", "[reply3] Not replied · x", outbound=True),
        _chain_message(1, sender, subject),
    ]
    with pytest.raises(ChainUnavailable):
        notice_chain_headers(chain)


def _gmail_with_chain(chain_raw: list[bytes], posted: list[dict]) -> GmailProvider:
    import base64

    class _Response(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    def opener(request, timeout=None):
        url = request.full_url
        if "oauth2" in url:
            return _Response(json.dumps({"access_token": "tok"}).encode())
        if "/threads/" in url:
            ids = [{"id": f"m{i}"} for i in range(len(chain_raw))]
            return _Response(json.dumps({"id": "CHAIN", "messages": ids}).encode())
        if "/messages/m" in url:
            index = int(url.split("/messages/m")[1].split("?")[0])
            raw = base64.urlsafe_b64encode(chain_raw[index]).decode()
            return _Response(json.dumps({"id": f"m{index}", "raw": raw}).encode())
        posted.append(json.loads(request.data))
        return _Response(json.dumps({"id": "N2", "threadId": "CHAIN"}).encode())

    return GmailProvider(
        client_id="i", client_secret="s", refresh_token="r",
        internal_recipients=STAFF, opener=opener,
    )


def _raw(sender: str, subject: str, message_id: str) -> bytes:
    return (
        f"From: {sender}\r\nTo: {STAFF[0]}\r\nSubject: {subject}\r\n"
        f"Message-ID: {message_id}\r\n\r\nbody\r\n"
    ).encode()


def test_gmail_replies_into_the_chain_with_its_thread_and_headers():
    posted: list[dict] = []
    provider = _gmail_with_chain(
        [_raw("eps.support@eko.co.in", "[reply3] Not replied · x", "<first@mail>")], posted
    )
    receipt = provider.send_internal(
        "Re: [reply3] Not replied · x", "body", to=STAFF[0], cc=STAFF[1:],
        chain_thread_id="CHAIN",
    )
    assert receipt.ok and receipt.thread_id == "CHAIN"
    [request] = posted
    assert request["threadId"] == "CHAIN"
    from app.emailing.mime import decode_b64url

    sent = decode_b64url(request["raw"]).decode()
    assert "In-Reply-To: <first@mail>" in sent


def test_gmail_refuses_a_partner_conversation_named_as_a_chain_before_sending():
    posted: list[dict] = []
    provider = _gmail_with_chain(
        [_raw("Dev <dev@partner.example.com>", "API failing", "<p@mail>")], posted
    )
    with pytest.raises(ChainUnavailable):
        provider.send_internal("x", "body", to=STAFF[0], chain_thread_id="CHAIN")
    assert posted == []


def test_an_unusable_chain_starts_a_new_one_instead_of_losing_the_notice(
    tmp_path, profile, registry
):
    state = StateStore(tmp_path / "state.sqlite3")
    runner = _followed_up(tmp_path, profile, registry, state)
    state.remember_escalation_chain("T1", "GONE", "[reply3] old subject")
    calls: list[str] = []
    real = runner.provider.send_internal

    def flaky(subject, body, *, to, cc=(), chain_thread_id=""):
        calls.append(chain_thread_id)
        if chain_thread_id:
            raise ChainUnavailable("the notice chain is empty or gone")
        return real(subject, body, to=to, cc=cc)

    object.__setattr__(runner.provider, "send_internal", flaky)
    assert runner.escalate([runner.process("T1")], now=MORNING) == ["notified  T1  FOLLOW_UP"]
    assert calls == ["GONE", ""]
    assert state.escalation_chain("T1")["notice_thread_id"] == "chain-1"


class TestTiming:
    """The partner's timestamp against the server's ``Date``, for the tech team.

    Without it, a person checking the two-minute window converts two clocks by
    hand. Shown only when the partner pasted both.
    """

    def _notice_body(self, *bodies: str) -> str:
        notice = notice_for("refused_our_end", thread(*bodies))
        assert notice is not None
        return notice.body

    def _timing(self, body: str) -> str:
        return next(line for line in body.splitlines() if line.startswith("  Timing:"))

    def test_a_fresh_timestamp_shows_the_gap_and_the_limit(self):
        body = self._notice_body(_paste(PROD_TIMESTAMP, "Date: Mon, 01 Sep 2025 04:13:21 GMT"))
        line = self._timing(body)
        assert "server Date 01 Sep 2025, 09:43:21 IST (04:13:21 GMT)" in line
        assert "1.00 s after the timestamp (limit 120 s)" in line
        assert body.index(line) > body.index("For the tech team:")

    def test_a_timestamp_ahead_of_the_server_says_before(self):
        body = self._notice_body(_paste(PROD_TIMESTAMP, "Date: Mon, 01 Sep 2025 04:08:20 GMT"))
        assert "300.00 s BEFORE the timestamp" in self._timing(body)

    def test_no_date_header_means_no_timing_line(self):
        body = self._notice_body(LIVE_TICKET)
        assert "Timing:" not in body


def test_a_mail_that_is_both_an_api_failure_and_an_account_request(tmp_path, profile, registry):
    """`1a134ae9743f75e2` (2026-10-13): the subject named production credentials,
    so every run skipped the whole thread as account mail and the 1468 half was
    never looked at. Now the API half takes the normal path, and staff are still
    told about the account half, under its own issue."""
    _write(
        tmp_path,
        "From: info@partner.example.com\n"
        "Message-ID: <both@partner.example.com>\n"
        "Subject: UAT BBPS Fetch Bill failing (1468) – Request for Production Credentials\n"
        "\n"
        "Dear Eko Support Team,\n"
        "Authentication (developer_key, secret-key, secret-key-timestamp) works on UAT. "
        "However, Fetch BBPS Bill always returns:\n"
        "Status: 1468 – Bill fetch failed\n"
        "Please also issue our production API credentials.\n",
    )
    runner = _runner(tmp_path, profile, registry, StateStore(tmp_path / "state.sqlite3"))
    outcome = runner.process("T1")
    assert outcome.outcome != "skipped_ops_request"

    lines = runner.escalate([outcome], now=MORNING)
    assert "notified in chain  T1  OPS_REQUEST" in lines or "notified  T1  OPS_REQUEST" in lines
    assert any(escalation.TITLE[Issue.OPS_REQUEST] in n for n in _notices(tmp_path))
    # The next run: nobody is told about the account half twice.
    sent = len(_notices(tmp_path))
    again = runner.escalate([runner.process("T1")], now=MORNING)
    assert "already told  T1  OPS_REQUEST" in again
    assert len(_notices(tmp_path)) == sent
