from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from eko_provision.config import Config, _read_env_file
from eko_provision.errors import ConfigError
from eko_provision.redact import REDACTOR


def test_loads_a_complete_environment(cfg: Config) -> None:
    assert cfg.gmail.account == "eps.support@eko.co.in"
    assert cfg.ssh_bastion.port == 22022
    assert cfg.mysql.database == "ekodb_icici"
    assert cfg.threescale.account_password_length == 15


def test_admin_url_trailing_slash_stripped(cfg: Config) -> None:
    """Page objects build paths by concatenation; a trailing slash yields '//buyers'."""
    assert cfg.threescale.admin_url == "https://example-admin.3scale.net"


def test_models_are_frozen(cfg: Config) -> None:
    with pytest.raises(ValidationError):
        cfg.mysql.database = "other"  # type: ignore[misc]


@pytest.mark.parametrize("raw", ["1", "true", "TRUE", "yes", "on", "On"])
def test_bool_truthy_forms(valid_env: dict[str, str], raw: str) -> None:
    valid_env["HEADED"] = raw
    assert Config.load(env=valid_env).browser.headed is True


@pytest.mark.parametrize("raw", ["0", "false", "no", "off", "", "anything"])
def test_bool_falsy_forms(valid_env: dict[str, str], raw: str) -> None:
    valid_env["HEADED"] = raw
    # "" falls through to the declared default, which is False for HEADED.
    assert Config.load(env=valid_env).browser.headed is False


def test_int_coercion_and_error(valid_env: dict[str, str]) -> None:
    valid_env["API_PORT"] = "9999"
    assert Config.load(env=valid_env).api.port == 9999
    valid_env["API_PORT"] = "not-a-number"
    with pytest.raises(ConfigError, match="API_PORT"):
        Config.load(env=valid_env)


def test_single_token_csps_default_to_empty(cfg: Config) -> None:
    """Absent key means the two-token username rule holds for every code."""
    assert cfg.pipeline.single_token_username_csps == frozenset()


def test_single_token_csps_parse_as_a_list(valid_env: dict[str, str]) -> None:
    valid_env["SINGLE_TOKEN_USERNAME_CSPS"] = "43260001, 27728001 ,,  "
    parsed = Config.load(env=valid_env).pipeline.single_token_username_csps
    assert parsed == frozenset({"43260001", "27728001"})


def test_paths_become_path_objects(cfg: Config) -> None:
    assert isinstance(cfg.gmail.token_path, Path)
    assert isinstance(cfg.browser.artifact_dir, Path)


def test_blank_optional_path_is_none(cfg: Config) -> None:
    assert cfg.gmail.client_secrets_path is None
    assert cfg.logging.dir is None


def test_db_transport_literal_rejects_junk(valid_env: dict[str, str]) -> None:
    valid_env["DB_TRANSPORT"] = "carrier-pigeon"
    with pytest.raises(ConfigError, match="DB_TRANSPORT"):
        Config.load(env=valid_env)


def test_log_format_literal_rejects_junk(valid_env: dict[str, str]) -> None:
    valid_env["LOG_FORMAT"] = "yaml"
    with pytest.raises(ConfigError, match="LOG_FORMAT"):
        Config.load(env=valid_env)


def test_log_level_upper_cased(valid_env: dict[str, str]) -> None:
    valid_env["LOG_LEVEL"] = "debug"
    assert Config.load(env=valid_env).logging.level == "DEBUG"


def test_missing_required_names_the_variable(valid_env: dict[str, str]) -> None:
    del valid_env["MYSQL_DATABASE"]
    with pytest.raises(ConfigError, match="MYSQL_DATABASE"):
        Config.load(env=valid_env)


# -- secret registration: the hinge INV-3 turns on --------------------------------------------


def test_load_registers_every_secret(valid_env: dict[str, str]) -> None:
    REDACTOR.reset()
    Config.load(env=valid_env)
    for secret in (
        "GOCSPX-test-client-secret-value",
        "bastion-test-pw",
        "internal-test-pw",
        "mysql-test-pw#with-hash",
        "threescale-test-pw",
    ):
        assert secret not in REDACTOR.scrub(f"value is {secret}")


