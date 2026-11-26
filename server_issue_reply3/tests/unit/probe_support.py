"""Shared pieces for the API-testing suites. Not a test module.

Everything is offline. `FakeTransport` stands in for the network and records
every request it was handed, so "zero calls" is asserted by counting, not
inferred from an outcome.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

from app.apidocs.registry import EndpointRegistry
from app.config.environments import ProductionFoundation, StagingFoundation
from app.config.masking import Secret
from app.diagnosis.context import build_context
from app.domain.enums import EvidenceSource
from app.domain.models import Evidence, EvidenceIndex, EvidenceRef, NormalizedRequest
from app.execution.policy import load
from app.execution.request import ProbeRequest
from app.execution.transport import ProbeTransport, RawResult
from app.partners.models import (
    PartnerCredentials,
    PartnerIdentity,
    PartnerResolution,
    ResolutionOutcome,
)

REGISTRY = EndpointRegistry.load("knowledge/eps_bundle.json")

IFSC = "GET /tools/reference/banks/ifsc/{ifsc}"
PAN_ADVANCED = "POST /tools/kyc/pan-advanced"
SENDER = "GET /customer/payment/dmt-fino/sender/{customer_id}"

#: Invented values. Distinctive, so a leak is found by a plain substring search.
STAGING_CREDS = {
    "user_code": "20810200",
    "initiator_id": "9999999999",
    "developer_key": "stgDEVkeySENTINEL00000000000000a",
    "secret_key": "STGsecretKEYsentinel0000000000000000000000=",
    "secret_key_timestamp": "1700000000000",
    "auth_key": "stg-auth-SENTINEL-0000-000000000000",
}
PROD_ACCESS_KEY = "prod-ACCESS-key-SENTINEL-1234"
PROD_DEVELOPER_KEY = "prodDEVkeySENTINEL0000000000000b"
PROD_INITIATOR = "9876543210"

SUCCESS = {
    "status": 0,
    "response_type_id": 414,
    "response_status_id": -1,
    "message": "Success",
    "data": {"bank": "STATE BANK OF INDIA", "branch": "MUMBAI MAIN", "ifsc": "SBIN0000001"},
}


def staging_profile(**overrides) -> StagingFoundation:
    return StagingFoundation(
        host="staging.eko.in",
        port=25004,
        version_prefix="/ekoapi/v3",
        credentials={k: Secret(v) for k, v in {**STAGING_CREDS, **overrides}.items()},
    )


def production_profile(*, developer_key: str = PROD_DEVELOPER_KEY) -> ProductionFoundation:
    return ProductionFoundation(
        host="api.eko.in",
        port=25002,
        version_prefix="/ekoicici/v3",
        initiator_id=PROD_INITIATOR,
        access_key=Secret(PROD_ACCESS_KEY),
        developer_key=Secret(developer_key),
    )


def partner() -> PartnerResolution:
    return PartnerResolution(
        outcome=ResolutionOutcome.PARTNER_IDENTIFIED,
        identity=PartnerIdentity(csp_code="12345678", display_name="Test Partner"),
        credentials=PartnerCredentials(initiator_id=PROD_INITIATOR),
    )


def write_policy(tmp_path: Path, *reviewed: str, environments=("staging",), **extra) -> Path:
    """The real policy with the named entries reviewed and opened as asked."""
    data = json.loads(Path("config/execution_policy.json").read_text(encoding="utf-8"))
    for key in reviewed:
        data["entries"][key].update(
            {"reviewed": True, "environments": list(environments), **extra}
        )
    target = tmp_path / "execution_policy.json"
    target.write_text(json.dumps(data), encoding="utf-8")
    return target


def policy(tmp_path: Path, *reviewed: str, **kwargs):
    return load(write_policy(tmp_path, *reviewed, **kwargs))


def ifsc_request(
    *,
    host: str = "staging.eko.in:25004",
    prefix: str = "/ekoapi/v3",
    ifsc: str = "SBIN0000001",
    ocr: bool = False,
    creds: dict | None = None,
) -> NormalizedRequest:
    creds = STAGING_CREDS if creds is None else creds
    url = f"https://{host}{prefix}/tools/reference/banks/ifsc/{ifsc}?initiator_id=9999999999"
    source = EvidenceSource.ATTACHMENT_OCR if ocr else EvidenceSource.EMAIL_BODY
    ref = EvidenceRef(source=source, message_id="m1")
    evidence = EvidenceIndex.of(
        {"url": Evidence("url", url, ref, ocr_only=ocr)}
        | {
            name: Evidence(name, value, ref)
            for name, value in creds.items()
            if name in ("developer_key", "secret_key", "secret_key_timestamp")
        }
    )
    return NormalizedRequest.build(
        url=url,
        method="GET",
        headers={
            "developer_key": creds.get("developer_key", ""),
            "secret-key": creds.get("secret_key", ""),
            "secret-key-timestamp": creds.get("secret_key_timestamp", ""),
        },
        evidence=evidence,
    )


def context_for(request: NormalizedRequest, profile=None, **kwargs):
    return build_context(
        request=request, profile=profile or staging_profile(), registry=REGISTRY, **kwargs
    )


@dataclass
class FakeTransport(ProbeTransport):
    """Answers every call with ``result`` and remembers what it was asked."""

    result: RawResult = field(
        default_factory=lambda: RawResult(status=200, body=json.dumps(SUCCESS).encode())
    )
    calls: list[ProbeRequest] = field(default_factory=list)

    def send(self, request: ProbeRequest, *, retry_safe: bool) -> RawResult:
        self.calls.append(request)
        return self.result


def responding(payload: dict, status: int = 200) -> FakeTransport:
    return FakeTransport(RawResult(status=status, body=json.dumps(payload).encode()))
