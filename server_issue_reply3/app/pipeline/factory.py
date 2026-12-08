"""Assemble the pipeline from configuration.

Every provider is chosen here and nowhere else, so swapping Gmail for the
filesystem, or Groq for nothing, is a configuration change rather than a code
change.
"""

from __future__ import annotations

import logging
from pathlib import Path

from app.apidocs.registry import EndpointRegistry
from app.config.settings import Settings
from app.diagnosis.advisories import AdvisoryRegistry
from app.drafting.composer import ComposeBudget, Library
from app.emailing.base import EmailProvider
from app.emailing.filesystem import FilesystemProvider
from app.emailing.gmail import GmailProvider
from app.execution.policy import load as load_execution_policy
from app.execution.runner import ProbeBudget
from app.execution.transport import UrllibTransport
from app.historical.format_profile import FormatProfile
from app.llm.base import LLMProvider, NullLLMProvider
from app.llm.claude_code import ClaudeCodeProvider
from app.llm.compose_runner import ComposeRunner
from app.ocr.base import NullOCRProvider, OCRProvider
from app.ocr.budget import OcrBudget
from app.ocr.cache import OcrCache
from app.ocr.groq import GroqOCRProvider
from app.partners.developer_key_sync import DeveloperKeySync
from app.partners.developer_keys import EdgeCache, ThreescaleEdges
from app.partners.provisioning_store import ProvisioningStore
from app.partners.repository import (
    LocalFilePartnerRepository,
    NullPartnerRepository,
    PartnerCredentialRepository,
)
from app.pipeline.orchestrator import Orchestrator
from app.storage.state import StateStore

logger = logging.getLogger(__name__)

PROFILE_PATH = Path("data/format_profile.json")


def email_provider(settings: Settings, *, inbox: Path | str | None = None) -> EmailProvider:
    """The mailbox. ``--inbox`` forces the filesystem one, whatever ``.env`` says.

    That precedence is load-bearing now that sending is direct: ``--inbox`` is
    how a run is exercised against saved mail, and a run that read saved
    threads while *sending* through Gmail would answer partners about tickets
    from a directory. One flag, one provider, both directions.
    """
    if inbox is not None or settings.email_provider == "filesystem":
        return FilesystemProvider(
            inbox or "samples",
            # Beside the state database rather than a fixed `data/sent`: the
            # test sandbox redirects `DB_PATH` into `tmp_path`, and a provider
            # that wrote its "sent" mail to a constant path would have the
            # suite depositing replies in the repository.
            sent=settings.db_path.parent / "sent",
            our_addresses={settings.gmail_account} if settings.gmail_account else set(),
            internal_recipients=settings.escalation_recipients,
        )
    return GmailProvider(
        client_id=settings.gmail_client_id.reveal(),
        client_secret=settings.gmail_client_secret.reveal(),
        refresh_token=settings.gmail_refresh_token(),
        account=settings.gmail_account,
        internal_recipients=settings.escalation_recipients,
    )


def ocr_provider(settings: Settings) -> OCRProvider:
    if not settings.groq_api_key or not settings.groq_model:
        logger.info("OCR disabled: GROQ_API_KEY or GROQ_MODEL is not set")
        return NullOCRProvider()
    return GroqOCRProvider(
        api_key=settings.groq_api_key.reveal(),
        model=settings.groq_model,
        timeout=settings.llm_timeout_seconds,
        max_retries=settings.max_llm_retries,
    )


def partner_repository(settings: Settings) -> PartnerCredentialRepository:
    """The partner store: the live database if configured, else the local file.

    The database wins where both are present. ``partners.json`` is a
    hand-maintained convenience that goes stale the moment a partner is
    onboarded; ``ekocsp`` is the source the credentials were issued from. The
    file remains the answer on a laptop, in the test suite, and anywhere the two
    SSH hops are not available.

    A missing store of either kind is a normal configuration, not an error:
    production tickets still get a full URL, method, header, payload and
    response diagnosis, and the credential checks report that they could not be
    verified.
    """
    if settings.partner_db.configured:
        # Imported here, not at module scope: this is the only path that needs
        # paramiko, and the offline suite must import the factory without it.
        from app.partners.mysql import MysqlPartnerRepository
        from app.partners.transport import LazyTunnelExecutor

        logger.info("partner credentials will be read from %s", settings.partner_db.database)
        # The local file still supplements the Developer Key, which is a 3scale
        # User Key and is in no MySQL table. Everything else comes from the
        # database, which is the source the credentials were issued from.
        supplement = (
            LocalFilePartnerRepository(settings.partner_store_path)
            if settings.partner_store_path and settings.partner_store_path.exists()
            else None
        )
        return MysqlPartnerRepository(
            LazyTunnelExecutor(settings),
            read_only=settings.partner_db.read_only,
            supplement=supplement,
        )
    if not settings.partner_store_path:
        return NullPartnerRepository()
    return LocalFilePartnerRepository(settings.partner_store_path)


def developer_keys(settings: Settings) -> ThreescaleEdges:
    """Cache-first Developer Key edges, with a 3scale harvest behind the cache.

    Always constructed: with no tool configured it is a plain cache read, which
    is what the rack runs until a browser there has been proven. The cache alone
    is worth having -- it is what a previously-answered partner is served from.
    """
    return ThreescaleEdges(
        EdgeCache(settings.developer_key_cache),
        tool=settings.developer_key_tool,
        budget=settings.max_developer_key_lookups_per_run,
    )


def developer_key_sync(settings: Settings) -> DeveloperKeySync | None:
    """The production-401 Developer Key sync, or ``None`` when it is off.

    ``check`` and ``write`` both build it; whether a run may write is the
    orchestrator's call, made from `developer_key_sync_write` and its own
    arming -- see `Orchestrator._sync_developer_key`.
    """
    if settings.developer_key_sync == "off":
        return None
    return DeveloperKeySync(
        settings.developer_key_sync_tool,
        budget=settings.max_developer_key_syncs_per_run,
    )


