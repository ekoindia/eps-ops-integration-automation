from __future__ import annotations

from pathlib import Path

import pytest

from app.config.settings import (
    DEFAULT_GMAIL_QUERY,
    Settings,
    parse_env_file,
)
from app.domain.errors import ConfigurationError

MINIMAL = {
    "STAGING_BASE_HOST": "staging.eko.in",
    "STAGING_BASE_PORT": "25004",
    "STAGING_VERSION_PREFIX": "/ekoapi/v3",
    "STAGING_USER_CODE": "20810200",
    "STAGING_INITIATOR_ID": "9999999999",
    "STAGING_DEVELOPER_KEY": "d" * 32,
    "STAGING_SECRET_KEY": "s" * 44,
    "STAGING_SECRET_KEY_TIMESTAMP": "1700000000000",
    "STAGING_AUTH_KEY": "a" * 36,
}


def test_loads_from_mapping():
    settings = Settings.from_mapping(dict(MINIMAL))
    assert settings.staging_port == 25004
    assert settings.history_lookback_days == 15  # brief default, not the reference 7d


def test_missing_credential_is_a_clear_error():
    env = dict(MINIMAL)
    del env["STAGING_USER_CODE"]
    with pytest.raises(ConfigurationError, match="STAGING_USER_CODE"):
        Settings.from_mapping(env)


def test_non_integer_port_is_rejected():
    env = dict(MINIMAL) | {"STAGING_BASE_PORT": "not-a-port"}
    with pytest.raises(ConfigurationError, match="STAGING_BASE_PORT"):
        Settings.from_mapping(env)


def test_version_prefix_is_normalised():
    settings = Settings.from_mapping(dict(MINIMAL) | {"STAGING_VERSION_PREFIX": "ekoapi/v3"})
    assert settings.staging_version_prefix == "/ekoapi/v3"


def test_profile_exposes_business_rule_port():
    profile = Settings.from_mapping(dict(MINIMAL)).staging_profile()
    assert profile.base_url() == "https://staging.eko.in:25004/ekoapi/v3"
    assert profile.port_authority == "BUSINESS_RULE"


def test_env_file_parsing_handles_quotes_comments_and_export(tmp_path):
    path = tmp_path / ".env"
    path.write_text(
        '# comment\nexport A=1\nB="quoted value"\nC=\'single\'\n\nD=\n', encoding="utf-8"
    )
    assert parse_env_file(path) == {"A": "1", "B": "quoted value", "C": "single", "D": ""}


def test_env_example_contains_no_values():
    """The committed template must never carry a real value."""
    from pathlib import Path

    example = Path(__file__).resolve().parents[2] / ".env.example"
    for line in example.read_text(encoding="utf-8").splitlines():
        if "=" not in line or line.lstrip().startswith("#"):
            continue
        key, _, value = line.partition("=")
        if key.startswith("STAGING_") and key not in {
            "STAGING_BASE_HOST",
            "STAGING_BASE_PORT",
            "STAGING_VERSION_PREFIX",
        }:
            assert value == "", f"{key} must be blank in .env.example"


def test_text_only_groq_model_is_rejected_loudly():
    """A text-only model returns prose instead of failing, which is how an
    earlier system lost OCR on every ticket for months without an alert."""
    env = dict(MINIMAL) | {"GROQ_MODEL": "openai/gpt-oss-120b"}
    with pytest.raises(ConfigurationError, match="cannot read images"):
        Settings.from_mapping(env)


def test_vision_capable_groq_model_is_accepted():
    settings = Settings.from_mapping(dict(MINIMAL) | {"GROQ_MODEL": "qwen/qwen3.8-27b"})
    assert settings.groq_model == "qwen/qwen3.8-27b"


def test_a_retired_groq_model_is_refused_at_startup():
    """qwen3.6-27b 404s since 2026-09-15. Per image, that failure made every
    screenshot-only ticket look like a non-ticket; at startup it is one line."""
    env = dict(MINIMAL) | {"GROQ_MODEL": "qwen/qwen3.6-27b"}
    with pytest.raises(ConfigurationError, match="retired") as caught:
        Settings.from_mapping(env)
    assert "qwen/qwen3.8-27b" in str(caught.value)


def test_every_suggested_model_is_live():
    """The fix message recommends `min(VISION_GROQ_MODELS)`. With the retired
    model still in that set, it recommended the retired model."""
    from app.config.settings import RETIRED_GROQ_MODELS, VISION_GROQ_MODELS

    assert VISION_GROQ_MODELS and not (VISION_GROQ_MODELS & RETIRED_GROQ_MODELS)


def test_unknown_groq_model_is_allowed_so_new_models_are_not_blocked():
    settings = Settings.from_mapping(dict(MINIMAL) | {"GROQ_MODEL": "some/new-vision-model"})
    assert settings.groq_model == "some/new-vision-model"


def test_empty_groq_model_is_allowed_for_the_ocr_free_core():
    assert Settings.from_mapping(dict(MINIMAL)).groq_model == ""


def test_thread_selection_does_not_depend_on_the_unread_flag():
    """The default query must match read mail as well as unread.

    ``is:unread`` was the original default and it lost a real ticket. Nothing
    in this codebase sets or clears the unread label -- it is whatever the last
    human to open the mailbox left behind -- so a partner mail somebody read
    before the cron fired dropped out of the selection permanently. It was
    never fetched, so it got no draft *and* no ``SKIPPED`` block in
    ``runs.log``: a silent miss indistinguishable from a quiet mailbox.
    """
    settings = Settings.from_mapping(dict(MINIMAL))
    assert settings.gmail_query == DEFAULT_GMAIL_QUERY
    assert "unread" not in settings.gmail_query


def test_an_explicit_query_still_wins():
    settings = Settings.from_mapping(dict(MINIMAL) | {"GMAIL_QUERY": "label:eps-uat"})
    assert settings.gmail_query == "label:eps-uat"


def test_a_blank_query_falls_back_rather_than_selecting_the_whole_mailbox():
    """An empty ``GMAIL_QUERY`` is a typo, not a request for every thread ever.

    Gmail treats an empty ``q`` as "match everything", which would hand the run
    the newest ``MAX_EMAILS_PER_RUN`` threads from all mail, spam and trash
    included.
    """
    settings = Settings.from_mapping(dict(MINIMAL) | {"GMAIL_QUERY": "   "})
    assert settings.gmail_query == DEFAULT_GMAIL_QUERY


def test_shipped_env_example_selects_read_and_unread_alike():
    """The regression is only fixed if the file operators actually copy is."""
    env = parse_env_file(Path(".env.example"))
    assert env["GMAIL_QUERY"] == DEFAULT_GMAIL_QUERY
