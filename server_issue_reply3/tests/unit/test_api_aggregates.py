"""The read-only aggregates the dashboard reports from.

Three questions an operator asks -- how many replies went out, how many did
not, and how many need a person -- and the third one was only half-answerable
before these landed: `send_backlog` counts stuck *sends*, and missed every
thread that was correctly withheld and is silently waiting.
"""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.api.factory import create_app
from app.config.settings import Settings
from app.storage.state import StateStore, idempotency_key
from tests.unit.test_api import ROOT, env_mapping


@pytest.fixture
def settings(tmp_path) -> Settings:
    return Settings.from_mapping(env_mapping(tmp_path))


def _backdate(store: StateStore, thread_id: str, *, hours: int) -> None:
    """Age a processed row, since `record` always stamps it now."""
    when = (datetime.now(UTC) - timedelta(hours=hours)).isoformat()
    with sqlite3.connect(store.path) as connection:
        connection.execute(
            "UPDATE processed_thread SET processed_at = ? WHERE thread_id = ?",
            (when, thread_id),
        )
        connection.commit()


@pytest.fixture
def wide(settings) -> Settings:
    """A store holding one of every shape the aggregates have to separate.

    Deliberately a second fixture rather than a widening of `populated`:
    `test_threads_are_listed_newest_first_with_a_total` asserts exact totals
    against that one, and a fixture that grows breaks tests that were right.
    """
    store = StateStore(settings.db_path)

    # answered: a decision plus a SENT send.
    store.record("t-answered", "d1", "sent", draft_id="msg-1", detail="")
    key = idempotency_key("t-answered", "<a@b>", "d1")
    store.claim_send(key, thread_id="t-answered", diagnosis_id="d1", decision="SEND_ALLOWED")
    store.record_sent(key, "msg-1")

    # asked: a mail went out carrying no answer.
    store.record("t-asked", "d2", "information_requested", detail="asked for one failing call")
    store.claim_information_request(
        "t-asked", trigger_code="multiple_candidate_values", asks="single_failing_call"
    )
    store.record_information_sent("t-asked", "ask-1")

    # silent, and waiting on a person: withheld long ago, nothing since.
    store.record("t-waiting", "d3", "withheld_ambiguous_diagnosis", detail="two values")
    _backdate(store, "t-waiting", hours=24)

    # silent, too recent to chase.
    store.record("t-fresh", "d4", "refused_our_end", detail="ours")

    # the double-count case: an AMBIGUOUS send AND a withheld latest outcome.
    stuck = idempotency_key("t-both", "<c@d>", "d5")
    store.claim_send(stuck, thread_id="t-both", diagnosis_id="d5")
    store.record_send_ambiguous(stuck, "neither confirmed nor denied")
    store.record("t-both", "d5", "withheld_prior_send_ambiguous", detail="prior send ambiguous")
    _backdate(store, "t-both", hours=24)

    # the historical bucket, which had no family a filter could name.
    store.record("t-drafted", "d6", "drafted", detail="")
    return settings


def _stats(settings: Settings) -> dict:
    return TestClient(create_app(settings, cwd=ROOT)).get("/api/v1/stats").json()


# -- the three answers --------------------------------------------------------
def test_an_information_request_is_not_counted_as_a_reply(wide):
    """An ask is outbound mail that carries no answer.

    Folding it into `answered` would report a partner as answered who is still
    waiting for us to say anything about their problem.
    """
    body = _stats(wide)
    assert body["threads_asked"] == 1
    assert body["threads_answered"] == 1  # t-answered only, never t-asked
    assert body["sent"] == 1
    assert body["information_sent"] == 1


def test_the_thread_buckets_partition_the_threads_seen(wide):
    body = _stats(wide)
    assert (
        body["threads_answered"]
        + body["threads_asked"]
        + body["threads_closed"]
        + body["threads_not_answered"]
        == body["threads_seen"]
    )


def test_threads_seen_counts_threads_and_threads_processed_counts_rows(wide):
    """The two grains, and the reason both are served.

    `threads_processed` is decision rows -- one per thread x diagnosis -- and on
    the live box it is 109 against 60 threads. A screen reporting "2 of 109
    answered" is mixing them.
    """
    store = StateStore(wide.db_path)
    store.record("t-answered", "d1-again", "sent", draft_id="msg-1", detail="")
    body = _stats(wide)
    assert body["threads_processed"] == 7
    assert body["threads_seen"] == 6


