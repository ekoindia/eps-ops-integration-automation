"""Typed settings, loaded from ``.env``.

Dependency-free on purpose: the deterministic core must be runnable and testable
with nothing but the standard library and pytest.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path

from app.config.environments import CREDENTIALS, ProductionFoundation, StagingFoundation
from app.config.masking import Secret, register_infrastructure_secret, register_secret
from app.domain.errors import ConfigurationError
from app.partners.models import PartnerCredentials

_LINE = re.compile(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*?)\s*$")

#: Groq models that cannot read an image at all -- text-only completion models,
#: audio models, and prompt classifiers.
#:
#: This denylist exists because of a real, months-long silent outage in an
#: earlier system: a text-only model was configured for OCR, and instead of
#: failing it returned prose, which was swallowed into an empty result and
#: logged at ERROR. Nothing upstream treated it as fatal, so every attachment on
#: every ticket produced no evidence and nobody noticed. A wrong model name must
#: be a loud startup error, not a quiet nothing.
TEXT_ONLY_GROQ_MODELS = frozenset(
    {
        "openai/gpt-oss-120b",
        "openai/gpt-oss-20b",
        "openai/gpt-oss-safeguard-20b",
        "allam-2-7b",
        "whisper-large-v3",
        "whisper-large-v3-turbo",
        "meta-llama/llama-prompt-guard-2-22m",
        "meta-llama/llama-prompt-guard-2-86m",
    }
)

#: Models confirmed to read images. Not in this set is a warning, not an error --
#: Groq adds models and we should not block a valid new one.
VISION_GROQ_MODELS = frozenset({"qwen/qwen3.8-27b"})

#: Models Groq has taken down. A pin to one of these 404s on every image, and the
#: failure only surfaces per attachment -- a screenshot-only ticket then reads as
#: "not an integration ticket" and the partner gets nothing. Refused at startup.
#:
#: `qwen/qwen3.6-27b` went on 2026-09-15 10:30 UTC. It was still listed in
#: VISION_GROQ_MODELS after that, so the error below -- which recommends
#: `min(VISION_GROQ_MODELS)` -- recommended the retired model itself.
RETIRED_GROQ_MODELS = frozenset({"qwen/qwen3.6-27b"})

#: Which threads a run considers. Deliberately *not* ``is:unread``.
#:
#: The unread flag belongs to whoever last opened the mailbox, not to this
#: pipeline -- nothing here ever sets or clears it. So a partner ticket that a
#: human reads before the cron fires silently leaves the selection and is never
#: fetched again: no draft, and no ``SKIPPED`` block in ``runs.log`` either,
#: because a thread that was never listed cannot be skipped. That is a miss
#: which looks exactly like a quiet mailbox, and it cost a real ticket
#: ("Error in payout api", 2026-09-07) a reply.
#:
#: ``in:inbox`` matches read and unread alike, and it is the mailbox's own
#: notion of "still open" -- archiving a thread is the deliberate act that
#: takes it out. Repeat work is stopped where it belongs: ``answered_check``
#: drops any thread already carrying a reply or a draft, before any evidence
#: is gathered, and the state store drops a repeat diagnosis after that.
DEFAULT_GMAIL_QUERY = "in:inbox"

#: Who hears about a partner the pipeline did not answer (owner, 2026-10-01).
DEFAULT_ESCALATION_RECIPIENTS = "ops.engineer@eko.co.in,priya.mehta@eko.co.in"
#: Who sends the onboarding approvals Phase 1 (server_creds_share) acts on.
#: Same value as that package's APPROVAL_SENDER; read here only to sort the
#: inbox for the dashboard, never to act on those mails.
DEFAULT_APPROVAL_SENDER = "onboarding.teamsupport@eko.co.in"

#: Credential env var names, derived from the credential catalogue so the two
#: cannot drift apart.
_CRED_ENV = {c.canonical: f"STAGING_{c.canonical.upper()}" for c in CREDENTIALS}


def parse_env_file(path: Path) -> dict[str, str]:
    if not path.exists():
        return {}
    values: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        match = _LINE.match(line)
        if not match:
            continue
        value = match.group(2)
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        values[match.group(1)] = value
    return values


def _bool(raw: str | None, default: bool = False) -> bool:
    if raw is None or raw == "":
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _int(raw: str | None, default: int, name: str) -> int:
    if raw is None or raw == "":
        return default
    try:
        return int(raw)
    except ValueError as exc:
        raise ConfigurationError(f"{name} must be an integer, got {raw!r}") from exc


#: `DEVELOPER_KEY_SYNC` values. Anything else is a configuration error, not a
#: silent "off": a typo for `write` must not read as a working switch.
SYNC_MODES = ("off", "check", "write")


def _sync_mode(raw: str | None) -> str:
    value = (raw or "").strip().lower() or "off"
    if value in {"0", "false", "no"}:
        return "off"
    if value not in SYNC_MODES:
        raise ConfigurationError(
            f"DEVELOPER_KEY_SYNC must be one of {', '.join(SYNC_MODES)}, got {raw!r}"
        )
    return value


def _hop(env: dict[str, str], label: str, default_port: int, timeout: int) -> SshHop:
    prefix = f"SSH_{label.upper()}"
    password = Secret(env.get(f"{prefix}_PASSWORD", "").strip())
    # Registered before anything can raise: a hop password appearing in a
    # paramiko error message must already be maskable by then.
    register_infrastructure_secret(password)
    return SshHop(
        label=label,
        host=env.get(f"{prefix}_HOST", "").strip(),
        port=_int(env.get(f"{prefix}_PORT"), default_port, f"{prefix}_PORT"),
        user=env.get(f"{prefix}_USER", "").strip(),
        key_path=env.get(f"{prefix}_KEY_PATH", "").strip(),
        password=password,
        connect_timeout_seconds=timeout,
    )


def _jump(env: dict[str, str], timeout: int) -> SshHop | None:
    """The hop in front of the bastion, or None when SSH_JUMP_HOST is blank.

    The bastion admits the rack and nothing else, so a laptop reaches it as
    ``laptop -> rack -> bastion``; the rack itself leaves this unset. A jump
    host with no user is refused rather than skipped: skipping it would dial the
    bastion directly and report a timeout that names the wrong machine.
    """
    if not env.get("SSH_JUMP_HOST", "").strip():
        return None
    hop = _hop(env, "jump", 22, timeout)
    if not hop.user:
        raise ConfigurationError("SSH_JUMP_HOST is set but SSH_JUMP_USER is empty")
    return hop


def _partner_db(env: dict[str, str]) -> PartnerDbConfig:
    timeout = _int(env.get("SSH_CONNECT_TIMEOUT_SECONDS"), 15, "SSH_CONNECT_TIMEOUT_SECONDS")
    password = Secret(env.get("MYSQL_PASSWORD", "").strip())
    register_infrastructure_secret(password)
    return PartnerDbConfig(
        bastion=_hop(env, "bastion", 22, timeout),
        internal=_hop(env, "internal", 22, timeout),
        host=env.get("MYSQL_HOST", "").strip(),
        port=_int(env.get("MYSQL_PORT"), 3306, "MYSQL_PORT"),
        user=env.get("MYSQL_USER", "").strip(),
        password=password,
        database=env.get("MYSQL_DATABASE", "").strip(),
        connect_timeout_seconds=_int(
            env.get("MYSQL_CONNECT_TIMEOUT_SECONDS"), 15, "MYSQL_CONNECT_TIMEOUT_SECONDS"
        ),
        # Defaults to on, and the sibling project's own default is on too. This
        # process has no reason ever to write to a production table.
        read_only=_bool(env.get("MYSQL_READ_ONLY"), True),
        jump=_jump(env, timeout),
    )


@dataclass(frozen=True, slots=True)
class SshHop:
    """One hop of the path to the partner database: jump (optional), bastion, internal."""

    label: str
    host: str
    port: int
    user: str
    key_path: str = ""
    password: Secret = field(default_factory=lambda: Secret(""))
    connect_timeout_seconds: int = 15


@dataclass(frozen=True, slots=True)
class PartnerDbConfig:
    """Reaching ``ekodb_icici`` for the Authenticator Key.

    ``configured`` is the whole switch. Absent settings mean the local JSON store
    is used and nothing opens a socket -- which is what a laptop, and the entire
    test suite, run with.
    """

    bastion: SshHop
    internal: SshHop
    host: str
    port: int
    user: str
    password: Secret
    database: str
    connect_timeout_seconds: int
    read_only: bool
    #: Set only off the rack -- see ``_jump``.
    jump: SshHop | None = None

    @property
    def configured(self) -> bool:
        return bool(
            self.bastion.host and self.internal.host and self.host and self.user and self.database
        )


@dataclass(frozen=True, slots=True)
class ApiConfig:
    """The read-only HTTP surface the dashboard talks to.

    Off the pipeline's critical path by construction: nothing here is consulted
    by a run, and a box that never starts the server is configured exactly as
    it was before. The one setting with teeth is :attr:`allow_run_trigger`,
    which is off by default for the same reason ``SEND_REPLIES`` is -- see
    ``app/api/routers/runs.py``.
    """

    host: str
    port: int
    #: Signs and verifies the bearer tokens ``POST /api/v1/auth/login`` issues. Empty
    #: switches authentication off entirely. It replaced a shared ``API_KEY`` header on
    #: 2026-09-21; the provisioning service verifies tokens with the SAME secret, so one
    #: login covers the dashboard and rotating it signs everybody out of both at once.
    jwt_secret: Secret
    #: How long an issued token stays valid. There is no refresh flow, so a short life
    #: means re-typing a password mid-task.
    jwt_ttl_minutes: int
    #: Operator accounts. Its OWN file, never the pipeline's store -- see ``app/users.py``.
    auth_db_path: Path
    cors_origins: tuple[str, ...]
    default_page_size: int
    max_page_size: int
    allow_run_trigger: bool
    docs_enabled: bool

    @property
    def auth_enabled(self) -> bool:
        return not self.jwt_secret.is_empty

    @property
    def loopback_only(self) -> bool:
        return self.host in {"127.0.0.1", "localhost", "::1"}

    def require_auth(self) -> None:
        """Refuse exactly one combination: reachable from the network, and open.

        A loopback bind with no key is the rack's working setup -- nginx owns
        the public address there -- and stays allowed. Binding ``0.0.0.0``
        without ``JWT_SECRET`` would put every processed thread and every send
        record on the network for anyone who can reach the port, so that is a
        startup error rather than a per-request refusal: a service that boots
        happily and then 401s everything reads as broken rather than as
        deliberate.
        """
        if not self.loopback_only and not self.auth_enabled:
            raise ConfigurationError(
                f"API_HOST={self.host} is reachable from the network but JWT_SECRET is empty. "
                "Set JWT_SECRET, or bind 127.0.0.1 and let a reverse proxy own the public "
                "address."
            )


def _api(env: dict[str, str]) -> ApiConfig:
    jwt_secret = Secret(env.get("JWT_SECRET", "").strip())
    # Registered before anything else can raise: the secret must already be
    # maskable by the time any error message could quote it.
    register_infrastructure_secret(jwt_secret)
    origins = tuple(
        origin.strip()
        for origin in env.get("API_CORS_ORIGINS", "").split(",")
        if origin.strip()
    )
    return ApiConfig(
        host=env.get("API_HOST", "127.0.0.1").strip() or "127.0.0.1",
        port=_int(env.get("API_PORT"), 8093, "API_PORT"),
        jwt_secret=jwt_secret,
        jwt_ttl_minutes=_int(env.get("JWT_TTL_MINUTES"), 720, "JWT_TTL_MINUTES"),
        auth_db_path=Path(env.get("AUTH_DB_PATH", "data/auth.sqlite3")),
        cors_origins=origins,
        default_page_size=_int(env.get("API_DEFAULT_PAGE_SIZE"), 50, "API_DEFAULT_PAGE_SIZE"),
        max_page_size=_int(env.get("API_MAX_PAGE_SIZE"), 200, "API_MAX_PAGE_SIZE"),
        allow_run_trigger=_bool(env.get("API_ALLOW_RUN_TRIGGER"), False),
        docs_enabled=_bool(env.get("API_DOCS_ENABLED"), True),
    )


@dataclass(frozen=True, slots=True)
class ComposeConfig:
    """The composer: Claude reads the partner's mail and answers from the eps MCP.

    Added 2026-10-06 on the owner's instruction ("it should answer from the
    MCP"). Two switches, both off by default, for the same reason the other
    outbound paths have two: **composing** costs subscription quota and is
    worth doing on a dry run, **sending** what was composed is the act. Sending
    is read as `send_replies and send_composed_answers`, never alone.

    The CLI runs on the owner's Claude subscription, Sonnet at medium effort
    (owner rule), with every built-in tool switched off and only the six read
    tools of one pinned eps MCP allowed. See `app/llm/compose_runner.py`.
    """

    enabled: bool = False
    send: bool = False
    #: Full path on the rack: the CLI is installed under /home/sourya/claude_cli,
    #: not on PATH.
    command: str = "claude"
    #: Where the subscription login lives. Kept in the bot's own folder on the
    #: rack so other projects running as the same user never use this seat.
    config_dir: str = ""
    #: The MCP config naming the pinned eps server. Empty means no composing.
    mcp_config: str = ""
    model: str = "sonnet"
    effort: str = "medium"
    timeout_seconds: int = 240
    max_per_run: int = 8

    @property
    def configured(self) -> bool:
        return self.enabled and bool(self.mcp_config)


@dataclass(frozen=True, slots=True)
class Settings:
    environment: str
    log_level: str
    debug: bool

    staging_host: str
    staging_port: int
    staging_version_prefix: str
    staging_credentials: dict[str, Secret]
    allow_staging_secret_sharing: bool

    # -- production ---------------------------------------------------------
    # Endpoint only. There is deliberately no PRODUCTION_DEVELOPER_KEY or
    # PRODUCTION_AUTH_KEY: production credentials are issued per partner, and a
    # single global pair in `.env` is exactly the wrong model -- it would be
    # compared against every partner who writes in, and be wrong for all but one.
    production_host: str
    production_port: int | None
    production_version_prefix: str
    partner_store_path: Path
    provisioning_db_path: Path | None
    partner_db: PartnerDbConfig
    #: `server_creds_share/bin/developer_key_edges.py`, or None. The only source
    #: for a Developer Key's visible ends where the ledger has no row.
    developer_key_tool: Path | None
    developer_key_cache: Path
    max_developer_key_lookups_per_run: int
    timestamp_tolerance_ms: int

    bundle_package: str
    bundle_version: str
    bundle_path: Path

    groq_api_key: Secret
    groq_model: str
    ocr_cache_dir: Path
    #: Shared by every outbound model call (Groq vision included -- it is an
    #: LLM request too, just one that reads pixels).
    llm_timeout_seconds: int
    max_llm_retries: int
    max_ocr_calls_per_run: int

    llm_provider: str
    claude_model: str
    claude_effort: str
    claude_timeout_seconds: int
    claude_max_retries: int
    claude_expected_account: str

    email_provider: str
    #: Whether this deployment may deliver a reply to a partner at all.
    #:
    #: **Default False, and the default is the point.** Sending is
    #: irreversible, so the code default must be the harmless one -- a laptop
    #: run, the test suite and a fresh deploy cannot mail a partner by
    #: accident. A run with this off still reads the mailbox, diagnoses, builds
    #: the reply and puts every gate decision in the operator log, including
    #: `SEND_ALLOWED`, so a full dry run can be read before a single mail goes
    #: out. `--send` on the command line arms one run without editing anything.
    #:
    #: The same convention as `server_creds_share`'s three gates, and for the
    #: same reason recorded there: a config value can be left on by accident,
    #: and the expensive act is the one that has to be chosen.
    send_replies: bool
    #: Whether a thread we could not diagnose gets an "here is what we need"
    #: mail instead of silence. **A second gate, not a mode of the first.**
    #:
    #: Separate from `send_replies` on purpose. The two authorise different
    #: acts: one sends a diagnosis that passed every gate, the other writes to
    #: a partner precisely because a gate refused. An operator arming the first
    #: has not agreed to the second, and folding them together would have meant
    #: `SEND_REPLIES=1` silently starting to mail every unresolvable thread on
    #: a box that was already armed.
    #:
    #: It is `send_replies and send_information_requests` at the call site --
    #: this one never sends anything on its own.
    send_information_requests: bool
    #: Whether a thread carrying a *question* rather than a broken call gets an
    #: answer built from the documentation. **A third gate, for the same reason
    #: the second one exists.**
    #:
    #: The act is different again from both of its siblings. The first sends a
    #: diagnosis that passed every gate; the second writes because a gate
    #: refused; this one asserts what the documentation says about our own API,
    #: on a thread nothing was diagnosed on at all. An operator who armed either
    #: of the others has not agreed to that.
    #:
    #: Also `send_replies and send_doc_answers` at the call site.
    send_doc_answers: bool
    #: Whether a staff notice goes out when a partner gets **no** reply -- see
    #: `app/pipeline/escalation.py`. A fourth outbound path, and like the other
    #: two secondary ones it is read as `send_replies and send_escalations`, so
    #: an unarmed box tells nobody anything. **False by default.**
    send_escalations: bool
    #: Who those notices go to: the first address is To, the rest Cc. Every one
    #: must also be an `@eko.co.in` address, which the provider checks again on
    #: every send -- a typo here naming a partner domain is refused, not obeyed.
    escalation_recipients: tuple[str, ...]
    #: The IST hour from which the day's digest goes out, on the first run at or
    #: after it. 19 is the end of the working day the hourly cron covers.
    escalation_digest_hour: int
    #: Whether the pipeline may call a **FREE, side-effect-free** EPS endpoint
    #: itself and put the real response in the reply. **False by default.**
    #:
    #: What may be called is not decided here -- `config/execution_policy.json`
    #: and `app.execution.gate.decide` decide that. This only says whether the
    #: gate is consulted at all; off, no call is made and no reply changes.
    execute_free_apis: bool
    #: The same, for production. Read **together with** `execute_free_apis`,
    #: never instead of it: `EXECUTE_FREE_APIS_PRODUCTION=1` alone calls
    #: nothing. A production call is signed with the partner's own credentials,
    #: which is a different thing to agree to than calling UAT.
    execute_free_apis_production: bool
    probe_timeout_seconds: int
    probe_max_response_bytes: int
    probe_max_per_run: int
    gmail_account: str
    gmail_client_id: Secret
    gmail_client_secret: Secret
    gmail_query: str
    gmail_token_path: Path
    max_emails_per_run: int
    #: Threads with a message in the last two days read on top of the newest
    #: `max_emails_per_run`. 0 turns the second listing off.
    recent_threads_cap: int
    max_attachment_size_mb: int

    history_lookback_days: int
    db_path: Path

    #: The dashboard's HTTP surface. Never read by a pipeline run.
    api: ApiConfig
    compose: ComposeConfig = ComposeConfig()
    #: A conversation whose first message is from this address is a Phase 1
    #: (credentials share) mail. Used only to count the inbox by kind.
    approval_sender: str = DEFAULT_APPROVAL_SENDER
    #: Whether a partner with no answer after `holding_after_hours` gets the
    #: "we have your email and will get back to you" reply. Read together with
    #: `send_replies`, never instead of it. **False by default.** (2026-10-07)
    send_holding_replies: bool = False
    #: The window a partner's latest email must fall in: older than the first,
    #: younger than the second. Owner: 24 to 72 hours, so the old backlog is not
    #: told "soon" weeks late.
    holding_after_hours: int = 24
    holding_max_age_hours: int = 72
    #: Whether a partner reporting a PAN verification failure during onboarding,
    #: with no API request or response in the thread, gets the fixed
    #: `Trigger.PAN_VERIFICATION_FAILED` ask (owner, 2026-12-07; Nexone,
    #: thread `1a245b7b6970e053`). Read together with `send_replies`, never
    #: instead of it, and **independent of `send_information_requests`** so
    #: arming it changes no other ask. **False by default**, and off means the
    #: path is not taken at all.
    send_pan_verification_asks: bool = False
    #: The production-401 Developer Key sync (owner, 2026-10-07). ``off`` calls
    #: nothing; ``check`` runs the tool as a dry run and records what it would
    #: do; ``write`` lets it save or replace the key in ekodb -- and only on a
    #: run that may send (`send_replies`), so a fix is never made without the
    #: partner being told to retry. **off by default.**
    developer_key_sync: str = "off"
    #: `server_creds_share/bin/sync_developer_key.py`. None means off.
    developer_key_sync_tool: Path | None = None
    #: Tool runs per pipeline run. Each is a 3scale browser login.
    max_developer_key_syncs_per_run: int = 2

    # -- construction ------------------------------------------------------
    @classmethod
    def from_mapping(cls, env: dict[str, str]) -> Settings:
        def need(key: str) -> str:
            value = env.get(key, "").strip()
            if not value:
                raise ConfigurationError(f"{key} is required but missing or empty")
            return value

        credentials: dict[str, Secret] = {}
        for canonical, var in _CRED_ENV.items():
            secret = Secret(need(var))
            credentials[canonical] = secret
            register_secret(secret)

        groq = Secret(env.get("GROQ_API_KEY", ""))
        register_infrastructure_secret(groq)
        register_infrastructure_secret(env.get("GMAIL_CLIENT_SECRET"))

        groq_model = env.get("GROQ_MODEL", "").strip()
        if groq_model in RETIRED_GROQ_MODELS:
            raise ConfigurationError(
                f"GROQ_MODEL={groq_model!r} has been retired by Groq and returns 404 on "
                f"every image, so attachment OCR would fail on every ticket. Use "
                f"{min(VISION_GROQ_MODELS)}."
            )
        if groq_model in TEXT_ONLY_GROQ_MODELS:
            raise ConfigurationError(
                f"GROQ_MODEL={groq_model!r} cannot read images, so attachment OCR would "
                "silently return nothing. Use a vision-capable model, for example "
                f"{min(VISION_GROQ_MODELS)}."
            )

        prefix = env.get("STAGING_VERSION_PREFIX", "/ekoapi/v3").strip() or "/ekoapi/v3"
        if not prefix.startswith("/"):
            prefix = f"/{prefix}"

        # `/ekoicici/v3` and port 25002, from the Production API Integration
        # Guide. The published EPS bundle gives the production base URL without
        # a port -- the same omission it makes for staging -- so the port is a
        # business rule, and the URL rule reports it as one.
        production_prefix = (
            env.get("PRODUCTION_VERSION_PREFIX", "/ekoicici/v3").strip() or "/ekoicici/v3"
        )
        if not production_prefix.startswith("/"):
            production_prefix = f"/{production_prefix}"

        return cls(
            environment=env.get("ENVIRONMENT", "staging").strip() or "staging",
            log_level=env.get("LOG_LEVEL", "INFO").strip() or "INFO",
            debug=_bool(env.get("DEBUG")),
            staging_host=need("STAGING_BASE_HOST"),
            staging_port=_int(env.get("STAGING_BASE_PORT"), 25004, "STAGING_BASE_PORT"),
            staging_version_prefix=prefix,
            staging_credentials=credentials,
            allow_staging_secret_sharing=_bool(env.get("ALLOW_STAGING_SECRET_SHARING"), True),
            production_host=env.get("PRODUCTION_BASE_HOST", "api.eko.in").strip() or "api.eko.in",
            production_port=_int(env.get("PRODUCTION_BASE_PORT"), 25002, "PRODUCTION_BASE_PORT"),
            production_version_prefix=production_prefix,
            partner_store_path=Path(env.get("PARTNER_STORE_PATH", "data/partners.json")),
            partner_db=_partner_db(env),
            developer_key_tool=(
                Path(env["DEVELOPER_KEY_TOOL"])
                if env.get("DEVELOPER_KEY_TOOL", "").strip()
                else None
            ),
            developer_key_cache=Path(
                env.get("DEVELOPER_KEY_CACHE", "data/developer_key_edges.json")
            ),
            # Two, not twenty. A harvest is a browser login against a shared
            # production admin account; the cache absorbs the steady state, and
            # a run that needs more than two new partners can catch up next time.
            max_developer_key_lookups_per_run=_int(
                env.get("MAX_DEVELOPER_KEY_LOOKUPS_PER_RUN"),
                2,
                "MAX_DEVELOPER_KEY_LOOKUPS_PER_RUN",
            ),
            provisioning_db_path=(
                Path(env["PROVISIONING_DB_PATH"])
                if env.get("PROVISIONING_DB_PATH", "").strip()
                else None
            ),
            timestamp_tolerance_ms=_int(
                env.get("TIMESTAMP_TOLERANCE_MS"), 86_400_000, "TIMESTAMP_TOLERANCE_MS"
            ),
            bundle_package=env.get("EPS_BUNDLE_PACKAGE", "@ekoindia/eps-context-mcp"),
            bundle_version=env.get("EPS_BUNDLE_VERSION", "0.1.33"),
            bundle_path=Path(env.get("EPS_BUNDLE_PATH", "knowledge/eps_bundle.json")),
            groq_api_key=groq,
            groq_model=groq_model,
            ocr_cache_dir=Path(env.get("OCR_CACHE_DIR", "data/ocr_cache")),
            llm_timeout_seconds=_int(
                env.get("LLM_TIMEOUT_SECONDS"), 60, "LLM_TIMEOUT_SECONDS"
            ),
            max_llm_retries=_int(env.get("MAX_LLM_RETRIES"), 3, "MAX_LLM_RETRIES"),
            max_ocr_calls_per_run=_int(
                env.get("MAX_OCR_CALLS_PER_RUN"), 12, "MAX_OCR_CALLS_PER_RUN"
            ),
            llm_provider=env.get("LLM_PROVIDER", "claude_code").strip() or "claude_code",
            claude_model=env.get("CLAUDE_MODEL", "sonnet").strip() or "sonnet",
            claude_effort=env.get("CLAUDE_EFFORT", "medium").strip() or "medium",
            claude_timeout_seconds=_int(
                env.get("CLAUDE_TIMEOUT_SECONDS"), 120, "CLAUDE_TIMEOUT_SECONDS"
            ),
            claude_max_retries=_int(env.get("CLAUDE_MAX_RETRIES"), 2, "CLAUDE_MAX_RETRIES"),
            claude_expected_account=env.get("CLAUDE_EXPECTED_ACCOUNT", "").strip(),
            email_provider=env.get("EMAIL_PROVIDER", "gmail").strip() or "gmail",
            send_replies=_bool(env.get("SEND_REPLIES"), False),
            send_information_requests=_bool(
                env.get("SEND_INFORMATION_REQUESTS"), False
            ),
            send_doc_answers=_bool(env.get("SEND_DOC_ANSWERS"), False),
            send_escalations=_bool(env.get("SEND_ESCALATIONS"), False),
            escalation_recipients=tuple(
                address.strip().lower()
                for address in env.get(
                    "ESCALATION_RECIPIENTS", DEFAULT_ESCALATION_RECIPIENTS
                ).split(",")
                if address.strip()
            ),
            escalation_digest_hour=_int(
                env.get("ESCALATION_DIGEST_HOUR"), 19, "ESCALATION_DIGEST_HOUR"
            ),
            execute_free_apis=_bool(env.get("EXECUTE_FREE_APIS"), False),
            execute_free_apis_production=_bool(env.get("EXECUTE_FREE_APIS_PRODUCTION"), False),
            probe_timeout_seconds=_int(
                env.get("PROBE_TIMEOUT_SECONDS"), 10, "PROBE_TIMEOUT_SECONDS"
            ),
            probe_max_response_bytes=_int(
                env.get("PROBE_MAX_RESPONSE_BYTES"), 64 * 1024, "PROBE_MAX_RESPONSE_BYTES"
            ),
            probe_max_per_run=_int(env.get("PROBE_MAX_PER_RUN"), 10, "PROBE_MAX_PER_RUN"),
            gmail_account=env.get("GMAIL_ACCOUNT", "").strip(),
            gmail_client_id=Secret(env.get("GMAIL_CLIENT_ID", "").strip()),
            gmail_client_secret=Secret(env.get("GMAIL_CLIENT_SECRET", "").strip()),
            gmail_query=env.get("GMAIL_QUERY", DEFAULT_GMAIL_QUERY).strip() or DEFAULT_GMAIL_QUERY,
            gmail_token_path=Path(env.get("GMAIL_TOKEN_PATH", ".secrets/gmail_token.json")),
            max_emails_per_run=_int(env.get("MAX_EMAILS_PER_RUN"), 20, "MAX_EMAILS_PER_RUN"),
            recent_threads_cap=_int(env.get("RECENT_THREADS_CAP"), 100, "RECENT_THREADS_CAP"),
            max_attachment_size_mb=_int(
                env.get("MAX_ATTACHMENT_SIZE_MB"), 10, "MAX_ATTACHMENT_SIZE_MB"
            ),
            history_lookback_days=_int(
                env.get("HISTORY_LOOKBACK_DAYS"), 15, "HISTORY_LOOKBACK_DAYS"
            ),
            db_path=Path(env.get("DB_PATH", "data/app.sqlite3")),
            api=_api(env),
            send_holding_replies=_bool(env.get("SEND_HOLDING_REPLIES"), False),
            holding_after_hours=_int(env.get("HOLDING_REPLY_AFTER_HOURS"), 24, "HOLDING_REPLY_AFTER_HOURS"),
            holding_max_age_hours=_int(
                env.get("HOLDING_REPLY_MAX_AGE_HOURS"), 72, "HOLDING_REPLY_MAX_AGE_HOURS"
            ),
            send_pan_verification_asks=_bool(env.get("SEND_PAN_VERIFICATION_ASKS"), False),
            developer_key_sync=_sync_mode(env.get("DEVELOPER_KEY_SYNC")),
            developer_key_sync_tool=(
                Path(env["DEVELOPER_KEY_SYNC_TOOL"])
                if env.get("DEVELOPER_KEY_SYNC_TOOL", "").strip()
                else None
            ),
            max_developer_key_syncs_per_run=_int(
                env.get("MAX_DEVELOPER_KEY_SYNCS_PER_RUN"), 2, "MAX_DEVELOPER_KEY_SYNCS_PER_RUN"
            ),
            approval_sender=(
                env.get("APPROVAL_SENDER", "").strip().lower() or DEFAULT_APPROVAL_SENDER
            ),
            compose=ComposeConfig(
                enabled=_bool(env.get("COMPOSE_ANSWERS"), False),
                send=_bool(env.get("SEND_COMPOSED_ANSWERS"), False),
                command=env.get("CLAUDE_COMMAND", "claude").strip() or "claude",
                config_dir=env.get("CLAUDE_CONFIG_DIR", "").strip(),
                mcp_config=env.get("COMPOSE_MCP_CONFIG", "").strip(),
                # Its own keys, not CLAUDE_MODEL/CLAUDE_EFFORT: those tune the
                # older rewrite step, and the owner's rule for this one is
                # Sonnet at medium effort whatever they say.
                model=env.get("COMPOSE_MODEL", "sonnet").strip() or "sonnet",
                effort=env.get("COMPOSE_EFFORT", "medium").strip() or "medium",
                timeout_seconds=_int(
                    env.get("COMPOSE_TIMEOUT_SECONDS"), 240, "COMPOSE_TIMEOUT_SECONDS"
                ),
                max_per_run=_int(env.get("COMPOSE_MAX_PER_RUN"), 8, "COMPOSE_MAX_PER_RUN"),
            ),
        )

    @classmethod
    def load(cls, env_path: Path | str = ".env", *, include_os_environ: bool = True) -> Settings:
        merged = parse_env_file(Path(env_path))
        if include_os_environ:
            # Real environment variables win over the file, so a deployment can
            # override without editing it.
            merged.update({k: v for k, v in os.environ.items() if k in merged or k.startswith(
                (
                    "STAGING_",
                    "PRODUCTION_",
                    "PARTNER_",
                    "PROVISIONING_",
                    "TIMESTAMP_",
                    "GROQ_",
                    "GMAIL_",
                    "CLAUDE_",
                    "LLM_",
                    "EPS_",
                    "HISTORY_",
                    "API_",
                )
            )})
        return cls.from_mapping(merged)

    # -- derived -----------------------------------------------------------
    def gmail_refresh_token(self) -> str:
        """Read the refresh token written by scripts/gmail_authorize.py."""
        import json

        path = self.gmail_token_path
        if not path.exists():
            raise ConfigurationError(
                f"no Gmail token at {path}. Run: python scripts/gmail_authorize.py"
            )
        try:
            token = json.loads(path.read_text(encoding="utf-8")).get("refresh_token", "")
        except (OSError, json.JSONDecodeError) as exc:
            raise ConfigurationError(f"Gmail token at {path} is unreadable: {exc}") from exc
        if not token:
            raise ConfigurationError(f"Gmail token at {path} has no refresh_token")
        register_infrastructure_secret(token)
        return token

    def production_profile(self, credentials: PartnerCredentials | None = None) -> ProductionFoundation:
        """A production profile for one identified partner.

        ``credentials`` is ``None`` when the partner could not be identified.
        The profile is still built -- URL, port, version, endpoint, method,
        header and payload checks all apply regardless of who sent the request
        -- and it simply carries no expected credentials, so the credential
        rules report ``UNCONFIRMED`` instead of guessing.
        """
        held = credentials or PartnerCredentials()
        return ProductionFoundation(
            host=self.production_host,
            port=self.production_port,
            version_prefix=self.production_version_prefix,
            initiator_id=held.initiator_id,
            access_key=held.access_key,
            developer_key=held.developer_key,
            developer_key_fingerprint=held.developer_key_fingerprint,
            developer_key_edges=held.developer_key_edges,
        )

    def staging_profile(self) -> StagingFoundation:
        return StagingFoundation(
            host=self.staging_host,
            port=self.staging_port,
            version_prefix=self.staging_version_prefix,
            credentials=self.staging_credentials,
            allow_secret_sharing=self.allow_staging_secret_sharing,
        )
