"""`--health` must say when the rewrite step cannot find its CLI.

Until 2026-10-07 the check only printed LLM_PROVIDER, while every rack run
silently fell back to the template: `claude` is not on the rack's PATH.
"""

from __future__ import annotations

import stat

from app.config.settings import Settings
from app.observability.health import _llm_provider
from tests.unit.test_api import env_mapping


def _settings(tmp_path, **env) -> Settings:
    return Settings.from_mapping(env_mapping(tmp_path, LLM_PROVIDER="claude_code", **env))


def test_a_cli_off_path_fails_the_check(tmp_path):
    check = _llm_provider(_settings(tmp_path, CLAUDE_COMMAND=str(tmp_path / "nope" / "claude")))
    assert not check.ok
    assert "not found" in check.detail


def test_the_full_path_and_seat_pass(tmp_path):
    cli = tmp_path / "claude"
    cli.write_text("#!/bin/sh\n")
    cli.chmod(cli.stat().st_mode | stat.S_IXUSR)
    seat = tmp_path / ".claude_home"
    seat.mkdir()
    check = _llm_provider(
        _settings(tmp_path, CLAUDE_COMMAND=str(cli), CLAUDE_CONFIG_DIR=str(seat))
    )
    assert check.ok, check.detail


def test_a_missing_seat_fails_the_check(tmp_path):
    cli = tmp_path / "claude"
    cli.write_text("#!/bin/sh\n")
    cli.chmod(cli.stat().st_mode | stat.S_IXUSR)
    check = _llm_provider(
        _settings(tmp_path, CLAUDE_COMMAND=str(cli), CLAUDE_CONFIG_DIR=str(tmp_path / "gone"))
    )
    assert not check.ok


def test_no_provider_is_not_a_failure(tmp_path):
    settings = Settings.from_mapping(env_mapping(tmp_path, LLM_PROVIDER="none"))
    assert _llm_provider(settings).ok
