"""The intake ledger: what have we seen, and what became of it.

Every test here pins a case that used to leave no trace at all.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from eko_provision.errors import ProvisionError
from eko_provision.intake import NEEDS_HUMAN, IntakeLedger, Outcome
from eko_provision.redact import REDACTOR


def test_an_unparsed_mail_is_recorded_even_with_no_csp_code(ledger: IntakeLedger) -> None:
    """The whole point.  This is the row that did not exist before.

    ``processed_messages.csp_code`` is NOT NULL and ``parse_approval`` returns before
    ``store.begin()``, so a mail whose code could not be read wrote nothing anywhere.
    """
    row = ledger.record(
        "gmail-msg-lost",
        outcome=Outcome.UNPARSED,
        subject="Re: New API Partner ORBIT FOUNDATION (21520001) Verifications",
        reason="no_csp_code",
    )

    assert row.csp_code is None
    assert row.outcome is Outcome.UNPARSED
    assert row.needs_human is True
    assert ledger.get("gmail-msg-lost") is not None


def test_the_ledger_is_a_separate_file_from_the_state_store(tmp_path: Path) -> None:
    """The owner's instruction on 2026-08-08: ``provisioning.sqlite3`` gains no tables.

    Also the design argument -- ``requests`` is keyed on CSP code and that key IS INV-2, so a mail
    with no readable code cannot be recorded there without inventing one.
    """
    from eko_provision.state import StateStore

    state_path = tmp_path / "provisioning.sqlite3"
    intake_path = tmp_path / "intake.sqlite3"
    StateStore(state_path)
    IntakeLedger(intake_path).record("m1", outcome=Outcome.UNPARSED)

    assert state_path != intake_path
    with sqlite3.connect(state_path) as conn:
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert "intake" not in tables, "the provisioning store must not gain the ledger's table"


def test_reseeing_a_mail_keeps_the_first_sighting(ledger: IntakeLedger) -> None:
    """A mail is re-listed on every run for as long as it sits in GMAIL_SEARCH_WINDOW.

    ``first_seen_at`` answers "how long has this been stuck?" and would be useless if each run
    reset it.  ``last_seen_at`` is what moves.
    """
    first = ledger.record("m1", outcome=Outcome.UNPARSED, reason="no_csp_code")
    again = ledger.record("m1", outcome=Outcome.UNPARSED, reason="no_csp_code")

    assert again.first_seen_at == first.first_seen_at
    assert again.last_seen_at >= first.last_seen_at
    assert len(ledger.list_rows()) == 1, "upsert, not a second row"


def test_a_mail_that_starts_unparsed_and_later_parses_is_updated(ledger: IntakeLedger) -> None:
    """A parser fix must clear the backlog by itself, with no manual step.

    This is why ``unprocessed()`` keeps filtering on ``processed_messages`` and not on the ledger:
    an unparsed row has to stay a live candidate.
    """
    ledger.record("m1", outcome=Outcome.UNPARSED, reason="no_csp_code")
    fixed = ledger.record("m1", outcome=Outcome.PARSED, csp_code="41750001")

    assert fixed.outcome is Outcome.PARSED
    assert fixed.csp_code == "41750001"
    assert fixed.needs_human is False
    assert ledger.unresolved() == []


def test_ordinary_noise_does_not_ask_for_a_human(ledger: IntakeLedger) -> None:
    """Most mail from the approval sender is not an approval.

    Treating those as a problem would bury the one signal that matters -- a health check that is
    red every week stops being read.
    """
    ledger.record("m1", outcome=Outcome.IGNORED, reason="structure_mismatch")
    ledger.record("m2", outcome=Outcome.PARSED, csp_code="41750001")

    assert ledger.unresolved() == []
    assert ledger.unresolved_count() == 0


def test_a_parse_time_quarantine_needs_a_human(ledger: IntakeLedger) -> None:
    """Audit A4: a quarantine raised at parse time has no trustworthy CSP code, so the state store
    has no row for it.  The ledger is the only place it appears."""
    ledger.record("m1", outcome=Outcome.QUARANTINED, reason="subject says C7728001, body 37728001")

    assert ledger.unresolved_count() == 1
    assert Outcome.QUARANTINED in NEEDS_HUMAN


def test_resolving_stops_the_alert_without_rewriting_history(ledger: IntakeLedger) -> None:
    """The outcome stays UNPARSED on purpose.

    The mail really was unreadable.  Flipping it to ``parsed`` because a human dealt with it would
    erase the evidence of the parser gap that caused it.
    """
    ledger.record("m1", outcome=Outcome.UNPARSED, reason="no_csp_code")
    resolved = ledger.resolve("m1", note="sent by hand")

    assert resolved.outcome is Outcome.UNPARSED
    assert resolved.resolved_at is not None
    assert resolved.needs_human is False
    assert "sent by hand" in (resolved.reason or "")
    assert ledger.unresolved_count() == 0


def test_reseeing_a_resolved_mail_does_not_reopen_it(ledger: IntakeLedger) -> None:
    """It stays in the poll window for days after a human deals with it."""
    ledger.record("m1", outcome=Outcome.UNPARSED, reason="no_csp_code")
    ledger.resolve("m1")
    ledger.record("m1", outcome=Outcome.UNPARSED, reason="no_csp_code")

    assert ledger.unresolved_count() == 0


def test_resolving_an_unknown_message_is_an_error(ledger: IntakeLedger) -> None:
    with pytest.raises(ProvisionError, match="no intake row"):
        ledger.resolve("never-seen")


def test_the_work_queue_is_oldest_first(ledger: IntakeLedger) -> None:
    """Unlike every other listing here.  The mail nearest to falling out of the poll window is the
    urgent one, and it is the oldest."""
    ledger.record("old", outcome=Outcome.UNPARSED)
    ledger.record("new", outcome=Outcome.UNPARSED)

    assert [r.gmail_message_id for r in ledger.unresolved()] == ["old", "new"]


def test_the_queue_is_not_ordered_by_the_mails_own_date_header(ledger: IntakeLedger) -> None:
    """``Date:`` is RFC 2822, so it sorts alphabetically: "Fri, 8 Aug" lands before "Mon, 2 Feb".

    Ordering the work queue by it would put the mail in least danger of ageing out at the top,
    which is the opposite of what this queue is for.
    """
    ledger.record("seen-first", outcome=Outcome.UNPARSED, internal_date="Sat, 8 Aug 2026 10:00 +0530")
    ledger.record("seen-second", outcome=Outcome.UNPARSED, internal_date="Mon, 2 Feb 2026 10:00 +0530")

    assert [r.gmail_message_id for r in ledger.unresolved()] == ["seen-first", "seen-second"]


def test_a_secret_in_a_reason_is_scrubbed(ledger: IntakeLedger) -> None:
    """INV-3.  Reasons are built from exception text, which quotes mail content back.

    The ledger must go through ``REDACTOR`` for the same reason ``state.fail()`` does: it is a file
    that gets read, pasted into tickets, and copied off the rack.
    """
    REDACTOR.register("abc123def456ghi7")
    try:
        row = ledger.record("m1", outcome=Outcome.UNPARSED, reason="key was abc123def456ghi7")
    finally:
        REDACTOR.reset()

    assert "abc123def456ghi7" not in (row.reason or "")


def test_counts_include_zeroes(ledger: IntakeLedger) -> None:
    """``/health`` and ``status`` render every outcome; a missing key would be a KeyError at the
    exact moment somebody is trying to find out what is wrong."""
    ledger.record("m1", outcome=Outcome.PARSED, csp_code="41750001")

    counts = ledger.counts()
    assert set(counts) == {o.value for o in Outcome}
    assert counts["parsed"] == 1
    assert counts["unparsed"] == 0


def test_an_unknown_outcome_is_rejected_by_the_schema(ledger: IntakeLedger) -> None:
    """The CHECK constraint, not just the enum: a hand-edited file must not be able to hide a row
    from ``unresolved()`` by inventing an outcome name."""
    with sqlite3.connect(ledger.path) as conn, pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "INSERT INTO intake (gmail_message_id, first_seen_at, last_seen_at, outcome) "
            "VALUES ('m9', 'now', 'now', 'invented')"
        )
