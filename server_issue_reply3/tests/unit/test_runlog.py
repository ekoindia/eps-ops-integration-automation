"""The operator log: it must answer "why was this skipped?" without a codebook.

The failure this file guards against is not a crash -- it is a log that is
technically written and practically unread, which is what a bare outcome code
per line produces.
"""

from __future__ import annotations

from dataclasses import dataclass

import pytest

from app.observability.runlog import MEANINGS, RunLog, meaning


@dataclass
class FakeOutcome:
    thread_id: str = "1a05bd6000057247"
    outcome: str = "sent"
    detail: str = ""
    subject: str = "Production APIs not working"
    environment: str = "PRODUCTION"
    partner: str = "48820001 (FinchBytes)"
    draft_id: str | None = None
    degradations: tuple[str, ...] = ()
    diagnosis: object | None = None
    send_decision: str = ""
    send_reason: str = ""
    idempotency_key: str = ""
    source_message_id: str = ""


def written(tmp_path, outcomes, **header):
    log = RunLog.open(tmp_path / "runs.log", run_id="abc123")
    log.header(**header)
    for outcome in outcomes:
        log.thread(outcome, total=len(outcomes), elapsed=0.5)
    log.footer(list(outcomes), exit_code=0)
    log.flush()
    return (tmp_path / "runs.log").read_text(encoding="utf-8")


class TestReadability:
    def test_every_outcome_the_pipeline_emits_has_a_plain_english_meaning(self):
        """The codebook problem, asserted. A code the pipeline can produce but
        this file cannot explain is a line an operator has to go and look up."""
        from pathlib import Path

        source = Path("app/pipeline/orchestrator.py").read_text(encoding="utf-8")
        emitted = {
            "sent",
            "failed",
            "send_failed",
            "send_result_unknown",
            "withheld_not_armed",
            "withheld_no_idempotency_store",
            "skipped_already_answered",
            "skipped_not_actionable",
            "skipped_duplicate",
            "skipped_no_request_evidence",
        }
        for code in emitted:
            assert f'"{code}"' in source, f"{code} is no longer emitted; update this test"
            assert code in MEANINGS, f"{code} has no plain-English meaning"

    def test_every_send_decision_has_an_outcome_with_a_meaning(self):
        """**Derived, never listed.** A new `SendDecision` member must not be
        able to reach `runs.log` as a code nobody can read.

        This is the same lesson the refusal-code test below records: a
        hand-written list is what let `refused_production` ship unexplained for
        months. Here the list comes from the enum, so adding a block reason
        fails this test until it has a sentence.
        """
        from app.drafting.drafter import Draft
        from app.pipeline.orchestrator import _blocked_outcome
        from app.pipeline.sendgate import SendAuthorisation, SendDecision

        # `SEND_BLOCKED_REFUSED` maps onto the drafter's own `refused_*` codes,
        # which `test_the_refusal_codes_are_explained` covers from the drafter.
        for decision in SendDecision:
            if decision in (
                SendDecision.SEND_ALLOWED, SendDecision.SEND_BLOCKED_REFUSED
            ):
                continue
            outcome = _blocked_outcome(SendAuthorisation(decision), Draft("", "", None))
            assert outcome in MEANINGS, (
                f"{decision} produces {outcome!r}, which has no plain-English meaning"
            )

    def test_every_unclaimed_send_state_has_an_outcome_with_a_meaning(self):
        """Same, for the idempotency states a claim can be refused with."""
        from app.pipeline.orchestrator import _CLAIM_OUTCOMES

        for state, outcome in _CLAIM_OUTCOMES.items():
            assert outcome in MEANINGS, (
                f"a claim blocked by {state} produces {outcome!r} with no meaning"
            )

    def test_the_refusal_codes_are_explained(self):
        """These are built as `refused_{code}` at runtime, so they cannot be
        found by scanning the orchestrator for a literal.

        Read out of the drafter rather than listed here. A hand-written list is
        what let `refused_production` ship unexplained: the code existed, the
        refusal path was live, and this test asserted only the three names
        somebody had remembered to type.
        """
        import re
        from pathlib import Path

        source = Path("app/drafting/drafter.py").read_text(encoding="utf-8")
        codes = set(re.findall(r'refusal_code="([a-z_]+)"', source))
        assert codes, "no refusal_code literals found; has the drafter moved?"
        for code in sorted(codes):
            assert f"refused_{code}" in MEANINGS, (
                f"refused_{code} is emitted by the drafter but has no plain-English meaning"
            )

    def test_an_unknown_outcome_says_so_rather_than_pretending(self):
        assert "no description recorded" in meaning("refused_something_new")

    def test_a_skipped_thread_states_the_reason_in_words(self, tmp_path):
        text = written(
            tmp_path,
            [FakeOutcome(outcome="skipped_not_actionable", detail="no request details")],
        )
        assert "SKIPPED NOT_ACTIONABLE" in text
        assert "not an integration ticket" in text
        assert "no request details" in text

    def test_the_subject_is_present_so_a_line_is_identifiable(self, tmp_path):
        text = written(tmp_path, [FakeOutcome()])
        assert "Production APIs not working" in text


