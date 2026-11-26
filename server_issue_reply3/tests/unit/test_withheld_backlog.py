"""`withholds_needing_a_human`: the report that a partner is waiting on a person.

Written from the thread that made it necessary. `1a08124d817a0f4a` was blocked
on 2026-09-10, then skipped as a duplicate on every run for four days while the
partner waited -- correctly, because the evidence had not changed, and
silently, because a duplicate skip says nothing. These tests pin the two halves
that make the report worth reading: a thread still owed an answer appears, and
a thread that has since been answered by *any* route disappears on its own. The
second half matters more. A backlog that keeps listing threads somebody already
handled is one a reader learns to skip, and then it reports nothing again.
"""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime, timedelta

import pytest

from app.storage.state import SendState, StateStore, idempotency_key


@pytest.fixture
def store(tmp_path) -> StateStore:
    return StateStore(tmp_path / "state.sqlite3")


def _backdate(store: StateStore, thread_id: str, *, hours: int) -> None:
    """Age a processed row, since `record` always stamps it now."""
    when = (datetime.now(UTC) - timedelta(hours=hours)).isoformat()
    with sqlite3.connect(store.path) as connection:
        connection.execute(
            "UPDATE processed_thread SET processed_at = ? WHERE thread_id = ?",
            (when, thread_id),
        )
        connection.commit()


def _withheld(store: StateStore, thread_id: str, outcome: str, *, hours: int = 24) -> None:
    store.record(thread_id, f"d-{thread_id}", outcome, detail="blocked")
    _backdate(store, thread_id, hours=hours)


def test_a_withheld_thread_is_reported(store):
    _withheld(store, "t1", "withheld_ambiguous_diagnosis")
    waiting = store.withholds_needing_a_human()
    assert [r.thread_id for r in waiting] == ["t1"]
    assert waiting[0].outcome == "withheld_ambiguous_diagnosis"


def test_a_refusal_counts_too(store):
    """A refusal is the partner getting nothing, exactly as a withhold is."""
    _withheld(store, "t1", "refused_environment_unknown")
    assert [r.thread_id for r in store.withholds_needing_a_human()] == ["t1"]


def test_a_fresh_block_is_not_reported_yet(store):
    """This run's block is not a backlog; the next run may well answer it."""
    _withheld(store, "t1", "withheld_ambiguous_diagnosis", hours=1)
    assert store.withholds_needing_a_human() == []
    assert len(store.withholds_needing_a_human(older_than_hours=0)) == 1


def test_an_answered_outcome_is_not_reported(store):
    """`sent` and `drafted` are not withholds, so they never enter the list."""
    store.record("t1", "d1", "sent", draft_id="m1")
    _backdate(store, "t1", hours=48)
    assert store.withholds_needing_a_human() == []


def test_a_thread_whose_latest_diagnosis_was_answered_drops_out(store):
    """The partner replied, the new diagnosis sent, the old block is history.

    The selection is on the latest row per thread rather than on any row,
    which is what this asserts. Keyed on `(thread_id, diagnosis_id)`, the
    blocked row stays in the table forever -- it has to, it is what suppresses
    re-processing -- so a query over every row would report this thread as
    waiting for the life of the database.
    """
    _withheld(store, "t1", "withheld_ambiguous_diagnosis", hours=96)
    store.record("t1", "d2", "sent", draft_id="m1")
    assert store.withholds_needing_a_human() == []


def test_a_thread_with_a_sent_reply_drops_out_even_if_the_latest_row_is_a_block(store):
    """A second block after a reply is not a partner waiting in silence."""
    key = idempotency_key("t1", "<msg@eko>", "d1")
    claim = store.claim_send(key, thread_id="t1", diagnosis_id="d1", in_reply_to="<msg@eko>")
    assert claim.granted
    store.record_sent(key, "m1")
    _withheld(store, "t1", "withheld_ambiguous_diagnosis", hours=96)
    assert store.withholds_needing_a_human() == []


def test_a_thread_already_asked_for_details_drops_out(store):
    """The ask is the fix for most of these, so it must clear the report.

    Without this, every thread the new `MULTIPLE_CANDIDATE_VALUES` ask
    successfully answers would still be listed as needing a person -- the
    backlog would grow fastest exactly when the fix was working.
    """
    _withheld(store, "t1", "withheld_ambiguous_diagnosis", hours=96)
    claim = store.claim_information_request("t1", trigger_code="multiple_candidate_values")
    assert claim.granted
    store.record_information_sent("t1", "m1")
    assert store.withholds_needing_a_human() == []


