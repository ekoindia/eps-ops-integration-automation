from __future__ import annotations

import logging
import sqlite3
from pathlib import Path

import pytest

from eko_provision.errors import ProvisionError
from eko_provision.models import IncomingMessage, Stage
from eko_provision.redact import REDACTOR
from eko_provision.state import LEGAL, SCHEMA_VERSION, StateStore, fingerprint

from ..conftest import SENTINEL

CSP = "41570001"


def _walk_to(store: StateStore, message: IncomingMessage, target: Stage) -> None:
    """Advance through the happy path until ``target`` is the current stage."""
    store.begin(CSP, message)
    path = [
        Stage.PARSED,
        Stage.DB_RESOLVED,
        Stage.ACCOUNT_CREATED,
        Stage.APP_ACCEPTED,
        Stage.WHITELISTED,
        Stage.KEY_HARVESTED,
        Stage.CREDS_SENT,
        Stage.COMPLETED,
    ]
    for stage in path:
        if store.get(CSP) is not None and store.get(CSP).stage is target:  # type: ignore[union-attr]
            return
        store.advance(CSP, stage)


# -- schema / setup -----------------------------------------------------------------------------


def test_creates_parent_directories(tmp_path: Path) -> None:
    store = StateStore(tmp_path / "deep" / "nested" / "state.sqlite3")
    assert store.path.exists()


def test_schema_is_idempotent(tmp_path: Path) -> None:
    path = tmp_path / "state.sqlite3"
    StateStore(path)
    StateStore(path)  # must not raise on re-application


# -- migration to the direct-send schema --------------------------------------------------------

#: The `requests` table exactly as it was before direct send: no message-id columns, and the stage
#: still spelled DRAFT_CREDS_CREATED. Written by hand rather than generated, because the point is to
#: test against the shape three real production rows are actually in.
_OLD_SCHEMA = """
CREATE TABLE requests (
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
    credentials_draft_id      TEXT,
    reply_draft_id            TEXT,
    attempts                  INTEGER NOT NULL DEFAULT 0,
    last_error                TEXT,
    created_at                TEXT NOT NULL,
    updated_at                TEXT NOT NULL,
    completed_at              TEXT
);
CREATE TABLE transitions (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    csp_code   TEXT NOT NULL REFERENCES requests(csp_code),
    from_stage TEXT,
    to_stage   TEXT NOT NULL,
    at         TEXT NOT NULL,
    note       TEXT
);
CREATE TABLE processed_messages (
    gmail_message_id TEXT PRIMARY KEY NOT NULL,
    csp_code         TEXT NOT NULL,
    at               TEXT NOT NULL
);
"""


def _old_shape_db(path: Path) -> None:
    with sqlite3.connect(path) as conn:
        conn.executescript(_OLD_SCHEMA)
        conn.execute(
            "INSERT INTO requests (csp_code, stage, credentials_draft_id, reply_draft_id, "
            "created_at, updated_at) VALUES (?,?,?,?,?,?)",
            (CSP, "DRAFT_CREDS_CREATED", "draft-old-1", "draft-old-2", "then", "then"),
        )
        conn.execute(
            "INSERT INTO transitions (csp_code, from_stage, to_stage, at) VALUES (?,?,?,?)",
            (CSP, "KEY_HARVESTED", "DRAFT_CREDS_CREATED", "then"),
        )


def test_migration_adds_the_message_id_columns(tmp_path: Path) -> None:
    path = tmp_path / "old.sqlite3"
    _old_shape_db(path)
    store = StateStore(path)
    row = store.get(CSP)
    assert row is not None
    assert row.credentials_message_id is None
    assert row.reply_message_id is None
    # The draft ids survive: they are the handles that let a historic mail still be sent.
    assert row.credentials_draft_id == "draft-old-1"


def test_migration_renames_the_historic_stage(tmp_path: Path) -> None:
    """Without the UPDATE, reading any of the three real rows raises.

    ``Stage("DRAFT_CREDS_CREATED")`` no longer exists, so ``RequestRow.model_validate`` fails and
    ``status --csp-code`` -- the one command an operator runs on a historic request -- crashes.
    """
    path = tmp_path / "old.sqlite3"
    _old_shape_db(path)
    store = StateStore(path)
    row = store.get(CSP)
    assert row is not None
    assert row.stage is Stage.CREDS_SENT
    # The transitions log is history and `status` renders it, so it migrates too.
    assert [entry["to_stage"] for entry in store.transitions(CSP)] == ["CREDS_SENT"]


def test_migration_is_idempotent(tmp_path: Path) -> None:
    """Re-opening must not try to ALTER a column that now exists."""
    path = tmp_path / "old.sqlite3"
    _old_shape_db(path)
    StateStore(path)
    StateStore(path)
    with sqlite3.connect(path) as conn:
        assert int(conn.execute("PRAGMA user_version").fetchone()[0]) == SCHEMA_VERSION


def test_a_fresh_store_is_already_at_the_current_version(tmp_path: Path) -> None:
    StateStore(tmp_path / "fresh.sqlite3")
    with sqlite3.connect(tmp_path / "fresh.sqlite3") as conn:
        assert int(conn.execute("PRAGMA user_version").fetchone()[0]) == SCHEMA_VERSION


# -- begin --------------------------------------------------------------------------------------


