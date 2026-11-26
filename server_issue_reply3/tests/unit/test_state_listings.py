"""The store-level reads behind the operator API's aggregates."""

from __future__ import annotations

import pytest

from app.api import outcomes
from app.storage.state import StateStore, idempotency_key


@pytest.fixture
def store(tmp_path) -> StateStore:
    return StateStore(tmp_path / "app.sqlite3")


# -- the LIKE wildcard --------------------------------------------------------
def test_a_prefix_filter_does_not_match_a_single_character_wildcard(store):
    """`_` is a single-character wildcard in SQL, so `refused_%` also matches
    `refusedxyz` unescaped.

    Harmless only for as long as no such code exists -- and a predicate that
    happens to be right today is how this quietly widens later. The sibling of
    the same guard on `withholds_needing_a_human`.
    """
    store.record("t1", "d1", "refused_our_end", detail="")
    store.record("t2", "d2", "refusedxyz", detail="")
    store.record("t3", "d3", "withheldxyz", detail="")

    rows, total = store.list_processed(outcome_prefix="refused_")
    assert [r.outcome for r in rows] == ["refused_our_end"]
    assert total == 1


# -- the complement -----------------------------------------------------------
def test_the_other_filter_returns_nothing_when_every_code_is_recognised(store):
    for index, code in enumerate(["sent", "failed", "drafted", "refused_our_end"]):
        store.record(f"t{index}", f"d{index}", code, detail="")

    selector = outcomes.filter_for("other")
    _, total = store.list_processed(
        outcome_not_prefixes=selector.not_prefixes, outcome_not_in=selector.not_in
    )
    assert total == 0


def test_the_other_filter_finds_exactly_the_unrecognised_code(store):
    store.record("t1", "d1", "refused_our_end", detail="")
    store.record("t2", "d2", "some_legacy_thing_we_never_heard_of", detail="")

    selector = outcomes.filter_for("other")
    rows, total = store.list_processed(
        outcome_not_prefixes=selector.not_prefixes, outcome_not_in=selector.not_in
    )
    assert total == 1
    assert rows[0].outcome == "some_legacy_thing_we_never_heard_of"


def test_the_complement_is_the_exact_inverse_of_the_named_families(store):
    """Over one row per family, `other` and the named families partition the table."""
    codes = ["sent", "failed", "drafted", "refused_our_end", "withheld_fact_guard",
             "skipped_duplicate", "send_failed", "information_requested", "mystery_code"]
    for index, code in enumerate(codes):
        store.record(f"t{index}", f"d{index}", code, detail="")

    covered = 0
    for name in outcomes.families():
        selector = outcomes.filter_for(name)
        _, total = store.list_processed(
            outcome=selector.outcome,
            outcome_prefix=selector.prefix,
            outcome_not_prefixes=selector.not_prefixes,
            outcome_not_in=selector.not_in,
        )
        covered += total
    assert covered == len(codes)


# -- thread_totals ------------------------------------------------------------
def test_a_thread_with_both_a_sent_reply_and_a_sent_ask_counts_only_as_answered(store):
    """A reply carrying findings beats an ask for details -- the partner was answered."""
    store.record("t1", "d1", "sent", draft_id="m1", detail="")
    key = idempotency_key("t1", "<a@b>", "d1")
    store.claim_send(key, thread_id="t1", diagnosis_id="d1", decision="SEND_ALLOWED")
    store.record_sent(key, "m1")
    store.claim_information_request("t1", trigger_code="no_explanation", asks="occurred_at")
    store.record_information_sent("t1", "ask-1")

    totals = store.thread_totals()
    assert (totals.seen, totals.answered, totals.asked, totals.silent) == (1, 1, 0, 0)


def test_a_crashed_run_counts_its_thread_as_silent_rather_than_answered(store):
    """`claim_send` commits before the provider call and `record` runs after it.

    A run that died between them leaves a SENT send with no decision row. Such a
    thread counts as silent, not answered -- and it is simultaneously in the
    send backlog, which is where a person will find it. Over-reporting answered
    partners is the error that goes unnoticed.
    """
    key = idempotency_key("ghost", "<a@b>", "d1")
    store.claim_send(key, thread_id="ghost", diagnosis_id="d1", decision="SEND_ALLOWED")
    store.record_sent(key, "m1")

    totals = store.thread_totals()
    assert totals.seen == 0
    assert totals.answered == 0


def test_the_buckets_never_exceed_the_threads_seen(store):
    store.record("t1", "d1", "sent", draft_id="m1", detail="")
    store.record("t1", "d2", "skipped_duplicate", detail="")  # same thread, second row
    store.record("t2", "d3", "refused_our_end", detail="")

    totals = store.thread_totals()
    assert totals.seen == 2
    assert totals.answered + totals.asked + totals.closed + totals.silent == totals.seen
    assert all(
        count >= 0
        for count in (totals.answered, totals.asked, totals.closed, totals.silent)
    )


def test_a_closed_thread_is_neither_answered_nor_silent(store):
    """An invoice request or a thread a person answered is not a partner we failed.

    12 of the 22 "not answered" on the rack on 2026-09-23 were these, and the
    dashboard's "57% answered" counted every one of them against the service.
    """
    store.record("t1", "d1", "refused_environment_unknown", detail="")
    store.close_if_waiting("t1", "closed_out_of_scope", "invoice request")
    store.record("t2", "d2", "refused_environment_unknown", detail="")

    totals = store.thread_totals()
    assert (totals.seen, totals.answered, totals.asked, totals.closed, totals.silent) == (
        2, 0, 0, 1, 1,
    )


def test_a_closed_thread_the_partner_reopened_is_silent_again(store):
    """Only the latest row closes a thread; a newer diagnosis reopens it."""
    import sqlite3

    store.record("t1", "d1", "refused_environment_unknown", detail="")
    store.close_if_waiting("t1", "closed_answered_by_person", "Priya replied")
    with sqlite3.connect(store.path) as connection:
        connection.execute(
            "UPDATE processed_thread SET processed_at = '2000-01-01T00:00:00+00:00' "
            "WHERE diagnosis_id = 'closed_answered_by_person'"
        )
        connection.commit()
    store.record("t1", "d2", "withheld_partner_unresolved", detail="")

    totals = store.thread_totals()
    assert (totals.closed, totals.silent) == (0, 1)
