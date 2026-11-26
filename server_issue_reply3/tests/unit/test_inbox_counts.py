"""The dashboard's "emails received" counts (owner request, 2026-10-07).

One place showing how much mail came in, and how much of it was Phase 1
(credentials share) against Phase 2 (partner tickets). `processed_thread`
could not answer that: it only holds threads that reached a decision, so a
newsletter or an approval left no trace.
"""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime, timedelta

import pytest

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient

from app.api.factory import create_app
from app.apidocs.registry import EndpointRegistry
from app.config.settings import Settings
from app.emailing.filesystem import FilesystemProvider
from app.llm.base import NullLLMProvider
from app.pipeline.orchestrator import Orchestrator, _utc_iso
from app.storage.state import StateStore
from tests.unit.probe_support import staging_profile
from tests.unit.test_api import ROOT, env_mapping

BUNDLE = EndpointRegistry.load("knowledge/eps_bundle.json")


def _mail(inbox, name: str, sender: str, subject: str, body: str = "Hello.") -> None:
    (inbox / f"{name}.txt").write_text(
        f"From: {sender}\nMessage-ID: <{name}@x.example>\nSubject: {subject}\n\n{body}\n",
        encoding="utf-8",
    )


def _run(tmp_path, store: StateStore, names: list[str]) -> None:
    orchestrator = Orchestrator(
        provider=FilesystemProvider(tmp_path / "inbox", sent=tmp_path / "sent"),
        registry=BUNDLE,
        profile=staging_profile(),
        llm=NullLLMProvider(),
        send_replies=False,
        state=store,
    )
    for name in names:
        orchestrator.process(name)


def test_a_run_records_every_conversation_and_spots_the_approvals(tmp_path):
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    _mail(
        inbox,
        "A1",
        "Onboarding <onboarding.teamsupport@eko.co.in>",
        "Request to Activate Account_ACME_24480001",
    )
    _mail(inbox, "N1", "Ravi <ravi@partner.example>", "Monthly newsletter")
    store = StateStore(tmp_path / "state.sqlite3")
    _run(tmp_path, store, ["A1", "N1", "A1"])

    with sqlite3.connect(store.path) as connection:
        rows = dict(
            connection.execute("SELECT thread_id, from_approval_sender FROM inbox_thread")
        )
    # Once each, however many runs read it; the approval is marked.
    assert rows == {"A1": 1, "N1": 0}


def test_the_counts_partition_what_came_in(tmp_path):
    store = StateStore(tmp_path / "state.sqlite3")
    now = datetime.now(UTC).isoformat()
    store.record_inbox_thread("approval", first_message_at=now, from_approval_sender=True)
    store.record_inbox_thread("ticket", first_message_at=now, from_approval_sender=False)
    store.record_inbox_thread("noise", first_message_at=now, from_approval_sender=False)
    store.record("ticket", "d1", "refused_environment_unknown", detail="")
    old = (datetime.now(UTC) - timedelta(days=60)).isoformat()
    store.record_inbox_thread("old", first_message_at=old, from_approval_sender=False)

    since = (datetime.now(UTC) - timedelta(days=1)).isoformat()
    counts = store.period_counts(since)
    assert counts["emails_received"] == 3
    assert (counts["creds_share"], counts["partner_tickets"], counts["other"]) == (1, 1, 1)


def test_the_api_serves_the_inbox_counts(tmp_path):
    settings = Settings.from_mapping(env_mapping(tmp_path))
    store = StateStore(settings.db_path)
    now = datetime.now(UTC).isoformat()
    store.record_inbox_thread("approval", first_message_at=now, from_approval_sender=True)
    store.record("x", "d1", "sent", detail="")
    today = TestClient(create_app(settings, cwd=ROOT)).get("/api/v1/stats").json()["periods"][
        "today"
    ]
    assert today["emails_received"] == 1
    assert today["creds_share"] == 1


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("2026-10-07T09:15:00+05:30", "2026-10-07T03:45:00+00:00"),
        ("2026-10-07T03:45:00", "2026-10-07T03:45:00+00:00"),
    ],
)
def test_message_dates_are_stored_in_utc(raw, expected):
    assert _utc_iso(raw) == expected


def test_a_missing_date_falls_back_to_now():
    assert _utc_iso("")[:10] == datetime.now(UTC).isoformat()[:10]


# -- every email, not only every conversation (owner request, 2026-10-07) ----


def test_every_email_counts_follow_ups_included(tmp_path):
    store = StateStore(tmp_path / "state.sqlite3")
    now = datetime.now(UTC).isoformat()
    store.record_inbox_messages("T1", [("m1", now), ("m2", now), ("m3", now)])
    store.record_inbox_messages("T1", [("m1", now), ("m2", now), ("m3", now)])  # a re-read
    store.record_inbox_messages("T2", [("m4", now)])
    old = (datetime.now(UTC) - timedelta(days=60)).isoformat()
    store.record_inbox_messages("T3", [("m5", old)])

    since = (datetime.now(UTC) - timedelta(days=1)).isoformat()
    assert store.period_counts(since)["messages_received"] == 4


def test_a_run_counts_received_mail_but_not_our_own_or_drafts(tmp_path):
    from app.domain.models import Message, Thread

    now = datetime.now(UTC).isoformat()
    thread = Thread(
        thread_id="T",
        subject="AePS failing",
        messages=(
            Message("p1", sender="Ravi <ravi@partner.example>", timestamp=now),
            Message("us", sender="EPS Support <eps.support@eko.co.in>", timestamp=now, outbound=True),
            Message("p2", sender="ravi@partner.example", timestamp=now),
            Message("dr", sender="eps.support@eko.co.in", timestamp=now, is_draft=True),
            Message("col", sender="Priya <priya.mehta@eko.co.in>", timestamp=now, outbound=True),
        ),
    )
    store = StateStore(tmp_path / "state.sqlite3")
    orchestrator = Orchestrator(
        provider=FilesystemProvider(tmp_path, sent=tmp_path / "sent"),
        registry=BUNDLE,
        profile=staging_profile(),
        llm=NullLLMProvider(),
        send_replies=False,
        state=store,
        mailbox_address="eps.support@eko.co.in",
    )
    orchestrator._remember_inbox(thread)
    with sqlite3.connect(store.path) as connection:
        ids = {row[0] for row in connection.execute("SELECT message_id FROM inbox_message")}
    # Our mailbox's own reply and the draft did not come in; a colleague's mail did.
    assert ids == {"p1", "p2", "col"}


def test_the_api_serves_the_email_count(tmp_path):
    settings = Settings.from_mapping(env_mapping(tmp_path))
    store = StateStore(settings.db_path)
    now = datetime.now(UTC).isoformat()
    store.record_inbox_messages("T1", [("m1", now), ("m2", now)])
    store.record("x", "d1", "sent", detail="")
    today = TestClient(create_app(settings, cwd=ROOT)).get("/api/v1/stats").json()["periods"][
        "today"
    ]
    assert today["messages_received"] == 2
