"""The ONE place that reads the environment.

Every other module in this codebase receives configuration as an argument or as a field on a
frozen model built here.  Nothing else calls ``os.environ``.  That makes every other module
testable by construction -- pass a fake config, no monkeypatching -- and makes "what does this
variable actually do" a one-file question.

Two behaviours are load-bearing:

**Validation is staged, not all-at-once.**  A unit test or a ``dry-run`` must not need a
credential it will never use, so ``load()`` builds happily with blanks.  It is
``require_gmail()`` / ``require_db()`` / ``require_threescale()`` -- called by the stage that is
about to need them -- that fail CLOSED, loudly, naming the exact missing variable (INV-6).
Nothing degrades or defaults a credential.

**Loading registers every secret with the redactor.**  That single call at the end of ``load()``
is what makes INV-3 hold for the rest of the process.  Without it, redaction falls back to
shape-matching alone and a password like ``hunter2`` would sail straight into a log line.
"""

from __future__ import annotations

import datetime as dt
import os
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, EmailStr, SecretStr, field_validator

from .errors import ConfigError
from .redact import REDACTOR

_TRUTHY = frozenset({"1", "true", "yes", "on"})


def uvicorn_bind_host(argv: Sequence[str], environ: Mapping[str, str]) -> str | None:
    """The host the uvicorn CLI is about to bind, or ``None`` when uvicorn's CLI did not launch us.

    Mirrors the CLI's own resolution: ``--host`` (either spelling), then ``UVICORN_HOST`` (click's
    ``auto_envvar_prefix``), then its default ``127.0.0.1``. ``--uds`` and ``--fd`` bind a local
    socket, which only this machine can reach. ``--reload`` needs nothing extra: its worker is
    spawned with the parent's argv.
    """
    if not argv:
        return None
    program = Path(argv[0])
    if program.name != "uvicorn" and program.parts[-2:] != ("uvicorn", "__main__.py"):
        return None
    args = list(argv[1:])
    if any(a in ("--uds", "--fd") or a.startswith(("--uds=", "--fd=")) for a in args):
        return "127.0.0.1"
    for index, arg in enumerate(args):
        if arg == "--host" and index + 1 < len(args):
            return args[index + 1]
        if arg.startswith("--host="):
            return arg.split("=", 1)[1]
    return environ.get("UVICORN_HOST") or "127.0.0.1"


def served_bind_host() -> str | None:
    """The host the uvicorn CLI that launched this process will bind, if one did.

    Here rather than in ``api/`` because this module is the only one that reads the environment
    (INV-6); ``uvicorn_bind_host`` is the pure part, and is what the tests exercise.
    """
    return uvicorn_bind_host(sys.argv, os.environ)

class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


# ---------------------------------------------------------------------------------------------
# section models -- one per .env section, so a stage can be handed exactly what it needs
# ---------------------------------------------------------------------------------------------


class GmailConfig(_Frozen):
    """INGEST plus both mails.

    Scopes are deliberately absent: they are a hardcoded constant in the gmail package, not a
    setting.  That mattered more when the token could not send at all; it still matters, because a
    configurable scope list is a scope list somebody widens in a hurry.  Whether a run may send is
    ``ALLOW_EMAIL_SEND`` on ``EmailContentConfig``, which is a policy decision, not a capability.
    """

    account: EmailStr
    client_id: str
    client_secret: SecretStr
    client_secrets_path: Path | None
    token_path: Path
    approval_sender: EmailStr
    search_window: str
    poll_interval_seconds: int
    #: ``YYYY-MM-DD``, or ``None`` for no floor. Approval mail older than this is never processed.
    #:
    #: This is the durable protection that a seeded state store is not. The rack's store was created
    #: fresh and had rows for one CSP code while eleven sat in the poll window, so a single run would
    #: have re-sent live credentials to ten partners who already had them. Seeding fixes that once;
    #: a floor keeps fixing it after a lost, moved or rebuilt state file.
    process_only_after: str | None
    #: The credential mail's own mailbox (``CREDENTIALS_SENDER``, owner decision 2026-10-12): its
    #: token file, and the OAuth client that token is minted with. Unused while the credential
    #: sender IS ``account`` -- see ``Config.credentials_gmail``. The client pair falls back to
    #: ``client_id``/``client_secret`` when left empty.
    credentials_token_path: Path | None = None
    credentials_client_id: str = ""
    credentials_client_secret: SecretStr = SecretStr("")

    @field_validator("process_only_after")
    @classmethod
    def _iso_date(cls, v: str | None) -> str | None:
        if not v:
            return None
        try:
            dt.date.fromisoformat(v)
        except ValueError as e:
            raise ValueError(
                f"PROCESS_ONLY_AFTER must be YYYY-MM-DD, got {v!r}"
            ) from e
        return v


class SshHopConfig(_Frozen):
    """One SSH hop.  Built for bastion and internal, and for jump when one is configured.

    Auth mode is not validated at construction -- an offline test builds a Config with both
    fields blank.  ``Config.require_db()`` is what rejects a hop with neither.
    """

    label: str
    host: str
    port: int
    user: str
    key_path: Path | None
    password: SecretStr | None
    connect_timeout_seconds: int

    @property
    def has_auth(self) -> bool:
        return self.key_path is not None or self.password is not None


