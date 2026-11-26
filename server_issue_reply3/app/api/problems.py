"""One error shape for the whole API, and the redactor on the way out.

Every failure leaves here as ``{"detail": …, "code": …, "request_id": …}``.
``detail`` is prose and gets reworded; ``code`` is the stable string a
dashboard branches on.

**Every message goes through `redact` before it is serialised.** That is the
point of the module rather than a flourish: exception text in this codebase
routinely carries the value that caused the failure -- a MySQL error quotes the
connection string, a provider error quotes the account it authenticated as --
and an HTTP response is the one place that text leaves the process for
something that may log it again upstream.
"""

from __future__ import annotations

import logging
from typing import Any

from fastapi import FastAPI, HTTPException, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from app.config.masking import redact
from app.domain.errors import ConfigurationError, DocumentationError, ProviderError

logger = logging.getLogger(__name__)


class ApiError(HTTPException):
    """An ``HTTPException`` that also carries a machine-readable ``code``."""

    def __init__(self, status_code: int, code: str, detail: str) -> None:
        super().__init__(status_code=status_code, detail=detail)
        self.code = code


def not_found(detail: str) -> ApiError:
    return ApiError(status.HTTP_404_NOT_FOUND, "not_found", detail)


def bad_request(detail: str) -> ApiError:
    return ApiError(status.HTTP_400_BAD_REQUEST, "bad_request", detail)


def conflict(detail: str) -> ApiError:
    return ApiError(status.HTTP_409_CONFLICT, "conflict", detail)


def gate_closed(detail: str) -> ApiError:
    """A configuration gate refused. 403, and the body names the switch.

    Deliberately not a 401: nothing about the caller's identity would change
    the answer, so a dashboard must not respond by asking anyone to log in
    again.
    """
    return ApiError(status.HTTP_403_FORBIDDEN, "gate_closed", detail)


def unavailable(detail: str) -> ApiError:
    return ApiError(status.HTTP_503_SERVICE_UNAVAILABLE, "unavailable", detail)


def _body(request: Request, code: str, detail: str) -> dict[str, Any]:
    return {
        "detail": redact(detail),
        "code": code,
        "request_id": getattr(request.state, "request_id", None),
    }


def install(app: FastAPI) -> None:
    """Register the handlers. Called once by ``create_app``."""

    @app.exception_handler(HTTPException)
    async def _http(request: Request, exc: HTTPException) -> JSONResponse:
        code = getattr(exc, "code", None) or _CODES.get(exc.status_code, "error")
        return JSONResponse(
            status_code=exc.status_code,
            content=_body(request, code, str(exc.detail)),
            headers=exc.headers,
        )

    @app.exception_handler(RequestValidationError)
    async def _validation(request: Request, exc: RequestValidationError) -> JSONResponse:
        # `exc.errors()` echoes the submitted value back, and a submitted value
        # on this API can be an API key typed into the wrong field. Report the
        # location and the rule, never the input.
        problems = [
            {
                "loc": [str(part) for part in error.get("loc", ())],
                "msg": str(error.get("msg", "")),
                "type": str(error.get("type", "")),
            }
            for error in exc.errors()
        ]
        content = _body(request, "validation_error", "the request did not validate")
        content["problems"] = problems
        return JSONResponse(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, content=content)

    @app.exception_handler(ConfigurationError)
    async def _configuration(request: Request, exc: ConfigurationError) -> JSONResponse:
        # 503, not 500: the service is correctly refusing, and the fix is an
        # operator editing `.env` rather than a bug report. The message names
        # the exact variable, which is `settings.py`'s whole contract.
        return JSONResponse(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            content=_body(request, "not_configured", str(exc)),
        )

    @app.exception_handler(DocumentationError)
    async def _documentation(request: Request, exc: DocumentationError) -> JSONResponse:
        return JSONResponse(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            content=_body(request, "documentation_unavailable", str(exc)),
        )

    @app.exception_handler(ProviderError)
    async def _provider(request: Request, exc: ProviderError) -> JSONResponse:
        return JSONResponse(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            content=_body(request, "provider_error", str(exc)),
        )

    @app.exception_handler(Exception)
    async def _unhandled(request: Request, exc: Exception) -> JSONResponse:
        """Anything unforeseen.

        The traceback goes to the log and a fixed sentence goes to the caller.
        An unexpected exception's ``str()`` is the least predictable text in the
        process -- the one place a value nobody classified as a secret can
        surface -- so it is not returned even redacted.
        """
        logger.exception(
            "unhandled error serving a request",
            extra={
                "event": "api_unhandled",
                "path": request.url.path,
                "request_id": getattr(request.state, "request_id", None),
            },
        )
        return JSONResponse(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            content=_body(
                request, "internal_error", "the request failed; see the server log for detail"
            ),
        )


#: Fallback codes for an ``HTTPException`` raised by FastAPI itself rather than
#: by ``ApiError``.
_CODES: dict[int, str] = {
    400: "bad_request",
    401: "unauthorized",
    403: "forbidden",
    404: "not_found",
    405: "method_not_allowed",
    409: "conflict",
    422: "validation_error",
    429: "rate_limited",
    503: "unavailable",
}
