"""The intake ledger: every candidate message we have seen, and what became of it.

This exists because of one hole.  Until now the only durable record of a message was
``processed_messages`` in the state store, which requires a non-null ``csp_code`` and is written
only on completion.  A mail whose CSP code could not be found therefore wrote **nothing** --
``parse_approval`` returns ``None`` before ``store.begin()`` is ever reached.  Combined with a poll
query of ``newer_than:7d``, that made a real approval indistinguishable from a quiet week: no row,
no alert, and after seven days the mail left the search window and the evidence was gone.  CSP
40790001 sat in exactly that state and was found by accident.

**Why a separate file, not a table in ``provisioning.sqlite3``.**  The owner's instruction on
2026-08-08 was that the provisioning database is not to be touched, and the separation is right on
its own merits: ``requests`` is keyed on CSP code and that key *is* INV-2.  A mail we cannot parse
has no CSP code, so recording it there would mean inventing one and permanently burning a slot in
the keyspace whose entire job is "never provision this partner twice".  The two stores answer
different questions:

* ``provisioning.sqlite3`` -- *what am I provisioning?*  (keyed on CSP code, INV-2 applies)
* ``intake.sqlite3``       -- *what mail have I seen?*   (keyed on Gmail message id, no INV-2)

They share no connection, no transaction and no schema version.  This file can be deleted and
rebuilt from Gmail without putting a single provisioning row at risk -- which is the point.

**Why the message id is the key.**  ``messages().get`` resolves a message by id regardless of the
search query that found it.  So a ledger row keeps an unparsed mail *reachable* after it has fallen
out of ``newer_than:7d``, which is the difference between "we lost it" and "we can still process it
whenever someone gets to it".  Visibility is only half the value.

Nothing here holds a secret: subjects and senders only, never a body and never a credential.
"""

from __future__ import annotations

import datetime as dt
import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from enum import StrEnum
from pathlib import Path
from typing import Any, Final

from pydantic import BaseModel, ConfigDict

from .errors import ProvisionError, TransientError
from .redact import REDACTOR

#: Matches the state store's, for the same reason: overlapping cron runs are expected.
BUSY_TIMEOUT_SECONDS: Final = 10.0


class Outcome(StrEnum):
    """What happened to a message the last time we looked at it.

    ``IGNORED`` and ``UNPARSED`` are deliberately different.  Ignored means the mail was never
    meant for us -- wrong sender, or no approval structure at all -- and there are far more of
    those than anything else, so treating them as a problem would bury the real signal.  Unparsed
    means the mail *did* look like an approval and we still could not read it, which is the one
    condition that must never stay quiet.
    """

    PARSED = "parsed"
    UNPARSED = "unparsed"
    IGNORED = "ignored"
    QUARANTINED = "quarantined"


#: The outcomes a human has to do something about.  ``QUARANTINED`` is included even though the
#: state store may also carry it: a quarantine raised at parse time has no CSP code, so the state
#: store has no row for it (audit A4) and the ledger is the only place it appears.
NEEDS_HUMAN: Final[frozenset[Outcome]] = frozenset({Outcome.UNPARSED, Outcome.QUARANTINED})

SCHEMA: Final = """
CREATE TABLE IF NOT EXISTS intake (
    gmail_message_id TEXT PRIMARY KEY NOT NULL,
    gmail_thread_id  TEXT,
    sender           TEXT,
    subject          TEXT,
    internal_date    TEXT,
    first_seen_at    TEXT NOT NULL,
    last_seen_at     TEXT NOT NULL,
    outcome          TEXT NOT NULL
        CHECK (outcome IN ('parsed','unparsed','ignored','quarantined')),
    reason           TEXT,
    csp_code         TEXT,
    resolved_at      TEXT
);

CREATE INDEX IF NOT EXISTS idx_intake_outcome ON intake(outcome);
CREATE INDEX IF NOT EXISTS idx_intake_seen ON intake(first_seen_at);
"""