def test_begin_inserts_at_new(store: StateStore, message: IncomingMessage) -> None:
    row = store.begin(CSP, message)
    assert row.stage is Stage.NEW
    assert row.gmail_message_id == "gmail-msg-1"
    assert row.gmail_thread_id == "gmail-thread-1"
    assert row.attempts == 0
    assert row.completed_at is None


def test_begin_twice_yields_one_row(store: StateStore, message: IncomingMessage) -> None:
    """Re-running the pipeline on the same email must be a no-op, not a second start (INV-2)."""
    first = store.begin(CSP, message)
    second = store.begin(CSP, message)
    assert first.created_at == second.created_at
    assert len(store.list_requests()) == 1


def test_begin_records_an_initial_transition(store: StateStore, message: IncomingMessage) -> None:
    store.begin(CSP, message)
    assert [t["to_stage"] for t in store.transitions(CSP)] == ["NEW"]


def test_get_missing_is_none(store: StateStore) -> None:
    assert store.get("99999999") is None


# -- INV-2: the structural backstop -------------------------------------------------------------


def test_duplicate_csp_insert_raises_at_the_database(
    store: StateStore, message: IncomingMessage
) -> None:
    """The PRIMARY KEY is what makes duplicate provisioning impossible even if the logic above
    is wrong. Asserted directly against the raw connection, bypassing begin()."""
    store.begin(CSP, message)
    with sqlite3.connect(store.path) as conn, pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "INSERT INTO requests (csp_code, stage, created_at, updated_at) VALUES (?,?,?,?)",
            (CSP, Stage.NEW.value, "now", "now"),
        )


# -- transitions --------------------------------------------------------------------------------


def test_full_happy_path(store: StateStore, message: IncomingMessage) -> None:
    store.begin(CSP, message)
    for stage in (
        Stage.PARSED,
        Stage.DB_RESOLVED,
        Stage.ACCOUNT_CREATED,
        Stage.APP_ACCEPTED,
        Stage.WHITELISTED,
        Stage.KEY_HARVESTED,
        Stage.CREDS_SENT,
        Stage.COMPLETED,
    ):
        row = store.advance(CSP, stage)
        assert row.stage is stage


def test_reuse_path_also_reaches_completed(store: StateStore, message: IncomingMessage) -> None:
    store.begin(CSP, message)
    store.advance(CSP, Stage.PARSED)
    store.advance(CSP, Stage.DB_RESOLVED)
    store.advance(CSP, Stage.ACCOUNT_REUSED, account_path="reused")
    store.advance(CSP, Stage.APP_ACCEPTED)
    store.advance(CSP, Stage.WHITELISTED)
    store.advance(CSP, Stage.KEY_HARVESTED)
    store.advance(CSP, Stage.CREDS_SENT)
    assert store.advance(CSP, Stage.COMPLETED).stage is Stage.COMPLETED


@pytest.mark.parametrize(
    ("reach", "illegal"),
    [
        (Stage.NEW, Stage.COMPLETED),
        (Stage.NEW, Stage.DB_RESOLVED),
        (Stage.DB_RESOLVED, Stage.COMPLETED),
        (Stage.DB_RESOLVED, Stage.KEY_HARVESTED),
        (Stage.APP_ACCEPTED, Stage.COMPLETED),
        (Stage.KEY_HARVESTED, Stage.COMPLETED),
    ],
)
def test_illegal_transitions_rejected(
    store: StateStore, message: IncomingMessage, reach: Stage, illegal: Stage
) -> None:
    """INV-5: COMPLETED is reachable only from CREDS_SENT, so a request cannot be
    marked done before both drafts exist."""
    _walk_to(store, message, reach)
    with pytest.raises(ProvisionError, match="illegal transition"):
        store.advance(CSP, illegal)


def test_completed_is_terminal(store: StateStore, message: IncomingMessage) -> None:
    _walk_to(store, message, Stage.COMPLETED)
    with pytest.raises(ProvisionError, match="terminal"):
        store.advance(CSP, Stage.PARSED)


def test_quarantined_is_terminal(store: StateStore, message: IncomingMessage) -> None:
    store.begin(CSP, message)
    store.quarantine(CSP, "CSP mismatch")
    with pytest.raises(ProvisionError, match="terminal"):
        store.advance(CSP, Stage.PARSED)


def test_key_harvested_may_repeat(store: StateStore, message: IncomingMessage) -> None:
    """The User Key is never persisted, so a resume re-reads it from 3scale -- read-only and
    idempotent. See docs/PLAN.md section 5."""
    _walk_to(store, message, Stage.KEY_HARVESTED)
    assert store.advance(CSP, Stage.KEY_HARVESTED).stage is Stage.KEY_HARVESTED


def test_creds_sent_may_not_repeat(store: StateStore, message: IncomingMessage) -> None:
    """The deliberate opposite of the KEY_HARVESTED self-loop directly above.

    Re-reading a User Key is read-only and idempotent, so repeating it is safe. Sending is neither:
    CREDS_SENT -> CREDS_SENT would mean mailing a partner their live production credentials a
    second time. If someone "fixes the inconsistency" between these two tests, this is the one that
    must win.
    """
    _walk_to(store, message, Stage.CREDS_SENT)
    with pytest.raises(ProvisionError, match="illegal transition"):
        store.advance(CSP, Stage.CREDS_SENT)