class MysqlConfig(_Frozen):
    """DB_LOOKUP.

    ``read_only`` is an assertion enforced by our own adapter before a statement reaches the
    wire -- the DB_LOOKUP stage issues SELECTs only, and a stray write should fail here rather
    than on a production table.
    """

    transport: Literal["tunnel", "shell"]
    host: str
    port: int
    user: str
    password: SecretStr | None
    database: str
    connect_timeout_seconds: int
    read_only: bool


class QuerygateConfig(_Frozen):
    """The agent-querygate broker: the only sanctioned way this service writes to ``ekodb_icici``.

    Separate from ``MysqlConfig`` on purpose.  That one describes a read-only SSH path this repo
    owns end to end; this one describes an HTTP call to a broker somebody else operates, whose
    policy -- not our code -- decides what the statement is allowed to touch.  Folding them into
    one object would invite a caller to reach for the wrong transport.

    ``allow_developer_key_write`` behaves like every other gate here: off unless the environment
    turns it on, so the write cannot fire from a developer's machine or from a fresh checkout.
    Reading needs no gate -- a SELECT through a SELECT-only policy changes nothing.
    """

    base_url: str
    api_key: SecretStr | None
    #: Omitted when blank.  QueryGate resolves the database itself when the agent has exactly one,
    #: which is the shape here; the field exists for the day that stops being true.
    database_id: str | None
    timeout_seconds: float
    allow_developer_key_write: bool
    #: A PEM file to verify the broker's certificate against, for when it is not signed by a public
    #: CA.  **This is pinning, not disabling.**  The broker is served by nginx on a bare IP with a
    #: self-signed certificate, so the public trust store cannot vouch for it -- but "trust nothing"
    #: and "trust exactly this certificate" are very different postures, and only the second one
    #: still notices if something else answers on that address tomorrow.  Blank means the ordinary
    #: public trust store, which is what a real hostname and certificate would need.
    ca_bundle: Path | None


class ThreescaleConfig(_Frozen):
    admin_url: str
    username: str | None
    password: SecretStr | None
    account_password_length: int

    #: Master switch for the only irreversible acts in the whole pipeline: submitting "Add an
    #: account", and clicking Accept on a pending application.  Defaults to FALSE.
    #:
    #: Reading the portal is free; writing to it is not.  Creating an account burns a real CSP
    #: code on the live tenant, and INV-2 then forbids a second one -- so an exploratory click
    #: during development leaves a real account that every later run must detect and reuse.
    #: Everything up to the click is therefore developed and tested with this off.
    allow_account_creation: bool

    #: Separate from the above so the Accept click can be enabled independently -- accepting an
    #: application we did not create is a smaller step than creating one.
    allow_application_accept: bool

    #: Whitelisting an IP from a *standalone request mail*, on an account that is already live.
    #:
    #: Its own switch, and a third one rather than a reuse of either above, because the act is
    #: different in kind from both: a Referrer Filter is an **access control**, so a wrong entry
    #: grants API access to whoever holds that IP. Unlike account creation it is reversible -- the
    #: filter can be deleted -- which is why this is a gate and not a prohibition.
    #:
    #: **This does NOT gate the whitelist inside a provisioning run.** That path has never had a
    #: gate (see ``pages.application.accept``, which records that a reuse run whitelists with both
    #: switches at 0) and putting one on it now would stop the rack cron mid-flow. A real gap,
    #: deliberately not closed here.
    allow_ip_whitelist: bool


class BrowserConfig(_Frozen):
    headed: bool
    #: Milliseconds Playwright pauses before each action.  0 in production; a few hundred ms makes
    #: a HEADED run watchable, which is the only way to verify by eye what is being clicked.
    slow_mo_ms: int
    timeout_ms: int
    trace_on_failure: bool
    artifact_dir: Path
    max_attempts: int


class PipelineConfig(_Frozen):
    state_db_path: Path
    #: The intake ledger, deliberately a SEPARATE file from ``state_db_path``.  See intake.py for
    #: why: the provisioning store is keyed on CSP code and that key is INV-2, so a mail with no
    #: readable CSP code has nowhere to live there.  The owner's instruction on 2026-08-08 was that
    #: ``provisioning.sqlite3`` is not to gain tables, which points the same way.
    intake_db_path: Path
    dry_run: bool
    max_attempts: int
    #: Hard wall-clock cap on one run, well under the hourly cron interval. A browser wedged against
    #: 3scale must not hold the run -- and the lock -- until someone notices.
    run_timeout_seconds: int
    #: CSP codes exempted from the two-token username rule.  Owner decision 2026-09-04, for
    #: CSPCode 43260001: both the approval mail and ``ekocsp.DisplayName`` carry the single word
    #: "Ramanuaj", so no ``FIRST.SECOND`` username exists to derive and the request quarantined.
    #: The exception is an explicit allowlist rather than a global loosening because the two-token
    #: rule is what keeps a truncated or boilerplate subject from silently becoming a username --
    #: naming the code means somebody looked at that partner and decided.
    single_token_username_csps: frozenset[str]
    #: Most mails a single run may send. Default 1.
    #:
    #: This is the blast-radius limit for the failure that nearly happened: the rack's state store
    #: was created fresh while eleven approval mails sat in the poll window, and one run would have
    #: re-sent live credentials to ten partners. A cap turns that into one mail, and the remainder
    #: drains an hour at a time -- which is fast enough for a queue that sees a few requests a week.
    max_sends_per_run: int