class TestSummary:
    def test_counts_are_grouped_and_explained(self, tmp_path):
        outcomes = [
            FakeOutcome(outcome="drafted"),
            FakeOutcome(outcome="skipped_already_answered"),
            FakeOutcome(outcome="skipped_already_answered"),
        ]
        text = written(tmp_path, outcomes)
        assert "3 thread(s)" in text
        assert "skipped_already_answered    2" in text.replace("  ", "  ")

    def test_degradations_are_collapsed_with_a_count(self, tmp_path):
        note = "image is 22x22, too small to be a screenshot"
        outcomes = [FakeOutcome(degradations=(note,)) for _ in range(3)]
        text = written(tmp_path, outcomes)
        assert "(x3)" in text

    def test_an_aborted_run_still_leaves_a_record(self, tmp_path):
        """Silence is the failure mode: a run that writes nothing looks exactly
        like a quiet mailbox, and that is how a wedged cron goes unnoticed."""
        log = RunLog.open(tmp_path / "runs.log", run_id="abc123")
        log.header(provider="gmail")
        log.aborted("another run holds the lock", exit_code=0)
        log.flush()
        text = (tmp_path / "runs.log").read_text(encoding="utf-8")
        assert "ABORTED" in text
        assert "another run holds the lock" in text


class TestSafety:
    def test_a_registered_secret_never_reaches_the_file(self, tmp_path):
        from app.config.masking import MASK, clear_registry, register_secret

        clear_registry()
        register_secret("supersecretvalue123")
        try:
            text = written(
                tmp_path,
                [FakeOutcome(subject="key is supersecretvalue123")],
                provider="supersecretvalue123",
            )
            assert "supersecretvalue123" not in text
            assert MASK in text
        finally:
            clear_registry()

    def test_an_unwritable_path_does_not_raise(self, tmp_path):
        """A logging failure must never fail a run. The drafts are the work."""
        blocked = tmp_path / "file"
        blocked.write_text("not a directory")
        log = RunLog.open(blocked / "runs.log", run_id="abc123")
        log.header(provider="gmail")
        log.flush()  # must not raise

    def test_the_file_rotates_instead_of_growing_forever(self, tmp_path, monkeypatch):
        """Unrotated, this is a disk-full incident with a date on it."""
        monkeypatch.setattr("app.observability.runlog.MAX_BYTES", 200)
        path = tmp_path / "runs.log"
        for _ in range(6):
            log = RunLog.open(path, run_id="abc123")
            log.header(provider="gmail" * 20)
            log.flush()
        assert path.exists()
        assert (tmp_path / "runs.log.1").exists()
        assert path.stat().st_size < 4000

    def test_rotation_keeps_at_most_the_configured_backups(self, tmp_path, monkeypatch):
        monkeypatch.setattr("app.observability.runlog.MAX_BYTES", 100)
        monkeypatch.setattr("app.observability.runlog.BACKUP_COUNT", 2)
        path = tmp_path / "runs.log"
        for _ in range(8):
            log = RunLog.open(path, run_id="abc123")
            log.header(provider="x" * 200)
            log.flush()
        assert not (tmp_path / "runs.log.3").exists()


class TestContiguity:
    def test_one_run_is_written_as_a_single_block(self, tmp_path):
        """Buffered, not streamed: two overlapping runs must not interleave
        line by line, which is unreadable exactly when it matters."""
        path = tmp_path / "runs.log"
        first = RunLog.open(path, run_id="aaa")
        second = RunLog.open(path, run_id="bbb")
        first.header(provider="one")
        second.header(provider="two")
        second.flush()
        first.flush()
        text = path.read_text(encoding="utf-8")
        assert text.index("id=bbb") < text.index("id=aaa")
        block = text[text.index("id=bbb") : text.index("id=aaa")]
        assert "one" not in block


@pytest.mark.parametrize("code", sorted(MEANINGS))
def test_no_meaning_is_a_restatement_of_its_code(code):
    """`refused_our_end: "refused our end"` teaches nobody anything."""
    assert meaning(code).replace(" ", "_").lower() != code
    assert len(meaning(code)) > len(code)


# -- the withheld backlog ---------------------------------------------------
@dataclass
class FakeWithheld:
    thread_id: str
    outcome: str
    processed_at: str
    diagnosis_id: str = "d1"
    draft_id: str | None = None
    detail: str | None = None


def test_a_quiet_run_says_nothing_about_the_backlog(tmp_path):
    """A healthy run must stay as short as it was.

    A summary that always prints a section is one people stop reading, and
    this section only means anything when it is unusual.
    """
    log = RunLog.open(tmp_path / "runs.log", run_id="abc123")
    log.waiting_on_a_human([])
    log.flush()
    # Nothing buffered at all, so `flush` writes no file -- which is the
    # strongest form of "says nothing" available.
    assert not (tmp_path / "runs.log").exists()


def test_the_backlog_names_the_oldest_thread_and_why(tmp_path):
    """The hourly cron does not run `--health`, so this is where it is seen.

    `1a08124d817a0f4a` waited four days across ~97 runs, every one of which
    recorded `skipped_duplicate` and printed nothing about it. The line a
    person needs is which thread has waited longest and what blocked it --
    without those it is a count, and a count is not actionable.
    """
    log = RunLog.open(tmp_path / "runs.log", run_id="abc123")
    log.waiting_on_a_human(
        [
            FakeWithheld("1a08124d817a0f4a", "withheld_ambiguous_diagnosis", "2026-09-10T05:51:49Z"),
            FakeWithheld("1a0812000000000b", "withheld_fact_guard", "2026-09-12T05:51:49Z"),
            FakeWithheld("1a0812000000000c", "withheld_ambiguous_diagnosis", "2026-09-13T05:51:49Z"),
        ]
    )
    log.flush()
    written_log = (tmp_path / "runs.log").read_text(encoding="utf-8")
    assert "waiting on a human    3" in written_log
    assert "withheld_ambiguous_diagnosis" in written_log
    assert "oldest 2026-09-10T05:51  1a08124d817a0f4a (withheld_ambiguous_diagnosis)" in written_log
