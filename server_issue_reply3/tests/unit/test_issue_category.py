"""What partners write in about: categorising, storing and serving it (2026-10-07).

Owner request: one dashboard place for the kinds of issue partners raise. These
pin the order of evidence (a URL beats an ops topic beats a keyword), the
store's period join on `inbox_thread`, and the two API routes -- including
that account mail, which writes no decision row, is still counted.
"""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime, timedelta

import pytest

from app.apidocs.registry import EndpointRegistry
from app.domain.models import Message, NormalizedRequest, Thread
from app.pipeline import issue_category
from app.pipeline.ops_topic import OpsRequest, OpsTopic
from app.storage.state import SendState, StateStore

BUNDLE = EndpointRegistry.load("knowledge/eps_bundle.json")


def _thread(subject: str, body: str = "", *, sender: str = "dev@partner.example") -> Thread:
    return Thread("T", messages=(Message("m1", sender=sender, body=body),), subject=subject)


# -- the order of evidence ----------------------------------------------------
def test_a_documented_url_names_the_product_and_the_endpoint():
    request = NormalizedRequest(
        url="https://api.eko.in:25002/ekoicici/v3/customer/payment/bbps/bill?utility_acc_no=1",
        method="GET",
    )
    category = issue_category.categorise(
        _thread("Getting 463 on IP whitelisting?"), request, None, BUNDLE
    )
    # The URL wins over the subject's words, which would have said "access".
    assert (category.group, category.topic, category.basis) == ("bbps", "Fetch BBPS Bill", "url")
    assert category.endpoint_slug == "bbps-fetch-bill"


def test_an_endpoint_named_outright_counts_but_a_prose_guess_does_not():
    named = NormalizedRequest(
        identified_endpoint_path="/tools/kyc/vehicle-rc", identified_endpoint_basis="slug"
    )
    assert issue_category.categorise(_thread("help"), named, None, BUNDLE).basis == "text"

    guessed = NormalizedRequest(
        identified_endpoint_path="/tools/kyc/vehicle-rc", identified_endpoint_basis="name"
    )
    # A name/summary match is the same guess `diagnosis.context` refuses to trust.
    assert issue_category.categorise(_thread("help"), guessed, None, BUNDLE).group == "other"


def test_an_ops_topic_beats_the_keyword_list():
    ops = OpsRequest(OpsTopic.IP_WHITELIST, "whitelist")
    category = issue_category.categorise(
        _thread("Please whitelist our IP for BBPS"), NormalizedRequest(), ops, BUNDLE
    )
    assert (category.group, category.topic, category.basis) == ("access", "IP whitelisting", "ops")


@pytest.mark.parametrize(
    ("subject", "group", "topic"),
    [
        ("BBPS Fetch Bill failing for BESCOM only", "bbps", "Fetch BBPS Bill"),
        ("Mobile Prepaid Recharge Plans – Category-wise Plans Not Received", "bbps", "Get Recharge Plans"),
        ("Regarding error in Biometric EKYC", "verification", "Biometric eKYC"),
        ("AePS Send OTP API Issue – V1 Working but V3 fails", "aeps", "AePS (general)"),
        ('FINO DMT declined "Insufficient balance"', "dmt", "DMT (general)"),
        ("UAT PAN API returning 403", "verification", "PAN Verification"),
        ("Urgent : Unable to test RC APIs", "verification", "Vehicle & RC Verification"),
        ("Error in payout api", "payouts", "Payout"),
        ("PPI wallet API", "payouts", "PPI wallet"),
        ("Cyber Complaint Received on payout done from our EKO wallet", "account", "Cyber cell / police complaint"),
        ("Transaction Initially Successful but Subsequently Reverted", "transactions", "Refund / reversal"),
        ("Production API returning Forbidden since this morning", "access", "Auth errors (401 / 403)"),
        # Four the first dry run (2026-10-07) misfiled as BBPS or Other, from a
        # service list in the body: a subject rule now names them first.
        ("Production Credentials for Eko API", "access", "Live keys / credentials"),
        ("Unable to login to connect.eko.in", "access", "Console login"),
        ("URGENT: HTTP 401 on all /tools/kyc/* APIs", "verification", "Verification (general)"),
        ("Request for Backend Approval – Single Name Retailer Registration", "agents", "Agent onboarding / approval"),
    ],
)
def test_real_subjects_land_where_a_person_would_put_them(subject, group, topic):
    # Subjects from the rack's own runs.log; the confusion table before deploy
    # is the wider version of this list.
    category = issue_category.from_words(_thread(subject))
    assert (category.group, category.topic, category.basis) == (group, topic, "keyword")


def test_quoted_replies_never_supply_the_topic():
    body = "Thanks, any update?\n\nOn Mon, 5 Oct 2026, Eko wrote:\n> Your BBPS fetch bill call..."
    assert issue_category.from_words(_thread("Follow up", body)) == issue_category.OTHER


