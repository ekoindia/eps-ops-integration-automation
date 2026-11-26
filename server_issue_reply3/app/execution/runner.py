"""One probe for one thread: decide, build, claim, call, classify, record.

**The only caller of `ProbeTransport.send` in the system**, and it calls it in
exactly one place, dominated by ``decision.allowed``. `test_execution_boundary`
reads this file's AST to hold both.

Returns ``None`` when API testing is switched off, and only then. That is what
keeps a disarmed deployment byte-identical to one without this package: no
evidence object, no fingerprint change, no new sentence in any reply.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime

from app.diagnosis.context import DiagnosisContext
from app.domain.enums import TransportClass
from app.domain.models import ProbeEvidence
from app.execution.gate import ProbeBlock, ProbeFacts, decide
from app.execution.outcome import classify, reduce, shown
from app.execution.policy import ExecutionPolicy
from app.execution.request import (
    ProbeInputs,
    build_probe_request,
    credentials_available,
    gather_inputs,
    request_fingerprint,
)
from app.execution.transport import ProbeTransport
from app.storage.state import StateStore

EXECUTED = "EXECUTED"
REUSED = "REUSED"


@dataclass
class ProbeBudget:
    """Live calls per run. A reused result costs nothing."""

    limit: int = 10
    used: int = field(default=0)

    @property
    def remaining(self) -> int:
        return max(self.limit - self.used, 0)

    def take(self) -> None:
        self.used += 1

    def reset(self) -> None:
        self.used = 0


def _epoch_ms() -> int:
    return int(time.time() * 1000)


def _utc_now() -> str:
    return datetime.now(UTC).isoformat()


def run_probe(
    context: DiagnosisContext,
    *,
    thread_id: str,
    policy: ExecutionPolicy,
    transport: ProbeTransport | None,
    store: StateStore | None,
    armed: bool,
    production_armed: bool,
    budget: ProbeBudget,
    allow_our_end: bool = False,
    clock_ms: Callable[[], int] = _epoch_ms,
    now: Callable[[], str] = _utc_now,
) -> ProbeEvidence | None:
    spec = context.endpoint
    entry = policy.entry_for(spec.method, spec.path) if spec is not None else None
    inputs = (
        gather_inputs(spec, context.endpoint_path, context.request, context.profile)
        if spec is not None
        else ProbeInputs()
    )
    # Looked up first, so a result we already hold never waits on this run's
    # budget: a reuse costs nothing, and refusing one printed "we have not run
    # this" about a request we had run.
    fingerprint = (
        request_fingerprint(spec, context.profile.name, inputs) if spec is not None else ""
    )
    prior = store.probe_record(thread_id, fingerprint) if store and spec else None
    advisory = context.advisory()
    decision = decide(
        ProbeFacts(
            armed=armed and transport is not None,
            production_armed=production_armed,
            has_state_store=store is not None,
            distinct_calls=context.request.distinct_calls,
            endpoint_known=spec is not None,
            endpoint_from_prose=context.endpoint_from_text,
            method_matches=bool(
                spec is not None
                and context.request.method
                and context.request.method.upper() == spec.method.upper()
            ),
            our_end_advisory=bool(advisory and advisory.our_end and not allow_our_end),
            entry=entry,
            detected=context.environment.detected,
            from_statement=context.environment.from_statement,
            profile_name=context.profile.name,
            partner_identified=context.partner.identified,
            foreign_credential=bool(context.foreign_credential_owners),
            credentials_available=credentials_available(context.profile),
            missing_inputs=inputs.missing,
            ocr_inputs=inputs.untrusted,
            budget_remaining=budget.remaining if prior is None else max(budget.remaining, 1),
        )
    )
    if decision.block is ProbeBlock.NOT_ARMED:
        return None

    base = ProbeEvidence(
        slug=spec.slug if spec else "",
        method=spec.method if spec else (context.request.method or ""),
        path_template=spec.path if spec else (context.endpoint_path or ""),
        environment=context.profile.name,
        billing=str(entry.billing) if entry else "UNKNOWN",
        side_effect=str(entry.side_effect) if entry else "UNKNOWN",
        decision=str(decision.block) if decision.block else EXECUTED,
        policy_version=policy.version,
        detail=decision.reason,
    )
    if not decision.allowed or spec is None or entry is None or store is None:
        return base

    production = context.profile.name == "production"
    request = build_probe_request(
        spec,
        context.profile,
        inputs,
        share_secrets=context.may_share_secrets(),
        clock_ms=clock_ms,
    )
    base = replace(base, request_fingerprint=request.fingerprint, curl=request.curl())
    if prior is not None:
        return _reused(base, prior)

    claimed = store.claim_probe(
        thread_id,
        fingerprint=request.fingerprint,
        policy_version=policy.version,
        endpoint_slug=spec.slug,
        method=spec.method,
        environment=context.profile.name,
        knowledge_version=context.docs_version,
    )
    if not claimed:
        return _reused(base, store.probe_record(thread_id, request.fingerprint))

    budget.take()
    if not decision.allowed or transport is None:  # unreachable; the guard the AST test reads
        return base
    try:
        raw = transport.send(request, retry_safe=entry.retry_safe)
    except BaseException:
        # Never leave a claim open: an open claim is reused as INCONCLUSIVE
        # forever. Released when a retry is safe, closed as a failure when not.
        if entry.retry_safe:
            store.release_probe(thread_id, fingerprint=request.fingerprint)
        else:
            store.complete_probe(
                thread_id, fingerprint=request.fingerprint,
                transport_class=str(TransportClass.NETWORK_ERROR), http_status=None,
                response_envelope="{}", attempts=1,
            )
        raise
    transport_class, payload = classify(raw)
    envelope = reduce(payload, production=production, show_data=entry.show_data)
    if transport_class is TransportClass.RESPONDED or not entry.retry_safe:
        store.complete_probe(
            thread_id,
            fingerprint=request.fingerprint,
            transport_class=str(transport_class),
            http_status=raw.status,
            response_envelope=json.dumps(envelope, sort_keys=True, ensure_ascii=False),
            attempts=raw.attempts,
        )
    else:
        # Nothing usable came back -- a TLS or DNS failure, a timeout, a 5xx, a
        # degraded upstream. Keeping it would pin this thread to "inconclusive"
        # long after the fault cleared, so the claim is dropped and a later run
        # may try again (one call per thread per run, inside the run budget).
        store.release_probe(thread_id, fingerprint=request.fingerprint)
    return replace(
        base,
        executed=True,
        http_status=raw.status,
        body=tuple(sorted(envelope.items())),
        transport_class=str(transport_class),
        executed_at=now(),
        shown_response=shown(envelope),
        detail=raw.detail or f"HTTP {raw.status}",
    )


def _reused(base: ProbeEvidence, record) -> ProbeEvidence:
    """The stored result of an earlier call for this exact request."""
    if record is None or not record.completed:
        # Claimed and never completed: a run died mid-call. We do not know
        # whether the request landed, so we neither call again nor claim it did.
        return replace(
            base,
            decision=REUSED,
            transport_class=str(TransportClass.INCONCLUSIVE),
            detail="an earlier run claimed this call and never recorded a result",
        )
    try:
        envelope = json.loads(record.response_envelope or "{}")
    except json.JSONDecodeError:
        envelope = {}
    return replace(
        base,
        decision=REUSED,
        executed=True,
        http_status=record.http_status,
        body=tuple(sorted(envelope.items())),
        transport_class=record.transport_class,
        executed_at=record.completed_at,
        shown_response=shown(envelope),
        detail="reused the result of an earlier call for this exact request",
    )
