#!/usr/bin/env python3
"""Deploy this project to the rack over SFTP.

    python scripts/deploy_rack.py                    # show the plan, transfer nothing
    python scripts/deploy_rack.py --deploy           # actually transfer
    python scripts/deploy_rack.py --deploy --with-secrets   # also send .env and the Gmail token
    python scripts/deploy_rack.py --remote-check     # run preflight ON the rack

**Plan-only by default.**  Transferring files to a production box is outward-facing and easy to do
by accident from the wrong directory, so the transfer needs an explicit ``--deploy``.

**Secrets are excluded by default.**  ``.env`` and ``.secrets/gmail_token.json`` are both bearer
credentials.  They do have to reach the rack for the service to run, but sending them should be a
decision rather than a side effect of syncing code -- hence ``--with-secrets``.

The rack has no browser, so the Gmail token cannot be minted there.  Mint it locally with
``bin/build_gmail_token.py`` and ship it with ``--with-secrets``.

Running ``--remote-check`` after a deploy matters more than it looks: the rack reaches the bastion
over a different network path than a laptop does, so a green preflight locally proves nothing about
whether the rack can open the tunnel.
"""

from __future__ import annotations

import argparse
import os
import stat
import sys
from contextlib import suppress
from pathlib import Path
from typing import Any

_ROOT = Path(__file__).resolve().parent.parent
_SRC = _ROOT / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from eko_provision.config import _read_env_file  # noqa: E402

#: Directory names never transferred: build artifacts, local state, and anything regenerated on the
#: far side. Shipping `state/` in particular would overwrite the rack's own idempotency record.
EXCLUDED_DIRS = frozenset(
    {
        ".git",
        ".venv",
        "venv",
        "__pycache__",
        ".mypy_cache",
        ".ruff_cache",
        ".pytest_cache",
        "state",
        "logs",
        "artifacts",
        "screenshots",
        ".secrets",
        "node_modules",
        ".idea",
        ".vscode",
    }
)

EXCLUDED_SUFFIXES = frozenset({".pyc", ".pyo", ".sqlite3", ".sqlite3-wal", ".sqlite3-shm", ".zip"})

#: Directories excluded only at the REPO ROOT, matched on the full relative path rather than on a
#: path *part*.
#:
#: **Empty today, and the mechanism stays.** Its only member was ``corpus`` -- the Phase 2 data
#: tree -- which left with the other repo at the 2026-08-17 split. What it is here to prevent is
#: not that directory, it is the shape of that bug: adding a name to ``EXCLUDED_DIRS`` looks
#: equivalent and is not, because that filter tests every *component* of the path. ``corpus``
#: there also excluded ``src/eko_provision/corpus/``, the source package, so the deploy shipped
#: ``tests/unit/test_corpus_*.py`` with no module for them to import and the rack's suite died at
#: collection with ``ModuleNotFoundError`` -- on the far side, after the transfer, on the box
#: running production. A top-level data directory sharing a name with a source package is
#: ordinary; a filter that cannot tell them apart is the bug.
#:
#: **Anchor every new exclusion here, not in ``EXCLUDED_DIRS``**, unless the name genuinely may
#: not appear anywhere in the tree.
EXCLUDED_ROOT_DIRS: frozenset[str] = frozenset()

#: Only sent with --with-secrets. Both are bearer credentials, and both are chmod 600 on arrival.
SECRET_FILES = (".env", ".secrets/gmail_token.json")

#: ``.env`` keys that describe how a laptop reaches the bastion -- through the rack.  They are
#: dropped from the copy the rack receives: the rack IS that hop, and a rack told to jump through
#: its own public address depends on hairpin NAT to reach the partner database at all.
LAPTOP_ONLY_PREFIXES = ("SSH_JUMP_",)


def env_for_rack(text: str) -> str:
    """``.env`` as the rack should see it: every laptop-only key removed, all else verbatim."""
    kept = [
        line for line in text.splitlines(keepends=True)
        if not line.lstrip().startswith(LAPTOP_ONLY_PREFIXES)
    ]
    return "".join(kept)