def test_our_own_messages_are_not_the_partner_s_words():
    thread = Thread(
        "T",
        messages=(Message("m1", sender="eps.support@eko.co.in", body="AePS docs attached", outbound=True),),
        subject="Hello",
    )
    assert issue_category.from_words(thread) == issue_category.OTHER


def test_a_broken_keyword_file_means_no_keyword_pass(tmp_path):
    bad = tmp_path / "issue_keywords.json"
    bad.write_text("{ not json", encoding="utf-8")
    assert issue_category.load_rules(bad) == ()
    good_and_bad = tmp_path / "mixed.json"
    good_and_bad.write_text(
        '{"rules": [{"group": "bbps", "topic": "x", "pattern": "("},'
        ' {"group": "nope", "topic": "y", "pattern": "a"},'
        ' {"group": "dmt", "topic": "z", "pattern": "dmt"}]}',
        encoding="utf-8",
    )
    # A bad regex and an unknown group are skipped, the rest still load.
    assert [rule.topic for rule in issue_category.load_rules(good_and_bad)] == ["z"]


def test_every_keyword_rule_names_a_known_group():
    rules = issue_category.load_rules()
    assert rules, "config/issue_keywords.json failed to load"
    assert {rule.group for rule in rules} <= set(issue_category.GROUPS)


# -- the store ---------------------------------------------------------------
def test_counts_are_anchored_on_the_inbox_and_uncategorised_reads_as_other(tmp_path):
    store = StateStore(tmp_path / "state.sqlite3")
    now = datetime.now(UTC).isoformat()
    old = (datetime.now(UTC) - timedelta(days=60)).isoformat()
    store.record_inbox_thread("bbps", first_message_at=now, from_approval_sender=False)
    store.record_inbox_thread("bare", first_message_at=now, from_approval_sender=False)
    store.record_inbox_thread("old", first_message_at=old, from_approval_sender=False)
    store.record_category("bbps", group="bbps", topic="Fetch BBPS Bill", basis="url")
    store.record_category("old", group="dmt", topic="x", basis="keyword")

    since = (datetime.now(UTC) - timedelta(days=1)).isoformat()
    rows = {row.thread_id: row for row in store.category_rows(since)}
    assert set(rows) == {"bbps", "bare"}
    assert rows["bare"].group == "other" and rows["bare"].basis == "none"
    assert [row.thread_id for row in store.category_rows(since, group="bbps")] == ["bbps"]


def test_the_early_guess_never_overwrites_a_better_answer(tmp_path):
    store = StateStore(tmp_path / "state.sqlite3")
    store.record_category("T", group="bbps", topic="Fetch BBPS Bill", basis="url")
    store.record_category("T", group="other", topic="Not matched", basis="none", only_if_absent=True)
    store.record_inbox_thread("T", first_message_at=datetime.now(UTC).isoformat(), from_approval_sender=False)
    (row,) = store.category_rows("2000-01-01")
    assert row.basis == "url"
    # The full pass, though, does replace: a partner can move to a new topic.
    store.record_category("T", group="access", topic="IP whitelisting", basis="ops")
    (row,) = store.category_rows("2000-01-01")
    assert row.group == "access"


# -- the orchestrator ----------------------------------------------------------
def test_a_run_categorises_account_mail_that_writes_no_decision(tmp_path):
    from app.emailing.filesystem import FilesystemProvider
    from app.llm.base import NullLLMProvider
    from app.pipeline.orchestrator import Orchestrator
    from tests.unit.probe_support import staging_profile

    inbox = tmp_path / "inbox"
    inbox.mkdir()
    (inbox / "W1.txt").write_text(
        "From: Ravi <ravi@partner.example>\nMessage-ID: <w1@partner.example>\n"
        "Subject: IP Whitelisting Request - 44000001\n\n"
        "Dear Eko team, please whitelist our server IP 103.50.60.10 for production.\n",
        encoding="utf-8",
    )
    (inbox / "A1.txt").write_text(
        "From: Onboarding <onboarding.teamsupport@eko.co.in>\nMessage-ID: <a1@eko.co.in>\n"
        "Subject: Request to Activate Account_ACME_24480001\n\nApproved.\n",
        encoding="utf-8",
    )
    store = StateStore(tmp_path / "state.sqlite3")
    orchestrator = Orchestrator(
        provider=FilesystemProvider(inbox, sent=tmp_path / "sent"),
        registry=BUNDLE,
        profile=staging_profile(),
        llm=NullLLMProvider(),
        send_replies=False,
        state=store,
    )
    outcome = orchestrator.process("W1")
    orchestrator.process("A1")

    assert outcome.outcome == "skipped_ops_request"
    with sqlite3.connect(store.path) as connection:
        rows = dict(connection.execute("SELECT thread_id, grp FROM thread_category"))
        decided = connection.execute("SELECT COUNT(*) FROM processed_thread").fetchone()[0]
    assert rows == {"W1": "access", "A1": "onboarding"}
    assert decided == 0


