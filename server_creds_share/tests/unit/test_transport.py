"""The SSH path ``open_executor`` builds, hop by hop -- checked against a fake paramiko.

Nothing here opens a socket. The fake records every ``connect`` and ``open_channel`` so the
assertions are about the *shape* of the path: which host each hop dials, and which channel it
dials it over. That shape is the whole change for a laptop, where the bastion admits the rack
only and every connection has to go ``rack -> bastion -> internal``.
"""

from __future__ import annotations

import sys
import types
from typing import Any

import pytest

from eko_provision.config import Config
from eko_provision.db.transport import ShellExecutor, open_executor


class _Channel:
    def __init__(self, via: str, target: tuple[str, int]) -> None:
        self.via, self.target = via, target


class _Transport:
    def __init__(self, client: _Client) -> None:
        self._client = client

    def open_channel(self, kind: str, dest: tuple[str, int], src: Any, timeout: float) -> _Channel:
        assert kind == "direct-tcpip"
        channel = _Channel(self._client.host, dest)
        self._client.log.append(("channel", self._client.host, dest))
        return channel


class _Client:
    def __init__(self, log: list[Any]) -> None:
        self.log = log
        self.host = ""
        self.closed = False

    def load_system_host_keys(self) -> None: ...
    def set_missing_host_key_policy(self, policy: Any) -> None: ...

    def connect(self, host: str, **kwargs: Any) -> None:
        self.host = host
        sock = kwargs.get("sock")
        self.log.append(("connect", host, kwargs["port"], sock.via if sock else None))

    def get_transport(self) -> _Transport:
        return _Transport(self)

    def close(self) -> None:
        self.closed = True
        self.log.append(("close", self.host))


@pytest.fixture
def fake_paramiko(monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    log: list[Any] = []
    module = types.ModuleType("paramiko")
    module.SSHClient = lambda: _Client(log)  # type: ignore[attr-defined]
    module.AutoAddPolicy = lambda: None  # type: ignore[attr-defined]
    module.AuthenticationException = type("AuthenticationException", (Exception,), {})  # type: ignore[attr-defined]
    module.SSHException = type("SSHException", (Exception,), {})  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "paramiko", module)
    return log


def _shell_cfg(env: dict[str, str], **extra: str) -> Config:
    # The shell transport stops at the internal hop, so no fake PyMySQL is needed.
    return Config.load(env={**env, "DB_TRANSPORT": "shell", **extra})


def test_without_a_jump_the_bastion_is_dialled_directly(
    valid_env: dict[str, str], fake_paramiko: list[Any]
) -> None:
    with open_executor(_shell_cfg(valid_env)) as executor:
        assert isinstance(executor, ShellExecutor)
    connects = [entry for entry in fake_paramiko if entry[0] == "connect"]
    assert connects == [
        ("connect", "198.51.100.10", 22022, None),
        ("connect", "10.0.0.5", 22, "198.51.100.10"),
    ]


def test_a_jump_hop_carries_the_bastion(
    valid_env: dict[str, str], fake_paramiko: list[Any]
) -> None:
    cfg = _shell_cfg(
        valid_env,
        SSH_JUMP_HOST="203.0.113.78",
        SSH_JUMP_PORT="2222",
        SSH_JUMP_USER="deploy",
        SSH_JUMP_PASSWORD="jump-test-pw",
    )
    with open_executor(cfg):
        pass
    connects = [entry for entry in fake_paramiko if entry[0] == "connect"]
    assert connects == [
        ("connect", "203.0.113.78", 2222, None),
        ("connect", "198.51.100.10", 22022, "203.0.113.78"),
        ("connect", "10.0.0.5", 22, "198.51.100.10"),
    ]
    assert ("channel", "203.0.113.78", ("198.51.100.10", 22022)) in fake_paramiko


def test_every_hop_is_closed_innermost_first(
    valid_env: dict[str, str], fake_paramiko: list[Any]
) -> None:
    cfg = _shell_cfg(
        valid_env, SSH_JUMP_HOST="203.0.113.78", SSH_JUMP_USER="deploy", SSH_JUMP_PASSWORD="pw"
    )
    with open_executor(cfg):
        pass
    closes = [entry[1] for entry in fake_paramiko if entry[0] == "close"]
    assert closes == ["10.0.0.5", "198.51.100.10", "203.0.113.78"]