class EmailContentConfig(_Frozen):
    #: When set, the credential draft is addressed HERE instead of to the partner's
    #: "Mail ID for Credential".  Exists for testing against real approval mail: the parsed
    #: recipient is a real partner (tools@northwind.com for CSP 24450001), and a draft addressed to
    #: them is one careless Send away from delivering test credentials to a customer.
    #: Empty in production -- the parsed address is then used, which is the intended behaviour.
    recipient_override: EmailStr | None
    #: Per-CSP replacements for the "Mail ID for Credential" parsed out of the approval mail,
    #: as ``CSPCODE=address`` pairs.  Narrow on purpose: ``recipient_override`` above is global,
    #: so using it to correct ONE partner would silently redirect every other partner in the same
    #: run -- and under cron that run is unattended.
    #:
    #: Why this exists: CSP 52450001's approval mail carried ``rakesh@brightpath.in``, which is
    #: already the administrator of a different live account (BRIGHTPATH ADVISORY SERVICES,
    #: 24480001).  3scale refuses a duplicate email, so the account could not be created at all,
    #: and the address would have sent one partner's production credentials to another.
    #:
    #: The address here feeds BOTH the 3scale account's administrator field and the credential
    #: mail's To, because they are one value -- so an entry is a statement about who the partner
    #: IS, not merely where to post the mail.  Owner confirmation required before adding one.
    credential_email_overrides: Mapping[str, EmailStr]
    #: Owner decision 2026-08-05, reversing INV-1: the pipeline sends the two mails instead of
    #: leaving them as drafts.  Gated rather than unconditional because ``dry-run`` must keep
    #: working, the offline suite needs a non-sending path, and a bad parse must not be able to
    #: reach a partner while somebody is debugging.  ``0`` leaves the old draft-only behaviour
    #: exactly as it was.
    allow_email_send: bool
    #: The mailbox the partner-facing credential mail is created and sent FROM --
    #: ``do.not.reply@eko.co.in`` in production, by owner decision 2026-10-12.  The reply-all is
    #: NOT affected: it goes out from ``GMAIL_ACCOUNT``, on the onboarding thread, as before.
    #:
    #: When this differs from ``GMAIL_ACCOUNT`` it is a mailbox of its own, reached with its own
    #: token (``CREDENTIALS_GMAIL_TOKEN_PATH``) -- not a "Send mail as" alias, which needs a
    #: confirmation mail that address cannot receive.  Defaults to ``GMAIL_ACCOUNT``: one mailbox
    #: for both mails, the pre-2026-10-12 behaviour, so a deploy that forgets the key changes
    #: nothing rather than stopping every credential mail.
    credentials_sender: EmailStr
    credentials_subject: str
    production_base_url: str
    developer_portal_url: str
    auth_guide_url: str
    postman_support_email: EmailStr


class LoggingConfig(_Frozen):
    level: str
    format: Literal["json", "text"]
    dir: Path | None

    @field_validator("level")
    @classmethod
    def _upper(cls, v: str) -> str:
        return v.upper()


class ApiConfig(_Frozen):
    """The HTTP surface. Read by ``api/`` only.

    Two fields carry real authority and the rest are ergonomics.

    ``jwt_secret`` signs and verifies the bearer tokens ``POST /api/v1/auth/login`` issues.
    Every route except ``/health`` and the login route itself requires one. **Empty means no
    authentication**, which is the historic behaviour and is correct for a loopback bind behind
    nginx -- but ``Config.require_api_auth()`` refuses to start on a NON-loopback bind with no
    secret, because that combination publishes every partner's provisioning state to the network.

    It replaced a shared ``API_KEY`` header on 2026-09-21. The difference that matters is not the
    format: a static key is a credential that every holder shares and nobody can revoke without
    rotating it for everyone, while a token names one account and expires on its own. Both
    services verify tokens with the SAME secret, so one login covers the dashboard -- which is why
    rotating it signs everybody out of both at once.

    ``allow_run_trigger`` gates ``POST /api/v1/runs``. It defaults to ``0`` and it belongs in the
    same family as the three irreversible gates: a run started from a dashboard button is the same
    run cron starts, and with ``ALLOW_EMAIL_SEND=1`` on the rack it mails a live partner. A button
    that can do that must be switched on deliberately, not inherited from a default.
    """

    host: str
    port: int
    #: Signs and verifies login tokens. Empty switches authentication off entirely.
    jwt_secret: SecretStr | None
    #: How long an issued token stays valid. Long enough for a working day by default: this
    #: dashboard has no refresh flow, so a short life means re-typing a password mid-task.
    jwt_ttl_minutes: int
    #: Operator accounts. Its OWN file, never the provisioning store -- see ``users.py``.
    auth_db_path: Path
    #: Browser origins allowed to call the API. Empty means "no cross-origin caller", which is what
    #: a dashboard served from the same origin needs. Never widened to ``*`` here: with a static key
    #: in play, ``*`` would let any page a browser loads read the whole store.
    cors_origins: tuple[str, ...]
    #: Serve ``/docs`` and ``/openapi.json``. On by default -- the schema names no secret and a
    #: dashboard author needs it -- and switchable off for a hardened deployment.
    docs_enabled: bool
    default_page_size: int
    max_page_size: int
    allow_run_trigger: bool

    @property
    def binds_loopback(self) -> bool:
        """Whether ``host`` is an address only this machine can reach."""
        return self.host in {"127.0.0.1", "localhost", "::1", "0:0:0:0:0:0:0:1"}

    @property
    def auth_enabled(self) -> bool:
        return self.jwt_secret is not None