# -- the API -------------------------------------------------------------------
@pytest.fixture
def served(tmp_path):
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from app.api.factory import create_app
    from app.config.settings import Settings
    from app.storage.state import idempotency_key
    from tests.unit.test_api import ROOT, env_mapping

    settings = Settings.from_mapping(env_mapping(tmp_path))
    store = StateStore(settings.db_path)
    now = datetime.now(UTC).isoformat()
    for thread_id, group, topic in (
        ("b1", "bbps", "Fetch BBPS Bill"),
        ("b2", "bbps", "Fetch BBPS Bill"),
        ("b3", "bbps", "Pay BBPS Bill"),
        ("w1", "access", "IP whitelisting"),
    ):
        store.record_inbox_thread(thread_id, first_message_at=now, from_approval_sender=False)
        store.record_category(thread_id, group=group, topic=topic, basis="url")
    store.record_inbox_thread("n1", first_message_at=now, from_approval_sender=False)
    store.record_contact("b1", "BBPS fetch bill fails", "ravi@partner.example")
    store.record("b1", "d1", "sent", detail="")
    key = idempotency_key("b1", "<a@b>", "d1")
    store.claim_send(key, thread_id="b1", diagnosis_id="d1", decision="SEND_ALLOWED")
    store.record_sent(key, "msg-1")
    return TestClient(create_app(settings, cwd=ROOT))


def test_the_categories_route_ranks_groups_and_splits_topics(served):
    body = served.get("/api/v1/categories", params={"period": "today"}).json()
    assert body["total"] == 5
    groups = {group["key"]: group for group in body["groups"]}
    assert body["groups"][0]["key"] == "bbps"
    assert groups["bbps"]["count"] == 3
    assert groups["bbps"]["answered"] == 1
    assert groups["bbps"]["topics"][0] == {
        "label": "Fetch BBPS Bill",
        "count": 2,
        "endpoint_slug": "",
    }
    assert groups["other"]["count"] == 1
    assert groups["bbps"]["label"] == "BBPS & recharge"


def test_the_threads_route_lists_a_category_including_account_mail(served):
    page = served.get("/api/v1/categories/threads", params={"group": "bbps"}).json()
    assert page["total"] == 3
    first = {item["thread_id"]: item for item in page["items"]}["b1"]
    assert first["status"] == "answered"
    assert first["subject"] == "BBPS fetch bill fails"

    access = served.get("/api/v1/categories/threads", params={"group": "access"}).json()
    assert [item["thread_id"] for item in access["items"]] == ["w1"]
    assert access["items"][0]["status"] == "open"


def test_an_unknown_period_is_refused(served):
    assert served.get("/api/v1/categories", params={"period": "forever"}).status_code == 422


def test_an_approval_reads_creds_shared_from_phase_one(tmp_path):
    """TRADELINKS, 2026-10-12: Phase 1 mailed the credentials and the Topics
    screen said "Sent to staff". Phase 1's own ledger decides an approval."""
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from app.api.factory import create_app
    from app.config.settings import Settings
    from tests.unit.test_api import ROOT, env_mapping

    ledger = tmp_path / "provisioning.sqlite3"
    with sqlite3.connect(ledger) as connection:
        connection.execute(
            "CREATE TABLE requests (csp_code TEXT PRIMARY KEY, stage TEXT, gmail_thread_id TEXT)"
        )
        connection.executemany(
            "INSERT INTO requests VALUES (?, ?, ?)",
            [("57520001", "COMPLETED", "a1"), ("57520002", "QUARANTINED", "a2")],
        )
    settings = Settings.from_mapping(
        {**env_mapping(tmp_path), "PROVISIONING_DB_PATH": str(ledger)}
    )
    store = StateStore(settings.db_path)
    now = datetime.now(UTC).isoformat()
    for thread_id in ("a1", "a2", "a3"):
        store.record_inbox_thread(thread_id, first_message_at=now, from_approval_sender=True)
        store.record_category(
            thread_id, group="onboarding", topic="Credential approval", basis="approval"
        )
    # The notice reply3 wrongly sent for a1 must not decide its status.
    assert store.claim_escalation("a1", "a1", "OPS_REQUEST", outcome="skipped_ops_request")
    store.finish_escalation("a1", "a1", "OPS_REQUEST", SendState.SENT, provider_message_id="n-1")

    served = TestClient(create_app(settings, cwd=ROOT))
    page = served.get("/api/v1/categories/threads", params={"group": "onboarding"}).json()
    status = {item["thread_id"]: item["status"] for item in page["items"]}
    assert status == {"a1": "creds_shared", "a2": "creds_not_shared", "a3": "open"}
    group = served.get("/api/v1/categories").json()["groups"][0]
    assert (group["key"], group["creds_shared"], group["with_staff"]) == ("onboarding", 1, 0)
