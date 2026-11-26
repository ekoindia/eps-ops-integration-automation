"""The exposure guard checks the address uvicorn binds, not the one `.env` names (H3).

`create_app` ran `require_auth()` against `settings.api.host` from `.env` while uvicorn
bound `--host`, so `--host 0.0.0.0` beside `API_HOST=127.0.0.1` and an empty `JWT_SECRET`
started silently and served the whole API to the network unauthenticated.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from app.config.settings import Settings
from app.domain.errors import ConfigurationError
from tests.unit.test_api import env_mapping

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

from serve_api import settings_for_bind


def _open_settings(tmp_path: Path) -> Settings:
    return Settings.from_mapping(env_mapping(tmp_path, API_HOST="127.0.0.1", JWT_SECRET=""))


def test_a_network_host_on_the_command_line_is_refused_without_a_secret(tmp_path: Path) -> None:
    with pytest.raises(ConfigurationError, match="JWT_SECRET"):
        settings_for_bind(_open_settings(tmp_path), "0.0.0.0", None)


def test_the_command_line_host_is_what_the_app_is_built_with(tmp_path: Path) -> None:
    bound = settings_for_bind(_open_settings(tmp_path), "localhost", 9999)
    assert (bound.api.host, bound.api.port) == ("localhost", 9999)


def test_no_override_keeps_the_env_values(tmp_path: Path) -> None:
    settings = _open_settings(tmp_path)
    assert settings_for_bind(settings, None, None).api == settings.api


def test_the_script_itself_refuses_before_binding(tmp_path: Path) -> None:
    """End to end, through argv. A timeout here means the server started: the bug."""
    env_file = tmp_path / ".env"
    env_file.write_text(
        "\n".join(f"{k}={v}" for k, v in env_mapping(tmp_path, API_HOST="127.0.0.1", JWT_SECRET="").items())
        + "\n",
        encoding="utf-8",
    )
    clean = {k: v for k, v in os.environ.items() if not k.startswith("API_") and k != "JWT_SECRET"}
    done = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "serve_api.py"), "--env", str(env_file),
         "--host", "0.0.0.0", "--port", "0"],
        cwd=ROOT, env=clean, capture_output=True, text=True, timeout=30, check=False,
    )
    assert done.returncode == 2, done.stderr
    assert "refusing to start" in done.stderr and "JWT_SECRET" in done.stderr