def test_failed_cannot_return_to_the_send_stage(
    store: StateStore, message: IncomingMessage
) -> None:
    """A FAILED row must not walk back onto the send stage.

    ``_resume_from_failed`` re-enters at KEY_HARVESTED instead, and lets the recorded message id
    decide whether anything still needs sending.
    """
    _walk_to(store, message, Stage.CREDS_SENT)
    store.fail(CSP, "boom", retryable=True)
    with pytest.raises(ProvisionError, match="illegal transition"):
        store.advance(CSP, Stage.CREDS_SENT)


def test_record_writes_without_moving_the_stage(
    store: StateStore, message: IncomingMessage
) -> None:
    """Proof of send is a fact about a mail, not a step on the happy path."""
    _walk_to(store, message, Stage.CREDS_SENT)
    row = store.record(CSP, credentials_message_id="sent-1")
    assert row.stage is Stage.CREDS_SENT
    assert row.credentials_message_id == "sent-1"
    # No transition is logged: nothing moved.
    assert [entry["to_stage"] for entry in store.transitions(CSP)][-1] == "CREDS_SENT"


def test_record_rejects_an_unknown_column(store: StateStore, message: IncomingMessage) -> None:
    """A typo'd column name is how proof-of-send goes missing, so it raises rather than no-ops."""
    store.begin(CSP, message)
    with pytest.raises(ProvisionError, match="unknown state columns"):
        store.record(CSP, credentials_msg_id="sent-1")


def test_failed_cannot_return_to_new(store: StateStore, message: IncomingMessage) -> None:
    store.begin(CSP, message)
    store.fail(CSP, "boom", retryable=True)
    with pytest.raises(ProvisionError, match="illegal transition"):
        store.advance(CSP, Stage.NEW)


def test_failed_cannot_return_to_account_creation(
    store: StateStore, message: IncomingMessage
) -> None:
    """Once an account exists, the CREATE path must be unreachable (INV-2)."""
    store.begin(CSP, message)
    store.fail(CSP, "boom", retryable=True)
    with pytest.raises(ProvisionError, match="illegal transition"):
        store.advance(CSP, Stage.ACCOUNT_CREATED)


def test_failed_may_resume_as_account_reused(
    store: StateStore, message: IncomingMessage
) -> None:
    """ACCOUNT_REUSED is permitted from FAILED, and ACCOUNT_CREATED is not.

    A failure right after account creation has to be resumable, and by then the account genuinely
    exists -- so "reused" is the accurate stage. Forbidding both left such a request stuck: it
    matched no stage gate, skipped Accept and the credential draft, and then died on
    FAILED -> COMPLETED.
    """
    store.begin(CSP, message)
    store.fail(CSP, "crashed just after creating the account", retryable=True)
    assert store.advance(CSP, Stage.ACCOUNT_REUSED).stage is Stage.ACCOUNT_REUSED


def test_failed_can_resume_mid_pipeline(store: StateStore, message: IncomingMessage) -> None:
    _walk_to(store, message, Stage.KEY_HARVESTED)
    store.fail(CSP, "draft creation failed", retryable=True)
    assert store.advance(CSP, Stage.KEY_HARVESTED).stage is Stage.KEY_HARVESTED


def test_advance_on_unknown_csp_raises(store: StateStore) -> None:
    with pytest.raises(ProvisionError, match="no request in state"):
        store.advance("00000000", Stage.PARSED)


def test_legal_table_covers_every_stage() -> None:
    assert set(LEGAL) == set(Stage)


# -- field writes -------------------------------------------------------------------------------


def test_advance_writes_permitted_fields(store: StateStore, message: IncomingMessage) -> None:
    store.begin(CSP, message)
    store.advance(CSP, Stage.PARSED)
    store.advance(CSP, Stage.DB_RESOLVED)
    row = store.advance(
        CSP,
        Stage.ACCOUNT_CREATED,
        threescale_account_id="acct-1",
        threescale_application_id="app-1",
        account_path="created",
        password_fingerprint=fingerprint("generated-password"),
    )
    assert row.threescale_account_id == "acct-1"
    assert row.account_path == "created"
    assert row.password_fingerprint == fingerprint("generated-password")


def test_unknown_field_is_rejected_not_ignored(
    store: StateStore, message: IncomingMessage
) -> None:
    """A typo'd column name is how a draft id silently goes missing."""
    store.begin(CSP, message)
    with pytest.raises(ProvisionError, match="unknown state columns"):
        store.advance(CSP, Stage.PARSED, threescale_acount_id="typo")


def test_account_path_check_constraint(store: StateStore, message: IncomingMessage) -> None:
    """The CHECK still fires, but as a ProvisionError -- a raw sqlite3 error would escape the
    pipeline's handlers and kill the whole poll cycle."""
    store.begin(CSP, message)
    store.advance(CSP, Stage.PARSED)
    store.advance(CSP, Stage.DB_RESOLVED)
    with pytest.raises(ProvisionError, match="CHECK constraint failed"):
        store.advance(CSP, Stage.ACCOUNT_CREATED, account_path="invented")


def test_completed_at_set_only_at_completion(store: StateStore, message: IncomingMessage) -> None:
    _walk_to(store, message, Stage.CREDS_SENT)
    assert store.get(CSP).completed_at is None  # type: ignore[union-attr]
    assert store.advance(CSP, Stage.COMPLETED).completed_at is not None


def test_each_advance_appends_exactly_one_transition(
    store: StateStore, message: IncomingMessage
) -> None:
    store.begin(CSP, message)
    store.advance(CSP, Stage.PARSED)
    store.advance(CSP, Stage.DB_RESOLVED)
    assert [t["to_stage"] for t in store.transitions(CSP)] == ["NEW", "PARSED", "DB_RESOLVED"]


