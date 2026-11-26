"""What ``deploy_rack.py`` will and will not put on the rack.

There were no tests here, and the first thing Phase 2 did to this file was break it in a way that
only shows up as a failing test suite on production hardware. Hence these.

Phase 2 took its data directory with it at the 2026-08-17 split, so the specific collision is gone
and the *shape* of it is what these still pin -- see the first test.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent.parent


def _load_deploy_rack():  # type: ignore[no-untyped-def]
    """Import ``scripts/deploy_rack.py`` by path -- ``scripts/`` is not a package."""
    spec = importlib.util.spec_from_file_location(
        "deploy_rack", ROOT / "scripts" / "deploy_rack.py"
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules["deploy_rack"] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def deploy_rack():  # type: ignore[no-untyped-def]
    return _load_deploy_rack()


def _tree(root: Path, paths: list[str]) -> None:
    for relative in paths:
        target = root / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("x", encoding="utf-8")


def test_a_root_excluded_dir_does_not_exclude_a_package_of_the_same_name(  # type: ignore[no-untyped-def]
    deploy_rack, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The bug this file was written for, kept alive after its subject left the repo.

    ``corpus`` was the real case: the name of a top-level *data* directory and of a *source
    package* at ``src/eko_provision/corpus/``. Putting it in ``EXCLUDED_DIRS`` excluded both,
    because that filter tests every component of the path -- so the deploy shipped
    ``tests/unit/test_corpus_*.py`` with no module behind them and the rack's suite died at
    collection with ``ModuleNotFoundError``, only on the far side, only after the transfer.

    The data directory went to the other repo at the split and ``EXCLUDED_ROOT_DIRS`` is empty
    now. The mechanism is what has to survive, so this exercises it with an injected name rather
    than a real one -- otherwise the next collision is caught by nobody.
    """
    monkeypatch.setattr(deploy_rack, "EXCLUDED_ROOT_DIRS", frozenset({"widgets"}))
    _tree(
        tmp_path,
        [
            "widgets/data.txt",
            "src/eko_provision/widgets/__init__.py",
            "src/eko_provision/widgets/store.py",
            "README.md",
        ],
    )
    shipped = {p.as_posix() for p in deploy_rack.collect_files(tmp_path)}

    assert "widgets/data.txt" not in shipped, "the root data directory shipped"
    assert "src/eko_provision/widgets/store.py" in shipped, (
        "a source package was excluded by a top-level directory sharing its name"
    )
    assert "src/eko_provision/widgets/__init__.py" in shipped
    assert "README.md" in shipped


def test_no_test_module_is_shipped_without_its_source(deploy_rack, tmp_path: Path) -> None:  # type: ignore[no-untyped-def]
    """The general form of the trap, so the next name collision is caught by shape.

    Any ``tests/unit/test_<name>.py`` that imports ``eko_provision.<pkg>`` needs that package on
    the far side. Rather than enumerate, this asserts the invariant on the REAL tree: every
    package under ``src/`` that has tests must survive the filter.
    """
    shipped = {p.as_posix() for p in deploy_rack.collect_files(ROOT)}
    # Relative paths, not bare names: `pages` lives at threescale/pages, so matching on the name
    # alone reports a false exclusion for every nested package.
    packages = {
        path.parent.relative_to(ROOT).as_posix()
        for path in (ROOT / "src" / "eko_provision").rglob("__init__.py")
    }
    assert packages, "found no packages — the guard would pass vacuously"

    missing = sorted(
        package
        for package in packages
        if not any(p.startswith(f"{package}/") for p in shipped)
    )
    assert not missing, f"source packages excluded from the deploy: {missing}"


def test_no_source_file_is_hidden_from_git() -> None:
    """The sibling of the deploy-filter guard above, for the OTHER filter with the same flaw.

    A gitignore pattern without a leading slash matches at any depth, so ``corpus/`` -- meant for
    the top-level database directory -- also ignored ``src/eko_provision/corpus/``. The package
    went invisible to git while its tests stayed untracked-but-visible, so a commit would have
    saved ``test_corpus_*.py`` and dropped the module they import. Nothing warns about this:
    ``git status`` simply does not mention the files, which reads as "already committed".

    Deliberately checks ``src/``, ``bin/`` and ``scripts/`` wholesale rather than naming the
    pattern. The failure mode is a *category* -- an unanchored ignore rule colliding with a source
    path -- and the next one will not be spelled ``corpus``.
    """
    import subprocess

    inside = subprocess.run(
        ["git", "rev-parse", "--is-inside-work-tree"],
        cwd=ROOT, check=False, capture_output=True, text=True,
    )
    if inside.returncode != 0 or inside.stdout.strip() != "true":
        pytest.skip("not a git work tree — git has no opinion to check")

    candidates = [
        path
        for directory in ("src", "bin", "scripts")
        for path in (ROOT / directory).rglob("*.py")
        if "__pycache__" not in path.parts
    ]
    assert candidates, "found no source files — the guard would pass vacuously"

    result = subprocess.run(
        ["git", "check-ignore", *[str(p) for p in candidates]],
        cwd=ROOT, check=False, capture_output=True, text=True,
    )
    hidden = sorted(
        Path(line).relative_to(ROOT).as_posix()
        for line in result.stdout.splitlines()
        if line.strip()
    )
    assert not hidden, (
        "source files are gitignored and would be lost on commit:\n" + "\n".join(hidden)
    )


def test_state_and_secrets_still_never_ship(deploy_rack, tmp_path: Path) -> None:  # type: ignore[no-untyped-def]
    """Unchanged behaviour, pinned here because this file now owns the filter's contract."""
    _tree(
        tmp_path,
        [
            "state/provisioning.sqlite3",
            "logs/cron.log",
            ".secrets/gmail_token.json",
            ".env",
            ".env.bak",
            ".env.example",
            "src/eko_provision/config.py",
        ],
    )
    shipped = {p.as_posix() for p in deploy_rack.collect_files(tmp_path)}
    assert shipped == {".env.example", "src/eko_provision/config.py"}


def test_a_sqlite_file_anywhere_is_excluded_by_suffix(deploy_rack, tmp_path: Path) -> None:  # type: ignore[no-untyped-def]
    """Belt and braces: the suffix filter catches a store pointed somewhere unexpected.

    ``STATE_DB_PATH`` and ``INTAKE_DB_PATH`` are settings, so neither is guaranteed to sit under
    ``state/`` where ``EXCLUDED_DIRS`` would catch it. Shipping one would overwrite the rack's own
    idempotency record -- which is what INV-2 is written into.
    """
    _tree(tmp_path, ["somewhere/else/provisioning.sqlite3", "keep.py"])
    shipped = {p.as_posix() for p in deploy_rack.collect_files(tmp_path)}
    assert shipped == {"keep.py"}


def test_the_rack_never_receives_the_laptop_jump_hop(deploy_rack) -> None:  # type: ignore[no-untyped-def]
    """The rack IS the jump hop; a copy of the laptop .env must not tell it to go through itself."""
    text = (
        "SSH_JUMP_HOST=203.0.113.78\n"
        "SSH_JUMP_PASSWORD=pw\n"
        "  SSH_JUMP_USER=deploy\n"
        "SSH_BASTION_HOST=198.51.100.10\n"
        "# SSH_JUMP_HOST is laptop-only\n"
        "ALLOW_EMAIL_SEND=0\n"
    )
    assert deploy_rack.env_for_rack(text) == (
        "SSH_BASTION_HOST=198.51.100.10\n"
        "# SSH_JUMP_HOST is laptop-only\n"
        "ALLOW_EMAIL_SEND=0\n"
    )
