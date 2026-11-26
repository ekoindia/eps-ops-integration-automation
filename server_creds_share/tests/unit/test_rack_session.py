"""What ``scripts/rack_session.py`` accepts as a rack configuration, and what it refuses.

Only the offline half is covered here: ``load_settings`` and ``Result``. Nothing in this file opens
a socket, so the suite still runs on a laptop with no route to the rack -- which is the same reason
``connect()`` imports paramiko lazily.

The validation is the part worth pinning. It is the only place that rejects the four mistakes that
otherwise surface as an unrelated-looking failure much later: a ``user@host`` becomes a DNS error, a
relative ``RACK_DIR`` silently resolves against the login user's home (``/home/deploy``, shared with
a dozen other automations, *not* this project's directory), a missing credential becomes an auth
rejection, and a non-numeric port becomes a ``ValueError`` from inside paramiko.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent.parent

GOOD = {
    "RACK_HOST": "122.10.20.30",
    "RACK_PORT": "2222",
    "RACK_USER": "deploy",
    "RACK_DIR": "/home/sourya/redhat_api_automation",
    "RACK_PASSWORD": "not-the-real-one",
}


def _load_rack_session():  # type: ignore[no-untyped-def]
    """Import ``scripts/rack_session.py`` by path -- ``scripts/`` is not a package."""
    spec = importlib.util.spec_from_file_location(
        "rack_session", ROOT / "scripts" / "rack_session.py"
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules["rack_session"] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def rack_session():  # type: ignore[no-untyped-def]
    return _load_rack_session()


@pytest.fixture(autouse=True)
def _no_ambient_rack_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """``load_settings`` lets the real environment win over the file, so clear it.

    Without this, a developer who happens to have ``RACK_HOST`` exported would see these tests
    pass or fail based on their shell rather than on the code.
    """
    for key in ("RACK_HOST", "RACK_PORT", "RACK_USER", "RACK_DIR", "RACK_PASSWORD", "RACK_KEY_PATH"):
        monkeypatch.delenv(key, raising=False)


def _env_file(tmp_path: Path, **overrides: str) -> Path:
    """Write an .env holding GOOD plus overrides; an empty value omits the key entirely."""
    values = {**GOOD, **overrides}
    path = tmp_path / ".env"
    path.write_text(
        "".join(f"{k}={v}\n" for k, v in values.items() if v != ""),
        encoding="utf-8",
    )
    return path


def test_a_good_env_file_loads(rack_session, tmp_path: Path) -> None:  # type: ignore[no-untyped-def]
    settings = rack_session.load_settings(_env_file(tmp_path))
    assert settings.host == "122.10.20.30"
    assert settings.port == 2222
    assert settings.user == "deploy"
    assert settings.remote_dir == "/home/sourya/redhat_api_automation"
    assert settings.target == "deploy@122.10.20.30:2222"


def test_the_target_string_carries_no_credential(rack_session, tmp_path: Path) -> None:  # type: ignore[no-untyped-def]
    """``target`` is printed by every entry point, so it must stay safe to paste (INV-3)."""
    settings = rack_session.load_settings(_env_file(tmp_path, RACK_PASSWORD="hunter2-secret"))
    assert "hunter2-secret" not in settings.target


def test_a_user_in_RACK_HOST_is_rejected(rack_session, tmp_path: Path) -> None:  # type: ignore[no-untyped-def]
    """paramiko would take ``deploy@host`` as a hostname and fail on DNS instead."""
    with pytest.raises(rack_session.RackError, match="bare host"):
        rack_session.load_settings(_env_file(tmp_path, RACK_HOST="deploy@122.10.20.30"))


def test_a_relative_RACK_DIR_is_rejected(rack_session, tmp_path: Path) -> None:  # type: ignore[no-untyped-def]
    """Every remote path is derived from RACK_DIR; a relative one resolves into the wrong home."""
    with pytest.raises(rack_session.RackError, match="absolute"):
        rack_session.load_settings(_env_file(tmp_path, RACK_DIR="redhat_api_automation"))


def test_no_credential_at_all_is_rejected(rack_session, tmp_path: Path) -> None:  # type: ignore[no-untyped-def]
    with pytest.raises(rack_session.RackError, match="no credentials"):
        rack_session.load_settings(_env_file(tmp_path, RACK_PASSWORD=""))


def test_a_key_path_that_does_not_exist_is_rejected(rack_session, tmp_path: Path) -> None:  # type: ignore[no-untyped-def]
    """Better here than as an auth rejection that reads like a wrong password."""
    with pytest.raises(rack_session.RackError, match="RACK_KEY_PATH does not exist"):
        rack_session.load_settings(
            _env_file(tmp_path, RACK_PASSWORD="", RACK_KEY_PATH=str(tmp_path / "absent_key"))
        )


def test_a_key_path_that_exists_is_accepted_without_a_password(rack_session, tmp_path: Path) -> None:  # type: ignore[no-untyped-def]
    key = tmp_path / "id_ed25519"
    key.write_text("not a real key", encoding="utf-8")
    settings = rack_session.load_settings(
        _env_file(tmp_path, RACK_PASSWORD="", RACK_KEY_PATH=str(key))
    )
    assert settings.key_path == str(key)
    assert settings.password == ""


@pytest.mark.parametrize("missing", ["RACK_HOST", "RACK_USER", "RACK_DIR"])
def test_each_required_key_is_named_when_absent(rack_session, tmp_path: Path, missing: str) -> None:  # type: ignore[no-untyped-def]
    with pytest.raises(rack_session.RackError, match=missing):
        rack_session.load_settings(_env_file(tmp_path, **{missing: ""}))


def test_a_non_numeric_port_is_rejected(rack_session, tmp_path: Path) -> None:  # type: ignore[no-untyped-def]
    with pytest.raises(rack_session.RackError, match="not a number"):
        rack_session.load_settings(_env_file(tmp_path, RACK_PORT="2222x"))


def test_an_absent_port_defaults_to_22(rack_session, tmp_path: Path) -> None:  # type: ignore[no-untyped-def]
    assert rack_session.load_settings(_env_file(tmp_path, RACK_PORT="")).port == 22


def test_the_real_env_overrides_the_file(rack_session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:  # type: ignore[no-untyped-def]
    """Documented precedence, and how a one-off run targets a different box without editing .env."""
    monkeypatch.setenv("RACK_USER", "sourya")
    assert rack_session.load_settings(_env_file(tmp_path)).user == "sourya"


def test_check_returns_self_on_success_and_raises_on_failure(rack_session) -> None:  # type: ignore[no-untyped-def]
    ok = rack_session.Result(command="true", exit_status=0, stdout="fine", stderr="")
    assert ok.ok is True
    assert ok.check() is ok

    bad = rack_session.Result(command="false", exit_status=2, stdout="", stderr="no such file")
    assert bad.ok is False
    with pytest.raises(rack_session.RackError, match="no such file"):
        bad.check()


def test_a_silent_failure_still_produces_a_usable_message(rack_session) -> None:  # type: ignore[no-untyped-def]
    """A non-zero exit with both streams empty must not raise a message with a blank in it."""
    silent = rack_session.Result(command="false", exit_status=1, stdout="", stderr="")
    with pytest.raises(rack_session.RackError, match="no output"):
        silent.check()