# -- fail / quarantine --------------------------------------------------------------------------


def test_fail_increments_attempts(store: StateStore, message: IncomingMessage) -> None:
    store.begin(CSP, message)
    assert store.fail(CSP, "one", retryable=True).attempts == 1
    store.advance(CSP, Stage.PARSED)
    assert store.fail(CSP, "two", retryable=True).attempts == 2


# -- A14: the attempt cap -----------------------------------------------------------------------


def test_D_attempts_unbounded(tmp_path: Path, message: IncomingMessage) -> None:
    """Audit A14, now fixed. Named as the audit named it, so the reference still resolves.

    This never existed as a test -- ``docs/AUDIT.md`` cited it as an ad-hoc repro that had been run
    by hand, which is why nothing caught the regression it described. The old behaviour: ten failing
    runs left ``attempts == 10`` with ``max_attempts == 3`` and the row still in ``FAILED``, eligible
    for an eleventh. Survivable while every run was manual; under an hourly cron each pickup launches
    Chromium and logs into the *shared* 3scale account, and repeated failed logins lock it for every
    partner.
    """
    store = StateStore(tmp_path / "state.sqlite3", max_attempts=3)
    store.begin(CSP, message)
    for _ in range(10):
        row = store.fail(CSP, "boom", retryable=True)

    assert row.attempts == 3, "attempts must stop at the cap, not keep climbing"
    assert row.stage is Stage.PARKED, "a row at the cap must be parked, not left eligible"


def test_the_last_attempt_before_the_cap_still_retries(
    tmp_path: Path, message: IncomingMessage
) -> None:
    """The boundary. An off-by-one here either wastes an attempt or parks one too early."""
    store = StateStore(tmp_path / "state.sqlite3", max_attempts=3)
    store.begin(CSP, message)
    assert store.fail(CSP, "1", retryable=True).stage is Stage.FAILED
    assert store.fail(CSP, "2", retryable=True).stage is Stage.FAILED
    assert store.fail(CSP, "3", retryable=True).stage is Stage.PARKED


def test_parked_is_terminal(tmp_path: Path, message: IncomingMessage) -> None:
    store = StateStore(tmp_path / "state.sqlite3", max_attempts=1)
    store.begin(CSP, message)
    assert store.fail(CSP, "boom", retryable=True).stage is Stage.PARKED
    with pytest.raises(ProvisionError, match="terminal"):
        store.advance(CSP, Stage.PARSED)


def test_revive_resets_attempts_and_returns_to_failed(
    tmp_path: Path, message: IncomingMessage
) -> None:
    """Resetting attempts is the substance: without it the row re-parks on its first failure."""
    store = StateStore(tmp_path / "state.sqlite3", max_attempts=1)
    store.begin(CSP, message)
    store.fail(CSP, "boom", retryable=True)

    revived = store.revive(CSP)
    assert revived.stage is Stage.FAILED
    assert revived.attempts == 0
    assert [e["to_stage"] for e in store.transitions(CSP)][-1] == "FAILED"


def test_revive_refuses_a_row_that_is_not_parked(
    store: StateStore, message: IncomingMessage
) -> None:
    store.begin(CSP, message)
    with pytest.raises(ProvisionError, match="not PARKED"):
        store.revive(CSP)


# -- BLOCKED: a gate refused ---------------------------------------------------------------------


def test_a_first_block_costs_no_attempt(store: StateStore, message: IncomingMessage) -> None:
    """A gate refusal is deterministic, so spending the attempt budget on it achieves nothing."""
    store.begin(CSP, message)
    store.advance(CSP, Stage.PARSED)
    store.advance(CSP, Stage.DB_RESOLVED)

    row = store.block(CSP, "ALLOW_ACCOUNT_CREATION is not set")
    assert row.stage is Stage.BLOCKED
    assert row.attempts == 0
    assert row.last_error is not None and "ALLOW_ACCOUNT_CREATION" in row.last_error


def test_a_blocked_row_can_resume_once_the_gate_opens(
    store: StateStore, message: IncomingMessage
) -> None:
    """BLOCKED was terminal, which made its own documented remedy impossible.

    ``revive()`` refused BLOCKED because changing ``.env`` and re-running was said to handle it, and
    ``process()`` returned early on BLOCKED before reading any gate -- so nothing handled it. CSP
    33100001 was stranded that way on 2026-08-07. Resuming to the furthest stage it reached must be
    legal, and ACCOUNT_CREATED must stay unreachable so a resume cannot create a second account.
    """
    store.begin(CSP, message)
    store.advance(CSP, Stage.PARSED)
    store.advance(CSP, Stage.DB_RESOLVED)
    store.block(CSP, "ALLOW_ACCOUNT_CREATION is not set")

    row = store.advance(CSP, Stage.DB_RESOLVED, note="resumed after a gate block")
    assert row.stage is Stage.DB_RESOLVED

    store.block(CSP, "ALLOW_ACCOUNT_CREATION is not set")
    with pytest.raises(ProvisionError, match=r"illegal|terminal"):
        store.advance(CSP, Stage.ACCOUNT_CREATED)