def test_a_thread_in_both_backlogs_is_counted_once(wide):
    """`send_backlog` and `waiting_on_a_human` overlap, and adding them over-counts.

    t-both has an AMBIGUOUS send *and* a `withheld_prior_send_ambiguous` latest
    outcome, so it is selected by both queries. One partner, one person needed.
    """
    body = _stats(wide)
    assert body["send_backlog"] == 1
    assert body["waiting_on_a_human"] == 2  # t-waiting and t-both
    assert body["needs_a_human_threads"] == 2  # not 3


def test_the_family_rollup_sums_to_the_outcome_counts(wide):
    body = _stats(wide)
    assert sum(body["families"].values()) == sum(body["outcomes"].values())
    assert sum(body["families"].values()) == body["threads_processed"]


def test_drafted_and_the_ask_codes_have_families_of_their_own(wide):
    """Five real codes used to fall into `other`, which no filter can name."""
    body = _stats(wide)
    assert body["families"]["drafted"] == 1
    assert body["families"]["information"] == 1
    assert "other" not in body["families"]


# -- the waiting route --------------------------------------------------------
def test_the_waiting_list_is_not_swallowed_by_the_thread_route(wide):
    """`/threads/waiting` must not resolve to `get_thread("waiting")`.

    Declaration order is the only thing preventing it, and the wrong answer is a
    200 carrying an empty ThreadDetail -- silently wrong, not an error.
    """
    body = TestClient(create_app(wide, cwd=ROOT)).get("/api/v1/threads/waiting").json()
    assert isinstance(body, list)
    assert {row["thread_id"] for row in body} == {"t-waiting", "t-both"}


def test_the_waiting_window_can_be_widened(wide):
    client = TestClient(create_app(wide, cwd=ROOT))
    default = client.get("/api/v1/threads/waiting").json()
    everything = client.get("/api/v1/threads/waiting", params={"older_than_hours": 0}).json()
    # t-fresh was refused minutes ago: chased at 0 hours, left alone at the default.
    assert "t-fresh" not in {row["thread_id"] for row in default}
    assert "t-fresh" in {row["thread_id"] for row in everything}


def test_a_waiting_row_carries_the_same_keys_as_any_thread_row(wide):
    """The field-set guard applies to the new route too -- same model, same pin."""
    body = TestClient(create_app(wide, cwd=ROOT)).get("/api/v1/threads/waiting").json()
    assert set(body[0]) == {
        "thread_id",
        "diagnosis_id",
        "outcome",
        "meaning",
        "family",
        "detail",
        "sent_message_id",
        "processed_at",
        # A version string -- two content hashes joined by a `+`. It names the
        # documentation a verdict was reached against and can hold no mail, no
        # credential and no address. Added to the pin deliberately rather than
        # the pin being loosened: the guard is the exhaustive set, so a field
        # that could carry a reply body still fails here.
        "knowledge_version",
        # Owner request 2026-09-30: so a person can find the thread.
        "subject",
        "partner_email",
    }


# -- the family filter --------------------------------------------------------
def test_family_other_does_not_silently_return_everything(wide):
    """The regression. `other` is a complement now, not a prefix that matches nothing.

    It used to fall through every branch and leave the query unfiltered, so the
    page came back carrying the full total wearing a filtered page's clothes.
    """
    client = TestClient(create_app(wide, cwd=ROOT))
    unfiltered = client.get("/api/v1/threads").json()
    other = client.get("/api/v1/threads", params={"family": "other"}).json()
    assert other["total"] < unfiltered["total"]
    assert other["total"] == len(other["items"])
    # Every code in the fixture is one the vocabulary names, so nothing is `other`.
    assert other["total"] == 0


def test_an_unknown_family_is_refused_rather_than_ignored(wide):
    response = TestClient(create_app(wide, cwd=ROOT)).get(
        "/api/v1/threads", params={"family": "nonsense"}
    )
    assert response.status_code == 422
    body = response.json()
    assert body["code"] == "validation_error"
    assert "refused" in body["detail"] or "unknown family" in body["detail"]


def test_outcome_and_family_together_are_refused(wide):
    response = TestClient(create_app(wide, cwd=ROOT)).get(
        "/api/v1/threads", params={"outcome": "sent", "family": "refused"}
    )
    assert response.status_code == 422


def test_every_family_meta_offers_is_one_the_filter_accepts(wide):
    """A dropdown built from /meta must not offer a value the filter then refuses."""
    client = TestClient(create_app(wide, cwd=ROOT))
    for name in client.get("/api/v1/meta").json()["families"]:
        assert client.get("/api/v1/threads", params={"family": name}).status_code == 200


