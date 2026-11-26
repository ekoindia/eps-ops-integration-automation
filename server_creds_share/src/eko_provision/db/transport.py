"""How a query reaches MySQL: through two SSH hops, one way or the other.

The path is ``here -> bastion:22022 -> internal:22 -> 3306``, and it is required in full even
when running on the rack (D5).  The bastion admits the rack and nothing else, so from anywhere
else there is a third hop in front: ``laptop -> rack:2222 -> bastion -> ...``, configured as
``SSH_JUMP_*`` and left blank on the rack itself.  Two implementations:

**Tunnel (default, verified working).**  paramiko opens a ``direct-tcpip`` channel through the
bastion to the internal host, a second SSH session runs over that channel, and a third channel
carries MySQL's wire protocol to PyMySQL.  This is what buys real bind parameters -- and it means
the MySQL password never appears in a command line, a ``ps`` listing, or a shell history.

**Shell (fallback).**  If a bastion ever forbids TCP forwarding, ``mysql --vertical -e`` runs on
the internal host and the output is parsed.  Bind parameters are impossible over a shell, so
values are validated against a strict allowlist and quoted.  Deliberately the second choice.

Neither implementation logs a password: every ``ProvisionError`` raised here is built from the
host and user only, and ``config.load()`` has already registered both passwords with the
redactor, so even an unexpected paramiko message is scrubbed on its way to a log.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from typing import Any, Final

from ..config import Config, MysqlConfig, SshHopConfig
from ..errors import ProvisionError, TransientError
from ..logging_setup import get_logger
from .mysql_client import QueryExecutor
from .vertical_parser import parse_vertical

log = get_logger(__name__)

#: Values interpolated into a shell-transport query must match this. CSP codes are alphanumeric
#: and service_provider is an int, so anything else is either a bug or an injection attempt.
_SAFE_VALUE: Final = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")


class PyMySQLExecutor:
    """Runs queries over an open PyMySQL connection."""

    def __init__(self, connection: Any) -> None:
        self._connection = connection

    def fetch_all(self, sql: str, params: tuple[Any, ...]) -> list[dict[str, Any]]:
        with self._connection.cursor() as cursor:
            cursor.execute(sql, params)
            return list(cursor.fetchall())


class ShellExecutor:
    """Runs queries as ``mysql --vertical -e`` on the internal host and parses the output."""

    def __init__(self, ssh_client: Any, cfg: MysqlConfig) -> None:
        self._ssh = ssh_client
        self._cfg = cfg

    def fetch_all(self, sql: str, params: tuple[Any, ...]) -> list[dict[str, Any]]:
        statement = self._interpolate(sql, params)
        # The password goes in via MYSQL_PWD in the channel environment where the server permits
        # it, and otherwise on the command line -- which is why this transport is the fallback.
        command = (
            f"mysql --batch --vertical --raw "
            f"-u {_shell_quote(self._cfg.user)} "
            f"-h {_shell_quote(self._cfg.host)} -P {self._cfg.port} "
            f"{_shell_quote(self._cfg.database)} -e {_shell_quote(statement)}"
        )
        password = self._cfg.password.get_secret_value() if self._cfg.password else ""
        _stdin, stdout, stderr = self._ssh.exec_command(
            f"MYSQL_PWD={_shell_quote(password)} {command}", timeout=self._cfg.connect_timeout_seconds
        )
        output = stdout.read().decode("utf-8", errors="replace")
        status = stdout.channel.recv_exit_status()
        if status != 0:
            error = stderr.read().decode("utf-8", errors="replace").strip()
            # Never include `command` here: it carries the interpolated statement.
            raise ProvisionError(f"mysql exited {status} on the internal host: {error[:400]}")
        return [dict(row) for row in parse_vertical(output)]

    def _interpolate(self, sql: str, params: tuple[Any, ...]) -> str:
        """Substitute ``%s`` placeholders, refusing anything outside the allowlist.

        There is no bind-parameter mechanism over a shell.  Rather than pretend otherwise, every
        value must match ``_SAFE_VALUE`` -- alphanumerics, dot, dash, underscore -- which the two
        real parameters (an alphanumeric CSP code, a numeric service_provider) always do.
        """
        parts = sql.split("%s")
        if len(parts) - 1 != len(params):
            raise ProvisionError(
                f"query has {len(parts) - 1} placeholders but {len(params)} parameters"
            )
        rendered = parts[0]
        for value, tail in zip(params, parts[1:], strict=True):
            text = str(value)
            if not _SAFE_VALUE.match(text):
                raise ProvisionError(
                    "refusing to interpolate a value that is not plain alphanumeric into a shell "
                    "query; use DB_TRANSPORT=tunnel for values like this"
                )
            rendered += f"'{text}'{tail}"
        return rendered


@contextmanager
def open_executor(cfg: Config) -> Iterator[QueryExecutor]:
    """Open the SSH path -- jump first, when one is set -- and yield an executor.

    Closes everything on the way out, innermost first.
    """
    cfg.require_db()
    import paramiko  # imported lazily so offline tests never need it

    with ExitStack() as stack:
        # The bastion admits the rack only, so anywhere else goes through the rack first.
        bastion_sock = None
        if cfg.ssh_jump is not None:
            jump = _connect_hop(paramiko, cfg.ssh_jump, sock=None)
            stack.callback(jump.close)
            bastion_sock = _open_channel(
                jump, cfg.ssh_bastion.host, cfg.ssh_bastion.port, cfg.ssh_jump
            )
        bastion = _connect_hop(paramiko, cfg.ssh_bastion, sock=bastion_sock)
        stack.callback(bastion.close)
        internal_channel = _open_channel(
            bastion, cfg.ssh_internal.host, cfg.ssh_internal.port, cfg.ssh_bastion
        )
        internal = _connect_hop(paramiko, cfg.ssh_internal, sock=internal_channel)
        stack.callback(internal.close)
        if cfg.mysql.transport == "shell":
            log.info("using the shell transport", extra={"event": "db_transport"})
            yield ShellExecutor(internal, cfg.mysql)
        else:
            connection = _open_mysql(internal, cfg)
            stack.callback(connection.close)
            yield PyMySQLExecutor(connection)


def _connect_hop(paramiko: Any, hop: SshHopConfig, *, sock: Any) -> Any:
    client = paramiko.SSHClient()
    client.load_system_host_keys()
    # AutoAdd rather than RejectUnknown: the internal host's key is not in our known_hosts (we
    # reach it through the bastion, so the bastion holds it), and a first run must not fail on
    # that. The hop itself is authenticated by password/key.
    client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    timeout = float(hop.connect_timeout_seconds)
    kwargs: dict[str, Any] = {
        "port": hop.port,
        "username": hop.user,
        "timeout": timeout,
        "banner_timeout": timeout,
        "auth_timeout": timeout,
        "look_for_keys": False,
        "allow_agent": False,
    }
    if sock is not None:
        kwargs["sock"] = sock
    if hop.key_path is not None:
        kwargs["key_filename"] = str(hop.key_path.expanduser())
    if hop.password is not None:
        kwargs["password"] = hop.password.get_secret_value()

    try:
        client.connect(hop.host, **kwargs)
    except paramiko.AuthenticationException as e:
        raise ProvisionError(
            f"SSH authentication rejected at the {hop.label} hop ({hop.user}@{hop.host}); check "
            f"SSH_{hop.label.upper()}_PASSWORD or SSH_{hop.label.upper()}_KEY_PATH"
        ) from e
    except (OSError, paramiko.SSHException) as e:
        raise TransientError(
            f"could not reach the {hop.label} hop at {hop.host}:{hop.port} ({type(e).__name__})"
        ) from e
    return client


def _open_channel(client: Any, host: str, port: int, hop: SshHopConfig) -> Any:
    transport = client.get_transport()
    if transport is None:
        raise TransientError(f"the {hop.label} SSH transport closed before a channel was opened")
    try:
        return transport.open_channel(
            "direct-tcpip", (host, port), ("127.0.0.1", 0),
            timeout=float(hop.connect_timeout_seconds),
        )
    except Exception as e:
        raise ProvisionError(
            f"the {hop.label} host refused to forward to {host}:{port} -- if TCP forwarding is "
            "disabled, set DB_TRANSPORT=shell"
        ) from e


def _open_mysql(internal_client: Any, cfg: Config) -> Any:
    import pymysql

    channel = _open_channel(
        internal_client, cfg.mysql.host, cfg.mysql.port, cfg.ssh_internal
    )
    assert cfg.mysql.password is not None  # require_db() guaranteed this
    connection = pymysql.connect(
        user=cfg.mysql.user,
        password=cfg.mysql.password.get_secret_value(),
        database=cfg.mysql.database,
        charset="utf8mb4",
        cursorclass=pymysql.cursors.DictCursor,
        connect_timeout=cfg.mysql.connect_timeout_seconds,
        defer_connect=True,
    )
    try:
        connection.connect(sock=channel)
    except pymysql.err.OperationalError as e:
        errno = e.args[0] if e.args else 0
        if errno == 1045:
            raise ProvisionError(
                f"MySQL rejected the credentials for {cfg.mysql.user!r}; check MYSQL_PASSWORD. "
                "If it contains '#', make sure it is quoted in .env"
            ) from e
        if errno == 1044:
            raise ProvisionError(
                f"MySQL accepted the password but {cfg.mysql.user!r} cannot open "
                f"{cfg.mysql.database!r}"
            ) from e
        raise TransientError(f"MySQL connection failed (errno {errno})") from e
    return connection


def _shell_quote(value: str) -> str:
    """POSIX single-quote a value for the shell transport."""
    return "'" + value.replace("'", "'\\''") + "'"