def test_repeated_blocks_park_the_row_instead_of_retrying_forever(
    store: StateStore, message: IncomingMessage
) -> None:
    """Making BLOCKED resumable must not reintroduce the A14 hourly-retry amplifier.

    A request that keeps meeting the same shut gate would otherwise launch Chromium against the
    *shared* 3scale account every hour forever, and repeated failed logins lock it for every
    partner. The re-block counts, so it converges on PARKED.
    """
    store.begin(CSP, message)
    store.advance(CSP, Stage.PARSED)
    store.max_attempts = 2

    first = store.block(CSP, "gate shut")
    assert first.stage is Stage.BLOCKED
    assert first.attempts == 0, "the first refusal is a work-queue entry, not an attempt"

    second = store.block(CSP, "gate shut")
    assert second.stage is Stage.BLOCKED
    assert second.attempts == 1, "a re-block against the same shut gate does count"

    third = store.block(CSP, "gate shut")
    assert third.stage is Stage.PARKED, "a permanently-gated row must not retry forever"
    assert third.attempts == store.max_attempts


def test_block_redacts_the_reason(store: StateStore, message: IncomingMessage) -> None:
    REDACTOR.register(SENTINEL)
    store.begin(CSP, message)
    row = store.block(CSP, f"refused while holding {SENTINEL}")
    assert row.last_error is not None and SENTINEL not in row.last_error


def test_fail_redacts_the_error(store: StateStore, message: IncomingMessage) -> None:
    """Exception text routinely carries the very credential that caused the failure."""
    REDACTOR.register(SENTINEL)
    store.begin(CSP, message)
    row = store.fail(CSP, f"auth failed using {SENTINEL}", retryable=False)
    assert SENTINEL not in (row.last_error or "")


def test_quarantine_redacts_the_reason(store: StateStore, message: IncomingMessage) -> None:
    REDACTOR.register(SENTINEL)
    store.begin(CSP, message)
    row = store.quarantine(CSP, f"bad value {SENTINEL}")
    assert row.stage is Stage.QUARANTINED
    assert SENTINEL not in (row.last_error or "")


def test_fail_on_unknown_csp_raises(store: StateStore) -> None:
    with pytest.raises(ProvisionError, match="no request in state"):
        store.fail("00000000", "boom", retryable=True)


# -- processed messages -------------------------------------------------------------------------


def test_processed_message_round_trip(store: StateStore) -> None:
    assert store.is_message_processed("gmail-msg-1") is False
    store.mark_message_processed("gmail-msg-1", CSP)
    assert store.is_message_processed("gmail-msg-1") is True


def test_marking_twice_is_safe(store: StateStore) -> None:
    store.mark_message_processed("gmail-msg-1", CSP)
    store.mark_message_processed("gmail-msg-1", CSP)
    assert store.is_message_processed("gmail-msg-1") is True


# -- listing ------------------------------------------------------------------------------------


def test_list_filters_by_stage(store: StateStore, message: IncomingMessage) -> None:
    store.begin(CSP, message)
    store.begin("41520001", message)
    store.advance(CSP, Stage.PARSED)
    assert [r.csp_code for r in store.list_requests(Stage.PARSED)] == [CSP]
    assert len(store.list_requests()) == 2


# -- fingerprint --------------------------------------------------------------------------------


def test_fingerprint_is_stable_and_short() -> None:
    assert fingerprint("abc") == fingerprint("abc")
    assert len(fingerprint("abc")) == 16
    assert fingerprint("abc") != fingerprint("abd")


def test_fingerprint_does_not_contain_the_input() -> None:
    assert "generated-password" not in fingerprint("generated-password")


# -- INV-3 at rest ------------------------------------------------------------------------------


def test_no_secret_reaches_the_database_file(store: StateStore, message: IncomingMessage) -> None:
    """Scan the raw bytes: a plaintext credential must not be recoverable from the state file."""
    REDACTOR.register(SENTINEL)
    store.begin(CSP, message)
    store.advance(CSP, Stage.PARSED)
    store.advance(CSP, Stage.DB_RESOLVED)
    store.advance(
        CSP,
        Stage.ACCOUNT_CREATED,
        account_path="created",
        password_fingerprint=fingerprint(SENTINEL),
    )
    store.fail(CSP, f"failed with {SENTINEL}", retryable=True)

    blobs = [store.path.read_bytes()]
    for suffix in ("-wal", "-shm"):
        sidecar = Path(str(store.path) + suffix)
        if sidecar.exists():
            blobs.append(sidecar.read_bytes())
    for blob in blobs:
        assert SENTINEL.encode() not in blob


def test_no_column_holds_a_plaintext_secret(store: StateStore) -> None:
    """There is deliberately no column a plaintext password or User Key could be written to."""
    with sqlite3.connect(store.path) as conn:
        columns = {r[1] for r in conn.execute("PRAGMA table_info(requests)")}
    assert "password" not in columns
    assert "user_key" not in columns
    assert {"password_fingerprint", "user_key_fingerprint"} <= columns


# -- concurrency: overlapping cron runs are expected, not anomalous -----------------------------


def test_sqlite_errors_become_provision_errors(store: StateStore) -> None:
    """pipeline.process catches ProvisionError and QuarantineError. A raw sqlite3.Error escapes
    both, propagates out of run_once, and skips every other partner's request."""
    store.path.write_bytes(b"this is not a sqlite database")
    with pytest.raises(ProvisionError):
        store.get(CSP)