# -- the ask on a thread ------------------------------------------------------
def test_a_thread_detail_carries_its_ask(wide):
    body = TestClient(create_app(wide, cwd=ROOT)).get("/api/v1/threads/t-asked").json()
    assert body["information"]["trigger_code"] == "multiple_candidate_values"
    # Split server-side so no client parses a comma-separated string.
    assert body["information"]["asks"] == ["single_failing_call"]
    assert body["information"]["status"] == "SENT"


def test_an_information_row_carries_no_field_that_could_hold_the_ask_text(wide):
    """Same rule as ThreadOut: the mail is in Gmail, not here."""
    body = TestClient(create_app(wide, cwd=ROOT)).get("/api/v1/threads/t-asked").json()
    assert set(body["information"]) == {
        "thread_id",
        "trigger_code",
        "asks",
        "status",
        "provider_message_id",
        "detail",
        "created_at",
        "updated_at",
    }


# -- the empty box ------------------------------------------------------------
def test_an_untouched_box_zeroes_every_aggregate_and_creates_nothing(settings):
    """A fresh install renders "nothing yet", and the read does not create the store."""
    client = TestClient(create_app(settings, cwd=ROOT))
    body = client.get("/api/v1/stats").json()
    for field in (
        "threads_processed",
        "threads_seen",
        "threads_answered",
        "threads_asked",
        "threads_not_answered",
        "waiting_on_a_human",
        "needs_a_human_threads",
        "information_sent",
        "send_backlog",
        "sent",
    ):
        assert body[field] == 0, field
    for field in ("outcomes", "families", "sends", "information_requests"):
        assert body[field] == {}, field
    assert client.get("/api/v1/threads/waiting").json() == []
    assert not Path(settings.db_path).exists()


def test_a_closed_thread_leaves_waiting_and_is_counted_on_its_own(wide):
    """Closing moves a thread out of "waiting" and into its own number.

    Not into `threads_answered`: a person replying in Gmail, or an invoice
    request, is not a reply this service sent, and the partition still holds.
    """
    before = _stats(wide)
    StateStore(wide.db_path).close_if_waiting(
        "t-waiting", "closed_answered_by_person", "a person replied"
    )
    after = _stats(wide)
    assert after["waiting_on_a_human"] == before["waiting_on_a_human"] - 1
    assert after["closed_threads"] == {"closed_answered_by_person": 1}
    assert after["threads_answered"] == before["threads_answered"]
    assert after["families"].get("closed") == 1
    assert after["threads_closed"] == 1
    assert after["threads_not_answered"] == before["threads_not_answered"] - 1


def test_an_empty_store_reports_no_closed_threads(settings):
    assert _stats(settings)["closed_threads"] == {}


# -- the Today / Last 7 days / Month to date table ---------------------------


def test_period_starts_are_ist_midnights():
    """00:30 IST on 3 Oct is still 2 Oct in UTC -- the day turns at the office's midnight."""
    from app.api.routers.meta import period_starts

    starts = period_starts(datetime(2026, 10, 2, 19, 0, tzinfo=UTC))
    assert starts["today"] == "2026-10-02T18:30:00+00:00"
    assert starts["last_7_days"] == "2026-09-26T18:30:00+00:00"
    assert starts["month_to_date"] == "2026-09-30T18:30:00+00:00"


def test_periods_count_todays_work(wide):
    body = TestClient(create_app(wide)).get("/api/v1/stats").json()
    today = body["periods"]["today"]
    # t-waiting and t-both were backdated 24h; today may or may not still hold
    # them depending on the hour, so the floor is the four stamped now.
    assert today["threads_handled"] >= 4
    assert today["replies_sent"] == 1
    assert today["asks_sent"] == 1
    month = body["periods"]["month_to_date"]
    assert month["threads_handled"] >= today["threads_handled"]


def test_periods_drop_old_work(wide):
    old = (datetime.now(UTC) - timedelta(days=40)).isoformat()
    with sqlite3.connect(wide.db_path) as connection:
        connection.execute("UPDATE processed_thread SET processed_at = ?", (old,))
        connection.execute("UPDATE send_attempt SET updated_at = ?", (old,))
        connection.execute("UPDATE information_request SET updated_at = ?", (old,))
        connection.commit()
    body = TestClient(create_app(wide)).get("/api/v1/stats").json()
    for name in ("today", "last_7_days", "month_to_date"):
        period = body["periods"][name]
        assert (period["threads_handled"], period["replies_sent"], period["asks_sent"]) == (0, 0, 0)


def test_periods_are_zero_on_a_box_that_has_never_run(settings):
    body = TestClient(create_app(settings)).get("/api/v1/stats").json()
    assert body["periods"]["today"]["threads_handled"] == 0
    assert body["periods"]["today"]["replies_sent"] == 0
