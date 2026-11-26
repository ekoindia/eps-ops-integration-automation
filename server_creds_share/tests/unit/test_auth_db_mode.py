"""The accounts database is owner-only (H4).

It holds every operator's PBKDF2 hash and was created 0644 on a box shared with other
projects' users. WAL is on, so the side files count too.
"""

from __future__ import annotations

import stat
from pathlib import Path

from eko_provision.users import UserStore


def _mode(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


def test_a_fresh_store_and_its_side_files_are_owner_only(tmp_path: Path) -> None:
    store = UserStore(tmp_path / "auth.sqlite3")
    store.create("someone@example.invalid", "not-a-real-password")
    db = tmp_path / "auth.sqlite3"
    for path in (db, db.with_name(db.name + "-wal"), db.with_name(db.name + "-shm")):
        if path.exists():
            assert _mode(path) & 0o077 == 0, f"{path.name} is {oct(_mode(path))}"
    assert _mode(db) == 0o600


def test_an_existing_world_readable_store_is_tightened(tmp_path: Path) -> None:
    db = tmp_path / "auth.sqlite3"
    UserStore(db).create("someone@example.invalid", "not-a-real-password")
    db.chmod(0o644)
    UserStore(db)
    assert _mode(db) == 0o600


def test_the_parent_directory_is_left_alone(tmp_path: Path) -> None:
    """It can hold another service's database, read by path."""
    parent = tmp_path / "state"
    parent.mkdir(mode=0o755)
    parent.chmod(0o755)
    UserStore(parent / "auth.sqlite3")
    assert _mode(parent) == 0o755
