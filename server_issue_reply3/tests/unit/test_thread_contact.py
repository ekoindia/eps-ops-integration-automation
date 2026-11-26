"""The subject line and partner address the dashboard shows (owner request, 2026-09-30).

Until then a waiting thread showed only its Gmail id, and finding the partner
meant opening Gmail id by id.
"""

from __future__ import annotations

import pytest

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient

from app.api.factory import create_app
from app.apidocs.registry import EndpointRegistry
from app.config.settings import Settings
from app.domain.models import Message, Thread
from app.emailing.filesystem import FilesystemProvider
from app.llm.base import NullLLMProvider
from app.pipeline.contact import contact_of
from app.pipeline.orchestrator import Orchestrator
from app.storage.state import StateStore
from tests.unit.probe_support import staging_profile
from tests.unit.test_api import ROOT, SECRET_KEY_VALUE, env_mapping

BUNDLE = EndpointRegistry.load("knowledge/eps_bundle.json")


# -- which address -----------------------------------------------------------
def test_the_address_is_the_latest_inbound_sender_off_the_envelope():
    thread = Thread(
        thread_id="T",
        subject="AePS activation failing",
        messages=(
            Message("1", sender="First Partner <first@partner.example>"),
            Message("2", sender="Support <support@eko.co.in>", outbound=True),
            Message("3", sender="Second <SECOND@Partner.Example>"),
            Message("4", sender="draft@partner.example", is_draft=True),
        ),
    )
    assert contact_of(thread) == ("AePS activation failing", "second@partner.example")


def test_a_thread_with_no_inbound_sender_has_no_address():
    thread = Thread(
        thread_id="T",
        subject="T",  # the filesystem provider's fallback, not a subject
        messages=(Message("1", sender="Support <support@eko.co.in>", outbound=True),),
    )
    assert contact_of(thread) == ("", "")


# -- the store ---------------------------------------------------------------
def test_the_latest_read_wins_and_unknown_ids_are_absent(tmp_path):
    store = StateStore(tmp_path / "s.sqlite3")
    store.record_contact("T1", "old subject", "a@partner.example")
    store.record_contact("T1", "new subject", "b@partner.example")
    found = store.contacts(["T1", "T2"])
    assert set(found) == {"T1"}
    assert (found["T1"].subject, found["T1"].partner_email) == (
        "new subject",
        "b@partner.example",
    )


def test_the_backfill_list_is_decided_threads_without_a_contact(tmp_path):
    store = StateStore(tmp_path / "s.sqlite3")
    store.record("T1", "d1", "refused_environment_unknown")
    store.record("T2", "d2", "refused_environment_unknown")
    store.record_contact("T1", "s", "a@partner.example")
    assert store.threads_without_contact() == ["T2"]


# -- the pipeline ------------------------------------------------------------
def test_a_run_stores_the_contact_even_when_it_records_no_decision(tmp_path):
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    (inbox / "T1.txt").write_text(
        "From: Ravi <ravi@partner.example>\n"
        "Message-ID: <p-1@partner.example>\n"
        "Subject: Monthly newsletter\n\n"
        "Our latest offers are inside.\n",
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
    orchestrator.process("T1")
    contact = store.contacts(["T1"])["T1"]
    assert (contact.subject, contact.partner_email) == (
        "Monthly newsletter",
        "ravi@partner.example",
    )


# -- the API -----------------------------------------------------------------
@pytest.fixture
def served(tmp_path) -> TestClient:
    settings = Settings.from_mapping(env_mapping(tmp_path))
    store = StateStore(settings.db_path)
    store.record("T-waiting", "d1", "refused_environment_unknown", detail="unknown")
    store.record("T-bare", "d2", "refused_environment_unknown", detail="unknown")
    store.record_contact(
        "T-waiting", f"key is {SECRET_KEY_VALUE} please help", "ravi@partner.example"
    )
    return TestClient(create_app(settings, cwd=ROOT))


def test_every_thread_surface_serves_the_pair(served):
    rows = {row["thread_id"]: row for row in served.get("/api/v1/threads").json()["items"]}
    assert rows["T-waiting"]["partner_email"] == "ravi@partner.example"
    assert rows["T-bare"]["subject"] is None and rows["T-bare"]["partner_email"] is None

    waiting = {
        row["thread_id"]: row
        for row in served.get("/api/v1/threads/waiting?older_than_hours=0").json()
    }
    assert waiting["T-waiting"]["partner_email"] == "ravi@partner.example"

    detail = served.get("/api/v1/threads/T-waiting").json()
    assert detail["partner_email"] == "ravi@partner.example"
    assert detail["history"][0]["partner_email"] == "ravi@partner.example"


def test_the_subject_is_redacted_on_the_way_out(served):
    """A subject is partner-written text, and partners paste keys into them."""
    body = served.get("/api/v1/threads").text
    assert SECRET_KEY_VALUE not in body
    detail = served.get("/api/v1/threads/T-waiting").json()
    assert detail["subject"].startswith("key is ")
    assert detail["subject"].endswith(" please help")
