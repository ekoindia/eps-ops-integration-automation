"""Signs in a thread that the problem or the fix is on our side.

Standing owner rule: never reply when the problem or the fix is ours. Until
2026-09-24 only a hand-edited advisory in `config/service_advisories.json`
could say so, which meant the rule reached exactly the outages somebody had
written down in time. Every other one was diagnosed as a partner fault and
answered -- and on the live mailbox that was most of the wrong replies:

* an operator-parameters call answering HTTP 500 for one category, told to
  send its secret keys and switch API version;
* Vehicle RC, e-Challan, Driving Licence and PAN Fetch answering an empty 204
  on production, told their placeholders were malformed;
* `1320 Service not activated for the user`, told to add a port;
* an expired certificate on `staging.eko.in:25004`, answered twice with the
  staging credentials and nothing about the certificate;
* the UAT sandbox answering `"Please provide the value of the field {2} {3}"`
  for every field, told each field was the one to change.

None of those is a request the partner can correct. This module reads only
what the thread and the parsed response already hold, deterministically, and
names the first signal it finds. It changes no verdict: the diagnosis is still
taken and recorded, and only the unattended reply is withheld.

Pure: no clock, no database, no mailbox, no model.
"""

from __future__ import annotations

import re

from app.diagnosis.models import DiagnosisResult
from app.domain.enums import Confidence, IssueCode, ValidationStatus
from app.domain.models import NormalizedResponse

#: The platform's own response template left unrendered -- `{2} {3}` where a
#: field name belongs. A request cannot cause that; the service is broken.
_UNRENDERED_TEMPLATE = re.compile(r"\{\d+\}")

#: A response message saying a service is not switched on for the account.
#: Read from the *response* only, never from the partner's prose, where "is the
#: service activated?" is a question and not a fact.
_NOT_ACTIVATED = re.compile(r"\bnot\s+activated\b", re.IGNORECASE)

#: A response message saying something upstream is down ("HGPay/Biller server
#: is down!!!", "Service is down for below 20k").
_IS_DOWN = re.compile(r"\b(?:is|are)\s+down\b", re.IGNORECASE)

#: The API gateway's own refusal when no route is mapped for the call. The
#: partner cannot map one; a person has to enable the service or the path.
_NO_MAPPING = re.compile(r"no\s+mapping\s+rule\s+matched", re.IGNORECASE)

#: An expired TLS certificate, in any of the ways a client prints it.
_CERT_EXPIRED = re.compile(
    r"CERT_HAS_EXPIRED|SEC_E_CERT_EXPIRED|certificate\s+(?:has\s+)?expired"
    r"|expired\s+(?:ssl|tls)?\s*certificate|ssl\s+certificate\s+expired",
    re.IGNORECASE,
)

#: The signal for an expired certificate named only in the partner's words.
#: Public so the orchestrator can tell this claim from proof -- see
#: `unconfirmed_partner_claim`.
CERT_EXPIRED_CLAIM = "the partner reports an expired TLS certificate on our host"

#: Documented transaction codes that mean the account is not set up for the
#: service. Kept to the one seen live; widen it only from a real ticket.
_NOT_ACTIVATED_CODES = frozenset({1320})


#: The findings that prove a 401 was the partner's signing, not our gateway.
#: Both are computed from the partner's own paste with no tolerance: a
#: signature recomputed from their Authenticator Key and the timestamp they
#: sent, and a timestamp the server's own `Date` puts past two minutes.
_SIGNING_FAULTS = frozenset({IssueCode.SECRET_KEY_NOT_DERIVED, IssueCode.TIMESTAMP_EXPIRED})


def signing_fault_proven(result: DiagnosisResult) -> bool:
    """Whether the diagnosis *proves* a signing mistake the partner can fix.

    Proven means ``CONFIRMED`` and ``INVALID`` on a partner-facing finding --
    the bar `sendgate` already sets for a correction. A ``LIKELY`` staleness,
    a masked signature or an OCR abstention does not count: lifting the our-end
    rule on a suspicion is how a partner gets told to fix a request that was
    never broken.
    """
    return any(
        issue.issue_code in _SIGNING_FAULTS
        and issue.status is ValidationStatus.INVALID
        and issue.confidence is Confidence.CONFIRMED
        for issue in result.partner_facing().issues
    )