def provisioning_store(settings: Settings) -> ProvisioningStore:
    """Read-only fingerprint lookups against ``server_creds_share``'s ledger.

    Optional, and absent by default -- that project may not be on this machine.
    """
    return ProvisioningStore(settings.provisioning_db_path)


def llm_provider(settings: Settings) -> LLMProvider:
    if settings.llm_provider in {"", "none", "null"}:
        return NullLLMProvider()
    if settings.llm_provider == "claude_code":
        return ClaudeCodeProvider(
            model=settings.claude_model,
            effort=settings.claude_effort,
            timeout=settings.claude_timeout_seconds,
            max_retries=settings.claude_max_retries,
            # Same CLAUDE_COMMAND / CLAUDE_CONFIG_DIR as the composer: one CLI,
            # one logged-in seat.
            command=settings.compose.command,
            config_dir=settings.compose.config_dir,
        )
    logger.warning("unknown LLM_PROVIDER %r; drafting deterministically",
                   settings.llm_provider)
    return NullLLMProvider()


def build(
    settings: Settings,
    *,
    inbox: Path | str | None = None,
    use_llm: bool = True,
    use_state: bool = True,
    allow_our_end_replies: bool = False,
    send: bool | None = None,
    probe: bool = True,
) -> Orchestrator:
    """Assemble the orchestrator.

    ``send`` is three-valued on purpose. ``None`` means "whatever the
    configuration says", which is what a scheduled run passes; ``True`` is
    ``--send`` arming one run by hand. There is no ``False`` path that a caller
    needs, but it exists so a test can pin the disarmed case explicitly rather
    than relying on what the loaded ``.env`` happens to hold -- the same trap
    ``test_cron_entry``'s sandbox fixture already records.
    """
    profile = FormatProfile.load(PROFILE_PATH)
    registry = EndpointRegistry.load(settings.bundle_path)
    composer, library = compose_parts(settings, registry)
    return Orchestrator(
        provider=email_provider(settings, inbox=inbox),
        send_replies=settings.send_replies if send is None else send,
        send_information_requests=settings.send_information_requests,
        send_doc_answers=settings.send_doc_answers,
        send_escalations=settings.send_escalations,
        escalation_recipients=settings.escalation_recipients,
        escalation_digest_hour=settings.escalation_digest_hour,
        approval_sender=settings.approval_sender,
        mailbox_address=settings.gmail_account.strip().lower(),
        send_holding_replies=settings.send_holding_replies,
        holding_after_hours=settings.holding_after_hours,
        holding_max_age_hours=settings.holding_max_age_hours,
        send_pan_verification_asks=settings.send_pan_verification_asks,
        registry=registry,
        advisories=AdvisoryRegistry.load(),
        allow_our_end_replies=allow_our_end_replies,
        profile=settings.staging_profile(),
        settings=settings,
        partners=partner_repository(settings),
        provisioning=provisioning_store(settings),
        developer_keys=developer_keys(settings),
        developer_key_sync=developer_key_sync(settings),
        developer_key_sync_write=settings.developer_key_sync == "write",
        state=StateStore(settings.db_path) if use_state else None,
        ocr=ocr_provider(settings),
        ocr_cache=OcrCache(settings.ocr_cache_dir),
        llm=llm_provider(settings) if use_llm else NullLLMProvider(),
        format_profile=profile.to_json_obj() if profile else {},
        max_attachment_bytes=settings.max_attachment_size_mb * 1024 * 1024,
        ocr_budget=OcrBudget(settings.max_ocr_calls_per_run),
        # `probe=False` is `--no-probe`: it disarms one run and can never arm
        # one. There is no path from the command line to *enabling* a call.
        execute_free_apis=settings.execute_free_apis and probe,
        execute_free_apis_production=settings.execute_free_apis_production and probe,
        execution_policy=load_execution_policy(),
        probe_transport=probe_transport(settings),
        probe_budget=ProbeBudget(settings.probe_max_per_run),
        # Off for `--inbox`: a directory of saved mail has no "recently active"
        # to ask about, and its listing already returns every file.
        recent_threads_cap=0 if inbox is not None else settings.recent_threads_cap,
        composer=composer,
        compose_library=library,
        send_composed_answers=settings.compose.send,
        compose_budget=ComposeBudget(settings.compose.max_per_run),
    )


def compose_parts(
    settings: Settings, registry: EndpointRegistry
) -> tuple[ComposeRunner | None, Library | None]:
    """The composer and what it reads, or ``(None, None)`` when it is off.

    Off unless `COMPOSE_ANSWERS=1` **and** an MCP config is named: the
    composer without its documentation is not a weaker composer, it is a model
    answering from memory, which is the one thing it exists not to do.
    """
    if not settings.compose.configured:
        return None, None
    compose = settings.compose
    runner = ComposeRunner(
        command=compose.command,
        mcp_config=compose.mcp_config,
        model=compose.model,
        effort=compose.effort,
        config_dir=compose.config_dir,
        timeout=compose.timeout_seconds,
    )
    library = Library.load(
        settings.bundle_path, registry.endpoints(), field_values=registry.field_values
    )
    return runner, library


def probe_transport(settings: Settings) -> UrllibTransport:
    """Pinned to the two configured EPS bases and nothing else."""
    return UrllibTransport(
        allowed=frozenset(
            {
                (settings.staging_host, settings.staging_port),
                (settings.production_host, settings.production_port),
            }
        ),
        timeout=float(settings.probe_timeout_seconds),
        max_bytes=settings.probe_max_response_bytes,
    )
