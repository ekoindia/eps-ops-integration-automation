"""The bot's own holding reply is not "a person answered".

Found on the rack 2026-10-11: the holding reply ("we have received your email
... we will get back to you") addresses the partner exactly as a person's reply
does, and `StateStore.our_sent_message_ids` -- the list the already-answered gate
subtracts -- carried replies, asks and documentation answers but not holding
replies. So the next hourly run read our own acknowledgement as a colleague's
answer and wrote `closed_answered_by_person`. 18 of the 30 holding replies sent
by then had closed their thread that way, usually within the hour, Zenvora
(47430001) among them: a partner waiting on a real answer dropped off the
waiting queue and every later run skipped them as a duplicate.
"""

from __future__ import annotations

from app.storage.state import SendState, StateStore


def test_a_sent_holding_reply_is_one_of_ours(tmp_path):
    store = StateStore(tmp_path / "state.sqlite3")
    assert store.claim_holding_reply("T1", message_id="partner-msg").granted
    store.record_holding("T1", SendState.SENT, message_id="holding-msg")
    assert "holding-msg" in store.our_sent_message_ids("T1")


def test_another_thread_s_holding_reply_is_not(tmp_path):
    store = StateStore(tmp_path / "state.sqlite3")
    assert store.claim_holding_reply("T1", message_id="partner-msg").granted
    store.record_holding("T1", SendState.SENT, message_id="holding-msg")
    assert "holding-msg" not in store.our_sent_message_ids("T2")


def test_a_holding_reply_that_never_went_names_no_message(tmp_path):
    """A claim with no provider id is not a mail, and '' must never match one."""
    store = StateStore(tmp_path / "state.sqlite3")
    assert store.claim_holding_reply("T1", message_id="partner-msg").granted
    assert store.our_sent_message_ids("T1") == set()
