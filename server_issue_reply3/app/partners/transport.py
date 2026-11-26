"""How a partner query reaches MySQL: two SSH hops, then PyMySQL.

``here -> bastion -> internal -> 3306``. Both hops are required even from the
rack; that is a property of the network, not of where this runs. The bastion
admits the rack and nothing else, so from a laptop there is a third hop in
front -- ``laptop -> rack -> bastion -> ...`` -- set as ``SSH_JUMP_*`` and left
blank on the rack.

**Tunnel only.** ``server_creds_share`` also carries a shell fallback that runs
``mysql --vertical -e`` on the internal host when a bastion forbids TCP
forwarding. It is deliberately not reproduced here. That path cannot use bind
parameters, so it validates values against an allowlist and quotes them by hand
-- a reasonable trade for a provisioning run a human triggers, and the wrong one
for a service that reads partner-supplied text out of support mail every fifteen
minutes. If forwarding is ever disabled, this repository degrades to "cannot
verify", which is a safe answer; a hand-quoted query built from mail content is
not.

**paramiko and PyMySQL are imported inside the function.** The offline test
suite must keep running with neither installed, which is what lets every rule,
every golden case and every draft be exercised with no network and no database.

**Nothing here logs a credential.** Every error is built from host and user
only, and the settings loader registers both passwords with the redactor before
this module is reachable, so even an unexpected library message is scrubbed.
"""

from __future__ import annotations

import logging
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from typing import Any

from app.partners.mysql import LookupUnavailable

logger = logging.getLogger(__name__)


class PyMySQLExecutor:
    """Runs queries over an open PyMySQL connection, with real bind parameters."""

    def __init__(self, connection: Any) -> None:
        self._connection = connection

    def fetch_all(self, sql: str, params: tuple[Any, ...]) -> list[dict[str, Any]]:
        with self._connection.cursor() as cursor:
            cursor.execute(sql, params)
            return list(cursor.fetchall())


class LazyTunnelExecutor:
    """Opens the tunnel on the first query, and not before.

    Most runs never need it. A batch of twenty threads is usually staging
    tickets, already-answered threads and mail that is not an integration
    question at all, and opening two SSH hops for those would spend seconds and
    a pair of connections to learn nothing. The first production ticket that
    names a partner pays for the connection; the rest of the run reuses it.

    A failed open is **remembered**. Without that, twenty production tickets on
    a run where the bastion is down mean twenty connection timeouts, and the run
    outlives its cron slot. The first failure answers for all of them, which is
    the same answer anyway.
    """

    def __init__(self, settings: Any) -> None:
        self._settings = settings
        self._stack: ExitStack | None = None
        self._executor: PyMySQLExecutor | None = None
        self._failure: LookupUnavailable | None = None

    def fetch_all(self, sql: str, params: tuple[Any, ...]) -> list[dict[str, Any]]:
        return self._open().fetch_all(sql, params)

    def _open(self) -> PyMySQLExecutor:
        if self._failure is not None:
            raise self._failure
        if self._executor is not None:
            return self._executor
        stack = ExitStack()
        try:
            self._executor = stack.enter_context(open_executor(self._settings))
        except LookupUnavailable as exc:
            stack.close()
            self._failure = exc
            raise
        self._stack = stack
        return self._executor

    def close(self) -> None:
        if self._stack is not None:
            self._stack.close()
            self._stack = None
        self._executor = None


@contextmanager
def open_executor(settings: Any) -> Iterator[PyMySQLExecutor]:
    """Open the SSH path -- jump first, when set -- and yield an executor.

    Closes everything on exit, innermost first.

    Every failure is a :class:`LookupUnavailable`. The caller's job is to turn
    that into "we could not check your credentials", never into "your Eko code
    is not one of ours" -- a tunnel refusal is not a fact about the partner.
    """
    db = settings.partner_db
    try:
        import paramiko
    except ImportError as exc:  # pragma: no cover -- depends on the install
        raise LookupUnavailable(
            "paramiko is not installed, so the partner database cannot be reached"
        ) from exc

    with ExitStack() as stack:
        # The bastion admits the rack only, so anywhere else goes through the rack first.
        bastion_sock = None
        if db.jump is not None:
            jump = _connect_hop(paramiko, db.jump, sock=None)
            stack.callback(jump.close)
            bastion_sock = _open_channel(jump, db.bastion.host, db.bastion.port, db.jump)
        bastion = _connect_hop(paramiko, db.bastion, sock=bastion_sock)
        stack.callback(bastion.close)
        channel = _open_channel(bastion, db.internal.host, db.internal.port, db.bastion)
        internal = _connect_hop(paramiko, db.internal, sock=channel)
        stack.callback(internal.close)
        connection = _open_mysql(paramiko, internal, db)
        stack.callback(connection.close)
        logger.info("partner database tunnel open")
        yield PyMySQLExecutor(connection)


def _connect_hop(paramiko: Any, hop: Any, *, sock: Any) -> Any:
    client = paramiko.SSHClient()
    client.load_system_host_keys()
    # AutoAdd rather than RejectUnknown, matching the sibling project: the
    # internal host's key is not in our known_hosts, because we reach it through
    # the bastion. The hop itself is authenticated by key or password.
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
    if hop.key_path:
        kwargs["key_filename"] = str(hop.key_path)
    if hop.password:
        kwargs["password"] = hop.password.reveal()

    try:
        client.connect(hop.host, **kwargs)
    except paramiko.AuthenticationException as exc:
        raise LookupUnavailable(
            f"SSH authentication rejected at the {hop.label} hop ({hop.user}@{hop.host})"
        ) from exc
    except (OSError, paramiko.SSHException) as exc:
        raise LookupUnavailable(
            f"could not reach the {hop.label} hop at {hop.host}:{hop.port} "
            f"({type(exc).__name__})"
        ) from exc
    return client


def _open_channel(client: Any, host: str, port: int, hop: Any) -> Any:
    transport = client.get_transport()
    if transport is None:
        raise LookupUnavailable(
            f"the {hop.label} SSH transport closed before a channel was opened"
        )
    try:
        return transport.open_channel(
            "direct-tcpip",
            (host, port),
            ("127.0.0.1", 0),
            timeout=float(hop.connect_timeout_seconds),
        )
    except Exception as exc:
        raise LookupUnavailable(
            f"the {hop.label} host refused to forward to {host}:{port}"
        ) from exc


def _open_mysql(paramiko: Any, internal: Any, db: Any) -> Any:
    try:
        import pymysql
    except ImportError as exc:  # pragma: no cover -- depends on the install
        raise LookupUnavailable(
            "PyMySQL is not installed, so the partner database cannot be reached"
        ) from exc

    channel = _open_channel(internal, db.host, db.port, db.internal)
    connection = pymysql.connect(
        user=db.user,
        password=db.password.reveal(),
        database=db.database,
        charset="utf8mb4",
        cursorclass=pymysql.cursors.DictCursor,
        connect_timeout=db.connect_timeout_seconds,
        defer_connect=True,
    )
    try:
        connection.connect(sock=channel)
    except pymysql.err.OperationalError as exc:
        errno = exc.args[0] if exc.args else 0
        if errno == 1045:
            raise LookupUnavailable(
                f"MySQL rejected the credentials for {db.user!r}"
            ) from exc
        if errno == 1044:
            raise LookupUnavailable(
                f"MySQL accepted the password but {db.user!r} cannot open {db.database!r}"
            ) from exc
        raise LookupUnavailable(f"MySQL connection failed (errno {errno})") from exc
    return connection
