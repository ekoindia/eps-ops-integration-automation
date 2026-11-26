#!/usr/bin/env python3
"""One reusable SSH connection to the rack, built from the ``RACK_*`` keys in ``.env``.

Why this exists: four places already needed the same connection and each built it from scratch --
``scripts/deploy_rack.py``, ``scripts/rack_connect.py``, and a pair of throwaway scripts written to
read the rack's crontab after the ``server/`` restructure. Four copies of "parse ``RACK_*``,
validate it, hand paramiko the right auth kwarg" is three too many, and the copies had already
drifted: only ``rack_connect.py`` rejects a ``user@host`` in ``RACK_HOST``, which paramiko would
otherwise accept as a hostname and fail on with a DNS error naming neither the user nor the
mistake.

Use it as a library -- this is the part worth reusing:

    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parent))   # scripts/ is not a package
    from rack_session import load_settings, session

    with session(load_settings()) as rack:
        print(rack.run("uptime").stdout)
        rack.run("ls logs", cd=True).check()      # raises RackError on a non-zero exit

...or from the command line:

    .venv/bin/python scripts/rack_session.py                 # connect, report, disconnect
    .venv/bin/python scripts/rack_session.py -c "uptime"     # run one command
    .venv/bin/python scripts/rack_session.py -c "ls" --cd    # ...from inside RACK_DIR
    .venv/bin/python scripts/rack_session.py --shell         # interactive shell (needs a tty)

**This runs whatever you give it, and that is the difference from its neighbour.**
``rack_connect.py`` can promise read-only because it owns every command it sends; a general
connector cannot. The rack hosts a dozen unrelated money-live automations under other users' home
directories, so ``--cd`` is the guard rail worth reaching for: it pins the working directory to
``RACK_DIR`` and a careless relative path then stays inside this project's tree.

The connection itself is never authenticated from anything but ``.env``. There is no
``--password`` and no ``--host``: a credential typed on a command line lands in shell history and
in the process table, where ``.env`` (chmod 600, gitignored) does not.
"""

from __future__ import annotations

import argparse
import os
import shlex
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

_ROOT = Path(__file__).resolve().parent.parent
_SRC = _ROOT / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from eko_provision.config import _read_env_file  # noqa: E402

#: Connect/auth timeout, seconds. The rack is reached over the public internet on a non-standard
#: port; 30s is what ``rack_connect.py`` and ``deploy_rack.py`` already use.
CONNECT_TIMEOUT = 30

#: Default timeout for a single ``run()``. Deliberately finite: a command that hangs on the far
#: side would otherwise hang a cron-invoked caller forever.
COMMAND_TIMEOUT = 120


class RackError(RuntimeError):
    """Configuration is unusable, the host is unreachable, or a checked command failed."""


@dataclass(frozen=True)
class RackSettings:
    """Everything needed to reach the rack, already validated."""

    host: str
    port: int
    user: str
    remote_dir: str
    password: str = ""
    key_path: str = ""

    @property
    def target(self) -> str:
        """``user@host:port`` -- safe to print, holds no credential."""
        return f"{self.user}@{self.host}:{self.port}"


@dataclass(frozen=True)
class Result:
    """The outcome of one remote command."""

    command: str
    exit_status: int
    stdout: str
    stderr: str

    @property
    def ok(self) -> bool:
        return self.exit_status == 0

    def check(self) -> Result:
        """Return self, or raise if the command failed. Chainable."""
        if not self.ok:
            detail = self.stderr.strip() or self.stdout.strip() or "(no output)"
            raise RackError(f"exit {self.exit_status} from {self.command!r}: {detail}")
        return self


