"""The SSH path to the partner database, hop by hop, against a fake paramiko.

No socket is opened. The fakes record each ``connect`` and which host's channel
it rode, so these tests pin the *shape* of the path -- in particular the jump
hop a laptop needs, since the bastion admits the rack and nothing else.
"""

from __future__ import annotations

import sys
import types
from typing import Any

import pytest

from app.config.masking import clear_registry
from app.config.settings import ConfigurationError, _partner_db
from app.partners.transport import open_executor

BASE_ENV = {
    "SSH_BASTION_HOST": "198.51.100.10",
    "SSH_BASTION_PORT": "22022",
    "SSH_BASTION_USER": "deploy",
    "SSH_BASTION_PASSWORD": "bastion-pw",
    "SSH_INTERNAL_HOST": "10.0.0.5",
    "SSH_INTERNAL_USER": "deploy",
    "SSH_INTERNAL_PASSWORD": "internal-pw",
    "MYSQL_HOST": "127.0.0.1",
    "MYSQL_USER": "deploy",
    "MYSQL_PASSWORD": "mysql-pw",
    "MYSQL_DATABASE": "ekodb_icici",
}
JUMP_ENV = {
    "SSH_JUMP_HOST": "203.0.113.78",
    "SSH_JUMP_PORT": "2222",
    "SSH_JUMP_USER": "deploy",
    "SSH_JUMP_PASSWORD": "jump-pw",
}


@pytest.fixture(autouse=True)
def _forget_the_fake_passwords() -> Any:
    """``_partner_db`` registers every password globally; leave none behind for other tests."""
    yield
    clear_registry()


class _Channel:
    def __init__(self, via: str) -> None:
        self.via = via


class _Client:
    def __init__(self, log: list[Any]) -> None:
        self.log, self.host = log, ""

    def load_system_host_keys(self) -> None: ...
    def set_missing_host_key_policy(self, policy: Any) -> None: ...

    def connect(self, host: str, **kwargs: Any) -> None:
        self.host = host
        sock = kwargs.get("sock")
        self.log.append(("connect", host, kwargs["port"], sock.via if sock else None))

    def get_transport(self) -> Any:
        client = self

        class _T:
            def open_channel(self, kind: str, dest: Any, src: Any, timeout: float) -> _Channel:
                client.log.append(("channel", client.host, dest))
                return _Channel(client.host)

        return _T()

    def close(self) -> None:
        self.log.append(("close", self.host))


class _Connection:
    def __init__(self, log: list[Any]) -> None:
        self.log = log

    def connect(self, sock: _Channel) -> None:
        self.log.append(("mysql", sock.via))

    def close(self) -> None:
        self.log.append(("close", "mysql"))


@pytest.fixture
def log(monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    entries: list[Any] = []
    paramiko = types.ModuleType("paramiko")
    paramiko.SSHClient = lambda: _Client(entries)  # type: ignore[attr-defined]
    paramiko.AutoAddPolicy = lambda: None  # type: ignore[attr-defined]
    paramiko.AuthenticationException = type("AuthErr", (Exception,), {})  # type: ignore[attr-defined]
    paramiko.SSHException = type("SSHErr", (Exception,), {})  # type: ignore[attr-defined]
    pymysql = types.ModuleType("pymysql")
    pymysql.connect = lambda **kwargs: _Connection(entries)  # type: ignore[attr-defined]
    pymysql.cursors = types.SimpleNamespace(DictCursor=object)  # type: ignore[attr-defined]
    pymysql.err = types.SimpleNamespace(OperationalError=type("OpErr", (Exception,), {}))  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "paramiko", paramiko)
    monkeypatch.setitem(sys.modules, "pymysql", pymysql)
    return entries


def _open(env: dict[str, str]) -> None:
    settings = types.SimpleNamespace(partner_db=_partner_db(env))
    with open_executor(settings):
        pass


def test_no_jump_hop_unless_one_is_configured() -> None:
    assert _partner_db(dict(BASE_ENV)).jump is None


def test_a_jump_host_without_a_user_is_refused() -> None:
    env = {**BASE_ENV, **JUMP_ENV, "SSH_JUMP_USER": ""}
    with pytest.raises(ConfigurationError, match="SSH_JUMP_USER"):
        _partner_db(env)


def test_without_a_jump_the_bastion_is_dialled_directly(log: list[Any]) -> None:
    _open(dict(BASE_ENV))
    assert [e for e in log if e[0] == "connect"] == [
        ("connect", "198.51.100.10", 22022, None),
        ("connect", "10.0.0.5", 22, "198.51.100.10"),
    ]
    assert ("mysql", "10.0.0.5") in log


def test_a_jump_hop_carries_the_bastion(log: list[Any]) -> None:
    _open({**BASE_ENV, **JUMP_ENV})
    assert [e for e in log if e[0] == "connect"] == [
        ("connect", "203.0.113.78", 2222, None),
        ("connect", "198.51.100.10", 22022, "203.0.113.78"),
        ("connect", "10.0.0.5", 22, "198.51.100.10"),
    ]
    assert [e[1] for e in log if e[0] == "close"] == [
        "mysql", "10.0.0.5", "198.51.100.10", "203.0.113.78",
    ]
