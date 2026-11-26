"""Choosing the environment, the partner, and therefore the profile.

Shared by the orchestrator and by ``scripts/diagnose_file.py`` so the two cannot
diverge. A CLI that classified differently from the pipeline would be a
debugging tool that lies about what the pipeline will do -- which is worse than
not having one.

**Two passes over ``build_context`` on the production path, deliberately.**
Classification needs a profile: telling a genuine production ticket apart from a
staging partner who sent their request to the wrong host is done by checking the
request against the *staging* credentials, which only the staging profile holds.
So staging classifies, and a production verdict then rebuilds with the profile
that verdict calls for.
"""

from __future__ import annotations

from datetime import UTC, datetime
from email.utils import parsedate_to_datetime

from app.apidocs.registry import EndpointRegistry
from app.config.settings import Settings
from app.diagnosis.advisories import AdvisoryRegistry
from app.diagnosis.context import DiagnosisContext, build_context
from app.domain.models import NormalizedRequest, NormalizedResponse, Thread
from app.partners.developer_keys import ThreescaleEdges
from app.partners.provisioning_store import ProvisioningStore
from app.partners.repository import PartnerCredentialRepository
from app.partners.resolver import foreign_key_owners, resolve


def context_for(
    *,
    thread: Thread,
    request: NormalizedRequest,
    response: NormalizedResponse | None,
    settings: Settings,
    registry: EndpointRegistry,
    partners: PartnerCredentialRepository,
    provisioning: ProvisioningStore | None = None,
    developer_keys: ThreescaleEdges | None = None,
    advisories: AdvisoryRegistry | None = None,
) -> DiagnosisContext:
    """Classify, resolve if production, and return the context to diagnose."""
    advisories = advisories or AdvisoryRegistry.empty()
    staging = build_context(
        request=request,
        profile=settings.staging_profile(),
        registry=registry,
        response=response,
        advisories=advisories,
    )
    if not staging.environment.is_production:
        return staging

    partner = resolve(thread, request, partners, provisioning, developer_keys)
    # Answered here rather than in the rule: it needs the provisioning ledger,
    # and every Developer Key the thread carried rather than the one fusion kept.
    foreign_owners = foreign_key_owners(request, partner, provisioning)
    return build_context(
        request=request,
        profile=settings.production_profile(partner.credentials),
        registry=registry,
        response=response,
        advisories=advisories,
        partner=partner,
        now=message_time(thread),
        # The UAT constants, carried alongside the partner's production ones so
        # `AUTH.SANDBOX_CREDENTIAL` can tell "wrong key" from "the sandbox key".
        # Cheap: `staging` above already built this profile.
        staging_reference=settings.staging_profile(),
        foreign_credential_owners=foreign_owners,
    )


def message_time(thread: Thread) -> datetime | None:
    """When the partner last wrote, as the anchor for timestamp freshness.

    **Not the wall clock, and this is the whole point.** A ticket reaches us
    hours or days after the request it describes. Measuring the partner's
    ``secret-key-timestamp`` against *our* current time would report every
    production ticket as stale -- a finding that is wrong on every ticket, and
    therefore one a reviewer learns to ignore within a week.

    ``None`` when no message carries a parseable timestamp, which leaves
    ``context.now`` at its default and makes the freshness rule report nothing.
    An absent anchor is not evidence of a stale value.
    """
    for message in reversed(thread.messages):
        if message.outbound or not message.timestamp:
            continue
        parsed = _parse_timestamp(message.timestamp)
        if parsed is not None:
            return parsed
    return None


def _parse_timestamp(raw: str) -> datetime | None:
    """Parse an ISO-8601 or RFC-2822 date, or give up quietly.

    Both shapes occur: the Gmail provider hands over an ISO string, and a
    filesystem fixture may carry the raw ``Date:`` header. A date we cannot read
    is not an error -- it only means freshness goes unchecked.
    """
    text = raw.strip()
    if not text:
        return None
    try:
        # `fromisoformat` handles a trailing "Z" natively on 3.11+.
        parsed = datetime.fromisoformat(text)
    except ValueError:
        try:
            parsed = parsedate_to_datetime(text)
        except (TypeError, ValueError):
            return None
    if parsed.tzinfo is None:
        # A naive timestamp is read as UTC rather than as local time: the
        # comparison must not depend on where this process happens to run.
        return parsed.replace(tzinfo=UTC)
    return parsed
