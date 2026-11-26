"""``/auth/login`` and ``/auth/me`` -- the only way in since 2026-09-21.

**Login is the one route that cannot require a token**, so it is mounted outside the
authenticated router rather than exempted from inside it. An exemption is a line
somebody can delete; a separate mount is a shape.

**A failed login says "email or password is wrong" and never which.** Distinguishing
them turns this route into a directory of who has an account here, and the operator
typing the password learns nothing useful from the difference either.

**The token is returned in the body, not set as a cookie.** The dashboard attaches it
as a header it chooses, which is why CORS here runs with ``allow_credentials=False`` --
nothing the browser sends automatically can be replayed by another origin, so this API
has no CSRF surface to defend.
"""

from __future__ import annotations

import logging
import math

from fastapi import APIRouter, Request, status

from app.api.deps import State
from app.api.login_limit import LoginBusy, LoginLimiter
from app.api.problems import ApiError, unavailable
from app.api.schemas import LoginIn, TokenOut, UserOut
from app.auth import encode_token
from app.users import User

logger = logging.getLogger(__name__)

#: Mounted WITHOUT the auth dependency -- see the module docstring.
login_router = APIRouter(prefix="/auth", tags=["auth"])
#: Mounted behind it, like every other route.
router = APIRouter(prefix="/auth", tags=["auth"])


def _user_out(user: User) -> UserOut:
    """Field by field, never ``model_dump``: the store's row is the thing that knows a
    password hash, and a model built from one by inheritance would publish it the day
    somebody adds a column."""
    return UserOut(
        email=user.email,
        created_at=user.created_at,
        last_login_at=user.last_login_at,
    )


@login_router.post("/login", response_model=TokenOut, summary="Exchange a password for a token")
def login(payload: LoginIn, request: Request, state: State) -> TokenOut:
    secret = state.settings.api.jwt_secret
    if secret.is_empty:
        # Not a 401: the caller did nothing wrong, and answering "wrong password" to a box
        # that has no passwords would send somebody hunting for an account that cannot exist.
        raise unavailable(
            "authentication is switched off on this box (JWT_SECRET is empty), so there is "
            "nothing to sign in to. Every route is already open."
        )

    # M12: refused BEFORE any hashing -- the hashing is the cost being bounded.
    limiter: LoginLimiter = request.app.state.login_limiter
    wait = limiter.retry_after(payload.email)
    if wait is not None:
        _log_refused(request, "too many failed attempts for this account")
        raise ApiError(
            status.HTTP_429_TOO_MANY_REQUESTS,
            "rate_limited",
            "too many failed sign-ins for this account. Try again in "
            f"{max(1, math.ceil(wait / 60))} minute(s).",
        )
    try:
        with limiter.slot():
            user = state.users().authenticate(payload.email, payload.password)
    except LoginBusy:
        _log_refused(request, "every password-check slot was busy")
        raise ApiError(
            status.HTTP_429_TOO_MANY_REQUESTS,
            "rate_limited",
            "sign-in is busy. Try again in a moment.",
        ) from None
    if user is None:
        limiter.failed(payload.email)
        # A failed sign-in logged nothing, unlike a refused token -- so a guessing run left no
        # trace. Never the password; the address, because it is the account being attacked.
        _log_refused(request, "wrong email or password", email=payload.email)
        raise ApiError(
            status.HTTP_401_UNAUTHORIZED,
            "unauthorized",
            "email or password is wrong.",
        )
    limiter.succeeded(payload.email)

    ttl_seconds = state.settings.api.jwt_ttl_minutes * 60
    token = encode_token({"sub": user.email}, secret.reveal(), ttl_seconds=ttl_seconds)
    return TokenOut(access_token=token, expires_in=ttl_seconds, user=_user_out(user))


@router.get("/me", response_model=UserOut, summary="Who this token belongs to")
def me(request: Request, state: State) -> UserOut:
    """The signed-in account. Mounted behind ``Authorised``, so reaching here means a valid token.

    Reads the address off ``request.state``, which ``authorised`` put there -- the token is
    the proof, and this route exists to turn it back into something a UI can display.
    """
    email = getattr(request.state, "user_email", None)
    if email is None:
        # Authentication is off; there is no account to describe and saying so beats inventing one.
        raise unavailable("authentication is switched off on this box, so no account is signed in.")
    user = state.users().by_email(email)
    if user is None:
        # The token is validly signed but names an account that has since been deleted.
        raise ApiError(
            status.HTTP_401_UNAUTHORIZED, "unauthorized", "this account no longer exists."
        )
    return _user_out(user)


def _log_refused(request: Request, reason: str, *, email: str | None = None) -> None:
    logger.warning(
        "refused a sign-in",
        extra={
            "event": "api_login_refused",
            "client": request.client.host if request.client else None,
            "reason": reason,
            "email": email,
        },
    )