def test_an_ask_that_never_went_out_leaves_the_thread_reported(store):
    """A FAILED ask is never retried, so the thread is owed a person."""
    _withheld(store, "t1", "withheld_ambiguous_diagnosis", hours=96)
    store.claim_information_request("t1", trigger_code="multiple_candidate_values")
    store.record_information_failed("t1", "provider refused")
    assert [r.thread_id for r in store.withholds_needing_a_human()] == ["t1"]


@pytest.mark.parametrize("outcome", ["withheld_already_sent", "withheld_send_in_progress"])
def test_withholds_that_mean_a_reply_exists_are_excluded(store, outcome):
    _withheld(store, "t1", outcome)
    assert store.withholds_needing_a_human() == []


def test_a_wildcard_in_the_like_pattern_does_not_widen_the_report(store):
    """`_` matches any character in LIKE, so the pattern is escaped.

    `withheldxyz` is not a real outcome. It is here because an unescaped
    `withheld_%` would match it, and a predicate that is right only because
    no such outcome exists yet is one that widens the day somebody adds one.
    """
    _withheld(store, "t1", "withheldxyz")
    _withheld(store, "t2", "refusedxyz")
    assert store.withholds_needing_a_human() == []


def test_the_report_is_ordered_oldest_first(store):
    _withheld(store, "new", "withheld_ambiguous_diagnosis", hours=12)
    _withheld(store, "old", "withheld_fact_guard", hours=200)
    assert [r.thread_id for r in store.withholds_needing_a_human()] == ["old", "new"]


def test_neither_reporter_creates_the_database(tmp_path):
    """A report must not be the reason a state store exists -- house rule.

    `StateStore.__init__` creates its file and its schema, so the rule cannot
    live in the query: it lives in the two callers, which check for the file
    first. Asserted on both, because this is the kind of guard a later caller
    copies without.
    """
    import sys
    from types import SimpleNamespace

    from app.observability import health

    sys.path.insert(0, "scripts")
    import run_pipeline

    absent = tmp_path / "nothing.sqlite3"
    settings = SimpleNamespace(db_path=absent)

    assert health._withheld_backlog(settings) == []
    assert run_pipeline._waiting_on_a_human(settings) == []
    assert not absent.exists()


def test_the_sent_status_it_excludes_on_is_the_real_one():
    """Guards against the string drifting away from the enum."""
    assert str(SendState.SENT) == "SENT"


# -- closing a thread that no longer waits on anyone here --------------------
#
# 12 of the 15 threads on the rack's list on 2026-09-23 were already answered
# by a person in Gmail, or were never API tickets (an invoice request, an eSign
# fault, a marketing mail). None could leave, because a `skipped_*` outcome is
# not stored and so never became any thread's latest row.


def test_a_closed_thread_drops_out(store):
    _withheld(store, "t1", "refused_environment_unknown", hours=96)
    assert store.close_if_waiting("t1", "closed_answered_by_person", "Priya replied")
    assert store.withholds_needing_a_human() == []
    assert store.closed_thread_counts() == {"closed_answered_by_person": 1}


def test_closing_leaves_the_diagnosis_row_that_suppresses_reprocessing(store):
    """The refusal is what stops the next run re-diagnosing unchanged evidence."""
    _withheld(store, "t1", "withheld_ambiguous_diagnosis", hours=96)
    store.close_if_waiting("t1", "closed_out_of_scope", "invoice request")
    assert store.already_processed("t1", "d-t1").outcome == "withheld_ambiguous_diagnosis"


def test_a_partner_writing_again_reopens_a_closed_thread(store):
    """A new diagnosis is newer than the close, so the thread is owed a person again."""
    _withheld(store, "t1", "refused_environment_unknown", hours=96)
    store.close_if_waiting("t1", "closed_answered_by_person", "Priya replied")
    _backdate(store, "t1", hours=48)
    store.record("t1", "d-new", "withheld_partner_unresolved")
    with sqlite3.connect(store.path) as connection:
        connection.execute(
            "UPDATE processed_thread SET processed_at = ? WHERE diagnosis_id = 'd-new'",
            ((datetime.now(UTC) - timedelta(hours=24)).isoformat(),),
        )
        connection.commit()
    assert [r.thread_id for r in store.withholds_needing_a_human()] == ["t1"]
    assert store.closed_thread_counts() == {}


