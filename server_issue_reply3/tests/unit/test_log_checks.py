"""Threads whose logs our team should read, on the dashboard (owner, 2026-10-08).

Organised by the promise each test keeps:

* the notice's "Check our server logs" answer is kept as data, and the notice
  text itself does not change;
* what is kept holds **no credential value** -- only which credentials the
  partner wrote, by name;
* every run records it, armed or not, and a case that cannot be read records
  nothing rather than a "no" nobody decided;
* the latest partner message decides, a person's "checked" survives a re-run,
  and a new partner message opens the thread again.

What the API serves from it is `test_api_log_checks.py`.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from app.pipeline import escalation_facts
from app.pipeline.escalation import notice_for
from app.storage.state import StateStore, idempotency_key
from tests.unit.test_escalation import (
    LIVE_TICKET,
    MORNING,
    STAFF,
    _followed_up,
    _runner,
    thread,
)

DEVELOPER_KEY = "443a5c0e9f1b2d3a4c5e6f7a8b9c8622"
INITIATOR_ID = "9962981729"


# -- the decision, as data ------------------------------------------------------
class TestTheLookup:
    def test_an_our_end_ticket_is_kept_with_its_search_keys(self, registry):
        notice = notice_for("refused_our_end", thread(LIVE_TICKET), registry=registry)
        assert notice is not None
        lookup = notice.log_lookup
        assert lookup is not None
        assert lookup.check is True
        assert lookup.reason == "the fault looks like it is on our side."
        assert lookup.call_time.endswith("IST") and lookup.call_time_exact
        assert lookup.client_ref_id == "ACT178812"
        assert lookup.api_path == "/ekoicici/v3/tools/kyc/pan-lite"
        assert lookup.credentials_named == ("initiator_id", "developer_key")

    def test_it_holds_no_credential_value(self, registry):
        notice = notice_for("refused_our_end", thread(LIVE_TICKET), registry=registry)
        assert notice is not None and notice.log_lookup is not None
        kept = repr(notice.log_lookup)
        assert DEVELOPER_KEY not in kept
        assert INITIATOR_ID not in kept
        # ...while the notice itself still carries them in full, by owner rule.
        assert f"developer_key = {DEVELOPER_KEY}" in notice.body

    def test_the_notice_text_is_unchanged(self, registry):
        notice = notice_for("refused_our_end", thread(LIVE_TICKET), registry=registry)
        assert notice is not None
        search = notice.body.split("Search by:")[1].splitlines()[1:6]
        assert [line.strip() for line in search] == [
            "- time of the call: 05 Oct 2025, 13:30:00 IST (from their secret-key-timestamp)",
            "- client_ref_id = ACT178812",
            f"- initiator_id = {INITIATOR_ID}",
            f"- developer_key = {DEVELOPER_KEY}",
            "- API path = /ekoicici/v3/tools/kyc/pan-lite",
        ]

    def test_without_a_timestamp_the_time_is_when_they_wrote(self):
        mail = thread("Our call to /ekoicici/v3/tools/kyc/pan-lite returned HTTP 500.")
        facts = escalation_facts.gather(
            mail, issue="OUR_END", diagnosis=None, environment="", partner_label="",
            registry=None,
        )
        assert facts.lookup is not None
        assert facts.lookup.call_time == "01 Oct 2026, 10:00 IST"
        assert facts.lookup.call_time_exact is False
        assert any(line.startswith("around 01 Oct 2026") for line in facts.search_by)

    def test_a_no_is_kept_too(self, registry):
        notice = notice_for("refused_credentials_not_issued", thread(LIVE_TICKET), registry=registry)
        assert notice is not None and notice.log_lookup is not None
        assert notice.log_lookup.check is False

    def test_a_case_that_cannot_be_read_carries_no_lookup(self, monkeypatch):
        def boom(*args, **kwargs):
            raise RuntimeError("shape nobody anticipated")

        monkeypatch.setattr(escalation_facts, "gather", boom)
        notice = notice_for("refused_our_end", thread(LIVE_TICKET))
        assert notice is not None and notice.log_lookup is None


# -- the store ------------------------------------------------------------------
def _record(store: StateStore, thread_id: str, message: str, *, check: bool = True, **extra):
    store.record_log_check(
        thread_id,
        message,
        issue=extra.pop("issue", "OUR_END"),
        outcome=extra.pop("outcome", "refused_our_end"),
        check_logs=check,
        reason=extra.pop("reason", "the fault looks like it is on our side."),
        **extra,
    )


class TestTheStore:
    def test_open_lists_only_threads_whose_latest_message_needs_logs(self, tmp_path):
        store = StateStore(tmp_path / "s.sqlite3")
        _record(store, "T1", "m1")
        _record(store, "T2", "m1", check=False)
        _record(store, "T3", "m1")
        _record(store, "T3", "m2", check=False)  # their newest mail points elsewhere
        assert [r.thread_id for r in store.log_checks("open")] == ["T1"]

    def test_a_checked_thread_moves_to_checked(self, tmp_path):
        store = StateStore(tmp_path / "s.sqlite3")
        _record(store, "T1", "m1")
        marked = store.mark_log_checked("T1", checked_by="ops@eko.co.in", note="timeout at bank")
        assert marked is not None and marked.checked_at
        assert store.log_checks("open") == []
        [checked] = store.log_checks("checked")
        assert (checked.checked_by, checked.note) == ("ops@eko.co.in", "timeout at bank")
        assert len(store.log_checks("all")) == 1

    def test_a_rerun_of_the_same_message_keeps_the_mark(self, tmp_path):
        store = StateStore(tmp_path / "s.sqlite3")
        _record(store, "T1", "m1")
        store.mark_log_checked("T1", checked_by="ops@eko.co.in")
        _record(store, "T1", "m1", reason="our server answered HTTP 502")
        [checked] = store.log_checks("checked")
        assert checked.reason == "our server answered HTTP 502"
        assert checked.checked_by == "ops@eko.co.in"

    def test_a_new_partner_message_opens_it_again(self, tmp_path):
        store = StateStore(tmp_path / "s.sqlite3")
        _record(store, "T1", "m1")
        store.mark_log_checked("T1")
        _record(store, "T1", "m2")
        [open_] = store.log_checks("open")
        assert open_.trigger_message_id == "m2" and open_.checked_at is None
        assert store.log_checks("checked") == []

    def test_a_reply_we_sent_afterwards_closes_it(self, tmp_path):
        store = StateStore(tmp_path / "s.sqlite3")
        _record(store, "T1", "m1")
        key = idempotency_key("T1", "<m1>", "d1")
        store.claim_send(key, thread_id="T1", diagnosis_id="d1", decision="SEND_ALLOWED")
        store.record_sent(key, "sent-1")
        assert store.log_checks("open") == []

    def test_marking_a_thread_with_nothing_open_is_refused(self, tmp_path):
        store = StateStore(tmp_path / "s.sqlite3")
        assert store.mark_log_checked("nowhere") is None
        _record(store, "T1", "m1", check=False)
        assert store.mark_log_checked("T1") is None

    def test_counts_follow_the_listing(self, tmp_path):
        store = StateStore(tmp_path / "s.sqlite3")
        _record(store, "T1", "m1")
        _record(store, "T2", "m1")
        store.mark_log_checked("T2")
        assert store.log_check_counts() == {"open": 1, "checked": 1}

    def test_an_unknown_state_is_refused(self, tmp_path):
        with pytest.raises(ValueError):
            StateStore(tmp_path / "s.sqlite3").log_checks("closed")

    def test_a_store_from_before_the_table_gains_it_on_open(self, tmp_path):
        path = tmp_path / "old.sqlite3"
        with sqlite3.connect(path) as connection:
            connection.execute(
                "CREATE TABLE processed_thread (thread_id TEXT, diagnosis_id TEXT, "
                "draft_id TEXT, outcome TEXT, detail TEXT, processed_at TEXT, "
                "PRIMARY KEY (thread_id, diagnosis_id))"
            )
        store = StateStore(path)
        _record(store, "T1", "m1")
        assert [r.thread_id for r in store.log_checks()] == ["T1"]


# -- the orchestrator -------------------------------------------------------------
def _rows(path: Path) -> list[sqlite3.Row]:
    with sqlite3.connect(path) as connection:
        connection.row_factory = sqlite3.Row
        return connection.execute("SELECT * FROM log_check").fetchall()


def test_an_unarmed_run_records_the_answer(tmp_path, profile, registry):
    state = StateStore(tmp_path / "state.sqlite3")
    runner = _followed_up(tmp_path, profile, registry, state)
    outcome = runner.process("T1")
    quiet = _runner(tmp_path, profile, registry, state, send_escalations=False)
    quiet._seen.update(runner._seen)

    assert quiet.escalate([outcome], now=MORNING) == ["would notify  T1  FOLLOW_UP"]
    [row] = _rows(tmp_path / "state.sqlite3")
    assert row["thread_id"] == "T1" and row["issue"] == "FOLLOW_UP"
    assert row["outcome"] == outcome.outcome


def test_a_case_that_cannot_be_read_records_nothing_and_still_notifies(
    tmp_path, profile, registry, monkeypatch
):
    state = StateStore(tmp_path / "state.sqlite3")
    runner = _followed_up(tmp_path, profile, registry, state)
    outcome = runner.process("T1")

    def boom(*args, **kwargs):
        raise RuntimeError("shape nobody anticipated")

    monkeypatch.setattr(escalation_facts, "gather", boom)
    assert runner.escalate([outcome], now=MORNING) == ["notified  T1  FOLLOW_UP"]
    assert _rows(tmp_path / "state.sqlite3") == []


def test_a_store_failure_never_costs_the_notice(tmp_path, profile, registry, monkeypatch):
    state = StateStore(tmp_path / "state.sqlite3")
    runner = _followed_up(tmp_path, profile, registry, state)
    outcome = runner.process("T1")

    def broken(*args, **kwargs):
        raise sqlite3.OperationalError("disk I/O error")

    monkeypatch.setattr(state, "record_log_check", broken)
    assert runner.escalate([outcome], now=MORNING) == ["notified  T1  FOLLOW_UP"]
    assert any(STAFF[0] in p.read_text() for p in (tmp_path / "sent").glob("internal-*.txt"))
