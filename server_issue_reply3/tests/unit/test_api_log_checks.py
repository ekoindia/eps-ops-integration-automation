"""``/api/v1/log-checks``: threads whose logs our team should read (owner, 2026-10-08).

What the dashboard reads, and what it may not: no credential value, asserted on
the field set and on the bytes of every row.
"""

from __future__ import annotations

import pytest

fastapi = pytest.importorskip("fastapi", reason="the operator API is the optional `api` extra")
from fastapi.testclient import TestClient

from app.api.factory import create_app
from app.config.settings import Settings
from app.pipeline import escalation
from app.pipeline.escalation import Issue
from app.storage.state import StateStore
from tests.unit.test_api import ROOT, env_mapping
from tests.unit.test_log_checks import DEVELOPER_KEY, INITIATOR_ID, _record


@pytest.fixture
def served(tmp_path) -> TestClient:
    settings = Settings.from_mapping(env_mapping(tmp_path))
    store = StateStore(settings.db_path)
    store.record_contact("T1", "PAN lite answers 500", "dev@partner.example.com")
    _record(
        store,
        "T1",
        "m1",
        call_time="05 Oct 2025, 13:30:00 IST",
        call_time_exact=True,
        client_ref_id="ACT178812",
        api_path="/ekoicici/v3/tools/kyc/pan-lite",
        credentials_named=("initiator_id", "developer_key"),
    )
    _record(store, "T2", "m1", issue="NOTHING_TO_CORRECT", outcome="withheld_nothing_to_correct")
    store.mark_log_checked("T2", checked_by="ops@eko.co.in", note="bank timeout")
    _record(store, "T3", "m1", check=False)
    return TestClient(create_app(settings, cwd=ROOT))


class TestTheApi:
    def test_open_is_the_default_and_carries_what_a_search_needs(self, served):
        answer = served.get("/api/v1/log-checks")
        assert answer.status_code == 200, answer.text
        [item] = answer.json()
        assert item["thread_id"] == "T1"
        assert item["issue_title"] == escalation.TITLE[Issue.OUR_END]
        assert item["family"] == "refused"
        assert item["meaning"]
        assert item["partner_email"] == "dev@partner.example.com"
        assert item["search"] == {
            "call_time": "05 Oct 2025, 13:30:00 IST",
            "call_time_exact": True,
            "client_ref_id": "ACT178812",
            "api_path": "/ekoicici/v3/tools/kyc/pan-lite",
            "credentials_in_notice": ["initiator_id", "developer_key"],
        }
        assert item["checked_at"] is None and item["checked_by"] is None

    def test_checked_and_all(self, served):
        checked = served.get("/api/v1/log-checks", params={"status": "checked"}).json()
        assert [(i["thread_id"], i["checked_by"], i["note"]) for i in checked] == [
            ("T2", "ops@eko.co.in", "bank timeout")
        ]
        every = served.get("/api/v1/log-checks", params={"status": "all"}).json()
        assert sorted(i["thread_id"] for i in every) == ["T1", "T2"]

    def test_an_unknown_status_is_a_422(self, served):
        assert served.get("/api/v1/log-checks", params={"status": "closed"}).status_code == 422

    def test_marking_moves_it_and_keeps_the_note(self, served):
        answer = served.post("/api/v1/log-checks/T1", json={"note": "502 from the bank"})
        assert answer.status_code == 200, answer.text
        assert answer.json()["note"] == "502 from the bank"
        assert answer.json()["checked_at"]
        assert served.get("/api/v1/log-checks").json() == []

    def test_marking_a_thread_with_nothing_open_is_a_404(self, served):
        assert served.post("/api/v1/log-checks/T3", json={}).status_code == 404
        assert served.post("/api/v1/log-checks/nowhere", json={}).status_code == 404

    def test_a_long_note_is_refused(self, served):
        assert served.post("/api/v1/log-checks/T1", json={"note": "x" * 501}).status_code == 422

    def test_no_credential_value_leaves_the_api(self, served):
        """Asserted on the field set, and on the bytes of every row."""
        body = served.get("/api/v1/log-checks", params={"status": "all"}).text
        assert DEVELOPER_KEY not in body
        assert INITIATOR_ID not in body
        [item] = served.get("/api/v1/log-checks").json()
        assert set(item["search"]) == {
            "call_time",
            "call_time_exact",
            "client_ref_id",
            "api_path",
            "credentials_in_notice",
        }

    def test_stats_counts_the_open_ones(self, served):
        assert served.get("/api/v1/stats").json()["log_checks_open"] == 1

    def test_a_box_with_no_store_answers_empty(self, tmp_path):
        client = TestClient(create_app(Settings.from_mapping(env_mapping(tmp_path)), cwd=ROOT))
        assert client.get("/api/v1/log-checks").json() == []
        assert client.get("/api/v1/stats").json()["log_checks_open"] == 0
        assert not (tmp_path / "data" / "app.sqlite3").exists()