def test_the_threescale_username_is_registered_too(valid_env: dict[str, str]) -> None:
    """Not a password, but the portal renders it into the dashboard chrome, so it lands in every
    captured DOM fixture unless it is registered."""
    REDACTOR.reset()
    Config.load(env=valid_env)
    assert "admin@example.com" not in REDACTOR.scrub("logged in as admin@example.com")


def test_blank_secrets_are_not_registered(valid_env: dict[str, str]) -> None:
    valid_env["THREESCALE_PASSWORD"] = ""
    valid_env["THREESCALE_USERNAME"] = ""
    REDACTOR.reset()
    Config.load(env=valid_env)
    # four passwords/secrets remain: gmail client secret, both SSH hops, mysql
    assert REDACTOR.registered_count() == 4


# -- staged validation -------------------------------------------------------------------------


def test_offline_config_builds_without_any_credential(valid_env: dict[str, str]) -> None:
    """A unit test or a dry-run must not need a credential it will never use."""
    for key in (
        "GMAIL_CLIENT_ID",
        "GMAIL_CLIENT_SECRET",
        "SSH_BASTION_PASSWORD",
        "SSH_INTERNAL_PASSWORD",
        "MYSQL_PASSWORD",
        "THREESCALE_USERNAME",
        "THREESCALE_PASSWORD",
    ):
        valid_env[key] = ""
    cfg = Config.load(env=valid_env)  # must not raise
    assert cfg.mysql.password is None


def test_require_gmail_needs_a_client(valid_env: dict[str, str]) -> None:
    valid_env["GMAIL_CLIENT_ID"] = ""
    valid_env["GMAIL_CLIENT_SECRET"] = ""
    with pytest.raises(ConfigError, match="GMAIL_CLIENT_ID"):
        Config.load(env=valid_env).require_gmail()


def test_require_gmail_accepts_a_secrets_file_instead(
    valid_env: dict[str, str], tmp_path: Path
) -> None:
    valid_env["GMAIL_CLIENT_ID"] = ""
    valid_env["GMAIL_CLIENT_SECRET"] = ""
    valid_env["GMAIL_CLIENT_SECRETS_PATH"] = str(tmp_path / "client.json")
    valid_env["GMAIL_TOKEN_PATH"] = str(tmp_path / "tok.json")
    Config.load(env=valid_env).require_gmail()  # must not raise


def test_require_gmail_catches_the_swapped_id_and_secret(
    valid_env: dict[str, str], tmp_path: Path
) -> None:
    """The real mistake this project already hit: a GOCSPX- secret pasted into the id field."""
    valid_env["GMAIL_CLIENT_ID"] = "GOCSPX-this-is-actually-the-secret"
    valid_env["GMAIL_TOKEN_PATH"] = str(tmp_path / "tok.json")
    with pytest.raises(ConfigError, match="client SECRET"):
        Config.load(env=valid_env).require_gmail()


def test_require_db_rejects_a_hop_with_no_auth(valid_env: dict[str, str]) -> None:
    valid_env["SSH_INTERNAL_PASSWORD"] = ""
    valid_env["SSH_INTERNAL_KEY_PATH"] = ""
    with pytest.raises(ConfigError, match=r"SSH_INTERNAL_(?:KEY_PATH|PASSWORD)"):
        Config.load(env=valid_env).require_db()


def test_require_db_rejects_a_missing_key_file(valid_env: dict[str, str], tmp_path: Path) -> None:
    valid_env["SSH_BASTION_PASSWORD"] = ""
    valid_env["SSH_BASTION_KEY_PATH"] = str(tmp_path / "nope" / "id_ed25519")
    with pytest.raises(ConfigError, match="SSH_BASTION_KEY_PATH"):
        Config.load(env=valid_env).require_db()