def signal(
    response: NormalizedResponse | None,
    inbound_text: str,
    *,
    production: bool,
    signing_fault_proven: bool = False,
) -> str:
    """The first sign the fault is ours, as a sentence for the log, or ``""``.

    ``signing_fault_proven`` lifts **only** the production-401 signal (owner,
    2026-10-08). A 401 is read as ours because a key problem does not produce
    one there -- but a signature that provably does not match, or a timestamp
    the server's own ``Date`` proves expired, is a cause the partner can fix,
    and Zenvora's 401 that day was exactly that. Every other signal still
    holds: a 5xx with a bad signature is still our outage.
    """
    if response is not None:
        status = response.http_status
        if status is not None and status >= 500:
            return f"the API answered HTTP {status}, a failure on our side"
        if production and status == 401 and not signing_fault_proven:
            # Probed by hand on 2026-09-24: the production gateway answers a
            # *missing* developer_key with 402 and an unknown one with 200 "No
            # key for Response". A 401 there is not the partner's header, and
            # three partners with issued keys reported one that same day.
            return (
                "the API answered HTTP 401 on production, which a missing or wrong "
                "developer_key does not produce there"
            )
        if production and status == 204:
            return (
                "the API answered an empty HTTP 204 on production, which no request can "
                "cause — the service is not returning data for this account"
            )
        for key in ("status", "response_type_id"):
            if _as_int(response.body_field(key)) in _NOT_ACTIVATED_CODES:
                return "the API reported the service is not activated for this account"
        message = " ".join(
            str(part)
            for part in (
                response.body_field("message"),
                response.error_message,
                _reason(response),
                _invalid_params(response),
                response.raw_body,
            )
            if part
        )
        if _UNRENDERED_TEMPLATE.search(message):
            return (
                "the API's own error message is an unrendered template ({n} placeholders), "
                "so the service itself is misbehaving"
            )
        if _NOT_ACTIVATED.search(message):
            return "the API reported the service is not activated for this account"
        if _IS_DOWN.search(message):
            return "the API reported an upstream service is down"
        if _NO_MAPPING.search(message):
            return "the API gateway has no route mapped for this call"

    if _CERT_EXPIRED.search(inbound_text):
        return CERT_EXPIRED_CLAIM
    if _NO_MAPPING.search(inbound_text):
        return "the API gateway has no route mapped for this call"
    return ""


def unconfirmed_partner_claim(ours: str, *, environment_confirmed: bool) -> bool:
    """Whether ``ours`` is only the partner's word, with nothing to check it by.

    Owner, 2026-10-14 (Web Horizon, thread `1a12f6ad995c466b`): *"certificate
    has expired"*, an API name, an initiator id -- and no URL, no host and no
    environment. Each of our hosts carries its own certificate, and they do not
    expire together: `staging.eko.in:25004`'s lapsed on 2026-08-11 and stays
    lapsed (UAT answers on 443), while production's was renewed on 2026-10-12,
    half an hour after that partner wrote. Refusing silently left the partner
    with a holding reply and staff with nothing to look up. Asking which
    environment, which address and when is the only move that lets anybody
    check it.

    Only the certificate claim qualifies. Every other signal is read from a
    response the partner pasted, which is evidence of the fault rather than a
    report of it; and a certificate claim on a thread whose environment *is*
    established stays ours, as before.
    """
    return ours == CERT_EXPIRED_CLAIM and not environment_confirmed


def _reason(response: NormalizedResponse) -> str:
    data = response.body_field("data")
    if isinstance(data, dict):
        return " ".join(str(data.get(key) or "") for key in ("reason", "description"))
    return ""


def _invalid_params(response: NormalizedResponse) -> str:
    """The API's per-field messages -- where `{2} {3}` turned up on the UAT sandbox."""
    params = response.body_field("invalid_params")
    if isinstance(params, dict):
        return " ".join(str(value) for value in params.values())
    return ""


def _as_int(value: object) -> int | None:
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return None