def test_begin_survives_a_concurrent_insert(
    store: StateStore, message: IncomingMessage
) -> None:
    """Simulates the cron-overlap race: another process inserts between our get() and INSERT.
    The UNIQUE constraint firing is INV-2 working, so we adopt their row rather than crash."""
    original = store._insert_new

    def racing(csp_code: str, msg: IncomingMessage, now: str) -> None:
        # stand in for the other process winning
        original(csp_code, msg, now)
        original(csp_code, msg, now)  # second insert violates the PRIMARY KEY

    store._insert_new = racing  # type: ignore[method-assign]
    row = store.begin(CSP, message)
    assert row.csp_code == CSP
    assert row.stage is Stage.NEW
    assert len(store.list_requests()) == 1


def test_busy_timeout_is_configured(store: StateStore) -> None:
    """Without it, a concurrent writer fails instantly instead of queueing."""
    with store._connect() as conn:
        timeout = conn.execute("PRAGMA busy_timeout").fetchone()[0]
    assert timeout >= 1000


# -- stage ranking, which drives resume ---------------------------------------------------------


def test_rank_orders_the_happy_path() -> None:
    from eko_provision.state import rank

    ordered = [
        Stage.NEW, Stage.PARSED, Stage.DB_RESOLVED, Stage.ACCOUNT_CREATED,
        Stage.APP_ACCEPTED, Stage.WHITELISTED, Stage.KEY_HARVESTED,
        Stage.CREDS_SENT, Stage.COMPLETED,
    ]
    assert [rank(s) for s in ordered] == sorted(rank(s) for s in ordered)


def test_reused_ranks_the_same_as_created() -> None:
    """They are alternative outcomes of one stage, not consecutive stages."""
    from eko_provision.state import rank

    assert rank(Stage.ACCOUNT_REUSED) == rank(Stage.ACCOUNT_CREATED)


@pytest.mark.parametrize("off_path", [Stage.FAILED, Stage.QUARANTINED, Stage.IGNORED])
def test_off_path_stages_rank_minus_one(off_path: Stage) -> None:
    from eko_provision.state import rank

    assert rank(off_path) == -1


def test_last_successful_stage_ignores_the_failure(
    store: StateStore, message: IncomingMessage
) -> None:
    """FAILED erases the current stage but not the history, and the history is what a resume needs."""
    from eko_provision.state import last_successful_stage

    store.begin(CSP, message)
    store.advance(CSP, Stage.PARSED)
    store.advance(CSP, Stage.DB_RESOLVED)
    store.fail(CSP, "boom", retryable=True)
    assert last_successful_stage(store.transitions(CSP)) is Stage.DB_RESOLVED


# -- seeding requests this pipeline never ran ----------------------------------------------------


def test_seed_completed_creates_a_completed_row_with_proof_of_send(
    store: StateStore, message: IncomingMessage
) -> None:
    """The state store is the only thing between a scheduled run and a second credential mail."""
    row = store.seed_completed(
        CSP,
        message,
        credentials_message_id="sent-creds",
        reply_message_id="sent-reply",
        note="seeded from Sent mail",
    )
    assert row.stage is Stage.COMPLETED
    assert row.credentials_message_id == "sent-creds"
    assert row.reply_message_id == "sent-reply"
    # ACCOUNT_REUSED, never ACCOUNT_CREATED: we did not create this account.
    stages = [e["to_stage"] for e in store.transitions(CSP)]
    assert "ACCOUNT_REUSED" in stages
    assert "ACCOUNT_CREATED" not in stages


def test_seed_completed_marks_every_transition_as_seeded(
    store: StateStore, message: IncomingMessage
) -> None:
    """Otherwise the log claims the account was created and accepted at seed time.

    A transitions log that reads like a real run is a more convincing lie than a missing row.
    """
    store.seed_completed(
        CSP,
        message,
        credentials_message_id="c",
        reply_message_id="r",
        note="seeded, not observed",
    )
    notes = [e["note"] for e in store.transitions(CSP) if e["from_stage"]]
    assert notes and all(n == "seeded, not observed" for n in notes)


def test_seed_completed_refuses_without_both_message_ids(
    store: StateStore, message: IncomingMessage
) -> None:
    """A COMPLETED row with no proof of send is the falsehood this exists to correct."""
    with pytest.raises(ProvisionError, match="without both message ids"):
        store.seed_completed(
            CSP, message, credentials_message_id="c", reply_message_id="", note="x"
        )
    assert store.get(CSP) is None


def test_seed_completed_repairs_a_failed_row_that_actually_completed(
    store: StateStore, message: IncomingMessage
) -> None:
    """24450001's shape: it reached COMPLETED, then something knocked it into FAILED.

    FAILED -> COMPLETED is illegal by design and stays illegal; the seed walks the legal
    FAILED -> KEY_HARVESTED re-entry that `_resume_from_failed` also uses.
    """
    _walk_to(store, message, Stage.CREDS_SENT)
    store.fail(CSP, "knocked over later", retryable=True)
    assert store.get(CSP).stage is Stage.FAILED  # type: ignore[union-attr]

    row = store.seed_completed(
        CSP, message, credentials_message_id="c", reply_message_id="r", note="reconciled"
    )
    assert row.stage is Stage.COMPLETED
    assert row.credentials_message_id == "c"


def test_seed_completed_on_an_already_completed_row_only_adds_the_ids(
    store: StateStore, message: IncomingMessage
) -> None:
    """42200001's shape: COMPLETED by a real run, then sent by hand."""
    _walk_to(store, message, Stage.COMPLETED)
    before = len(store.transitions(CSP))

    row = store.seed_completed(
        CSP, message, credentials_message_id="c", reply_message_id="r", note="reconciled"
    )
    assert row.stage is Stage.COMPLETED
    assert row.credentials_message_id == "c"
    assert len(store.transitions(CSP)) == before, "must not invent transitions on a done row"


