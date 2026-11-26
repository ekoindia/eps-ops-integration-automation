"""The SQLite state store: what has happened to each CSP code, and what may happen next.

Two structural guarantees live here, deliberately expressed as schema and data rather than as
careful code:

**INV-2** -- ``csp_code`` is the PRIMARY KEY.  A second ``INSERT`` for the same partner raises
``IntegrityError`` at the database, so duplicate provisioning is impossible even if the
application logic above is wrong.

**INV-5** -- ``LEGAL`` is a transition table, and ``advance()`` refuses anything not in it.
``COMPLETED`` is reachable only from ``CREDS_SENT``, so a request cannot be marked done
until both drafts exist.  ``FAILED`` fans back to mid-pipeline stages but never to ``NEW`` and
never to the account-creation stages -- once an account exists, the create path is unreachable.

No column here holds a plaintext secret.  Passwords and User Keys enter as ``fingerprint()``
only, which is enough to detect drift and useless to an attacker who reads the file.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from pathlib import Path
from typing import Any, Final

from pydantic import BaseModel, ConfigDict

from .errors import ProvisionError, TransientError
from .logging_setup import get_logger
from .models import IncomingMessage, Stage
from .redact import REDACTOR

log = get_logger(__name__)

#: Which stage may follow which.  Anything absent is rejected by ``advance()``.
#:
#: ``BLOCKED`` is reachable from every non-terminal stage, exactly as ``FAILED`` is, and for the same
#: reason: it is written from inside an exception handler. ``ALLOW_ACCOUNT_CREATION`` refuses at
#: ``DB_RESOLVED``, ``ALLOW_APPLICATION_ACCEPT`` at ``ACCOUNT_CREATED`` / ``ACCOUNT_REUSED``, and
#: ``ALLOW_EMAIL_SEND`` at ``KEY_HARVESTED`` or ``CREDS_SENT`` -- but ``require_db()`` can refuse at
#: ``PARSED`` too, and an edge that turns out to be missing would raise "illegal transition" *while
#: handling* the refusal, escaping ``process()`` and killing the whole poll cycle.
LEGAL: Final[dict[Stage, frozenset[Stage]]] = {
    Stage.NEW: frozenset(
        {Stage.PARSED, Stage.IGNORED, Stage.QUARANTINED, Stage.FAILED, Stage.BLOCKED}
    ),
    Stage.PARSED: frozenset(
        {Stage.DB_RESOLVED, Stage.QUARANTINED, Stage.FAILED, Stage.BLOCKED}
    ),
    Stage.DB_RESOLVED: frozenset(
        {
            Stage.ACCOUNT_CREATED,
            Stage.ACCOUNT_REUSED,
            Stage.QUARANTINED,
            Stage.FAILED,
            Stage.BLOCKED,
        }
    ),
    Stage.ACCOUNT_CREATED: frozenset(
        {Stage.APP_ACCEPTED, Stage.QUARANTINED, Stage.FAILED, Stage.BLOCKED}
    ),
    Stage.ACCOUNT_REUSED: frozenset(
        {Stage.APP_ACCEPTED, Stage.QUARANTINED, Stage.FAILED, Stage.BLOCKED}
    ),
    Stage.APP_ACCEPTED: frozenset(
        {Stage.WHITELISTED, Stage.QUARANTINED, Stage.FAILED, Stage.BLOCKED}
    ),
    Stage.WHITELISTED: frozenset(
        {Stage.KEY_HARVESTED, Stage.QUARANTINED, Stage.FAILED, Stage.BLOCKED}
    ),
    # KEY_HARVESTED -> KEY_HARVESTED is legal on purpose.  The User Key is never persisted
    # (INV-3), so a resume cannot recover it from state and must re-read it from 3scale -- a
    # read-only, idempotent operation.  See docs/PLAN.md section 5.
    Stage.KEY_HARVESTED: frozenset(
        {
            Stage.CREDS_SENT,
            Stage.KEY_HARVESTED,
            Stage.QUARANTINED,
            Stage.FAILED,
            Stage.BLOCKED,
        }
    ),
    # CREDS_SENT -> CREDS_SENT is deliberately ABSENT, and it is the exact opposite of the
    # KEY_HARVESTED self-loop directly above.  Re-reading a User Key is read-only and idempotent;
    # re-sending a credential mail delivers live production credentials to a partner a second
    # time.  Do not "fix the inconsistency" by adding it.
    Stage.CREDS_SENT: frozenset({Stage.COMPLETED, Stage.FAILED, Stage.BLOCKED}),
    Stage.COMPLETED: frozenset(),
    Stage.IGNORED: frozenset(),
    # QUARANTINED is terminal, and unlike PARKED it has no operator escape either. The system hit an
    # ambiguity -- two disagreeing CSP codes, two DB rows, an empty CellNumber -- and refused to
    # guess, because guessing means mailing production credentials to the wrong company. There is no
    # edge out and no Revive button to add; the engineer handles it by hand and the row stands as the
    # record of what was refused.
    #
    # It carried `{Stage.FAILED}` from 2026-08-25 (e80405d) until 2026-09-18, alongside a
    # `revive()` that accepted a QUARANTINED row. Nothing else in the system agreed: the API's
    # revive route refuses anything but PARKED, `docs/DASHBOARD_CONTEXT.md` documents quarantine as
    # terminal, and both dashboard screens carry a comment saying a Retry button here would be a
    # lie. `test_quarantined_is_terminal` had been failing on main the whole time, and the
    # half-built path would have written a transition claiming the row came from PARKED -- a false
    # audit entry, on the trail the detail screen renders as truth.
    Stage.QUARANTINED: frozenset(),
    # BLOCKED fans back exactly as FAILED does, and it must. It was terminal once, on the reasoning
    # that "undoing a gate refusal means an operator changing .env and re-running deliberately" --
    # but `process()` returns early on BLOCKED *before* reading any gate, so changing .env and
    # re-running did nothing at all. The row was unreachable by every code path, gate open or shut,
    # and `revive()` refused it on the grounds that the normal path already handled it. Nothing did.
    # CSP 33100001 sat in it from 2026-08-07 until the gates were turned on and this was fixed.
    #
    # CREDS_SENT is absent here for the same reason it is absent from FAILED: walking back to the
    # send stage re-sends live credentials.
    Stage.BLOCKED: frozenset(
        {
            Stage.PARSED,
            Stage.DB_RESOLVED,
            Stage.ACCOUNT_REUSED,
            Stage.APP_ACCEPTED,
            Stage.WHITELISTED,
            Stage.KEY_HARVESTED,
            Stage.QUARANTINED,
            Stage.FAILED,
            # A retry that meets the same shut gate re-blocks; the attempt cap turns that into
            # PARKED rather than an hourly Chromium launch forever.
            Stage.BLOCKED,
            Stage.PARKED,
        }
    ),
    # PARKED is terminal too, with one deliberate exception: `cli revive` moves it to FAILED so the
    # normal resume path takes over. That transition is written by revive(), not by advance().
    Stage.PARKED: frozenset(),
    Stage.FAILED: frozenset(
        {
            Stage.PARSED,
            Stage.DB_RESOLVED,
            # ACCOUNT_REUSED, not ACCOUNT_CREATED: resuming means the account already exists, so
            # "reused" is what actually happened. The create path stays unreachable.
            Stage.ACCOUNT_REUSED,
            Stage.APP_ACCEPTED,
            Stage.WHITELISTED,
            Stage.KEY_HARVESTED,
            # PARKED: the attempt cap is reached from FAILED, so this is the one non-terminal edge
            # out of it. BLOCKED too -- a resumed run can hit a closed gate.
            Stage.PARKED,
            Stage.BLOCKED,
            # CREDS_SENT is deliberately NOT here.  A FAILED row walking back to the send stage
            # would re-send a mail that may already have gone out -- and the message id recorded
            # before the send is the only way to tell.  Resume for an already-sent request means
            # record it as sent and stop, which is what `_resume_from_failed` now does.
        }
    ),
}

#: The happy path, in order.  ``rank()`` turns a stage into a position so resume logic can ask
#: "have we already passed this point?" instead of comparing against one specific stage.
#:
#: Identity checks were the original approach and they were wrong: a row sitting in FAILED matched
#: none of them, so a re-run silently skipped Accept, the whitelist, and the credential draft while
#: still creating the reply-all draft and then trying to complete.
HAPPY_PATH: Final = (
    Stage.NEW,
    Stage.PARSED,
    Stage.DB_RESOLVED,
    Stage.ACCOUNT_CREATED,   # ACCOUNT_REUSED ranks the same -- see rank()
    Stage.APP_ACCEPTED,
    Stage.WHITELISTED,
    Stage.KEY_HARVESTED,
    Stage.CREDS_SENT,
    Stage.COMPLETED,
)


#: Whitelist outcomes that settle a request mail for good.  ``blocked`` and ``failed`` are absent on
#: purpose: a gate that opens or a portal that recovers must let the same mail through on a later
#: tick, exactly as ``BLOCKED`` and ``FAILED`` resume on the provisioning path.
#:
#: Why it exists: nothing marked a handled whitelist mail as done, so it stayed a candidate for the
#: whole 7-day poll window. Every tick re-opened Chromium and logged into the *shared* 3scale
#: account for it, and ``INSERT OR REPLACE`` then overwrote ``added 103.50.60.10`` with
#: ``already_present`` and an empty ``ips_added`` -- erasing the only record of which IP this
#: service had put on a live allowlist.
WHITELIST_SETTLED_OUTCOMES: Final = frozenset({"added", "already_present", "no_account"})


def rank(stage: Stage) -> int:
    """Position on the happy path.  ``-1`` for the terminal/off-path stages."""
    if stage is Stage.ACCOUNT_REUSED:
        return HAPPY_PATH.index(Stage.ACCOUNT_CREATED)
    try:
        return HAPPY_PATH.index(stage)
    except ValueError:
        return -1


#: Columns ``advance()`` will write.  An unknown key is a programming error, not a silent no-op.
UPDATABLE: Final = frozenset(
    {
        "gmail_message_id",
        "gmail_thread_id",
        "rfc822_message_id",
        "threescale_account_id",
        "threescale_application_id",
        "account_path",
        "password_fingerprint",
        "user_key_fingerprint",
        "user_key_edges",
        # Two distinct facts, deliberately two columns.  A draft id means "we built it"; a message
        # id means "it went out".  Overloading one column with both is how a resume cannot tell a
        # created-but-unsent mail from a sent one, and re-sends live credentials.
        "credentials_draft_id",
        "credentials_message_id",
        "reply_draft_id",
        "reply_message_id",
        # A third fact, and the one a store alone cannot know: the draft we built is no longer in
        # the mailbox, so the mail left by some route that is not this pipeline.  Written only from
        # a Gmail read -- see `pipeline._deliver`.
        "credentials_draft_gone_at",
        "reply_draft_gone_at",
        # Where the credential draft lives. A draft id resolves only in the mailbox that created
        # it, and asking any other mailbox answers 404 -- which `_deliver` reads as "already sent".
        "credentials_mailbox",
        # The broker write. Its own column for the reason the two mail facts have their own: a
        # replay walks the stage back, and only a recorded fact can tell "already stored" from
        # "not yet". See `pipeline._store_developer_key`.
        "developer_key_saved_at",
        "last_error",
    }
)

#: How long to wait for a concurrent writer before giving up. Overlapping cron runs are the
#: expected case: the second one should queue, not crash.
BUSY_TIMEOUT_SECONDS: Final = 10.0

#: Bumped whenever an existing store needs changing. Tracked in ``PRAGMA user_version``.
#: 1 = the direct-send change: two message-id columns, and DRAFT_CREDS_CREATED renamed.
#: 2 = the already-shared guard: two ``*_draft_gone_at`` columns.
#: 3 = ``user_key_edges``, so a partner's redacted Developer Key can be judged.
#: 4 = ``developer_key_saved_at``: the Developer Key reached ekodb through the QueryGate broker.
SCHEMA_VERSION: Final = 5

#: The pre-direct-send name of ``Stage.CREDS_SENT``, as it still sits in old rows. Kept as a bare
#: string on purpose -- it is no longer a member of ``Stage``, so it cannot be spelled any other way.
_LEGACY_CREDS_STAGE: Final = "DRAFT_CREDS_CREATED"

SCHEMA: Final = """
CREATE TABLE IF NOT EXISTS requests (
    csp_code                  TEXT PRIMARY KEY NOT NULL,
    stage                     TEXT NOT NULL,
    gmail_message_id          TEXT,
    gmail_thread_id           TEXT,
    rfc822_message_id         TEXT,
    threescale_account_id     TEXT,
    threescale_application_id TEXT,
    account_path              TEXT CHECK (account_path IN ('created','reused')),
    password_fingerprint      TEXT,
    user_key_fingerprint      TEXT,
    -- The first and last few characters of the User Key, as `443a5…8622`. Lets a
    -- partner's *redacted* key be judged, which a hash cannot do. See key_edges().
    user_key_edges            TEXT,
    credentials_draft_id      TEXT,
    credentials_message_id    TEXT,
    credentials_draft_gone_at TEXT,
    -- Which mailbox the credential draft was created in, so the "is the draft
    -- still there?" check asks the right one. NULL = GMAIL_ACCOUNT: every row
    -- written before the credential mail got its own mailbox (2026-10-12).
    credentials_mailbox       TEXT,
    reply_draft_id            TEXT,
    reply_message_id          TEXT,
    reply_draft_gone_at       TEXT,
    -- When the Developer Key was written back to ekodb_icici through the QueryGate
    -- broker.  A timestamp, not a flag, and never the key itself: the question a
    -- resume asks is "has this already been stored?", and a NULL that means "no"
    -- must not be confusable with a NULL that means "we never tried".  Written only
    -- after the broker reports exactly one row affected.
    developer_key_saved_at    TEXT,
    attempts                  INTEGER NOT NULL DEFAULT 0,
    last_error                TEXT,
    created_at                TEXT NOT NULL,
    updated_at                TEXT NOT NULL,
    completed_at              TEXT
);