def collect_files(root: Path) -> list[Path]:
    """Every file to transfer, relative to the project root."""
    found: list[Path] = []
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        relative = path.relative_to(root)
        if any(part in EXCLUDED_DIRS for part in relative.parts):
            continue
        if relative.parts and relative.parts[0] in EXCLUDED_ROOT_DIRS:
            continue
        if path.suffix in EXCLUDED_SUFFIXES:
            continue
        # .env* never ships by default -- .env.example is the one deliberate exception.
        if relative.name.startswith(".env") and relative.name != ".env.example":
            continue
        found.append(relative)
    return found


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--env-file", default=".env")
    parser.add_argument(
        "--deploy", action="store_true", help="actually transfer (default: show the plan only)"
    )
    parser.add_argument(
        "--with-secrets",
        action="store_true",
        help="also send .env and the Gmail token — both are bearer credentials",
    )
    parser.add_argument(
        "--remote-check",
        action="store_true",
        help="run bin/preflight.py on the rack after deploying",
    )
    args = parser.parse_args()

    env = _read_env_file(_ROOT / args.env_file)
    env = {**env, **os.environ}

    host = env.get("RACK_HOST", "")
    port = int(env.get("RACK_PORT", "22") or 22)
    user = env.get("RACK_USER", "")
    password = env.get("RACK_PASSWORD", "")
    key_path = env.get("RACK_KEY_PATH", "")
    remote_dir = env.get("RACK_DIR", "")

    missing = [
        name
        for name, value in (
            ("RACK_HOST", host),
            ("RACK_USER", user),
            ("RACK_DIR", remote_dir),
        )
        if not value
    ]
    if missing:
        print(f"cannot deploy: {', '.join(missing)} not set in {args.env_file}")
        return 1
    if not password and not key_path:
        print("cannot deploy: set RACK_PASSWORD or RACK_KEY_PATH")
        return 1

    files = collect_files(_ROOT)
    total = sum((_ROOT / f).stat().st_size for f in files)

    print(f"target      {user}@{host}:{port}")
    print(f"remote dir  {remote_dir}")
    print(f"files       {len(files)}  ({total / 1024:.0f} KiB)")
    print(f"secrets     {'INCLUDED' if args.with_secrets else 'excluded'}")
    print()
    for relative in files:
        print(f"    {relative}")

    if args.with_secrets:
        print("\n  plus, because --with-secrets was given:")
        for name in SECRET_FILES:
            exists = (_ROOT / name).exists()
            print(f"    {name}{'' if exists else '   (absent locally — skipped)'}")

    if not args.deploy:
        print("\nPlan only. Nothing was transferred. Re-run with --deploy to go ahead.")
        return 0

    return _transfer(
        files=files,
        host=host,
        port=port,
        user=user,
        password=password,
        key_path=key_path,
        remote_dir=remote_dir,
        with_secrets=args.with_secrets,
        remote_check=args.remote_check,
    )


def _transfer(
    *,
    files: list[Path],
    host: str,
    port: int,
    user: str,
    password: str,
    key_path: str,
    remote_dir: str,
    with_secrets: bool,
    remote_check: bool,
) -> int:
    import paramiko

    client = paramiko.SSHClient()
    client.load_system_host_keys()
    client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    kwargs: dict[str, Any] = {
        "port": port,
        "username": user,
        "timeout": 30,
        "look_for_keys": False,
        "allow_agent": False,
    }
    if key_path:
        kwargs["key_filename"] = str(Path(key_path).expanduser())
    if password:
        kwargs["password"] = password

    print(f"\nconnecting to {user}@{host}:{port} …")
    try:
        client.connect(host, **kwargs)
    except paramiko.AuthenticationException:
        print("authentication rejected — check RACK_PASSWORD / RACK_KEY_PATH")
        return 1
    except OSError as e:
        print(f"could not reach the rack: {type(e).__name__}: {e}")
        return 1

    try:
        sftp = client.open_sftp()
        made: set[str] = set()

        to_send = list(files)
        if with_secrets:
            for name in SECRET_FILES:
                if (_ROOT / name).exists():
                    to_send.append(Path(name))

        for relative in to_send:
            remote_path = f"{remote_dir}/{relative.as_posix()}"
            _ensure_dir(sftp, str(Path(remote_path).parent), made)
            if relative == Path(".env"):
                with sftp.open(remote_path, "w") as remote:
                    remote.write(env_for_rack((_ROOT / relative).read_text(encoding="utf-8")))
            else:
                sftp.put(str(_ROOT / relative), remote_path)
            # Bearer credentials must not land group-readable on a shared box.
            if relative.name == ".env" or relative.parts[:1] == (".secrets",):
                sftp.chmod(remote_path, 0o600)
        print(f"transferred {len(to_send)} file(s)")

        for script in ("bin/preflight.py", "bin/build_gmail_token.py", "scripts/deploy_rack.py"):
            with suppress(OSError):
                sftp.chmod(f"{remote_dir}/{script}", 0o755)
        sftp.close()

        print("\nNext, on the rack:")
        print(f"    cd {remote_dir}")
        print("    python3 -m venv .venv && .venv/bin/pip install -r requirements.txt")
        print("    .venv/bin/pip install -e .")
        print("    .venv/bin/playwright install chromium")
        print("    .venv/bin/python bin/preflight.py --csp-code <a real code>")
        if not with_secrets:
            print("\n.env was NOT sent. Either create it on the rack, or re-run with --with-secrets.")

        if remote_check:
            print("\nrunning preflight on the rack …")
            command = f"cd {remote_dir} && .venv/bin/python bin/preflight.py"
            _stdin, stdout, stderr = client.exec_command(command, timeout=240)
            print(stdout.read().decode("utf-8", errors="replace"))
            err = stderr.read().decode("utf-8", errors="replace").strip()
            if err:
                print(f"stderr: {err[:600]}")
            return int(stdout.channel.recv_exit_status() != 0)
        return 0
    finally:
        client.close()


def _ensure_dir(sftp: Any, path: str, made: set[str]) -> None:
    """mkdir -p over SFTP, remembering what already exists to avoid a round trip per file."""
    if path in made or path in {"", "/", "."}:
        return
    with suppress(OSError):
        if stat.S_ISDIR(sftp.stat(path).st_mode):
            made.add(path)
            return
    _ensure_dir(sftp, str(Path(path).parent), made)
    # Tolerate a concurrent deploy, or the directory appearing between the stat and the mkdir.
    with suppress(OSError):
        sftp.mkdir(path)
    made.add(path)


if __name__ == "__main__":
    raise SystemExit(main())