# ---------------------------------------------------------------------------------------------
# coercion helpers -- tolerant of the whitespace and stray quoting real .env files accumulate
# ---------------------------------------------------------------------------------------------


def _get(env: Mapping[str, str], key: str, default: str = "") -> str:
    raw = env.get(key, default)
    return raw.strip() if raw else default


def _require(env: Mapping[str, str], key: str) -> str:
    value = _get(env, key)
    if not value:
        raise ConfigError(f"{key} is required but missing or empty in the environment/.env")
    return value


def _int(env: Mapping[str, str], key: str, default: int) -> int:
    raw = _get(env, key)
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError as e:
        raise ConfigError(f"{key} must be an integer, got {raw!r}") from e


def _float(env: Mapping[str, str], key: str, default: float) -> float:
    raw = _get(env, key)
    if not raw:
        return default
    try:
        return float(raw)
    except ValueError as e:
        raise ConfigError(f"{key} must be a number, got {raw!r}") from e


def _bool(env: Mapping[str, str], key: str, default: bool) -> bool:
    raw = _get(env, key)
    return raw.lower() in _TRUTHY if raw else default


def _path(env: Mapping[str, str], key: str, default: str = "") -> Path | None:
    raw = _get(env, key, default)
    return Path(raw).expanduser() if raw else None


def _secret(env: Mapping[str, str], key: str) -> SecretStr | None:
    raw = _get(env, key)
    return SecretStr(raw) if raw else None


def _csp_email_map(env: Mapping[str, str], key: str) -> Mapping[str, str]:
    """Parse ``CSPCODE=address,CSPCODE=address`` into a mapping.

    Malformed input raises rather than being skipped.  A silently dropped pair would mean the
    approval mail's address is used instead -- which is the exact outcome the entry was added to
    prevent, and it would go out unnoticed under cron.
    """
    raw = _get(env, key)
    if not raw:
        return {}
    pairs: dict[str, str] = {}
    for part in raw.split(","):
        part = part.strip()
        if not part:
            continue
        code, sep, address = part.partition("=")
        code, address = code.strip(), address.strip()
        if not sep or not code or not address:
            raise ConfigError(
                f"{key} entries must be CSPCODE=address; got {part!r}"
            )
        if code in pairs:
            raise ConfigError(f"{key} names CSP code {code} twice")
        pairs[code] = address
    return pairs


def _jump_hop(env: Mapping[str, str]) -> SshHopConfig | None:
    """The optional hop in front of the bastion -- None unless SSH_JUMP_HOST is set.

    A half-configured jump raises rather than being skipped: dropping it silently would send the
    connection straight at the bastion, which from a laptop is a 20-second timeout that names the
    bastion and hides the real cause.
    """
    if not _get(env, "SSH_JUMP_HOST"):
        return None
    return SshHopConfig(
        label="jump",
        host=_require(env, "SSH_JUMP_HOST"),
        port=_int(env, "SSH_JUMP_PORT", 22),
        user=_require(env, "SSH_JUMP_USER"),
        key_path=_path(env, "SSH_JUMP_KEY_PATH"),
        password=_secret(env, "SSH_JUMP_PASSWORD"),
        connect_timeout_seconds=_int(env, "SSH_CONNECT_TIMEOUT_SECONDS", 20),
    )


def _literal(env: Mapping[str, str], key: str, allowed: tuple[str, ...], default: str) -> str:
    raw = _get(env, key, default).lower()
    if raw not in allowed:
        raise ConfigError(f"{key} must be one of {allowed}, got {raw!r}")
    return raw


# ---------------------------------------------------------------------------------------------
# the aggregate
# ---------------------------------------------------------------------------------------------