CREATE TABLE IF NOT EXISTS transitions (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    csp_code   TEXT NOT NULL REFERENCES requests(csp_code),
    from_stage TEXT,
    to_stage   TEXT NOT NULL,
    at         TEXT NOT NULL,
    note       TEXT
);

CREATE TABLE IF NOT EXISTS processed_messages (
    gmail_message_id TEXT PRIMARY KEY NOT NULL,
    csp_code         TEXT NOT NULL,
    at               TEXT NOT NULL
);

-- Standalone IP-whitelist requests: a partner who had no IP at onboarding sending one later.
--
-- **Keyed on the message id, not the CSP code, and that is the whole reason this is a separate
-- table.** `requests` is keyed `csp_code PRIMARY KEY` because INV-2 says one account per CSP code,
-- forever. Whitelisting is once per *request mail*: the same partner may legitimately send three
-- over a year, and each must be processed. Putting these rows in `requests` would force INV-2's
-- rule onto a guarantee that is not INV-2 -- and would mean re-opening COMPLETED rows, which INV-5
-- forbids.
--
-- No `user_version` bump: `executescript(SCHEMA)` runs on every open, so `IF NOT EXISTS` creates
-- this on an existing file too. A bump with no migration step attached would suggest work that
-- does not happen.
CREATE TABLE IF NOT EXISTS whitelist_requests (
    gmail_message_id TEXT PRIMARY KEY NOT NULL,
    csp_code         TEXT NOT NULL,
    application_id   TEXT,
    ips_requested    TEXT NOT NULL,
    ips_added        TEXT NOT NULL,
    outcome          TEXT NOT NULL CHECK (outcome IN
                       ('added','already_present','no_account','blocked','failed')),
    detail           TEXT,
    at               TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_requests_stage ON requests(stage);
CREATE INDEX IF NOT EXISTS idx_transitions_csp ON transitions(csp_code);
CREATE INDEX IF NOT EXISTS idx_whitelist_csp ON whitelist_requests(csp_code);
"""


def fingerprint(value: str) -> str:
    """A stable, non-reversible marker for a secret we must not store.

    Lets ``did the User Key change since last run?`` be answerable without the file ever holding
    a usable credential.  Unsalted on purpose: a salt would break exactly the cross-run
    comparison this exists for, and the input is high-entropy.
    """
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:16]


#: How much of a User Key ``key_edges`` reveals.  Deliberately the same shape the
#: credential mail's masked hint already shows a partner, and deliberately named
#: constants so the width is one edit in one place rather than a slice literal.
KEY_EDGE_LEAD: Final = 5
KEY_EDGE_TAIL: Final = 4

#: A User Key is 32 hex characters.  Anything shorter than this is not one, and
#: edging it would reveal a large fraction of a short value -- so it is refused.
KEY_EDGE_MIN_LENGTH: Final = 3 * (KEY_EDGE_LEAD + KEY_EDGE_TAIL)


def key_edges(value: str) -> str:
    """The visible ends of a User Key, for checking a *redacted* one later.

    A 32-hex User Key ``443a5 …23 more… 8622`` becomes ``443a5…8622``.

    (Written out like that on purpose: ``test_no_real_credentials_are_committed``
    flags any 32-hex run in a tracked source file, and it is right to -- nothing
    can tell an illustrative key from a live one by looking. The example lives in
    ``tests/unit/test_state.py`` instead, where a real literal is exercised.)

    **Why this exists and the fingerprint does not suffice.**  A hash answers
    exactly one question -- "is this whole value the right one?" -- and partners
    routinely paste a redacted key into a support mail::

        --header 'developer_key: 443a5**************8622'

    There is no whole value there to hash, so the fingerprint cannot judge it and
    the partner gets "we could not check it" on the credential most likely to be
    the cause.  Nine characters is enough to answer them.

    **Why storing this does not break INV-3.**  The invariant is that no *usable*
    credential is written.  9 of 32 hex characters leaves 23 unknown -- 92 bits,
    which is not a credential and not brute-forceable.  It is also exactly what
    the sibling diagnosis project already prints back to a partner as a masked
    hint, by the owner's decision, so it discloses nothing new to anyone reading
    a reply.  The ellipsis is stored so the column can never be mistaken for a
    key, by a person or by a redaction scan.

    Returns ``""`` for anything too short to edge safely -- fail closed, exactly
    as ``Secret.masked_hint`` does in the consuming project.
    """
    candidate = (value or "").strip()
    if len(candidate) < KEY_EDGE_MIN_LENGTH:
        return ""
    return f"{candidate[:KEY_EDGE_LEAD]}…{candidate[-KEY_EDGE_TAIL:]}"


def now_iso() -> str:
    """UTC, ISO 8601.  Public so a caller writing a timestamp *column* stamps it the same way the
    store stamps ``updated_at`` -- two clocks in one row is how an ordering question stops having
    an answer."""
    return dt.datetime.now(tz=dt.UTC).isoformat()


def _now() -> str:
    return now_iso()


class RequestRow(BaseModel):
    """One row of ``requests``.  Lives here rather than in models.py: it is storage shape, not
    a stage boundary."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    csp_code: str
    stage: Stage
    gmail_message_id: str | None = None
    gmail_thread_id: str | None = None
    rfc822_message_id: str | None = None
    threescale_account_id: str | None = None
    threescale_application_id: str | None = None
    account_path: str | None = None
    password_fingerprint: str | None = None
    user_key_fingerprint: str | None = None
    #: ``443a5…8622``.  Never a whole key -- see ``key_edges``.
    user_key_edges: str | None = None
    credentials_draft_id: str | None = None
    #: Non-null is proof the credential mail was sent.  Null with a draft id set means it was built
    #: and not sent -- either the gate is off, or the process died in between.
    credentials_message_id: str | None = None
    #: Set when Gmail no longer holds ``credentials_draft_id``.  A draft is *consumed* by being
    #: sent, so a vanished draft means the mail already reached the partner -- by our hand or by
    #: somebody pressing Send -- and a second one must never be built or sent.  A trashed draft
    #: sets it too: throwing the draft away is a decision, and re-sending would overrule it.
    credentials_draft_gone_at: str | None = None
    #: The mailbox ``credentials_draft_id`` lives in. ``None`` means ``GMAIL_ACCOUNT`` -- every row
    #: written before the credential mail moved to its own mailbox on 2026-10-12.
    credentials_mailbox: str | None = None
    reply_draft_id: str | None = None
    reply_message_id: str | None = None
    reply_draft_gone_at: str | None = None
    developer_key_saved_at: str | None = None
    attempts: int = 0
    last_error: str | None = None
    created_at: str
    updated_at: str
    completed_at: str | None = None


class StateStore:
    """Owns the SQLite file.  One instance per process; connections are per-operation."""

    #: Default attempt cap, matching ``MAX_ATTEMPTS``'s default in config.py. The real number comes
    #: from config at construction; this exists so a test store behaves like production without
    #: every test having to know about the cap.
    DEFAULT_MAX_ATTEMPTS: Final = 3

    def __init__(self, path: Path, max_attempts: int = DEFAULT_MAX_ATTEMPTS) -> None:
        self.path = path
        # The cap lives here rather than being read from config at the call site, because `fail()`
        # is the only place that can enforce it and it must not be possible to call `fail()` without
        # it. `MAX_ATTEMPTS` was loaded and never read for exactly that reason (audit A14).
        self.max_attempts = max_attempts
        if str(path) != ":memory:":
            path.parent.mkdir(parents=True, exist_ok=True)
        self._apply_schema()

    # -- plumbing ----------------------------------------------------------------------------

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        """Open a connection, translating sqlite failures into this project's error taxonomy.

        The translation is not cosmetic.  ``pipeline.process`` catches ``ProvisionError`` and
        ``QuarantineError``; a raw ``sqlite3.Error`` escapes both, propagates out of ``run_once``,
        and kills the whole poll cycle -- so one partner's locked write would skip every other
        partner's credentials.  ``OperationalError`` becomes retryable, everything else does not.
        """
        conn = sqlite3.connect(self.path, isolation_level=None, timeout=BUSY_TIMEOUT_SECONDS)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA foreign_keys=ON")
            # Wait for a concurrent writer rather than failing instantly. Overlapping cron runs
            # are the expected case, not an anomaly.
            conn.execute(f"PRAGMA busy_timeout={int(BUSY_TIMEOUT_SECONDS * 1000)}")
            yield conn
        except sqlite3.OperationalError as e:
            raise TransientError(f"state store is busy or unavailable: {e}") from e
        except sqlite3.Error as e:
            raise ProvisionError(f"state store error ({type(e).__name__}): {e}") from e
        finally:
            conn.close()

    @contextmanager
    def _transaction(self) -> Iterator[sqlite3.Connection]:
        """One transaction: a stage write and its audit row land together or not at all (M15).

        The connection is autocommit (`isolation_level=None`), so each statement used to commit on
        its own and a crash between the UPDATE and the `transitions` INSERT left a stage change
        with no audit row. `_resume_from_failed` reads that log to decide where to re-enter, so a
        missing row is a resume from lower than reality. `BEGIN IMMEDIATE` takes the write lock up
        front, which is also what makes two overlapping runs serialise here rather than interleave.
        """
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                yield conn
            except BaseException:
                conn.execute("ROLLBACK")
                raise
            conn.execute("COMMIT")

    def _apply_schema(self) -> None:
        with self._connect() as conn:
            conn.executescript(SCHEMA)
            self._migrate(conn)

    @staticmethod
    def _migrate(conn: sqlite3.Connection) -> None:
        """Bring an existing file up to ``SCHEMA_VERSION``.

        ``CREATE TABLE IF NOT EXISTS`` is a no-op on a file that already has the table, so a store
        written before direct send has neither the two message-id columns nor the new stage name.
        Three production rows are in that shape; without the ``UPDATE``, ``status --csp-code`` on
        any of them raises, because ``Stage("DRAFT_CREDS_CREATED")`` no longer exists.

        Runs inside ``_connect``, so a sqlite failure here is translated into this project's error
        taxonomy rather than escaping as a raw ``sqlite3.Error`` and killing the poll cycle.
        """
        version = int(conn.execute("PRAGMA user_version").fetchone()[0])
        if version >= SCHEMA_VERSION:
            return

        if version < 1:
            existing = {row["name"] for row in conn.execute("PRAGMA table_info(requests)")}
            for column in ("credentials_message_id", "reply_message_id"):
                # Guarded because a file created fresh by SCHEMA above already has them, and
                # ALTER TABLE ADD COLUMN on an existing column is an error, not a no-op.
                if column not in existing:
                    conn.execute(f"ALTER TABLE requests ADD COLUMN {column} TEXT")
            conn.execute(
                "UPDATE requests SET stage = ? WHERE stage = ?",
                (Stage.CREDS_SENT.value, _LEGACY_CREDS_STAGE),
            )
            # The transitions log is history, and `status --csp-code` renders it. Leaving the old
            # string there would raise on exactly the rows this migration exists to preserve.
            for column in ("from_stage", "to_stage"):
                conn.execute(
                    f"UPDATE transitions SET {column} = ? WHERE {column} = ?",
                    (Stage.CREDS_SENT.value, _LEGACY_CREDS_STAGE),
                )

        if version < 2:
            # The already-shared guard. Nothing is backfilled: "the draft is gone" is a fact only
            # Gmail can supply, and inventing a stamp for the ten rows this shipped against would
            # be the same false record the guard exists to stop. They are left NULL and settled by
            # `scripts/reconcile_sent.py`, which records the real message id.
            existing = {row["name"] for row in conn.execute("PRAGMA table_info(requests)")}
            for column in ("credentials_draft_gone_at", "reply_draft_gone_at"):
                if column not in existing:
                    conn.execute(f"ALTER TABLE requests ADD COLUMN {column} TEXT")

        if version < 3:
            # Nothing is backfilled, and cannot be: the User Key is never
            # persisted (INV-3), so the edges for an existing row are not
            # recoverable from this file.  They are filled in the next time that
            # partner's key is harvested; until then a redacted key from them
            # reports "could not check it", exactly as it does today.
            existing = {row["name"] for row in conn.execute("PRAGMA table_info(requests)")}
            if "user_key_edges" not in existing:
                conn.execute("ALTER TABLE requests ADD COLUMN user_key_edges TEXT")

        if version < 4:
            # Nothing is backfilled, and the reason is the same one as every other migration here:
            # a stamp invented for an existing row would assert that a partner's Developer Key is
            # in ekodb when nobody has checked.  The rows that predate this feature read as "not
            # stored", which is honest -- and `bin/querygate_probe.py --csp-code` answers the
            # question for any one of them without guessing.
            existing = {row["name"] for row in conn.execute("PRAGMA table_info(requests)")}
            if "developer_key_saved_at" not in existing:
                conn.execute("ALTER TABLE requests ADD COLUMN developer_key_saved_at TEXT")

        if version < 5:
            # Nothing is backfilled, and NULL is a true statement here, not a gap: every existing
            # credential draft was created in GMAIL_ACCOUNT, because no other mailbox existed.
            existing = {row["name"] for row in conn.execute("PRAGMA table_info(requests)")}
            if "credentials_mailbox" not in existing:
                conn.execute("ALTER TABLE requests ADD COLUMN credentials_mailbox TEXT")

        conn.execute(f"PRAGMA user_version={SCHEMA_VERSION}")

    @staticmethod
    def _row(row: sqlite3.Row) -> RequestRow:
        return RequestRow.model_validate(dict(row))

    # -- reads -------------------------------------------------------------------------------

    def get(self, csp_code: str) -> RequestRow | None:
        with self._connect() as conn, closing(conn.cursor()) as cur:
            cur.execute("SELECT * FROM requests WHERE csp_code = ?", (csp_code,))
            row = cur.fetchone()
        return self._row(row) if row else None

    def list_requests(self, stage: Stage | None = None) -> list[RequestRow]:
        query = "SELECT * FROM requests"
        params: tuple[Any, ...] = ()
        if stage is not None:
            query += " WHERE stage = ?"
            params = (stage.value,)
        query += " ORDER BY created_at DESC"
        with self._connect() as conn, closing(conn.cursor()) as cur:
            cur.execute(query, params)
            rows = cur.fetchall()
        return [self._row(r) for r in rows]

    # -- dashboard reads -----------------------------------------------------------------------
    #
    # Everything below is SELECT-only and exists for the HTTP surface. It lives here rather than in
    # the API layer for the reason the rest of this module exists: SQL against `requests` belongs
    # with the schema that defines it, so a column rename is one file's problem. None of it is used
    # by the pipeline, and none of it may write.

    #: Columns ``query_requests`` will sort on. An allow-list because the value is interpolated into
    #: the SQL -- ORDER BY cannot take a bind parameter, so the only safe form is a fixed set.
    SORTABLE: Final = frozenset(
        {"created_at", "updated_at", "completed_at", "csp_code", "attempts", "stage"}
    )

    def stage_counts(self) -> dict[str, int]:
        """One count per stage, including the zeroes.

        Zeroes included on purpose: a dashboard that renders only the stages present would silently
        drop ``PARKED`` from the display on the day it matters most -- the day it goes from one back
        to none, and equally the day the panel has never seen one and so never draws the box.
        """
        with self._connect() as conn, closing(conn.cursor()) as cur:
            cur.execute("SELECT stage, COUNT(*) AS n FROM requests GROUP BY stage")
            seen = {str(r["stage"]): int(r["n"]) for r in cur.fetchall()}
        return {stage.value: seen.get(stage.value, 0) for stage in Stage}

    def query_requests(
        self,
        *,
        stages: tuple[Stage, ...] = (),
        account_path: str | None = None,
        search: str | None = None,
        created_after: str | None = None,
        created_before: str | None = None,
        has_error: bool | None = None,
        sort: str = "created_at",
        descending: bool = True,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[RequestRow], int]:
        """A filtered page of requests, plus the **total matching count**.

        The total is the reason this exists beside ``list_requests`` rather than growing it: a
        paginated table needs to know how many rows it is showing a page *of*, and computing that by
        fetching everything and taking ``len()`` is exactly the scan the page size was meant to
        avoid. Both queries share one ``WHERE``, built once, so the count can never describe a
        different filter from the page.
        """
        clauses: list[str] = []
        params: list[Any] = []
        if stages:
            clauses.append(f"stage IN ({','.join('?' * len(stages))})")
            params.extend(s.value for s in stages)
        if account_path is not None:
            clauses.append("account_path = ?")
            params.append(account_path)
        if search:
            # CSP codes only. There is no partner name in this table -- identity lives in the mail
            # and in MySQL, never here -- so a free-text search would silently match nothing and
            # read as "no such partner" rather than "this store cannot answer that".
            clauses.append("csp_code LIKE ?")
            params.append(f"%{search.strip().upper()}%")
        if created_after:
            clauses.append("created_at >= ?")
            params.append(created_after)
        if created_before:
            clauses.append("created_at <= ?")
            params.append(created_before)
        if has_error is not None:
            clauses.append(
                "(last_error IS NOT NULL AND last_error != '')"
                if has_error
                else "(last_error IS NULL OR last_error = '')"
            )
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""

        if sort not in self.SORTABLE:
            raise ProvisionError(f"cannot sort requests by {sort!r}; try {sorted(self.SORTABLE)}")
        direction = "DESC" if descending else "ASC"

        with self._connect() as conn, closing(conn.cursor()) as cur:
            cur.execute(f"SELECT COUNT(*) AS n FROM requests{where}", tuple(params))
            total = int(cur.fetchone()["n"])
            cur.execute(
                # A second key on csp_code, so a page boundary is stable: `completed_at` is NULL for
                # every unfinished row, and SQLite is free to return ties in any order it likes --
                # which means the same row can appear on page 1 and page 2 of the same table.
                f"SELECT * FROM requests{where} ORDER BY {sort} {direction}, csp_code {direction} "
                "LIMIT ? OFFSET ?",
                (*params, limit, offset),
            )
            rows = cur.fetchall()
        return [self._row(r) for r in rows], total

    def recent_transitions(
        self, *, csp_code: str | None = None, limit: int = 50, offset: int = 0
    ) -> tuple[list[dict[str, Any]], int]:
        """The transitions log across every request, newest first -- the activity feed.

        ``transitions()`` above answers "what happened to this partner"; this answers "what has this
        service been doing", which is the question a dashboard opens with and which nothing could
        answer before. Ordered by ``id`` rather than ``at``: two transitions inside the same
        ``isoformat()`` microsecond are ordinary during a resume, and the autoincrement is the only
        key that keeps them in the order they actually occurred.
        """
        where = " WHERE csp_code = ?" if csp_code else ""
        params: tuple[Any, ...] = (csp_code,) if csp_code else ()
        with self._connect() as conn, closing(conn.cursor()) as cur:
            cur.execute(f"SELECT COUNT(*) AS n FROM transitions{where}", params)
            total = int(cur.fetchone()["n"])
            cur.execute(
                f"SELECT csp_code, from_stage, to_stage, at, note FROM transitions{where} "
                "ORDER BY id DESC LIMIT ? OFFSET ?",
                (*params, limit, offset),
            )
            return [dict(r) for r in cur.fetchall()], total

    def completed_since(self, since: str) -> int:
        """How many requests completed at or after ``since`` (ISO-8601 UTC).

        ``completed_at`` and not ``updated_at``: a COMPLETED row still gets its ``updated_at``
        bumped by a later ``record()``, so counting on that would report a partner as newly
        onboarded every time a reconciliation wrote a message id.
        """
        with self._connect() as conn, closing(conn.cursor()) as cur:
            cur.execute(
                "SELECT COUNT(*) AS n FROM requests WHERE completed_at IS NOT NULL "
                "AND completed_at >= ?",
                (since,),
            )
            return int(cur.fetchone()["n"])

    def period_counts(self, since: str) -> dict[str, int]:
        """What happened at or after ``since`` (ISO-8601 UTC), for the dashboard's period table.

        ``received`` counts requests by ``created_at``, ``credentials_shared`` by ``completed_at``
        (see ``completed_since`` for why not ``updated_at``), and ``ips_whitelisted`` counts
        standalone whitelist mails that actually added an IP.
        """
        with self._connect() as conn, closing(conn.cursor()) as cur:
            cur.execute("SELECT COUNT(*) AS n FROM requests WHERE created_at >= ?", (since,))
            received = int(cur.fetchone()["n"])
            cur.execute(
                "SELECT COUNT(*) AS n FROM requests WHERE completed_at IS NOT NULL "
                "AND completed_at >= ?",
                (since,),
            )
            shared = int(cur.fetchone()["n"])
            cur.execute(
                "SELECT COUNT(*) AS n FROM whitelist_requests WHERE outcome = 'added' AND at >= ?",
                (since,),
            )
            whitelisted = int(cur.fetchone()["n"])
        return {
            "received": received,
            "credentials_shared": shared,
            "ips_whitelisted": whitelisted,
        }

    def last_activity_at(self) -> str | None:
        """When anything last moved. ``None`` on an empty store."""
        with self._connect() as conn, closing(conn.cursor()) as cur:
            cur.execute("SELECT MAX(at) AS at FROM transitions")
            row = cur.fetchone()
        return str(row["at"]) if row and row["at"] else None

    def query_whitelist_requests(
        self,
        *,
        csp_code: str | None = None,
        outcome: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[dict[str, Any]], int]:
        """A page of standalone whitelist requests, newest first, plus the total.

        Newest first, unlike ``whitelist_requests_for``, which is oldest first because it reads as a
        history of one partner. This is a feed.
        """
        clauses: list[str] = []
        params: list[Any] = []
        if csp_code:
            clauses.append("csp_code = ?")
            params.append(csp_code.strip().upper())
        if outcome:
            clauses.append("outcome = ?")
            params.append(outcome)
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        with self._connect() as conn, closing(conn.cursor()) as cur:
            cur.execute(f"SELECT COUNT(*) AS n FROM whitelist_requests{where}", tuple(params))
            total = int(cur.fetchone()["n"])
            cur.execute(
                f"SELECT * FROM whitelist_requests{where} ORDER BY at DESC, gmail_message_id DESC "
                "LIMIT ? OFFSET ?",
                (*params, limit, offset),
            )
            return [dict(r) for r in cur.fetchall()], total

    def whitelist_outcome_counts(self) -> dict[str, int]:
        with self._connect() as conn, closing(conn.cursor()) as cur:
            cur.execute("SELECT outcome, COUNT(*) AS n FROM whitelist_requests GROUP BY outcome")
            return {str(r["outcome"]): int(r["n"]) for r in cur.fetchall()}

    def transitions(self, csp_code: str) -> list[dict[str, Any]]:
        with self._connect() as conn, closing(conn.cursor()) as cur:
            cur.execute(
                "SELECT from_stage, to_stage, at, note FROM transitions "
                "WHERE csp_code = ? ORDER BY id",
                (csp_code,),
            )
            return [dict(r) for r in cur.fetchall()]

    def is_message_processed(self, gmail_message_id: str) -> bool:
        with self._connect() as conn, closing(conn.cursor()) as cur:
            cur.execute(
                "SELECT 1 FROM processed_messages WHERE gmail_message_id = ?", (gmail_message_id,)
            )
            return cur.fetchone() is not None

    # -- standalone whitelist requests ---------------------------------------------------------

    def whitelist_request(self, gmail_message_id: str) -> dict[str, Any] | None:
        """One recorded whitelist request, or ``None`` if this mail has not been handled."""
        with self._connect() as conn, closing(conn.cursor()) as cur:
            cur.execute(
                "SELECT * FROM whitelist_requests WHERE gmail_message_id = ?", (gmail_message_id,)
            )
            row = cur.fetchone()
            return dict(row) if row else None

    def is_whitelist_request_settled(self, gmail_message_id: str) -> bool:
        """True once this mail's whitelist request has an outcome no later run should revisit.

        See ``WHITELIST_SETTLED_OUTCOMES``.  Read by ``Pipeline.unprocessed`` before any browser
        opens and by ``Pipeline._process_whitelist`` before any portal call.
        """
        row = self.whitelist_request(gmail_message_id)
        return row is not None and row["outcome"] in WHITELIST_SETTLED_OUTCOMES

    def whitelist_requests_for(self, csp_code: str) -> list[dict[str, Any]]:
        """Every whitelist request recorded against one partner, oldest first.

        A list rather than a row: the same CSP code may send several over time, which is exactly
        the case ``requests`` is keyed to forbid.
        """
        with self._connect() as conn, closing(conn.cursor()) as cur:
            cur.execute(
                "SELECT * FROM whitelist_requests WHERE csp_code = ? ORDER BY at", (csp_code,)
            )
            return [dict(r) for r in cur.fetchall()]

    def record_whitelist_request(
        self,
        *,
        gmail_message_id: str,
        csp_code: str,
        ips_requested: tuple[str, ...],
        ips_added: tuple[str, ...] = (),
        outcome: str,
        application_id: str | None = None,
        detail: str = "",
    ) -> None:
        """Write the outcome of one whitelist request.

        An upsert: re-running the same mail after a failure must update the row rather than raise
        on the primary key. That is safe here in a way it would not be in ``requests``, because
        nothing irreversible is keyed on it -- ``add_referrer_filter`` is already idempotent.

        **A settled row is never overwritten.**  This was ``INSERT OR REPLACE`` until 2026-09-24,
        and the second run over a mail already handled found its IP present, recorded
        ``already_present`` with an empty ``ips_added``, and replaced ``added 103.50.60.10`` --
        the one record of what this service wrote to a live allowlist. The ``WHERE`` on the
        conflict branch makes that unreachable from any caller, ``bin/whitelist_ip.py`` included,
        rather than relying on every caller checking first; ``blocked`` and ``failed`` rows stay
        writable so a retry can still settle them.
        """
        settled = ",".join(f"'{o}'" for o in sorted(WHITELIST_SETTLED_OUTCOMES))
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO whitelist_requests "
                "(gmail_message_id, csp_code, application_id, ips_requested, ips_added, "
                " outcome, detail, at) VALUES (?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(gmail_message_id) DO UPDATE SET "
                " csp_code = excluded.csp_code, application_id = excluded.application_id, "
                " ips_requested = excluded.ips_requested, ips_added = excluded.ips_added, "
                " outcome = excluded.outcome, detail = excluded.detail, at = excluded.at "
                f"WHERE whitelist_requests.outcome NOT IN ({settled})",
                (
                    gmail_message_id,
                    csp_code,
                    application_id,
                    ",".join(ips_requested),
                    ",".join(ips_added),
                    outcome,
                    detail[:500],
                    _now(),
                ),
            )

    # -- writes ------------------------------------------------------------------------------

    def begin(self, csp_code: str, message: IncomingMessage) -> RequestRow:
        """Insert at ``NEW``, or return the existing row untouched.

        Idempotent by design: re-running the pipeline on the same email must be a safe no-op or a
        resume, never a second start (INV-2).
        """
        existing = self.get(csp_code)
        if existing is not None:
            return existing
        now = _now()
        try:
            self._insert_new(csp_code, message, now)
        except ProvisionError:
            # The UNIQUE constraint fired, which means a concurrent run inserted it between our
            # get() and our INSERT. That is INV-2 working, not a failure: the other process owns
            # this request, so return its row rather than competing for it.
            existing = self.get(csp_code)
            if existing is None:
                raise
            return existing
        row = self.get(csp_code)
        assert row is not None
        return row

    def _insert_new(self, csp_code: str, message: IncomingMessage, now: str) -> None:
        with self._transaction() as conn:
            conn.execute(
                "INSERT INTO requests (csp_code, stage, gmail_message_id, gmail_thread_id, "
                "rfc822_message_id, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    csp_code,
                    Stage.NEW.value,
                    message.message_id,
                    message.thread_id,
                    message.rfc822_message_id,
                    now,
                    now,
                ),
            )
            conn.execute(
                "INSERT INTO transitions (csp_code, from_stage, to_stage, at, note) "
                "VALUES (?, ?, ?, ?, ?)",
                (csp_code, None, Stage.NEW.value, now, "request created"),
            )

    def mark_message_processed(self, gmail_message_id: str, csp_code: str) -> None:
        with self._connect() as conn:
            conn.execute(
                "INSERT OR IGNORE INTO processed_messages (gmail_message_id, csp_code, at) "
                "VALUES (?, ?, ?)",
                (gmail_message_id, csp_code, _now()),
            )

    def advance(
        self,
        csp_code: str,
        to_stage: Stage,
        *,
        note: str | None = None,
        **fields: str | None,
    ) -> RequestRow:
        """Move a request to ``to_stage``, validating the transition first.

        Extra keyword arguments write the columns named in ``UPDATABLE``.  An unrecognised name
        raises rather than being ignored -- a typo'd field is how a draft id goes missing.
        """
        current = self.get(csp_code)
        if current is None:
            raise ProvisionError(f"no request in state for CSP code {csp_code}", csp_code=csp_code)

        allowed = LEGAL.get(current.stage, frozenset())
        if to_stage not in allowed:
            raise ProvisionError(
                f"illegal transition {current.stage.value} -> {to_stage.value}; "
                f"permitted: {sorted(s.value for s in allowed) or 'none (terminal)'}",
                stage=current.stage.value,
                csp_code=csp_code,
            )

        unknown = set(fields) - UPDATABLE
        if unknown:
            raise ProvisionError(
                f"cannot write unknown state columns: {sorted(unknown)}", csp_code=csp_code
            )

        now = _now()
        assignments = ["stage = ?", "updated_at = ?"]
        params: list[Any] = [to_stage.value, now]
        for key, value in fields.items():
            assignments.append(f"{key} = ?")
            params.append(REDACTOR.scrub(value) if key == "last_error" and value else value)
        if to_stage is Stage.COMPLETED:
            assignments.append("completed_at = ?")
            params.append(now)
        params.append(csp_code)

        with self._transaction() as conn:
            conn.execute(
                f"UPDATE requests SET {', '.join(assignments)} WHERE csp_code = ?", params
            )
            conn.execute(
                "INSERT INTO transitions (csp_code, from_stage, to_stage, at, note) "
                "VALUES (?, ?, ?, ?, ?)",
                (
                    csp_code,
                    current.stage.value,
                    to_stage.value,
                    now,
                    REDACTOR.scrub(note) if note else None,
                ),
            )
        row = self.get(csp_code)
        assert row is not None
        return row

    def record(self, csp_code: str, **fields: str | None) -> RequestRow:
        """Write columns without moving the stage.

        Direct send needs this.  "The credential mail went out" is a fact about a mail, not a step
        on the happy path: the stage is already ``CREDS_SENT`` by the time the send happens, and
        ``CREDS_SENT -> CREDS_SENT`` is deliberately illegal precisely so a re-send cannot be
        expressed as a transition.  Folding the id into the next ``advance()`` instead was the old
        shape's bug -- it made recording conditional on rank, so a row already at ``COMPLETED``
        recorded nothing.

        Same ``UPDATABLE`` check as ``advance``: an unknown column raises rather than being
        silently dropped, because a typo'd field name is how proof-of-send goes missing.
        """
        if not fields:
            raise ProvisionError("record() needs at least one column to write", csp_code=csp_code)
        unknown = set(fields) - UPDATABLE
        if unknown:
            raise ProvisionError(
                f"cannot write unknown state columns: {sorted(unknown)}", csp_code=csp_code
            )
        if self.get(csp_code) is None:
            raise ProvisionError(f"no request in state for CSP code {csp_code}", csp_code=csp_code)

        assignments = ["updated_at = ?"]
        params: list[Any] = [_now()]
        for key, value in fields.items():
            assignments.append(f"{key} = ?")
            params.append(REDACTOR.scrub(value) if key == "last_error" and value else value)
        params.append(csp_code)

        with self._connect() as conn:
            conn.execute(
                f"UPDATE requests SET {', '.join(assignments)} WHERE csp_code = ?", params
            )
        row = self.get(csp_code)
        assert row is not None
        return row

    def fail(self, csp_code: str, error: str, *, retryable: bool) -> RequestRow:
        """Record a failure, incrementing the attempt count.  Parks the row once the cap is hit.

        The error string is scrubbed before storage -- exception text routinely carries the very
        credential that caused the failure (INV-3).

        **``attempts >= max_attempts`` writes ``PARKED``, not ``FAILED``** (audit A14). Before this,
        ``attempts`` was incremented and never compared, so a ``FAILED`` row stayed eligible for
        every future run -- survivable while runs were manual, and not survivable hourly: each
        pickup launches Chromium and logs into the *shared* 3scale account, and repeated failed
        logins lock it for every partner, not just the failing one.
        """
        current = self.get(csp_code)
        if current is None:
            raise ProvisionError(f"no request in state for CSP code {csp_code}", csp_code=csp_code)
        if not LEGAL[current.stage]:
            # A terminal stage -- COMPLETED, QUARANTINED, IGNORED, PARKED -- is left exactly as it is.
            # `fail()` is called from exception handlers and must never make things worse.
            #
            # It guarded PARKED alone until 2026-09-22, and wrote the raw UPDATE below for everything
            # else without consulting LEGAL -- so `fail()` on a COMPLETED row returned FAILED, a
            # terminal row reopened. Reachable: `_process_parsed` calls `begin()` before its
            # COMPLETED early-return, so one SQLite busy there is a TransientError, then `fail()`,
            # then a finished partner walking back into the resume path. QUARANTINED is the sharper
            # case: it has no escape by design, and this was one. Read off the table rather than
            # listed, so a terminal stage added later is covered without anyone remembering.
            return current
        scrubbed = REDACTOR.scrub(error)
        now = _now()
        attempts = current.attempts + 1
        parked = attempts >= self.max_attempts
        to_stage = Stage.PARKED if parked else Stage.FAILED
        note = f"retryable={retryable}"
        if parked:
            note = f"attempts {attempts} >= max_attempts {self.max_attempts}; parked for a human"
        with self._transaction() as conn:
            conn.execute(
                "UPDATE requests SET stage = ?, attempts = ?, last_error = ?, "
                "updated_at = ? WHERE csp_code = ?",
                (to_stage.value, attempts, scrubbed, now, csp_code),
            )
            conn.execute(
                "INSERT INTO transitions (csp_code, from_stage, to_stage, at, note) "
                "VALUES (?, ?, ?, ?, ?)",
                (csp_code, current.stage.value, to_stage.value, now, note),
            )
        if parked and retryable:
            # M5, the minimum: park the row -- the cap is what keeps repeated failed 3scale logins
            # from locking the SHARED account, and it stays -- but say loudly that what used the
            # last attempt was transient. A refused SSH hop, a Gmail 503 and a broken config each
            # cost one attempt alike, so three ticks of a 45-minute tunnel outage park a request
            # that nothing will ever pick up again, and until now the only trace was a stage.
            # Counting transient failures separately is the real fix and an owner decision: a
            # 3scale login timeout is also transient, so not counting those weakens the lockout
            # guard this cap exists for.
            log.warning(
                "request parked by a transient failure -- a human must revive it",
                extra={
                    "event": "parked_on_transient",
                    "needs_human": True,
                    "csp_code": csp_code,
                    "attempts": attempts,
                    "error": scrubbed[:400],
                },
            )
        row = self.get(csp_code)
        assert row is not None
        return row

    def seed_completed(
        self,
        csp_code: str,
        message: IncomingMessage,
        *,
        credentials_message_id: str,
        reply_message_id: str,
        note: str,
    ) -> RequestRow:
        """Record a request this pipeline did not run: mails already sent, outside our observation.

        Needed because the store is the only thing standing between a scheduled run and a second
        credential mail, and it did not exist when these requests were handled. Every transition is
        walked LEGALLY -- ``NEW -> ... -> CREDS_SENT -> COMPLETED``, or ``FAILED -> KEY_HARVESTED ->
        ...`` for a row that already exists -- so no privileged write path is introduced. ``FAILED ->
        COMPLETED`` stays illegal, as designed.

        Every transition carries ``note`` saying the row was seeded rather than observed. Without
        that the transitions log would claim the account was created and the application accepted at
        seed time, which is a more convincing lie than a missing row.

        Both message ids are REQUIRED. A ``COMPLETED`` row with no proof of send is the same class of
        falsehood this exists to correct, and INV-7 reads exactly those columns.
        """
        if not credentials_message_id or not reply_message_id:
            raise ProvisionError(
                f"refusing to seed {csp_code} as COMPLETED without both message ids -- a completed "
                "row with no proof of send is what this function exists to stop",
                csp_code=csp_code,
            )

        current = self.get(csp_code)
        if current is None:
            self.begin(csp_code, message)
            path = [
                Stage.PARSED,
                Stage.DB_RESOLVED,
                # REUSED, never CREATED: we did not create this account, and the create path must
                # stay unreachable for it.
                Stage.ACCOUNT_REUSED,
                Stage.APP_ACCEPTED,
                Stage.WHITELISTED,
                Stage.KEY_HARVESTED,
            ]
        elif current.stage is Stage.COMPLETED:
            # Already terminal; just make sure the proof of send is on it.
            return self.record(
                csp_code,
                credentials_message_id=credentials_message_id,
                reply_message_id=reply_message_id,
            )
        elif current.stage is Stage.FAILED:
            # 24450001's shape: it completed, then something knocked it into FAILED. KEY_HARVESTED is
            # the reachable re-entry point -- the same one `_resume_from_failed` uses.
            path = [Stage.KEY_HARVESTED]
        else:
            raise ProvisionError(
                f"cannot seed {csp_code}: it is {current.stage.value}. Seeding is for requests this "
                "pipeline never ran, or for a FAILED row that actually completed",
                stage=current.stage.value,
                csp_code=csp_code,
            )

        for stage in path:
            if rank(self.get(csp_code).stage) < rank(stage):  # type: ignore[union-attr]
                self.advance(csp_code, stage, note=note)
        self.advance(
            csp_code,
            Stage.CREDS_SENT,
            note=note,
            credentials_message_id=credentials_message_id,
        )
        self.record(csp_code, reply_message_id=reply_message_id)
        return self.advance(csp_code, Stage.COMPLETED, note=note)

    def block(self, csp_code: str, reason: str) -> RequestRow:
        """A gate refused.  Routine, and the *first* refusal is NOT counted as an attempt.

        ``ConfigError`` is permanently non-retryable -- no amount of waiting adds a variable to
        ``.env`` -- so spending the attempt budget on a deterministic refusal achieves nothing but
        noise. Routing it straight here removes the A14 amplifier at source: under the cron division
        of labour every new-account partner refuses at ``ALLOW_ACCOUNT_CREATION``, and that must be
        a work queue entry rather than three failed runs and a page.

        **A re-block does count**, and that asymmetry is the whole design. The first refusal parks
        the request in a work queue at ``attempts=0``, costing nothing. Once an operator opens the
        gate, the row retries; if it meets a *still*-shut gate it re-blocks and burns an attempt, so
        a permanently-gated request converges on ``PARKED`` instead of launching Chromium against
        the shared 3scale account every hour forever -- which is the A14 lock-out this file exists
        to prevent. Counting the first refusal too would park every queued partner after three runs
        and destroy the work queue.
        """
        current = self.get(csp_code)
        if current is None:
            raise ProvisionError(f"no request in state for CSP code {csp_code}", csp_code=csp_code)
        scrubbed = REDACTOR.scrub(reason)
        if current.stage is not Stage.BLOCKED:
            return self.advance(
                csp_code, Stage.BLOCKED, note="blocked by a gate", last_error=scrubbed
            )
        # `attempts` is not in UPDATABLE, so this writes the row directly, exactly as `fail()` does.
        attempts = current.attempts + 1
        parked = attempts >= self.max_attempts
        to_stage = Stage.PARKED if parked else Stage.BLOCKED
        note = (
            f"re-blocked {attempts}x by the same gate; parked for a human"
            if parked
            else f"blocked by a gate again (attempt {attempts})"
        )
        now = _now()
        with self._transaction() as conn:
            conn.execute(
                "UPDATE requests SET stage = ?, attempts = ?, last_error = ?, "
                "updated_at = ? WHERE csp_code = ?",
                (to_stage.value, attempts, scrubbed, now, csp_code),
            )
            conn.execute(
                "INSERT INTO transitions (csp_code, from_stage, to_stage, at, note) "
                "VALUES (?, ?, ?, ?, ?)",
                (csp_code, Stage.BLOCKED.value, to_stage.value, now, note),
            )
        row = self.get(csp_code)
        assert row is not None
        return row

    def revive(self, csp_code: str) -> RequestRow:
        """Move a ``PARKED`` row back to ``FAILED`` and reset its attempts.  Operator action only.

        ``PARKED -> FAILED`` is deliberately absent from ``LEGAL``: parking exists to stop the
        pipeline resuming something by itself, so the one edge out of it is written here rather than
        being reachable through ``advance()``. Resetting ``attempts`` is the point -- without it the
        row would re-park on its first failure.

        Not offered for ``BLOCKED``: that clears by changing the gate in ``.env`` and re-running,
        which the normal path already handles.

        Not offered for ``QUARANTINED`` either, and that is the sharper of the two refusals. A
        parked row failed three times at something that might work on the fourth; a quarantined row
        met an ambiguity the pipeline refuses to resolve, and reviving it asks the pipeline to guess
        which partner a credential mail belongs to. The transition written below hardcodes
        ``PARKED`` as its ``from_stage``, so any widening here also has to stop this method
        recording an audit entry that never happened.
        """
        current = self.get(csp_code)
        if current is None:
            raise ProvisionError(f"no request in state for CSP code {csp_code}", csp_code=csp_code)
        if current.stage is not Stage.PARKED:
            raise ProvisionError(
                f"cannot revive {csp_code}: it is {current.stage.value}, not PARKED",
                stage=current.stage.value,
                csp_code=csp_code,
            )
        now = _now()
        with self._transaction() as conn:
            conn.execute(
                "UPDATE requests SET stage = ?, attempts = 0, updated_at = ? WHERE csp_code = ?",
                (Stage.FAILED.value, now, csp_code),
            )
            conn.execute(
                "INSERT INTO transitions (csp_code, from_stage, to_stage, at, note) "
                "VALUES (?, ?, ?, ?, ?)",
                (csp_code, Stage.PARKED.value, Stage.FAILED.value, now, "revived by an operator"),
            )
        row = self.get(csp_code)
        assert row is not None
        return row

    def quarantine(self, csp_code: str, reason: str) -> RequestRow:
        """Park a request for a human.  Terminal: nothing auto-resumes from here (INV-4)."""
        return self.advance(
            csp_code, Stage.QUARANTINED, note="quarantined", last_error=REDACTOR.scrub(reason)
        )


def last_successful_stage(transitions: list[dict[str, Any]]) -> Stage:
    """The furthest happy-path stage a request actually reached.

    Read from the transitions log rather than inferred, because ``FAILED`` erases the current stage
    but not the history -- and resuming needs to know where to re-enter.
    """
    best = Stage.NEW
    for entry in transitions:
        try:
            stage = Stage(entry["to_stage"])
        except ValueError:  # pragma: no cover - a stage removed from the enum
            continue
        if rank(stage) > rank(best):
            best = stage
    return best
