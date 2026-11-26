"""Shared fixtures.

Tests use invented credential constants, never the real ones: the deterministic
core must be fully testable without any secret present.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from app.apidocs.registry import EndpointRegistry
from app.config.environments import ProductionFoundation, StagingFoundation
from app.config.masking import Secret
from app.diagnosis.context import DiagnosisContext, build_context
from app.domain.enums import EvidenceSource
from app.domain.models import (
    Evidence,
    EvidenceIndex,
    EvidenceRef,
    NormalizedRequest,
    NormalizedResponse,
)
from app.partners.fingerprints import fingerprint
from app.partners.models import (
    PartnerCredentials,
    PartnerIdentity,
    PartnerResolution,
    ResolutionOutcome,
)

FIXTURE_CREDENTIALS = {
    # The staging user code is a published, non-secret constant.
    "user_code": "20810200",
    "initiator_id": "9999999999",
    "developer_key": "fakedevkey000000000000000000000f",
    "secret_key": "FAKEsecretKEYvalue000000000000000000000000=",
    "secret_key_timestamp": "1700000000000",
    "auth_key": "00000000-0000-4000-8000-000000000000",
}

GOOD_URL = "https://staging.eko.in:25004/ekoapi/v3/tools/kyc/pan-advanced"


@pytest.fixture(scope="session")
def registry() -> EndpointRegistry:
    path = Path(__file__).parent / "fixtures" / "endpoints_fixture.json"
    return EndpointRegistry.from_bundle(json.loads(path.read_text(encoding="utf-8")))


@pytest.fixture
def profile() -> StagingFoundation:
    return StagingFoundation(
        host="staging.eko.in",
        port=25004,
        version_prefix="/ekoapi/v3",
        credentials={k: Secret(v) for k, v in FIXTURE_CREDENTIALS.items()},
        allow_secret_sharing=True,
    )


@pytest.fixture
def strict_profile() -> StagingFoundation:
    """Same, but with secret sharing switched off."""
    return StagingFoundation(
        host="staging.eko.in",
        port=25004,
        version_prefix="/ekoapi/v3",
        credentials={k: Secret(v) for k, v in FIXTURE_CREDENTIALS.items()},
        allow_secret_sharing=False,
    )


def good_headers(**overrides: str) -> dict[str, str]:
    headers = {
        "developer_key": FIXTURE_CREDENTIALS["developer_key"],
        "secret-key": FIXTURE_CREDENTIALS["secret_key"],
        "secret-key-timestamp": FIXTURE_CREDENTIALS["secret_key_timestamp"],
        "auth-key": FIXTURE_CREDENTIALS["auth_key"],
        "content-type": "application/json",
    }
    headers.update(overrides)
    return headers


def foreign_credentials() -> tuple[dict[str, str], dict[str, str]]:
    """Headers and body matching **no** staging constant.

    A real production partner's own values. Needed wherever a test's premise is
    "the environment could not be established": the environment ladder settles
    it from a fixed staging credential alone, so `good_headers()` -- which
    carries all six -- makes the environment *confirmed* and there is then
    nothing unconfirmed to withhold.

    The timestamp deliberately avoids `1799999999999`: it contains the fixture
    initiator id `9999999999` as a substring, and the credential-leak checks
    scan for substrings, so a coincidence read as a leak.
    """
    headers = good_headers(
        developer_key="prod-developer-key-not-ours",
        **{
            "secret-key": "prod-secret-not-ours",
            "secret-key-timestamp": "1712345678901",
            "auth-key": "11111111-1111-4111-8111-111111111111",
        },
    )
    body = good_body(user_code="99887766", initiator_id="8888888888")
    return headers, body


def good_body(**overrides: Any) -> dict[str, Any]:
    body = {
        "initiator_id": FIXTURE_CREDENTIALS["initiator_id"],
        "user_code": FIXTURE_CREDENTIALS["user_code"],
        "pan": "ABCDE1234F",
        "name": "Rajesh Kumar",
    }
    body.update(overrides)
    return body


def evidence_for(fields: dict[str, str], *, ambiguous: set[str] | None = None) -> EvidenceIndex:
    ambiguous = ambiguous or set()
    ref = EvidenceRef(
        source=EvidenceSource.EMAIL_BODY, message_id="msg-1", excerpt="test fixture"
    )
    return EvidenceIndex.of(
        {
            name: Evidence(field_name=name, value=value, ref=ref, ambiguous=name in ambiguous)
            for name, value in fields.items()
        }
    )


def make_request(
    *,
    url: str | None = GOOD_URL,
    method: str | None = "POST",
    headers: dict[str, str] | None = None,
    body: dict[str, Any] | None = None,
    raw_body: str | None = None,
    ambiguous: set[str] | None = None,
    stated_environment: str | None = None,
) -> NormalizedRequest:
    """Build a coherent request.

    ``raw_body`` defaults to a serialisation of ``body`` rather than to a fixed
    string: a fixture whose raw body disagrees with its parsed fields cannot
    arise from real extraction, and one that did hid a genuine assertion.
    """
    headers = good_headers() if headers is None else headers
    body = good_body() if body is None else body
    if raw_body is None:
        raw_body = json.dumps(body) if body else None
    tracked = {"url": url or "", "method": method or ""}
    tracked.update({k: str(v) for k, v in body.items()})
    return NormalizedRequest.build(
        url=url,
        method=method,
        headers=headers,
        body=body,
        raw_body=raw_body,
        evidence=evidence_for(tracked, ambiguous=ambiguous),
        stated_environment=stated_environment,
        stated_environment_excerpt=(
            f"we are integrating on {stated_environment}" if stated_environment else ""
        ),
    )


def make_context(
    registry: EndpointRegistry,
    profile: StagingFoundation,
    request: NormalizedRequest | None = None,
    response: NormalizedResponse | None = None,
) -> DiagnosisContext:
    return build_context(
        request=request if request is not None else make_request(),
        profile=profile,
        registry=registry,
        response=response,
    )


# ---------------------------------------------------------------- production
# Production credentials are per-partner, so a fixture must invent a partner as
# well as their values. Every one of these is made up; none is a real key.
PROD_CSP = "24450001"
PROD_INITIATOR = "9876543210"
PROD_ACCESS_KEY = "691ac2b1-39ff-b3c0-5166-8f52232f1b8a"
PROD_DEVELOPER_KEY = "aaaabbbbccccddddeeeeffff00001111"
#: A fixed millisecond epoch, so a golden case never depends on when it runs.
PROD_TIMESTAMP = "1756700000000"
PROD_URL = "https://api.eko.in:25002/ekoicici/v3/tools/kyc/pan-advanced"


def prod_secret_key(timestamp: str = PROD_TIMESTAMP) -> str:
    """The signature a correct client would send, computed the documented way."""
    from app.signing.eps import compute_secret_key

    return compute_secret_key(PROD_ACCESS_KEY, timestamp)


#: The message time a production case is judged against -- the same instant as
#: PROD_TIMESTAMP, so a correct request is never reported as stale, and so the
#: result does not change with the calendar.
PROD_NOW = datetime.fromtimestamp(int(PROD_TIMESTAMP) / 1000, tz=UTC)


@pytest.fixture
def prod_credentials() -> PartnerCredentials:
    return PartnerCredentials(
        initiator_id=PROD_INITIATOR,
        access_key=Secret(PROD_ACCESS_KEY),
        developer_key_fingerprint=fingerprint(PROD_DEVELOPER_KEY),
    )


@pytest.fixture
def prod_partner(prod_credentials) -> PartnerResolution:
    return PartnerResolution(
        ResolutionOutcome.PARTNER_IDENTIFIED,
        identity=PartnerIdentity(PROD_CSP, "EXAMPLE SERVICES", "123456"),
        credentials=prod_credentials,
        signal="CSP code stated in the thread",
    )


@pytest.fixture
def prod_profile(prod_credentials) -> ProductionFoundation:
    return make_prod_profile(prod_credentials)


def make_prod_profile(credentials: PartnerCredentials | None = None) -> ProductionFoundation:
    held = credentials or PartnerCredentials()
    return ProductionFoundation(
        host="api.eko.in",
        port=25002,
        version_prefix="/ekoicici/v3",
        initiator_id=held.initiator_id,
        access_key=held.access_key,
        developer_key=held.developer_key,
        developer_key_fingerprint=held.developer_key_fingerprint,
        developer_key_edges=held.developer_key_edges,
    )


def prod_headers(**overrides: str) -> dict[str, str]:
    headers = {
        "developer_key": PROD_DEVELOPER_KEY,
        "secret-key": prod_secret_key(),
        "secret-key-timestamp": PROD_TIMESTAMP,
        "content-type": "application/json",
    }
    headers.update(overrides)
    return headers


def prod_body(**overrides: Any) -> dict[str, Any]:
    body = {
        "initiator_id": PROD_INITIATOR,
        "user_code": "37659001",
        "pan": "ABCDE1234F",
        "name": "Rajesh Kumar",
    }
    body.update(overrides)
    return body


def make_prod_request(
    *,
    url: str | None = PROD_URL,
    method: str | None = "POST",
    headers: dict[str, str] | None = None,
    body: dict[str, Any] | None = None,
    raw_body: str | None = None,
) -> NormalizedRequest:
    return make_request(
        url=url,
        method=method,
        headers=prod_headers() if headers is None else headers,
        body=prod_body() if body is None else body,
        raw_body=raw_body,
    )


def make_prod_context(
    registry: EndpointRegistry,
    profile: ProductionFoundation,
    partner: PartnerResolution,
    request: NormalizedRequest | None = None,
    response: NormalizedResponse | None = None,
    now: datetime | None = PROD_NOW,
    foreign_credential_owners: tuple[str, ...] = (),
) -> DiagnosisContext:
    return build_context(
        request=request if request is not None else make_prod_request(),
        profile=profile,
        registry=registry,
        response=response,
        partner=partner,
        now=now,
        foreign_credential_owners=foreign_credential_owners,
    )