def test_seed_completed_refuses_a_mid_pipeline_row(
    store: StateStore, message: IncomingMessage
) -> None:
    """A row mid-flight is a live request, not a historical one — do not paper over it."""
    _walk_to(store, message, Stage.WHITELISTED)
    with pytest.raises(ProvisionError, match="cannot seed"):
        store.seed_completed(
            CSP, message, credentials_message_id="c", reply_message_id="r", note="x"
        )


class TestKeyEdges:
    """`user_key_edges`: enough to judge a redacted key, never enough to use one.

    Added so the diagnosis project can answer a partner who writes
    `developer_key: 443a5**************8622`. A hash cannot judge that -- there
    is no whole value to hash -- and "we could not check it" is the least useful
    reply available on the credential most likely to be the cause.
    """

    def test_a_user_key_yields_its_visible_ends(self):
        from eko_provision.state import key_edges

        assert key_edges("443a5f1c2d3e4b5a6978cd0e12348622") == "443a5…8622"

    def test_it_reveals_less_than_a_third_of_the_key(self):
        """A guard on the *width*, not on today's constants. Widening the edges
        is the one change here that could turn a hint into a disclosure, and it
        should fail a test rather than pass a review."""
        from eko_provision.state import KEY_EDGE_LEAD, KEY_EDGE_TAIL

        assert KEY_EDGE_LEAD + KEY_EDGE_TAIL <= 32 // 3

    def test_the_stored_form_can_never_be_mistaken_for_a_key(self):
        from eko_provision.state import key_edges

        edged = key_edges("443a5f1c2d3e4b5a6978cd0e12348622")
        assert "…" in edged
        assert edged not in "443a5f1c2d3e4b5a6978cd0e12348622"

    @pytest.mark.parametrize("value", ["", "   ", "short", "443a5f1c2d3e"])
    def test_a_short_value_is_refused_rather_than_edged(self, value):
        """Fail closed. Edging a 12-character value would reveal three quarters
        of it, and a 'hint' that discloses most of a secret is not a hint."""
        from eko_provision.state import key_edges

        assert key_edges(value) == ""

    def test_a_harvest_records_the_edges_beside_the_fingerprint(
        self, store: StateStore, message: IncomingMessage
    ):
        """Written at the one moment the key is in memory, or never."""
        from eko_provision.state import key_edges

        key = "443a5f1c2d3e4b5a6978cd0e12348622"
        _walk_to(store, message, Stage.WHITELISTED)
        store.advance(
            CSP,
            Stage.KEY_HARVESTED,
            user_key_fingerprint=fingerprint(key),
            user_key_edges=key_edges(key),
        )
        row = store.get(CSP)
        assert row is not None
        assert row.user_key_edges == "443a5\u20268622"
        assert row.user_key_fingerprint == fingerprint(key)

    def test_an_existing_store_gains_the_column_without_losing_rows(
        self, tmp_path: Path, message: IncomingMessage
    ):
        """The rack's ledger is a live file at version 2. A migration that
        dropped a row would lose the record of a partner already provisioned."""
        path = tmp_path / "old.sqlite3"
        first = StateStore(path)
        first.begin(CSP, message)

        # Force it back to the pre-edges shape, as the rack's file is today.
        with sqlite3.connect(path) as conn:
            conn.execute("ALTER TABLE requests DROP COLUMN user_key_edges")
            conn.execute("PRAGMA user_version=2")

        reopened = StateStore(path)
        row = reopened.get(CSP)
        assert row is not None
        # Not backfilled, and cannot be: the key was never persisted, so the
        # edges for an existing row are not recoverable from this file.
        assert row.user_key_edges is None
        with sqlite3.connect(path) as conn:
            assert int(conn.execute("PRAGMA user_version").fetchone()[0]) == SCHEMA_VERSION


# -- M4: fail() must not reopen a terminal row ------------------------------------------------------


@pytest.mark.parametrize("terminal", sorted((s for s in Stage if not LEGAL[s]), key=lambda s: s.value))
def test_fail_leaves_every_terminal_stage_alone(
    store: StateStore, message: IncomingMessage, terminal: Stage
) -> None:
    """`fail()` wrote its UPDATE without consulting LEGAL, and guarded PARKED alone -- so a
    COMPLETED row came back FAILED, and a QUARANTINED one, which has no escape by design, did too."""
    store.begin(CSP, message)
    with store._connect() as conn:  # put the row straight into the stage under test
        conn.execute("UPDATE requests SET stage = ? WHERE csp_code = ?", (terminal.value, CSP))
    before = store.get(CSP)
    transitions = len(store.transitions(CSP))
    after = store.fail(CSP, "database is locked", retryable=True)
    assert after.stage is terminal
    assert after.attempts == before.attempts  # type: ignore[union-attr]
    assert len(store.transitions(CSP)) == transitions, "fail() wrote an audit row"


def test_a_completed_row_survives_a_failure_on_the_way_in(
    store: StateStore, message: IncomingMessage
) -> None:
    """The reachable route: a busy database during `begin()` on an already-completed request."""
    _walk_to(store, message, Stage.COMPLETED)
    transitions = len(store.transitions(CSP))
    assert store.fail(CSP, "database is locked", retryable=True).stage is Stage.COMPLETED
    assert len(store.transitions(CSP)) == transitions