@pytest.mark.parametrize(
    "outcome", ["sent", "drafted", "withheld_already_sent", "withheld_send_in_progress"]
)
def test_a_thread_that_is_not_waiting_is_not_closed(store, outcome):
    """Closing is only ever written over a refusal or withhold, never over a reply."""
    store.record("t1", "d1", outcome, draft_id="m1")
    assert not store.close_if_waiting("t1", "closed_out_of_scope", "x")
    assert [r.outcome for r in store.history("t1")] == [outcome]


def test_closing_twice_writes_nothing_the_second_time(store):
    """Every run that skips the thread calls this; one row, not one per run."""
    _withheld(store, "t1", "refused_environment_unknown", hours=96)
    assert store.close_if_waiting("t1", "closed_answered_by_person", "Priya replied")
    assert not store.close_if_waiting("t1", "closed_answered_by_person", "Priya replied")
    assert len(store.history("t1")) == 2


def test_an_unrecorded_thread_is_not_closed(store):
    """No row means nothing was ever decided, so there is nothing to close."""
    assert not store.close_if_waiting("never", "closed_out_of_scope", "x")
    assert store.history("never") == []


def test_only_a_closing_outcome_may_be_written(store):
    _withheld(store, "t1", "refused_environment_unknown", hours=96)
    with pytest.raises(ValueError):
        store.close_if_waiting("t1", "sent", "x")


@pytest.mark.parametrize(
    "outcome",
    [
        "withheld_ambiguous_diagnosis",
        "refused_environment_unknown",
        "withheld_already_sent",
        "withheld_send_in_progress",
        "withheldxyz",
        "refusedxyz",
        "sent",
        "closed_out_of_scope",
    ],
)
def test_the_python_predicate_agrees_with_the_sql_one(store, outcome):
    """`is_waiting_outcome` and the query must never disagree about a code."""
    from app.storage.state import is_waiting_outcome

    _withheld(store, "t1", outcome)
    assert is_waiting_outcome(outcome) == bool(store.withholds_needing_a_human())


def test_the_operator_script_closes_and_reports(tmp_path, monkeypatch, capsys):
    import sys
    from types import SimpleNamespace

    sys.path.insert(0, "scripts")
    import close_thread

    db = tmp_path / "state.sqlite3"
    store = StateStore(db)
    _withheld(store, "waiting", "refused_environment_unknown", hours=96)
    store.record("answered", "d1", "sent", draft_id="m1")
    monkeypatch.setattr(
        close_thread.Settings, "load", staticmethod(lambda _: SimpleNamespace(db_path=db))
    )

    code = close_thread.main(
        ["--thread", "waiting", "--thread", "answered", "--reason", "out-of-scope",
         "--note", "invoice request, forwarded to finance"]
    )

    assert code == 1  # one thread was left alone, and the exit status says so
    out = capsys.readouterr().out
    assert "waiting  closed_out_of_scope" in out
    assert "answered  left alone: latest row is sent" in out
    assert store.history("waiting")[-1].detail == (
        "closed by an operator: invoice request, forwarded to finance"
    )


def test_the_operator_script_never_creates_the_database(tmp_path, monkeypatch):
    import sys
    from types import SimpleNamespace

    sys.path.insert(0, "scripts")
    import close_thread

    absent = tmp_path / "nothing.sqlite3"
    monkeypatch.setattr(
        close_thread.Settings, "load", staticmethod(lambda _: SimpleNamespace(db_path=absent))
    )
    with pytest.raises(SystemExit):
        close_thread.main(["--thread", "t", "--reason", "out-of-scope", "--note", "x"])
    assert not absent.exists()


def test_a_close_is_not_the_last_decision(store):
    """Closing twelve threads by hand is not the pipeline deciding anything."""
    _withheld(store, "t1", "refused_environment_unknown", hours=96)
    before = store.last_processed_at()
    store.close_if_waiting("t1", "closed_out_of_scope", "invoice request")
    assert store.last_processed_at() == before
