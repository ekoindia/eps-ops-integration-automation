"""Bearer-token authentication.

    Authorization: Bearer <token>

issued by ``POST /api/v1/auth/login`` and signed with ``JWT_SECRET``. This replaced a
shared ``X-API-Key`` on 2026-09-21; the key header is no longer read at all, so a caller
still sending one gets the same 401 as a caller sending nothing.

Four decisions worth keeping.

**Verification is offline.** A token carries its own subject and expiry and is checked
against the signing secret alone, so an authenticated request touches no database. That
is what lets the provisioning service accept a token this service minted without either
one being able to see the other's accounts.

**A rejected token never names why.** "Expired" and "bad signature" are different facts
to a developer and the same fact to an attacker, who learns from the difference which
half of a forgery attempt worked. The log line records the distinction; the response
does not.

**An empty ``JWT_SECRET`` disables authentication rather than locking everyone out.**
That is correct for a loopback bind behind nginx, which is how the rack runs. What is *not* allowed is the pair "reachable from the
network" plus "no secret", and ``ApiConfig.require_auth()`` refuses that at startup
rather than here -- a refusal per request would be a service that boots happily and 401s
everything, which reads as a broken deployment rather than as a deliberate one.

**``/health`` is exempt**, and so is the login route, which cannot require the thing it
issues. ``/health`` is a liveness probe: the rack's deploy check calls it, monitoring
will call it, and a probe that needs a credential is a probe that reports the
credential's health rather than the service's. It exposes counts and gate states, never
a row.
"""

from __future__ import annotations

import logging

from fastapi import Request, status

from app.api.problems import ApiError
from app.auth import TokenError, decode_token
from app.config.masking import Secret

logger = logging.getLogger(__name__)

_BEARER = "bearer "


def presented(request: Request) -> str | None:
    """The token the caller offered."""
    authorization = request.headers.get("Authorization", "")
    if authorization.lower().startswith(_BEARER):
        return authorization[len(_BEARER) :].strip() or None
    return None


def _refuse(request: Request, reason: str, *, offered: bool) -> ApiError:
    # Records that a request was refused and where from; never the token itself. A rejected
    # token is still a token somebody held, and quoting it in a log file re-publishes it.
    logger.warning(
        "rejected an unauthenticated API request",
        extra={
            "event": "api_auth_rejected",
            "path": request.url.path,
            "client": request.client.host if request.client else None,
            "presented_a_token": offered,
            "reason": reason,
        },
    )
    return ApiError(
        status.HTTP_401_UNAUTHORIZED,
        "unauthorized",
        "this route needs a signed-in session. Send the token from POST /api/v1/auth/login "
        "as `Authorization: Bearer <token>`.",
    )


def check(request: Request, secret: Secret) -> str | None:
    """The signed-in address, or ``None`` when authentication is switched off.

    An empty secret means off. Anything else raises unless the caller presented a token
    signed with it that has not yet expired -- minted here or by the provisioning
    service, which is the point of the two sharing one ``JWT_SECRET``.
    """
    if secret.is_empty:
        return None

    token = presented(request)
    if token is None:
        raise _refuse(request, "no bearer token", offered=False)
    try:
        claims = decode_token(token, secret.reveal())
    except TokenError as exc:
        raise _refuse(request, str(exc), offered=True) from exc

    subject = claims.get("sub")
    if not isinstance(subject, str) or not subject:
        raise _refuse(request, "token carries no subject", offered=True)
    return subject