# -- M5, the minimum: a transient park is announced -------------------------------------------------


def _parked_events(caplog: pytest.LogCaptureFixture) -> list[logging.LogRecord]:
    return [r for r in caplog.records if getattr(r, "event", None) == "parked_on_transient"]


def test_a_request_parked_by_a_transient_failure_says_so(
    tmp_path: Path, message: IncomingMessage, caplog: pytest.LogCaptureFixture
) -> None:
    """Three ticks of a tunnel outage park a request nothing will pick up again. The cap stays
    (it protects the shared 3scale account); what changes is that it is no longer silent."""
    caplog.set_level("WARNING", logger="eko_provision")
    store = StateStore(tmp_path / "s.sqlite3", max_attempts=3)
    store.begin(CSP, message)
    for _ in range(2):
        store.fail(CSP, "ssh: connection refused", retryable=True)
    assert _parked_events(caplog) == []  # not parked yet, nothing to announce
    assert store.fail(CSP, "ssh: connection refused", retryable=True).stage is Stage.PARKED
    [event] = _parked_events(caplog)
    assert event.needs_human is True  # type: ignore[attr-defined]
    assert event.csp_code == CSP  # type: ignore[attr-defined]


def test_a_permanent_failure_that_parks_is_not_called_transient(
    tmp_path: Path, message: IncomingMessage, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level("WARNING", logger="eko_provision")
    store = StateStore(tmp_path / "s.sqlite3", max_attempts=1)
    store.begin(CSP, message)
    assert store.fail(CSP, "bad config", retryable=False).stage is Stage.PARKED
    assert _parked_events(caplog) == []


# -- M15: a stage change and its audit row are one transaction ----------------------------------------


def _break_the_audit_log(store: StateStore) -> None:
    """Make the `transitions` INSERT fail, as a crash between the two statements would."""
    with store._connect() as conn:
        conn.execute(
            "CREATE TRIGGER no_audit BEFORE INSERT ON transitions "
            "BEGIN SELECT RAISE(ABORT, 'simulated crash'); END"
        )


def test_a_failed_audit_write_leaves_the_stage_where_it_was(
    store: StateStore, message: IncomingMessage
) -> None:
    """Autocommit made the UPDATE durable before the INSERT ran, so this used to leave the row
    at PARSED with no transition saying how it got there -- and `_resume_from_failed` reads
    that log to decide where to re-enter."""
    store.begin(CSP, message)
    _break_the_audit_log(store)
    with pytest.raises(ProvisionError):
        store.advance(CSP, Stage.PARSED)
    row = store.get(CSP)
    assert row is not None and row.stage is Stage.NEW


def test_a_failed_audit_write_does_not_count_an_attempt(
    store: StateStore, message: IncomingMessage
) -> None:
    store.begin(CSP, message)
    _break_the_audit_log(store)
    with pytest.raises(ProvisionError):
        store.fail(CSP, "boom", retryable=True)
    row = store.get(CSP)
    assert row is not None and row.stage is Stage.NEW and row.attempts == 0


def test_a_failed_audit_write_creates_no_request(
    store: StateStore, message: IncomingMessage
) -> None:
    """`begin()` too: a request row with no 'request created' transition is the same gap."""
    _break_the_audit_log(store)
    with pytest.raises(ProvisionError):
        store.begin(CSP, message)
    assert store.get(CSP) is None


# -- whitelist rows: a settled outcome is never overwritten ---------------------------------------


@pytest.mark.parametrize("settled", ["added", "already_present", "no_account"])
def test_a_settled_whitelist_row_is_never_overwritten(tmp_path: Path, settled: str) -> None:
    """``INSERT OR REPLACE`` let a second run turn ``added 103.50.60.10`` into ``already_present``
    with an empty ``ips_added`` -- erasing the record of what went onto a live allowlist."""
    store = StateStore(tmp_path / "state.sqlite3")
    ips = ("103.50.60.10",)
    added = ips if settled == "added" else ()
    store.record_whitelist_request(
        gmail_message_id="m1", csp_code="41930001", ips_requested=ips, ips_added=added,
        outcome=settled,
    )
    assert store.is_whitelist_request_settled("m1")

    store.record_whitelist_request(
        gmail_message_id="m1", csp_code="41930001", ips_requested=ips, outcome="already_present",
    )
    store.record_whitelist_request(
        gmail_message_id="m1", csp_code="41930001", ips_requested=ips, outcome="failed",
        detail="later",
    )
    row = store.whitelist_request("m1")
    assert row is not None
    assert row["outcome"] == settled
    assert row["ips_added"] == ",".join(added)


@pytest.mark.parametrize("retryable", ["blocked", "failed"])
def test_a_retryable_whitelist_row_can_still_be_settled(tmp_path: Path, retryable: str) -> None:
    store = StateStore(tmp_path / "state.sqlite3")
    ips = ("103.50.60.10",)
    store.record_whitelist_request(
        gmail_message_id="m1", csp_code="41930001", ips_requested=ips, outcome=retryable,
    )
    assert not store.is_whitelist_request_settled("m1")

    store.record_whitelist_request(
        gmail_message_id="m1", csp_code="41930001", ips_requested=ips, ips_added=ips,
        outcome="added",
    )
    row = store.whitelist_request("m1")
    assert row is not None and (row["outcome"], row["ips_added"]) == ("added", "103.50.60.10")
    assert store.is_whitelist_request_settled("m1")
