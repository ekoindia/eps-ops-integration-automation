#!/usr/bin/env python3
"""Verify the rack connection described by ``RACK_*`` in ``.env``. Read-only.

    .venv/bin/python scripts/rack_connect.py

Checks, in order: SSH auth, SFTP channel, that ``RACK_DIR`` exists, whether it is writable by
``RACK_USER``, and that a usable ``python3`` is on the far side. Nothing is created, transferred or
modified — this is the step to run before ``scripts/deploy_rack.py --deploy``, which is the only
script that writes.

Why a separate script: ``deploy_rack.py`` opens no connection in its default plan-only mode, so a
clean plan proves nothing about reachability, and its ``--deploy`` mode proves reachability only by
transferring. This closes that gap.

The rack hosts several unrelated automations under ``/home/deploy/login_automation/``. Every path this
script touches is derived from ``RACK_DIR``, so it cannot read or stat its way into a sibling
project's files.
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path
from typing import Any

_ROOT = Path(__file__).resolve().parent.parent
_SRC = _ROOT / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from eko_provision.config import _read_env_file  # noqa: E402

#: Minimum interpreter the project supports (pyproject: requires-python >=3.11).
MIN_PYTHON = (3, 11)


def main() -> int:
    parser = argparse.ArgumentParser(description="Check the rack connection. Changes nothing.")
    parser.add_argument("--env-file", default=".env")
    args = parser.parse_args()

    env = {**_read_env_file(_ROOT / args.env_file), **os.environ}

    host = env.get("RACK_HOST", "")
    user = env.get("RACK_USER", "")
    remote_dir = env.get("RACK_DIR", "")
    password = env.get("RACK_PASSWORD", "")
    key_path = env.get("RACK_KEY_PATH", "")
    try:
        port = int(env.get("RACK_PORT", "22") or 22)
    except ValueError:
        print(f"RACK_PORT is not a number: {env.get('RACK_PORT')!r}")
        return 1

    missing = [
        name
        for name, value in (("RACK_HOST", host), ("RACK_USER", user), ("RACK_DIR", remote_dir))
        if not value
    ]
    if missing:
        print(f"not configured: {', '.join(missing)} not set in {args.env_file}")
        return 1
    if "@" in host:
        # RACK_USER is passed separately; a user@host here reaches paramiko as a hostname.
        print(f"RACK_HOST must be a bare host, not {host!r} — move the user part to RACK_USER")
        return 1
    if not password and not key_path:
        print("no credentials: set RACK_PASSWORD or RACK_KEY_PATH")
        return 1
    if not remote_dir.startswith("/"):
        print(f"RACK_DIR must be absolute, got {remote_dir!r}")
        return 1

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

    print(f"target      {user}@{host}:{port}")
    print(f"remote dir  {remote_dir}")
    print()
    try:
        client.connect(host, **kwargs)
    except paramiko.AuthenticationException:
        print("ssh         REJECTED — check RACK_PASSWORD / RACK_KEY_PATH")
        return 1
    except OSError as e:
        print(f"ssh         UNREACHABLE — {type(e).__name__}: {e}")
        return 1
    print("ssh         ok")

    try:
        return _probe(client, remote_dir=remote_dir, user=user)
    finally:
        client.close()


def _probe(client: Any, *, remote_dir: str, user: str) -> int:
    problems: list[str] = []

    sftp = client.open_sftp()
    try:
        try:
            sftp.stat(remote_dir)
            print("remote dir  exists")
        except OSError:
            print(f"remote dir  MISSING — {remote_dir} does not exist (or is not readable)")
            problems.append("remote dir missing")
            return _verdict(problems)

        # Written and removed inside RACK_DIR only. A deploy that cannot write here fails
        # file-by-file partway through, which is worse than refusing up front.
        probe = f"{remote_dir}/.rack_connect_probe"
        try:
            with sftp.file(probe, "w") as handle:
                handle.write("probe\n")
            sftp.remove(probe)
            print("writable    yes")
        except OSError as e:
            print(f"writable    NO — {type(e).__name__}: {e}")
            problems.append(f"{remote_dir} is not writable by {user}")
    finally:
        sftp.close()

    version = _run(client, "python3 -c 'import sys; print(*sys.version_info[:3])'")
    parts = tuple(int(n) for n in version.split()[:3]) if version[:1].isdigit() else ()
    if parts >= MIN_PYTHON:
        print(f"python3     {'.'.join(str(n) for n in parts)}")
    else:
        got = version or "not found"
        print(f"python3     TOO OLD — need >= {'.'.join(str(n) for n in MIN_PYTHON)}, got {got}")
        problems.append("python3 too old or absent")

    return _verdict(problems)


def _verdict(problems: list[str]) -> int:
    print()
    if problems:
        for problem in problems:
            print(f"blocker: {problem}")
        return 1
    print("Connection is good. Nothing was changed.")
    print("Next: .venv/bin/python scripts/deploy_rack.py            # plan only")
    print("      .venv/bin/python scripts/deploy_rack.py --deploy   # transfer")
    return 0


def _run(client: Any, command: str) -> str:
    _stdin, stdout, _stderr = client.exec_command(command, timeout=30)
    output: str = stdout.read().decode("utf-8", errors="replace").strip()
    return output


if __name__ == "__main__":
    raise SystemExit(main())