class IntakeRow(BaseModel):
    """One row of ``intake``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    gmail_message_id: str
    gmail_thread_id: str | None = None
    sender: str | None = None
    subject: str | None = None
    #: The mail's own ``Date:`` header, for display only.  Deliberately NOT used for ordering: it
    #: is RFC 2822 ("Fri, 8 Aug 2026 17:58:00 +0530"), which sorts alphabetically rather than
    #: chronologically, so a queue ordered by it would put August before February.
    internal_date: str | None = None
    #: ISO-8601 UTC, so it sorts correctly as text.  This is the ordering key.
    first_seen_at: str
    last_seen_at: str
    outcome: Outcome
    reason: str | None = None
    csp_code: str | None = None
    #: Set by ``resolve()`` when a human has dealt with an unparsed mail by hand.  A resolved row
    #: keeps its ``UNPARSED`` outcome -- the mail really was unreadable, and rewriting history to
    #: say otherwise would hide the parser gap that caused it.
    resolved_at: str | None = None

    @property
    def needs_human(self) -> bool:
        return self.outcome in NEEDS_HUMAN and self.resolved_at is None


def _now() -> str:
    return dt.datetime.now(tz=dt.UTC).isoformat()


class IntakeLedger:
    """Owns ``intake.sqlite3``.  One instance per process; connections are per-operation."""

    def __init__(self, path: Path) -> None:
        self.path = path
        if str(path) != ":memory:":
            path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as conn:
            conn.executescript(SCHEMA)

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        """Open a connection, translating sqlite failures into this project's error taxonomy.

        Same reasoning as ``StateStore._connect``: a raw ``sqlite3.Error`` escapes every handler in
        ``pipeline.process`` and kills the whole poll cycle, so one locked write would skip every
        other partner's credentials.  That would be a particularly bitter way for a ledger whose
        job is preventing silent loss to *cause* it.
        """
        conn = sqlite3.connect(self.path, isolation_level=None, timeout=BUSY_TIMEOUT_SECONDS)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute(f"PRAGMA busy_timeout={int(BUSY_TIMEOUT_SECONDS * 1000)}")
            yield conn
        except sqlite3.OperationalError as e:
            raise TransientError(f"intake ledger is busy or unavailable: {e}") from e
        except sqlite3.Error as e:
            raise ProvisionError(f"intake ledger error ({type(e).__name__}): {e}") from e
        finally:
            conn.close()

    # -- writes ------------------------------------------------------------------------------

    def record(
        self,
        gmail_message_id: str,
        *,
        outcome: Outcome,
        thread_id: str | None = None,
        sender: str | None = None,
        subject: str | None = None,
        internal_date: str | None = None,
        reason: str | None = None,
        csp_code: str | None = None,
    ) -> IntakeRow:
        """Insert or update the row for ``gmail_message_id``.

        Upsert rather than insert: a mail is re-listed on every run for as long as it sits inside
        ``GMAIL_SEARCH_WINDOW``, so the same id arrives many times.  ``first_seen_at`` is written
        once and never moves -- it is the answer to "how long has this been stuck?" and would be
        useless if each run reset it.  ``last_seen_at`` moves, which is how a mail that has aged
        out of the poll window is told apart from one still being offered.

        ``resolved_at`` is preserved on update for the same reason: re-seeing a mail a human has
        already dealt with must not silently re-open it.
        """
        now = _now()
        scrubbed = REDACTOR.scrub(reason) if reason else None
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO intake (
                    gmail_message_id, gmail_thread_id, sender, subject, internal_date,
                    first_seen_at, last_seen_at, outcome, reason, csp_code
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(gmail_message_id) DO UPDATE SET
                    gmail_thread_id = COALESCE(excluded.gmail_thread_id, gmail_thread_id),
                    sender          = COALESCE(excluded.sender, sender),
                    subject         = COALESCE(excluded.subject, subject),
                    internal_date   = COALESCE(excluded.internal_date, internal_date),
                    last_seen_at    = excluded.last_seen_at,
                    outcome         = excluded.outcome,
                    reason          = excluded.reason,
                    csp_code        = COALESCE(excluded.csp_code, csp_code)
                """,
                (
                    gmail_message_id,
                    thread_id,
                    sender,
                    subject,
                    internal_date,
                    now,
                    now,
                    outcome.value,
                    scrubbed,
                    csp_code,
                ),
            )
        row = self.get(gmail_message_id)
        if row is None:  # pragma: no cover -- the insert above just ran
            raise ProvisionError(f"intake row vanished immediately after write: {gmail_message_id}")
        return row

    def resolve(self, gmail_message_id: str, *, note: str | None = None) -> IntakeRow:
        """Mark an unparsed mail as dealt with by hand, so it stops holding ``/health`` unhealthy.

        The outcome is left alone on purpose -- see ``IntakeRow.resolved_at``.
        """
        row = self.get(gmail_message_id)
        if row is None:
            raise ProvisionError(f"no intake row for message {gmail_message_id}")
        reason = row.reason
        if note:
            scrubbed = REDACTOR.scrub(note)
            reason = f"{reason}; resolved: {scrubbed}" if reason else f"resolved: {scrubbed}"
        with self._connect() as conn:
            conn.execute(
                "UPDATE intake SET resolved_at = ?, reason = ? WHERE gmail_message_id = ?",
                (_now(), reason, gmail_message_id),
            )
        resolved = self.get(gmail_message_id)
        if resolved is None:  # pragma: no cover -- the row existed a statement ago
            raise ProvisionError(f"intake row vanished during resolve: {gmail_message_id}")
        return resolved

    # -- reads -------------------------------------------------------------------------------

    def get(self, gmail_message_id: str) -> IntakeRow | None:
        with self._connect() as conn, closing(conn.cursor()) as cur:
            cur.execute("SELECT * FROM intake WHERE gmail_message_id = ?", (gmail_message_id,))
            row = cur.fetchone()
        return IntakeRow.model_validate(dict(row)) if row else None

    def list_rows(self, outcome: Outcome | None = None) -> list[IntakeRow]:
        query = "SELECT * FROM intake"
        params: tuple[Any, ...] = ()
        if outcome is not None:
            query += " WHERE outcome = ?"
            params = (outcome.value,)
        query += " ORDER BY first_seen_at DESC"
        with self._connect() as conn, closing(conn.cursor()) as cur:
            cur.execute(query, params)
            return [IntakeRow.model_validate(dict(r)) for r in cur.fetchall()]

    def query(
        self,
        *,
        outcome: Outcome | None = None,
        needs_human: bool | None = None,
        search: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[IntakeRow], int]:
        """A filtered page of the ledger, plus the total matching count.

        ``needs_human=True`` is the work queue -- ``NEEDS_HUMAN`` outcomes with no ``resolved_at``
        -- and it is expressed here rather than left to the caller because the definition has two
        halves and a caller who filters on the outcome alone gets a queue that never empties.

        Ordering flips with that filter, deliberately, and it is the same split ``unresolved()``
        makes: a work queue is oldest-first, because the mail nearest to falling out of the poll
        window is the one to look at; everything else is a feed and reads newest-first.
        """
        clauses: list[str] = []
        params: list[Any] = []
        if outcome is not None:
            clauses.append("outcome = ?")
            params.append(outcome.value)
        if needs_human is not None:
            placeholders = ",".join("?" for _ in NEEDS_HUMAN)
            human = f"(outcome IN ({placeholders}) AND resolved_at IS NULL)"
            clauses.append(human if needs_human else f"NOT {human}")
            params.extend(sorted(o.value for o in NEEDS_HUMAN))
        if search:
            # Subject and sender only. The ledger holds no body by design, so there is nothing else
            # here to search -- see the module docstring.
            clauses.append("(subject LIKE ? OR sender LIKE ? OR gmail_message_id LIKE ?)")
            params.extend([f"%{search}%"] * 3)
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        direction = "ASC" if needs_human else "DESC"

        with self._connect() as conn, closing(conn.cursor()) as cur:
            cur.execute(f"SELECT COUNT(*) AS n FROM intake{where}", tuple(params))
            total = int(cur.fetchone()["n"])
            cur.execute(
                f"SELECT * FROM intake{where} ORDER BY first_seen_at {direction}, "
                f"gmail_message_id {direction} LIMIT ? OFFSET ?",
                (*params, limit, offset),
            )
            rows = [IntakeRow.model_validate(dict(r)) for r in cur.fetchall()]
        return rows, total

    def unresolved(self) -> list[IntakeRow]:
        """Approval-shaped mail nobody can read, oldest first.

        Oldest first, unlike every other listing here, because this is a work queue: the mail in
        most danger of falling out of the poll window is the one to look at first.  Ordered by
        ``first_seen_at`` and not by the mail's own date -- see ``IntakeRow.internal_date``.
        """
        placeholders = ",".join("?" for _ in NEEDS_HUMAN)
        with self._connect() as conn, closing(conn.cursor()) as cur:
            cur.execute(
                f"SELECT * FROM intake WHERE outcome IN ({placeholders}) AND resolved_at IS NULL "
                "ORDER BY first_seen_at ASC",
                tuple(sorted(o.value for o in NEEDS_HUMAN)),
            )
            return [IntakeRow.model_validate(dict(r)) for r in cur.fetchall()]

    def unresolved_count(self) -> int:
        return len(self.unresolved())

    def counts(self) -> dict[str, int]:
        """One count per outcome, including zeroes, for ``/health`` and ``cli status``."""
        with self._connect() as conn, closing(conn.cursor()) as cur:
            cur.execute("SELECT outcome, COUNT(*) AS n FROM intake GROUP BY outcome")
            seen = {str(r["outcome"]): int(r["n"]) for r in cur.fetchall()}
        return {o.value: seen.get(o.value, 0) for o in Outcome}