def load_settings(env_file: str | Path = ".env") -> RackSettings:
    """Build settings from ``RACK_*``, with the real environment winning over the file.

    Validation lives here rather than in each caller so every entry point rejects the same
    mistakes with the same message. Raises ``RackError`` -- callers that want an exit code instead
    of a traceback should catch it.
    """
    path = Path(env_file)
    if not path.is_absolute():
        path = _ROOT / path
    env = {**_read_env_file(path), **os.environ}

    host = env.get("RACK_HOST", "").strip()
    user = env.get("RACK_USER", "").strip()
    remote_dir = env.get("RACK_DIR", "").strip()
    password = env.get("RACK_PASSWORD", "")
    key_path = env.get("RACK_KEY_PATH", "").strip()

    missing = [
        name
        for name, value in (("RACK_HOST", host), ("RACK_USER", user), ("RACK_DIR", remote_dir))
        if not value
    ]
    if missing:
        raise RackError(f"not configured: {', '.join(missing)} not set in {path.name}")

    raw_port = env.get("RACK_PORT", "22") or "22"
    try:
        port = int(raw_port)
    except ValueError:
        raise RackError(f"RACK_PORT is not a number: {raw_port!r}") from None

    # paramiko takes a bare hostname; a "deploy@host" here becomes part of the DNS lookup and the
    # failure names neither the user nor the real mistake.
    if "@" in host:
        raise RackError(f"RACK_HOST must be a bare host, not {host!r} -- move the user part to RACK_USER")
    if not password and not key_path:
        raise RackError("no credentials: set RACK_PASSWORD or RACK_KEY_PATH")
    if key_path and not Path(key_path).expanduser().exists():
        raise RackError(f"RACK_KEY_PATH does not exist: {key_path}")
    # Every remote path this module builds is derived from RACK_DIR. A relative one would resolve
    # against the login user's home -- which is not this project's directory.
    if not remote_dir.startswith("/"):
        raise RackError(f"RACK_DIR must be absolute, got {remote_dir!r}")

    return RackSettings(
        host=host,
        port=port,
        user=user,
        remote_dir=remote_dir,
        password=password,
        key_path=key_path,
    )


class RackSession:
    """A live connection. Prefer the ``session()`` context manager, which closes it for you."""

    def __init__(self, client: Any, settings: RackSettings) -> None:
        self._client = client
        self.settings = settings

    @property
    def client(self) -> Any:
        """The paramiko ``SSHClient``, for callers needing SFTP or a raw channel."""
        return self._client

    def run(
        self,
        command: str,
        *,
        cd: bool = False,
        timeout: int = COMMAND_TIMEOUT,
    ) -> Result:
        """Run one command and collect its output.

        ``cd=True`` runs it from ``RACK_DIR``. Use it for anything touching this project: the
        login user's home is shared with other automations, so a bare relative path is a path
        into somebody else's tree.
        """
        full = f"cd {shlex.quote(self.settings.remote_dir)} && {command}" if cd else command
        _stdin, stdout, stderr = self._client.exec_command(full, timeout=timeout)
        out = stdout.read().decode("utf-8", "replace")
        err = stderr.read().decode("utf-8", "replace")
        status = int(stdout.channel.recv_exit_status())
        return Result(command=full, exit_status=status, stdout=out, stderr=err)

    def close(self) -> None:
        self._client.close()


def connect(settings: RackSettings) -> RackSession:
    """Open the connection, or raise ``RackError`` explaining which stage failed."""
    import paramiko  # imported lazily so offline callers never need it

    client = paramiko.SSHClient()
    client.load_system_host_keys()
    # The rack is a known fixed IP reached by password; pinning its host key here would only move
    # the trust decision into a file nobody maintains. Matches deploy_rack.py and rack_connect.py.
    client.set_missing_host_key_policy(paramiko.AutoAddPolicy())

    kwargs: dict[str, Any] = {
        "port": settings.port,
        "username": settings.user,
        "timeout": CONNECT_TIMEOUT,
        # Never fall back to the developer's agent or ~/.ssh keys: the point is to prove that what
        # is in .env works, which is what the rack's own cron will be using.
        "look_for_keys": False,
        "allow_agent": False,
    }
    if settings.key_path:
        kwargs["key_filename"] = str(Path(settings.key_path).expanduser())
    if settings.password:
        kwargs["password"] = settings.password

    try:
        client.connect(settings.host, **kwargs)
    except paramiko.AuthenticationException:
        raise RackError(
            f"authentication REJECTED for {settings.target} -- check RACK_PASSWORD / RACK_KEY_PATH"
        ) from None
    # OSError covers the timeout and refused-connection cases; SSHException covers a peer that
    # answers but does not speak SSH -- a wrong port on a busy host looks exactly like that.
    except (OSError, paramiko.SSHException) as e:
        raise RackError(f"cannot reach {settings.target} -- {type(e).__name__}: {e}") from None

    return RackSession(client, settings)


