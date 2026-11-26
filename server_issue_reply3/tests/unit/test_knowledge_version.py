"""Which EPS knowledge decided this row?

`docs_version` has always been folded into `diagnosis_id`, so a knowledge bump
already re-diagnoses every thread once. What it was not is *legible*: nothing
stored said which version produced a decision, so the only way to answer the
question was to re-derive a fingerprint and see whether it still matched.

That is the difference between a system that is reproducible and one that can
be shown to be.
"""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path

from app.storage.state import StateStore

#: The `processed_thread` table exactly as it stood before this column existed.
#: Written out in full rather than derived, because the point of the migration
#: test is to open a database this code has never seen.
_OLD_SCHEMA = """
CREATE TABLE processed_thread (
    thread_id    TEXT NOT NULL,
    diagnosis_id TEXT NOT NULL,
    draft_id     TEXT,
    outcome      TEXT NOT NULL,
    detail       TEXT,
    processed_at TEXT NOT NULL,
    PRIMARY KEY (thread_id, diagnosis_id)
);
"""


def _columns(path: Path, table: str = "processed_thread") -> set[str]:
    with closing(sqlite3.connect(path)) as connection:
        connection.row_factory = sqlite3.Row
        return {row["name"] for row in connection.execute(f"PRAGMA table_info({table})")}


def test_a_recorded_decision_names_the_knowledge_that_produced_it(tmp_path):
    store = StateStore(tmp_path / "app.sqlite3")
    store.record("t-1", "d-1", "sent", draft_id="msg-1", knowledge_version="4b18a8ba+f130e06f")

    row = store.already_processed("t-1", "d-1")
    assert row is not None
    assert row.knowledge_version == "4b18a8ba+f130e06f"


def test_a_caller_that_supplies_none_stores_none(tmp_path):
    """Never backfilled from whatever happens to be loaded now.

    A plausible guess is the dangerous answer here: it would assert that an old
    decision is reproducible against a version nobody ever checked it against.
    """
    store = StateStore(tmp_path / "app.sqlite3")
    store.record("t-2", "d-2", "sent")

    row = store.already_processed("t-2", "d-2")
    assert row is not None
    assert row.knowledge_version is None


def test_an_existing_database_gains_the_column_on_open(tmp_path):
    """`CREATE TABLE IF NOT EXISTS` does nothing to a table that already exists.

    Without the migration the column never reaches the live store, and the first
    write fails on the one machine that answers partners.
    """
    path = tmp_path / "app.sqlite3"
    with closing(sqlite3.connect(path)) as connection:
        connection.executescript(_OLD_SCHEMA)
        connection.execute(
            "INSERT INTO processed_thread VALUES (?, ?, ?, ?, ?, ?)",
            ("t-old", "d-old", None, "drafted", "from before", "2026-09-01T00:00:00+00:00"),
        )
        connection.commit()
    assert "knowledge_version" not in _columns(path)

    store = StateStore(path)
    assert "knowledge_version" in _columns(path)

    # The pre-existing row survives, and reads as "we do not know".
    row = store.already_processed("t-old", "d-old")
    assert row is not None
    assert row.outcome == "drafted"
    assert row.knowledge_version is None


def test_the_migration_is_idempotent(tmp_path):
    """It runs on every open, including twice in one process."""
    path = tmp_path / "app.sqlite3"
    StateStore(path)
    StateStore(path)
    store = StateStore(path)
    store.record("t-3", "d-3", "sent", knowledge_version="v1")
    assert store.already_processed("t-3", "d-3").knowledge_version == "v1"


def test_the_orchestrator_stamps_every_row_without_the_call_sites_knowing(tmp_path):
    """The stamp is applied in `_record`, not at the five places that call it.

    Asserted on the source rather than by running a pipeline: the guarantee is
    that a call site added tomorrow cannot forget, and only the single choke
    point gives that.
    """
    source = Path("app/pipeline/orchestrator.py").read_text(encoding="utf-8")
    assert source.count('kwargs.setdefault("knowledge_version"') == 1
    # No call site passes it itself -- if one did, the choke point would be
    # decoration rather than a guarantee.
    assert 'self._record(' in source
    for line in source.splitlines():
        if "self._record(" in line:
            assert "knowledge_version" not in line
