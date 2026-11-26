"""A partner writing again is read again (2026-10-01).

`diagnosis_id` fingerprints the *evidence*, so a partner's "any update?" or the
same cURL pasted a second time hashed to the row that had already decided the
thread, and every later run said `skipped_duplicate` for the life of the
thread. On the rack that was a DMT partner chasing two unanswered faults for
three days and a production 401 withheld on 09-24 and never looked at again.

Each test pins one half of the trade:

* a new partner message is decided afresh, and the existing gates -- not a
  second copy of the reply -- answer it;
* an unchanged thread is still a duplicate, so a re-run sends nothing;
* rows written before the column existed suppress an unchanged thread, and
  are compared by time when the partner writes again (2026-10-06: 222 of 235
  rack rows had no id, and nothing ever stamped them).
"""

from __future__ import annotations

from app.emailing.filesystem import FilesystemProvider
from app.llm.base import NullLLMProvider
from app.pipeline.orchestrator import Orchestrator
from app.storage.state import StateStore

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

Any update on this? We are still waiting.
"""


def _runner(tmp_path, profile, registry, state: StateStore) -> Orchestrator:
    return Orchestrator(
        provider=FilesystemProvider(tmp_path / "inbox", sent=tmp_path / "sent"),
        registry=registry,
        profile=profile,
        llm=NullLLMProvider(),
        send_replies=True,
        state=state,
    )


def _write(tmp_path, *chunks: str) -> None:
    inbox = tmp_path / "inbox"
    inbox.mkdir(exist_ok=True)
    (inbox / "T1.txt").write_text("\n-----\n".join(chunks), encoding="utf-8")


def _our_reply(body: str) -> str:
    return "[support]\nTo: partner@example.com\n\n" + body


def _sent(tmp_path) -> int:
    return len(list((tmp_path / "sent").glob("*.sent.txt")))


def test_a_reminder_after_our_reply_is_decided_again_not_skipped(tmp_path, profile, registry):
    state = StateStore(tmp_path / "state.sqlite3")
    _write(tmp_path, TICKET)
    first = _runner(tmp_path, profile, registry, state).process("T1")
    assert first.outcome == "sent"

    _write(tmp_path, TICKET, _our_reply(first.draft.body), REMINDER)
    again = _runner(tmp_path, profile, registry, state).process("T1")

    # Re-decided by the gate that exists for exactly this message, and nothing
    # was sent: re-diagnosing the old request answers none of "any update?".
    assert again.outcome == "withheld_no_new_evidence"
    assert _sent(tmp_path) == 1
    record = state.already_processed("T1", first.diagnosis.diagnosis_id)
    assert record.outcome == "withheld_no_new_evidence"
    assert record.last_inbound_message_id == "T1-3"


def test_the_same_thread_unchanged_is_still_a_duplicate(tmp_path, profile, registry):
    state = StateStore(tmp_path / "state.sqlite3")
    _write(tmp_path, TICKET)
    first = _runner(tmp_path, profile, registry, state).process("T1")
    _write(tmp_path, TICKET, _our_reply(first.draft.body), REMINDER)
    _runner(tmp_path, profile, registry, state).process("T1")

    third = _runner(tmp_path, profile, registry, state).process("T1")
    assert third.outcome == "skipped_duplicate"
    assert third.detail == "withheld_no_new_evidence"


def test_the_same_request_pasted_again_is_never_answered_twice(tmp_path, profile, registry):
    """The resend risk the dedup fix opens, closed by the gate that already existed."""
    state = StateStore(tmp_path / "state.sqlite3")
    _write(tmp_path, TICKET)
    first = _runner(tmp_path, profile, registry, state).process("T1")
    assert first.outcome == "sent"

    repasted = TICKET.replace("<ticket@", "<repaste@")
    _write(tmp_path, TICKET, _our_reply(first.draft.body), repasted)
    again = _runner(tmp_path, profile, registry, state).process("T1")

    assert again.outcome == "withheld_repeat_reply"
    assert _sent(tmp_path) == 1


def test_a_row_from_before_the_column_still_suppresses(tmp_path, profile, registry):
    """No flood on the first run after the deploy."""
    probe_state = StateStore(tmp_path / "probe.sqlite3")
    _write(tmp_path, TICKET)
    diagnosis_id = _runner(tmp_path, profile, registry, probe_state).process(
        "T1"
    ).diagnosis.diagnosis_id

    legacy = StateStore(tmp_path / "legacy.sqlite3")
    legacy.record("T1", diagnosis_id, "withheld_nothing_to_correct")
    assert legacy.already_processed("T1", diagnosis_id).last_inbound_message_id is None

    _write(tmp_path, TICKET, REMINDER)
    again = _runner(tmp_path, profile, registry, legacy).process("T1")
    assert again.outcome == "skipped_duplicate"


def test_a_partner_chasing_after_our_reply_is_on_the_waiting_list(
    tmp_path, profile, registry
):
    """`withholds_needing_a_human` used to drop a thread on *any* earlier send.

    Harmless while a reminder was a duplicate nobody re-decided; wrong once it
    is re-decided, because "we replied in September" hid a partner who has
    been waiting since.
    """
    state = StateStore(tmp_path / "state.sqlite3")
    _write(tmp_path, TICKET)
    first = _runner(tmp_path, profile, registry, state).process("T1")
    assert state.withholds_needing_a_human(older_than_hours=0) == []

    _write(tmp_path, TICKET, _our_reply(first.draft.body), REMINDER)
    _runner(tmp_path, profile, registry, state).process("T1")

    waiting = state.withholds_needing_a_human(older_than_hours=0)
    assert [(r.thread_id, r.outcome) for r in waiting] == [
        ("T1", "withheld_no_new_evidence")
    ]


def test_the_migration_adds_the_column_to_an_existing_store(tmp_path):
    import sqlite3

    path = tmp_path / "old.sqlite3"
    with sqlite3.connect(path) as connection:
        connection.execute(
            "CREATE TABLE processed_thread (thread_id TEXT NOT NULL, diagnosis_id TEXT NOT "
            "NULL, draft_id TEXT, outcome TEXT NOT NULL, detail TEXT, processed_at TEXT "
            "NOT NULL, PRIMARY KEY (thread_id, diagnosis_id))"
        )
        connection.execute(
            "INSERT INTO processed_thread VALUES ('T1','d1',NULL,'sent',NULL,'2026-09-01')"
        )
    store = StateStore(path)
    assert store.already_processed("T1", "d1").last_inbound_message_id is None
    store.record("T2", "d2", "sent", last_inbound_message_id="m9")
    assert store.already_processed("T2", "d2").last_inbound_message_id == "m9"


def _legacy_row(tmp_path, profile, registry, outcome="withheld_nothing_to_correct"):
    probe_state = StateStore(tmp_path / "probe.sqlite3")
    _write(tmp_path, TICKET)
    diagnosis_id = _runner(tmp_path, profile, registry, probe_state).process(
        "T1"
    ).diagnosis.diagnosis_id
    legacy = StateStore(tmp_path / "legacy.sqlite3")
    legacy.record("T1", diagnosis_id, outcome)
    return legacy, diagnosis_id


def test_a_row_from_before_the_column_reopens_when_the_partner_writes_later(
    tmp_path, profile, registry
):
    legacy, _ = _legacy_row(tmp_path, profile, registry)
    later = REMINDER.replace("Message-ID:", "Date: Mon, 1 Jan 2099 10:00:00 +0530\nMessage-ID:")
    _write(tmp_path, TICKET, later)
    again = _runner(tmp_path, profile, registry, legacy).process("T1")
    assert again.outcome != "skipped_duplicate"


def test_a_row_from_before_the_column_ignores_a_message_written_before_it(
    tmp_path, profile, registry
):
    legacy, _ = _legacy_row(tmp_path, profile, registry)
    earlier = REMINDER.replace("Message-ID:", "Date: Mon, 1 Jan 2001 10:00:00 +0530\nMessage-ID:")
    _write(tmp_path, TICKET, earlier)
    again = _runner(tmp_path, profile, registry, legacy).process("T1")
    assert again.outcome == "skipped_duplicate"


def test_a_lookup_outage_is_decided_again_on_the_next_run(tmp_path, profile, registry):
    """The diagnosis id does not change when the partner database comes back."""
    legacy, _ = _legacy_row(
        tmp_path, profile, registry, outcome="withheld_credential_lookup_unavailable"
    )
    _write(tmp_path, TICKET)
    again = _runner(tmp_path, profile, registry, legacy).process("T1")
    assert again.outcome != "skipped_duplicate"


def test_a_lookup_outage_older_than_a_week_is_left_for_a_person(tmp_path, profile, registry):
    import sqlite3

    legacy, _ = _legacy_row(
        tmp_path, profile, registry, outcome="withheld_credential_lookup_unavailable"
    )
    with sqlite3.connect(tmp_path / "legacy.sqlite3") as connection:
        connection.execute(
            "UPDATE processed_thread SET processed_at = '2020-01-01T00:00:00+00:00'"
        )
    _write(tmp_path, TICKET)
    again = _runner(tmp_path, profile, registry, legacy).process("T1")
    assert again.outcome == "skipped_duplicate"