@contextmanager
def session(settings: RackSettings | None = None) -> Iterator[RackSession]:
    """Connect, yield, and always close -- even if the body raises."""
    rack = connect(settings or load_settings())
    try:
        yield rack
    finally:
        rack.close()


def _interactive_shell(rack: RackSession) -> int:
    """Attach the local terminal to a remote shell.

    Needs a real tty, so it cannot run under a pipe or from an agent -- there is nothing to put
    into raw mode, and without raw mode every keystroke would wait for a newline while the remote
    shell echoed its own. Callers without a tty are told to use ``-c`` instead.
    """
    import termios
    import tty

    if not sys.stdin.isatty():
        print("--shell needs a real terminal; use -c \"<command>\" for non-interactive use.")
        return 2

    size = os.get_terminal_size()
    channel = rack.client.invoke_shell(
        term=os.environ.get("TERM", "xterm"), width=size.columns, height=size.lines
    )
    print(f"connected to {rack.settings.target} -- exit or Ctrl-D to leave")

    original = termios.tcgetattr(sys.stdin)
    try:
        tty.setraw(sys.stdin.fileno())
        channel.settimeout(0.0)
        import select

        while True:
            readable, _w, _x = select.select([channel, sys.stdin], [], [])
            if channel in readable:
                try:
                    data = channel.recv(4096)
                except TimeoutError:
                    data = b""
                if not data:
                    break
                sys.stdout.buffer.write(data)
                sys.stdout.buffer.flush()
            if sys.stdin in readable:
                typed = os.read(sys.stdin.fileno(), 4096)
                if not typed:
                    break
                channel.sendall(typed)
    finally:
        # Restore the terminal no matter how we left, or the user's shell stays in raw mode with
        # no echo -- a broken terminal is a worse outcome than any error we could report.
        termios.tcsetattr(sys.stdin, termios.TCSADRAIN, original)
        channel.close()
    print()
    return 0


def _probe(rack: RackSession) -> int:
    """The default action: prove the connection is usable and say what is on the far side."""
    whoami = rack.run("id -un && hostname && python3 -V")
    if not whoami.ok:
        print(f"connected, but the shell failed: {whoami.stderr.strip()}")
        return 1
    lines = whoami.stdout.split()
    print("ssh         ok")
    if len(lines) >= 2:
        print(f"remote      {lines[0]}@{lines[1]}")
    print(f"python3     {lines[-1] if lines else 'unknown'}")

    listing = rack.run("ls -1", cd=True)
    if listing.ok:
        entries = [line for line in listing.stdout.splitlines() if line]
        print(f"remote dir  exists, {len(entries)} entries")
    else:
        print(f"remote dir  UNUSABLE -- {listing.stderr.strip()}")
        return 1
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Open an SSH connection to the rack using the RACK_* keys in .env."
    )
    parser.add_argument("--env-file", default=".env", help="default: .env")
    parser.add_argument("-c", "--command", help="run this command, print its output, exit")
    parser.add_argument(
        "--cd",
        action="store_true",
        help="run --command from RACK_DIR instead of the login home directory",
    )
    parser.add_argument("--shell", action="store_true", help="interactive shell (needs a tty)")
    parser.add_argument(
        "--timeout", type=int, default=COMMAND_TIMEOUT, help=f"seconds (default: {COMMAND_TIMEOUT})"
    )
    args = parser.parse_args()

    if args.command and args.shell:
        print("choose one: -c/--command or --shell")
        return 2

    try:
        settings = load_settings(args.env_file)
    except RackError as e:
        print(e)
        return 1

    print(f"target      {settings.target}")
    print(f"remote dir  {settings.remote_dir}")
    print(f"auth        {'key ' + settings.key_path if settings.key_path else 'password'}")
    print()

    try:
        with session(settings) as rack:
            if args.shell:
                return _interactive_shell(rack)
            if args.command:
                result = rack.run(args.command, cd=args.cd, timeout=args.timeout)
                if result.stdout:
                    sys.stdout.write(result.stdout)
                if result.stderr:
                    sys.stderr.write(result.stderr)
                return result.exit_status
            return _probe(rack)
    except RackError as e:
        print(e)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