def test_require_db_needs_the_mysql_password(valid_env: dict[str, str]) -> None:
    valid_env["MYSQL_PASSWORD"] = ""
    with pytest.raises(ConfigError, match="MYSQL_PASSWORD"):
        Config.load(env=valid_env).require_db()


def test_require_db_passes_when_complete(cfg: Config) -> None:
    cfg.require_db()


def test_require_threescale_names_the_missing_variable(valid_env: dict[str, str]) -> None:
    valid_env["THREESCALE_USERNAME"] = ""
    with pytest.raises(ConfigError, match="THREESCALE_USERNAME"):
        Config.load(env=valid_env).require_threescale()
    valid_env["THREESCALE_USERNAME"] = "admin@example.com"
    valid_env["THREESCALE_PASSWORD"] = ""
    with pytest.raises(ConfigError, match="THREESCALE_PASSWORD"):
        Config.load(env=valid_env).require_threescale()


def test_creation_gates_default_to_off(cfg: Config) -> None:
    """The safe value must be the one you get by doing nothing."""
    assert cfg.threescale.allow_account_creation is False
    assert cfg.threescale.allow_application_accept is False


def test_reading_the_portal_is_allowed_with_the_gates_off(cfg: Config) -> None:
    cfg.require_threescale()


def test_account_creation_is_blocked_by_default(cfg: Config) -> None:
    """Creating an account is irreversible and burns a real CSP code, so it cannot be reached
    without an explicit opt-in -- not by remembering, by refusing."""
    with pytest.raises(ConfigError, match="ALLOW_ACCOUNT_CREATION"):
        cfg.require_account_creation()


def test_application_accept_is_blocked_by_default(cfg: Config) -> None:
    with pytest.raises(ConfigError, match="ALLOW_APPLICATION_ACCEPT"):
        cfg.require_application_accept()


def test_gates_open_only_when_explicitly_set(valid_env: dict[str, str]) -> None:
    valid_env["ALLOW_ACCOUNT_CREATION"] = "1"
    valid_env["ALLOW_APPLICATION_ACCEPT"] = "1"
    cfg = Config.load(env=valid_env)
    cfg.require_account_creation()
    cfg.require_application_accept()


def test_an_open_gate_still_requires_credentials(valid_env: dict[str, str]) -> None:
    """The gate is an addition to the credential check, not a replacement for it."""
    valid_env["ALLOW_ACCOUNT_CREATION"] = "1"
    valid_env["THREESCALE_PASSWORD"] = ""
    with pytest.raises(ConfigError, match="THREESCALE_PASSWORD"):
        Config.load(env=valid_env).require_account_creation()


def test_require_threescale_rejects_a_weak_password_length(valid_env: dict[str, str]) -> None:
    valid_env["THREESCALE_PASSWORD_LENGTH"] = "8"
    with pytest.raises(ConfigError, match="THREESCALE_PASSWORD_LENGTH"):
        Config.load(env=valid_env).require_threescale()


# -- the .env reader ---------------------------------------------------------------------------


def test_env_file_keeps_a_quoted_hash(tmp_path: Path) -> None:
    """The production MySQL password contains '#'. A naive parser truncates it there and the
    failure surfaces as a baffling 'Access denied'.

    The value below is SYNTHETIC but shares the shape that breaks naive parsers. Using the real
    password here -- which an earlier draft of this test did -- would have committed a live
    production credential to git, where no runtime redaction can reach it.
    """
    env_file = tmp_path / ".env"
    env_file.write_text("MYSQL_PASSWORD='Aa1Bb2@cc3#dddd'\n", encoding="utf-8")
    assert _read_env_file(env_file)["MYSQL_PASSWORD"] == "Aa1Bb2@cc3#dddd"


def test_env_file_keeps_an_unquoted_hash_with_no_leading_space(tmp_path: Path) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text("KEY=abc#def\n", encoding="utf-8")
    assert _read_env_file(env_file)["KEY"] == "abc#def"