class Config(_Frozen):
    gmail: GmailConfig
    ssh_bastion: SshHopConfig
    ssh_internal: SshHopConfig
    mysql: MysqlConfig
    querygate: QuerygateConfig
    threescale: ThreescaleConfig
    browser: BrowserConfig
    pipeline: PipelineConfig
    email: EmailContentConfig
    logging: LoggingConfig
    api: ApiConfig
    #: The hop BEFORE the bastion, for a machine the bastion does not admit.  The bastion only
    #: accepts connections from the rack, so a laptop reaches it as ``laptop -> rack -> bastion``;
    #: the rack itself leaves SSH_JUMP_HOST blank and this stays None.
    ssh_jump: SshHopConfig | None = None

    # -- construction ------------------------------------------------------------------------

    @classmethod
    def load(
        cls,
        env_file: Path | str | None = ".env",
        env: Mapping[str, str] | None = None,
    ) -> Config:
        """Build a Config and register its secrets with the redactor.

        Pass ``env`` to bypass both the process environment and any file -- that is how every
        test builds a Config, so no test can be affected by the developer's real ``.env``.
        """
        source: Mapping[str, str]
        if env is not None:
            source = env
        else:
            merged: dict[str, str] = {}
            if env_file is not None:
                merged.update(_read_env_file(Path(env_file)))
            merged.update(os.environ)
            source = merged

        cfg = cls(
            gmail=GmailConfig(
                account=_require(source, "GMAIL_ACCOUNT"),
                client_id=_get(source, "GMAIL_CLIENT_ID"),
                client_secret=_secret(source, "GMAIL_CLIENT_SECRET") or SecretStr(""),
                client_secrets_path=_path(source, "GMAIL_CLIENT_SECRETS_PATH"),
                token_path=_path(source, "GMAIL_TOKEN_PATH", ".secrets/gmail_token.json")
                or Path(".secrets/gmail_token.json"),
                approval_sender=_require(source, "APPROVAL_SENDER"),
                search_window=_get(source, "GMAIL_SEARCH_WINDOW", "7d"),
                process_only_after=_get(source, "PROCESS_ONLY_AFTER") or None,
                poll_interval_seconds=_int(source, "POLL_INTERVAL_SECONDS", 300),
                credentials_token_path=_path(source, "CREDENTIALS_GMAIL_TOKEN_PATH"),
                credentials_client_id=_get(source, "CREDENTIALS_GMAIL_CLIENT_ID"),
                credentials_client_secret=_secret(source, "CREDENTIALS_GMAIL_CLIENT_SECRET")
                or SecretStr(""),
            ),
            ssh_bastion=SshHopConfig(
                label="bastion",
                host=_require(source, "SSH_BASTION_HOST"),
                port=_int(source, "SSH_BASTION_PORT", 22),
                user=_require(source, "SSH_BASTION_USER"),
                key_path=_path(source, "SSH_BASTION_KEY_PATH"),
                password=_secret(source, "SSH_BASTION_PASSWORD"),
                connect_timeout_seconds=_int(source, "SSH_CONNECT_TIMEOUT_SECONDS", 20),
            ),
            ssh_internal=SshHopConfig(
                label="internal",
                host=_require(source, "SSH_INTERNAL_HOST"),
                port=_int(source, "SSH_INTERNAL_PORT", 22),
                user=_require(source, "SSH_INTERNAL_USER"),
                key_path=_path(source, "SSH_INTERNAL_KEY_PATH"),
                password=_secret(source, "SSH_INTERNAL_PASSWORD"),
                connect_timeout_seconds=_int(source, "SSH_CONNECT_TIMEOUT_SECONDS", 20),
            ),
            mysql=MysqlConfig(
                transport=_literal(source, "DB_TRANSPORT", ("tunnel", "shell"), "tunnel"),  # type: ignore[arg-type]
                host=_get(source, "MYSQL_HOST", "127.0.0.1"),
                port=_int(source, "MYSQL_PORT", 3306),
                user=_require(source, "MYSQL_USER"),
                password=_secret(source, "MYSQL_PASSWORD"),
                database=_require(source, "MYSQL_DATABASE"),
                connect_timeout_seconds=_int(source, "MYSQL_CONNECT_TIMEOUT_SECONDS", 20),
                read_only=_bool(source, "MYSQL_READ_ONLY", True),
            ),
            querygate=QuerygateConfig(
                base_url=_get(source, "QUERYGATE_BASE_URL"),
                api_key=_secret(source, "QUERYGATE_API_KEY"),
                database_id=_get(source, "QUERYGATE_DATABASE_ID") or None,
                timeout_seconds=_float(source, "QUERYGATE_TIMEOUT_SECONDS", 30.0),
                allow_developer_key_write=_bool(source, "ALLOW_DEVELOPER_KEY_WRITE", False),
                ca_bundle=_path(source, "QUERYGATE_CA_BUNDLE"),
            ),
            threescale=ThreescaleConfig(
                admin_url=_require(source, "THREESCALE_ADMIN_URL").rstrip("/"),
                username=_get(source, "THREESCALE_USERNAME") or None,
                password=_secret(source, "THREESCALE_PASSWORD"),
                account_password_length=_int(source, "THREESCALE_PASSWORD_LENGTH", 15),
                # Both default to False: the safe value must be the one you get by doing nothing.
                allow_account_creation=_bool(source, "ALLOW_ACCOUNT_CREATION", False),
                allow_application_accept=_bool(source, "ALLOW_APPLICATION_ACCEPT", False),
                allow_ip_whitelist=_bool(source, "ALLOW_IP_WHITELIST", False),
            ),
            browser=BrowserConfig(
                headed=_bool(source, "HEADED", False),
                slow_mo_ms=_int(source, "BROWSER_SLOW_MO_MS", 0),
                timeout_ms=_int(source, "BROWSER_TIMEOUT_MS", 30_000),
                trace_on_failure=_bool(source, "TRACE_ON_FAILURE", True),
                artifact_dir=_path(source, "ARTIFACT_DIR", "artifacts") or Path("artifacts"),
                max_attempts=_int(source, "BROWSER_MAX_ATTEMPTS", 3),
            ),
            pipeline=PipelineConfig(
                state_db_path=_path(source, "STATE_DB_PATH", "state/provisioning.sqlite3")
                or Path("state/provisioning.sqlite3"),
                intake_db_path=_path(source, "INTAKE_DB_PATH", "state/intake.sqlite3")
                or Path("state/intake.sqlite3"),
                dry_run=_bool(source, "DRY_RUN", False),
                max_attempts=_int(source, "MAX_ATTEMPTS", 3),
                run_timeout_seconds=_int(source, "RUN_TIMEOUT_SECONDS", 1800),
                single_token_username_csps=frozenset(
                    part.strip()
                    for part in _get(source, "SINGLE_TOKEN_USERNAME_CSPS").split(",")
                    if part.strip()
                ),
                max_sends_per_run=_int(source, "MAX_SENDS_PER_RUN", 1),
            ),
            email=EmailContentConfig(
                recipient_override=_get(source, "CREDENTIAL_RECIPIENT_OVERRIDE") or None,
                credential_email_overrides=_csp_email_map(
                    source, "CREDENTIAL_EMAIL_OVERRIDES"
                ),
                allow_email_send=_bool(source, "ALLOW_EMAIL_SEND", False),
                credentials_sender=_get(source, "CREDENTIALS_SENDER")
                or _require(source, "GMAIL_ACCOUNT"),
                credentials_subject=_get(
                    source, "CREDENTIALS_SUBJECT", "Production Credentials for Eko API"
                ),
                production_base_url=_require(source, "PRODUCTION_BASE_URL"),
                developer_portal_url=_get(
                    source, "DEVELOPER_PORTAL_URL", "https://eps.eko.in/docs"
                ),
                auth_guide_url=_get(
                    source, "AUTH_GUIDE_URL", "https://eps.eko.in/docs/how-auth-works"
                ),
                postman_support_email=_require(source, "POSTMAN_SUPPORT_EMAIL"),
            ),
            logging=LoggingConfig(
                level=_get(source, "LOG_LEVEL", "INFO"),
                format=_literal(source, "LOG_FORMAT", ("json", "text"), "json"),  # type: ignore[arg-type]
                dir=_path(source, "LOG_DIR"),
            ),
            api=ApiConfig(
                host=_get(source, "API_HOST", "127.0.0.1"),
                port=_int(source, "API_PORT", 8080),
                jwt_secret=_secret(source, "JWT_SECRET"),
                jwt_ttl_minutes=_int(source, "JWT_TTL_MINUTES", 720),
                auth_db_path=_path(source, "AUTH_DB_PATH", "state/auth.sqlite3")
                or Path("state/auth.sqlite3"),
                cors_origins=tuple(
                    part.strip().rstrip("/")
                    for part in _get(source, "API_CORS_ORIGINS").split(",")
                    if part.strip()
                ),
                docs_enabled=_bool(source, "API_DOCS_ENABLED", True),
                default_page_size=_int(source, "API_DEFAULT_PAGE_SIZE", 50),
                max_page_size=_int(source, "API_MAX_PAGE_SIZE", 200),
                # Defaults off, like the three irreversible gates -- see ApiConfig's docstring.
                allow_run_trigger=_bool(source, "API_ALLOW_RUN_TRIGGER", False),
            ),
            ssh_jump=_jump_hop(source),
        )
        cfg.register_secrets()
        return cfg

    def register_secrets(self) -> None:
        """Hand every configured secret to the redactor.

        This is the hinge INV-3 turns on.  Called automatically by ``load()``; exposed
        separately only so a hand-built Config in a test can opt in.
        """
        for secret in (
            self.gmail.client_secret,
            self.gmail.credentials_client_secret,
            self.ssh_jump.password if self.ssh_jump is not None else None,
            self.ssh_bastion.password,
            self.ssh_internal.password,
            self.mysql.password,
            # The broker's agent key authorises a write to a production table. It reaches the
            # redactor before the first request, so a 4xx body echoed into a log cannot carry it.
            self.querygate.api_key,
            self.threescale.password,
            # The signing secret mints bearer tokens for every account at once, so it is a
            # stronger credential than any single password. It reaches the redactor for the same
            # reason the others do -- an exception quoting a rejected header must not print it.
            self.api.jwt_secret,
        ):
            if secret is not None:
                REDACTOR.register(secret.get_secret_value())

        # The 3scale username is not a password, but it is half a credential and the portal
        # renders it into the dashboard chrome -- so it lands in every captured DOM fixture
        # unless it is registered here.
        if self.threescale.username:
            REDACTOR.register(self.threescale.username)

    # -- the credential mail's mailbox ---------------------------------------------------------

    @property
    def separate_credentials_mailbox(self) -> bool:
        """Whether the credential mail goes out from a mailbox other than ``GMAIL_ACCOUNT``."""
        return str(self.email.credentials_sender).lower() != str(self.gmail.account).lower()

    def credentials_gmail(self) -> GmailConfig:
        """The Gmail settings for the mailbox the credential mail is created and sent from.

        ``self.gmail`` itself when the credential sender is ``GMAIL_ACCOUNT``. Otherwise a copy
        pointing at that mailbox's own token and OAuth client, so ``gmail.auth`` builds it with the
        same code, the same scope guards and the same refresh-only rule as the main mailbox --
        there is no second implementation of any of it. Refuses, naming the key, when the token
        path is not set: an unset path must not quietly mean "use eps.support's token", which
        would send the credential mail from the wrong mailbox.
        """
        if not self.separate_credentials_mailbox:
            return self.gmail
        if self.gmail.credentials_token_path is None:
            raise ConfigError(
                f"CREDENTIALS_SENDER={self.email.credentials_sender} is its own mailbox, but "
                "CREDENTIALS_GMAIL_TOKEN_PATH is not set. Set it and mint the token with "
                "'python bin/build_gmail_token.py --credentials-sender', signing in as that "
                "address -- or set CREDENTIALS_SENDER to GMAIL_ACCOUNT for one mailbox."
            )
        own_client = bool(self.gmail.credentials_client_id)
        return self.gmail.model_copy(
            update={
                "account": self.email.credentials_sender,
                "token_path": self.gmail.credentials_token_path,
                "client_id": (
                    self.gmail.credentials_client_id if own_client else self.gmail.client_id
                ),
                "client_secret": (
                    self.gmail.credentials_client_secret
                    if own_client
                    else self.gmail.client_secret
                ),
                "client_secrets_path": None if own_client else self.gmail.client_secrets_path,
            }
        )

    # -- staged validation -------------------------------------------------------------------

    def require_gmail(self) -> None:
        """About to talk to Gmail."""
        has_inline = bool(self.gmail.client_id and self.gmail.client_secret.get_secret_value())
        has_file = self.gmail.client_secrets_path is not None
        if not (has_inline or has_file):
            raise ConfigError(
                "Gmail OAuth client is not configured: set GMAIL_CLIENT_ID and "
                "GMAIL_CLIENT_SECRET, or point GMAIL_CLIENT_SECRETS_PATH at a downloaded "
                "credentials.json"
            )
        if has_inline and not self.gmail.client_id.endswith(".apps.googleusercontent.com"):
            raise ConfigError(
                "GMAIL_CLIENT_ID does not look like a Google OAuth client id -- it must end in "
                "'.apps.googleusercontent.com'. A value starting 'GOCSPX-' is the client "
                "SECRET, not the id."
            )
        parent = self.gmail.token_path.expanduser().parent
        if parent and not parent.exists():
            try:
                parent.mkdir(parents=True, exist_ok=True)
            except OSError as e:
                raise ConfigError(
                    f"GMAIL_TOKEN_PATH parent directory {parent} is not creatable: {e}"
                ) from e

    def require_db(self) -> None:
        """About to open the SSH tunnel and query MySQL."""
        hops: tuple[SshHopConfig, ...] = (self.ssh_bastion, self.ssh_internal)
        if self.ssh_jump is not None:
            hops = (self.ssh_jump, *hops)
        for hop in hops:
            if not hop.has_auth:
                prefix = f"SSH_{hop.label.upper()}"
                raise ConfigError(
                    f"the {hop.label} SSH hop has no usable auth: set {prefix}_KEY_PATH or "
                    f"{prefix}_PASSWORD"
                )
            if hop.key_path is not None and not hop.key_path.expanduser().exists():
                raise ConfigError(
                    f"SSH_{hop.label.upper()}_KEY_PATH points at {hop.key_path}, which does "
                    "not exist"
                )
        if self.mysql.password is None:
            raise ConfigError("MYSQL_PASSWORD is required to query the database")

    def require_querygate(self) -> None:
        """About to call the broker -- for a read or a write, both need a reachable endpoint."""
        if not self.querygate.base_url:
            raise ConfigError("QUERYGATE_BASE_URL is required to reach the agent-querygate broker")
        if self.querygate.api_key is None:
            raise ConfigError("QUERYGATE_API_KEY is required to authenticate to agent-querygate")

    def require_developer_key_write(self) -> None:
        """About to store a Developer Key in a production row.

        Another gate in the established shape: checked immediately before the call rather than at
        startup, so no path reaches the write by accident.  The broker's policy refuses
        independently of this -- two locks, and neither relies on the other holding.
        """
        self.require_querygate()
        if not self.querygate.allow_developer_key_write:
            raise ConfigError(
                "refusing to write a Developer Key: ALLOW_DEVELOPER_KEY_WRITE is not set. This "
                "gate exists because the write lands on a live partner row in ekodb_icici. Set "
                "it to 1 in .env only for a deliberate run."
            )

    def require_threescale(self) -> None:
        """About to drive the 3scale admin portal (reading only)."""
        if not self.threescale.username:
            raise ConfigError("THREESCALE_USERNAME is required to log into the admin portal")
        if self.threescale.password is None:
            raise ConfigError("THREESCALE_PASSWORD is required to log into the admin portal")
        if self.threescale.account_password_length < 12:
            raise ConfigError(
                "THREESCALE_PASSWORD_LENGTH must be at least 12; the spec calls for 15"
            )

    def require_account_creation(self) -> None:
        """About to submit "Add an account" -- the one irreversible act in the pipeline.

        Called immediately before the click, not at startup, so no code path can reach it by
        accident.  Creating an account burns a real CSP code on the live tenant and INV-2 then
        forbids a second one, so this stays off until the whole pipeline is finished and a real
        run is deliberately green-lit.
        """
        self.require_threescale()
        if not self.threescale.allow_account_creation:
            raise ConfigError(
                "refusing to create a 3scale account: ALLOW_ACCOUNT_CREATION is not set. This "
                "gate exists because creating an account is irreversible and burns a real CSP "
                "code. Set ALLOW_ACCOUNT_CREATION=1 in .env only for a deliberate live run."
            )

    def require_application_accept(self) -> None:
        """About to click Accept on a pending application -- also a live state change."""
        self.require_threescale()
        if not self.threescale.allow_application_accept:
            raise ConfigError(
                "refusing to accept a 3scale application: ALLOW_APPLICATION_ACCEPT is not set. "
                "Set it to 1 in .env only for a deliberate live run."
            )

    def require_ip_whitelist(self) -> None:
        """About to add a Referrer Filter from a standalone request mail.

        A Referrer Filter is an access control: the IP that goes in can call the API. The mail comes
        from the same internal approver the approval mails come from, so the trust is the same --
        but a typo'd IP now lands with nobody having read it, which is the change from doing this by
        hand.

        Called from ``ThreescaleProvisioner.whitelist_on_request`` and nowhere else. It is one call
        above the click rather than immediately before it, because the click lives in
        ``add_referrer_filter``, which is shared with the ungated provisioning path;
        ``test_invariants`` asserts the ordering inside that one function instead.
        """
        self.require_threescale()
        if not self.threescale.allow_ip_whitelist:
            raise ConfigError(
                "refusing to whitelist an IP from a request mail: ALLOW_IP_WHITELIST is not set. "
                "Set it to 1 in .env only for a deliberate live run. This gate covers the "
                "standalone request path only -- the whitelist inside a provisioning run is "
                "unaffected by it."
            )

    def require_api_auth(self) -> None:
        """About to serve HTTP. Refuse the one configuration that publishes the store.

        Called once at app construction, not per request. The check is deliberately narrow: an
        empty ``JWT_SECRET`` is *fine* on a loopback bind, because that is what the rack runs today
        behind nginx and turning it into a hard failure would break a working deployment on the
        next deploy. It is only the pair -- reachable from the network **and** unauthenticated --
        that is refused, and that pair has no legitimate use.

        ``0.0.0.0`` is the shape this exists for. It reads as "the default" to anyone who has met
        Docker, and it is one edit away from serving every partner's CSP code, stage, error text
        and 3scale account id to the office network.
        """
        if self.api.binds_loopback or self.api.auth_enabled:
            return
        raise ConfigError(
            f"refusing to serve the API on {self.api.host} with no JWT_SECRET set. That host is "
            "reachable from the network, and every /api/v1 route returns partner provisioning "
            "state. Either set JWT_SECRET to a long random string, or set API_HOST=127.0.0.1 and "
            "put the dashboard behind a reverse proxy that authenticates."
        )

    def require_email_send(self) -> None:
        """About to send a mail carrying live production credentials.

        Called immediately before the send call, never at startup -- the same discipline the two
        provisioning gates get, and for the same reason: a check at startup can be drifted past by
        a new code path, a check one line before the act cannot.

        This gate is the last thing standing between a parsing bug and a partner's inbox.  Until
        the owner reversed INV-1 on 2026-08-05 the mails were drafts, and a human read them before
        pressing Send; sending directly removes that reader.  Note that
        ``CREDENTIAL_RECIPIENT_OVERRIDE`` becomes safety-critical once this is on: empty means the
        credential mail goes to the real partner parsed from the approval mail.
        """
        if not self.email.allow_email_send:
            raise ConfigError(
                "refusing to send email: ALLOW_EMAIL_SEND is not set. Any mail already built for "
                "this request is waiting in the mailbox as an unsent draft. Set ALLOW_EMAIL_SEND=1 "
                "in .env only for a deliberate live run, and set CREDENTIAL_RECIPIENT_OVERRIDE to "
                "an internal address first if you are testing the send path."
            )


def _read_env_file(path: Path) -> dict[str, str]:
    """Minimal ``.env`` reader.

    Deliberately not ``python-dotenv``: this must not mutate ``os.environ`` as a side effect,
    and it must handle a quoted value containing ``#`` -- the MySQL password does, and an
    unquoted ``#`` is exactly where a naive parser silently truncates a credential.
    """
    if not path.exists():
        return {}
    values: dict[str, str] = {}
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]  # quoted: take verbatim, '#' and all
        else:
            # unquoted: an inline comment must be whitespace-separated to count as one
            hash_at = value.find(" #")
            if hash_at != -1:
                value = value[:hash_at].rstrip()
        values[key] = value
    return values
