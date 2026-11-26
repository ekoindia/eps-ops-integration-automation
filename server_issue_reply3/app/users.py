"""The operator accounts the dashboard logs in with.

**Its own database file, not the pipeline's.** The obvious place for a ``users`` table
was the store this service already keeps, and that would have been wrong twice over.
The state store is absent on a box that has never processed an approval, and the API
treats that absence as a real answer rather than creating one -- so putting logins
there would make signing in either impossible or a write performed by a read. It is
also operational data about *partners*; an operator's password belongs nowhere near it.
The file is created by the CLI that adds the first account, never by a request.

**Email is normalised to lowercase on the way in and on the way out.** SQLite's
``COLLATE NOCASE`` folds ASCII only, so a unique index on a raw address would happily
accept two rows that a person reads as the same login. Folding in Python and storing
the folded form means the uniqueness constraint and the lookup agree by construction.

**The hash is never returned.** ``User`` carries no ``password_hash`` field, so no route
can leak one by serialising a row it was handed -- the same shape ``schemas.py`` uses
for fingerprints, and for the same reason.
"""

from __future__ import annotations

import datetime as dt
import os
import sqlite3
from contextlib import closing, suppress
from dataclasses import dataclass
from pathlib import Path

from app.auth import hash_password, verify_password

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    email         TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    created_at    TEXT NOT NULL,
    last_login_at TEXT
);
"""


class UserExists(Exception):
    """A second account for an address that already has one."""


@dataclass(frozen=True, slots=True)
class User:
    """An account, minus the secret. There is deliberately no ``password_hash`` here."""

    id: int
    email: str
    created_at: str
    last_login_at: str | None


def _now() -> str:
    return dt.datetime.now(dt.UTC).isoformat()


def normalise_email(email: str) -> str:
    return email.strip().lower()


def _owner_only(path: Path) -> None:
    """0600, created that way rather than tightened afterwards, so there is no window.

    This file holds every operator's PBKDF2 hash, and it was created 0644 on a box shared with
    other projects' users -- the one credential store here that got no mode at all, while
    `deploy_rack.py` chmods `.env` and both Gmail token writers chmod their tokens. The parent
    directory is deliberately left alone: it can hold another service's database (the
    provisioning ledger reply3 reads by path), and a 0700 directory there fails that read.
    """
    if not path.exists():
        os.close(os.open(path, os.O_CREAT | os.O_WRONLY, 0o600))
    # Owned by somebody else: opening it will say so far more usefully than this would.
    with suppress(PermissionError):
        path.chmod(0o600)


class UserStore:
    """Accounts in ``auth.sqlite3``. A connection per operation, like every other store here."""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        _owner_only(self.path)
        with self._connect() as conn:
            conn.executescript(SCHEMA)
        # WAL is on, so the database is three files. SQLite gives the side files the main file's
        # mode, but one left over from before this landed keeps whatever it had.
        for side in (self.path.with_name(self.path.name + "-wal"), self.path.with_name(self.path.name + "-shm")):
            if side.exists():
                _owner_only(side)

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, timeout=10.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA busy_timeout=10000")
        return conn

    # -- reads -----------------------------------------------------------------------------

    def count(self) -> int:
        with closing(self._connect()) as conn:
            return int(conn.execute("SELECT count(*) FROM users").fetchone()[0])

    def by_email(self, email: str) -> User | None:
        with closing(self._connect()) as conn:
            row = conn.execute(
                "SELECT id, email, created_at, last_login_at FROM users WHERE email = ?",
                (normalise_email(email),),
            ).fetchone()
        return _user(row) if row else None

    def all(self) -> list[User]:
        with closing(self._connect()) as conn:
            rows = conn.execute(
                "SELECT id, email, created_at, last_login_at FROM users ORDER BY email"
            ).fetchall()
        return [_user(row) for row in rows]

    # -- writes ----------------------------------------------------------------------------

    def create(self, email: str, password: str) -> User:
        address = normalise_email(email)
        if not address or "@" not in address:
            raise ValueError(f"not an email address: {email!r}")
        if not password:
            raise ValueError("refusing to create an account with an empty password")
        try:
            with closing(self._connect()) as conn, conn:
                conn.execute(
                    "INSERT INTO users (email, password_hash, created_at) VALUES (?, ?, ?)",
                    (address, hash_password(password), _now()),
                )
        except sqlite3.IntegrityError as exc:
            raise UserExists(address) from exc
        created = self.by_email(address)
        assert created is not None
        return created

    def set_password(self, email: str, password: str) -> bool:
        if not password:
            raise ValueError("refusing to set an empty password")
        with closing(self._connect()) as conn, conn:
            changed = conn.execute(
                "UPDATE users SET password_hash = ? WHERE email = ?",
                (hash_password(password), normalise_email(email)),
            ).rowcount
        return changed > 0

    def delete(self, email: str) -> bool:
        with closing(self._connect()) as conn, conn:
            changed = conn.execute(
                "DELETE FROM users WHERE email = ?", (normalise_email(email),)
            ).rowcount
        return changed > 0

    # -- the one that matters --------------------------------------------------------------

    def authenticate(self, email: str, password: str) -> User | None:
        """The account if the password is right, else ``None``.

        The hash is fetched and checked even when no row matched, against a dummy of the
        same shape. Skipping the work for an unknown address makes "no such user" return
        measurably faster than "wrong password", which turns the login route into an
        oracle for which addresses exist.
        """
        address = normalise_email(email)
        with closing(self._connect()) as conn:
            row = conn.execute(
                "SELECT id, email, password_hash, created_at, last_login_at "
                "FROM users WHERE email = ?",
                (address,),
            ).fetchone()

        stored = row["password_hash"] if row else _dummy_hash()
        if not verify_password(password, stored) or row is None:
            return None

        with closing(self._connect()) as conn, conn:
            conn.execute("UPDATE users SET last_login_at = ? WHERE id = ?", (_now(), row["id"]))
        return _user(row)


def _user(row: sqlite3.Row) -> User:
    return User(
        id=int(row["id"]),
        email=row["email"],
        created_at=row["created_at"],
        last_login_at=row["last_login_at"],
    )


#: A real hash of a value nobody can present, so the unknown-address branch does the same
#: PBKDF2 work as the known one. Built on first use and cached: at 600k iterations this is
#: a third of a second, and paying it at import would tax every CLI invocation and every
#: test that merely imports this module.
_absent_hash: str | None = None


def _dummy_hash() -> str:
    global _absent_hash
    if _absent_hash is None:
        _absent_hash = hash_password("no account with this address")
    return _absent_hash