def test_env_file_strips_a_spaced_inline_comment(tmp_path: Path) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text("KEY=value  # trailing note\n", encoding="utf-8")
    assert _read_env_file(env_file)["KEY"] == "value"


def test_env_file_skips_comments_and_blanks(tmp_path: Path) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text("# header\n\nA=1\nnot-an-assignment\nB=2\n", encoding="utf-8")
    assert _read_env_file(env_file) == {"A": "1", "B": "2"}


def test_env_file_missing_is_empty(tmp_path: Path) -> None:
    assert _read_env_file(tmp_path / "absent") == {}


def test_explicit_env_ignores_process_environment(
    valid_env: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """No test may be influenced by the developer's real environment."""
    monkeypatch.setenv("MYSQL_DATABASE", "some_other_db")
    assert Config.load(env=valid_env).mysql.database == "ekodb_icici"




def test_credential_email_overrides_parse(valid_env: dict[str, str]) -> None:
    valid_env["CREDENTIAL_EMAIL_OVERRIDES"] = "52450001=a@b.example, 33100001=c@d.example"
    cfg = Config.load(env=valid_env)
    assert cfg.email.credential_email_overrides == {
        "52450001": "a@b.example",
        "33100001": "c@d.example",
    }


def test_credential_email_overrides_default_to_empty(cfg: Config) -> None:
    assert cfg.email.credential_email_overrides == {}


def test_a_malformed_override_pair_is_refused(valid_env: dict[str, str]) -> None:
    """Skipping it would silently fall back to the approval mail's address -- the very thing the
    entry was added to stop, and unnoticed under cron."""
    valid_env["CREDENTIAL_EMAIL_OVERRIDES"] = "52450001"
    with pytest.raises(ConfigError, match="CSPCODE=address"):
        Config.load(env=valid_env)


def test_a_duplicated_csp_code_in_the_overrides_is_refused(valid_env: dict[str, str]) -> None:
    valid_env["CREDENTIAL_EMAIL_OVERRIDES"] = "52450001=a@b.example,52450001=c@d.example"
    with pytest.raises(ConfigError, match="twice"):
        Config.load(env=valid_env)


# -- the jump hop: laptop -> rack -> bastion ---------------------------------------------------


def _with_jump(env: dict[str, str]) -> dict[str, str]:
    env.update(
        {
            "SSH_JUMP_HOST": "203.0.113.78",
            "SSH_JUMP_PORT": "2222",
            "SSH_JUMP_USER": "deploy",
            "SSH_JUMP_PASSWORD": "jump-test-pw",
        }
    )
    return env


def test_no_jump_hop_unless_one_is_configured(cfg: Config) -> None:
    """The rack reaches the bastion directly and sets nothing -- the default must be that path."""
    assert cfg.ssh_jump is None


def test_a_configured_jump_hop_loads(valid_env: dict[str, str]) -> None:
    jump = Config.load(env=_with_jump(valid_env)).ssh_jump
    assert jump is not None
    assert (jump.label, jump.host, jump.port, jump.user) == ("jump", "203.0.113.78", 2222, "deploy")


def test_a_jump_host_without_a_user_is_refused(valid_env: dict[str, str]) -> None:
    """Skipping a half-configured jump would aim straight at the bastion and time out there."""
    env = _with_jump(valid_env)
    del env["SSH_JUMP_USER"]
    with pytest.raises(ConfigError, match="SSH_JUMP_USER"):
        Config.load(env=env)


def test_the_jump_password_reaches_the_redactor(valid_env: dict[str, str]) -> None:
    Config.load(env=_with_jump(valid_env))
    assert "jump-test-pw" not in REDACTOR.scrub("login with jump-test-pw")


def test_require_db_refuses_a_jump_hop_with_no_auth(valid_env: dict[str, str]) -> None:
    env = _with_jump(valid_env)
    env["SSH_JUMP_PASSWORD"] = ""
    with pytest.raises(ConfigError, match="SSH_JUMP_KEY_PATH or SSH_JUMP_PASSWORD"):
        Config.load(env=env).require_db()
