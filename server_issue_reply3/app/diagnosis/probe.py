"""What our own call to the API means -- the business half of a probe.

`app/execution/outcome.py` says what came back on the wire. This says what it
*means*, and it lives here, beside the response rules, so business meaning has
one owner: the same endpoint table that reads a response the partner pasted
reads the one we got.

**HTTP 200 is never success on its own.** Success is ``status == 0`` **and**
the endpoint's documented success `response_type_id`, and not a documented
state carried inside a success envelope. ``response_status_id`` is never read
as the outcome: the IFSC lookup returns ``-1`` on success.

**No expected value is invented.** An envelope whose code neither this
endpoint nor the global table documents is `UNDOCUMENTED`, and nothing is said
about it to the partner. A call that failed on the wire, or failed on *our*
side -- a 401/403 on our own credentials, a degraded upstream, a timeout -- is
`INCONCLUSIVE`: it is never evidence against the partner.
"""

from __future__ import annotations

from dataclasses import replace

from app.diagnosis.context import DiagnosisContext
from app.diagnosis.models import ProbeFinding
from app.diagnosis.rules.response import _documented
from app.domain.enums import ProbeVerdict, TransportClass

#: `ProbeEvidence.decision` values that mean a call was attempted rather than
#: refused by the gate. Spelled here, not imported, because diagnosis may not
#: import `app.execution`.
_ATTEMPTED = frozenset({"EXECUTED", "REUSED"})


def _as_int(value: object) -> int | None:
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return None


def assess(context: DiagnosisContext) -> ProbeFinding | None:
    probe = context.probe
    if probe is None:
        return None
    base = ProbeFinding(
        verdict=ProbeVerdict.NOT_EXECUTED,
        environment=probe.environment,
        executed=probe.executed,
        decision=probe.decision,
        billing=probe.billing,
        slug=probe.slug,
        http_status=probe.http_status,
        transport_class=probe.transport_class,
    )
    if probe.decision not in _ATTEMPTED:
        return base
    if not probe.executed or probe.transport_class != str(TransportClass.RESPONDED):
        return replace(base, verdict=ProbeVerdict.INCONCLUSIVE)

    endpoint = context.endpoint
    status = _as_int(probe.body_field("status"))
    type_id = _as_int(probe.body_field("response_type_id"))
    shown = {"curl": probe.curl, "response": probe.shown_response,
             "executed_at": probe.executed_at}

    if (
        status == 0
        and endpoint is not None
        and endpoint.success_response_type_id is not None
        and type_id == endpoint.success_response_type_id
        and (probe.http_status or 0) < 400
    ):
        return replace(base, verdict=ProbeVerdict.SUCCESS, code=type_id, **shown)

    # The endpoint's own `response_type_id` first -- the most specific meaning
    # there is -- then the transaction `status`, through the same lookup the
    # response rules use.
    probed = replace(context, response=probe.as_response())
    for code in (type_id, status):
        if code is None or code < 0 or (code == 0 and code == status):
            continue
        documented = _documented(probed, code, scope="transaction")
        if documented is not None:
            meaning = documented.partner_note or documented.meaning
            return replace(
                base, verdict=ProbeVerdict.DOCUMENTED_FAILURE, code=code, meaning=meaning,
                **shown,
            )
    return replace(base, verdict=ProbeVerdict.UNDOCUMENTED, code=type_id or status)


def degradation(finding: ProbeFinding | None) -> tuple[str, ...]:
    """The operator note for a call that was made and could not be used."""
    if finding is None or finding.verdict not in (
        ProbeVerdict.INCONCLUSIVE, ProbeVerdict.UNDOCUMENTED
    ):
        return ()
    note = (
        f"our own {finding.environment} API call was {finding.verdict.lower()} "
        "and is not used as evidence"
    )
    return (note,)
