"""The one network call to EPS.

Standard-library `urllib`, like every other client here, with the shared
User-Agent from `app.net` (a bare urllib agent is a Cloudflare 403).

Defence in depth behind the gate -- none of this is how a call is authorised,
all of it is how a call that somehow got this far is still contained:

* **host pinned.** The URL's host and port must be one this transport was
  built for (the configured staging and production bases). Anything else is
  refused without opening a socket;
* **no redirects.** A 3xx is reported, never followed -- following one would
  send our credentials to wherever it pointed;
* **TLS always verified.** There is no `--insecure` here;
* **bounded.** A timeout on every call, and at most ``max_bytes`` read;
* **retried at most once**, and only when nothing reached the server: a
  refused connection, a DNS failure, a reset before any response. Never after a
  timeout -- the request may have landed -- and never on any HTTP response.
"""

from __future__ import annotations

import http.client
import socket
import ssl
import urllib.error
import urllib.request
from abc import ABC, abstractmethod
from dataclasses import dataclass
from urllib.parse import urlsplit

from app.config.masking import Secret, redact
from app.domain.enums import TransportClass
from app.execution.request import ProbeRequest
from app.net import headers as net_headers


@dataclass(frozen=True, slots=True)
class RawResult:
    status: int | None = None
    body: bytes = b""
    truncated: bool = False
    #: Set when no usable response arrived.
    failure: TransportClass | None = None
    #: Operator-facing and redacted -- an exception's text can quote a URL.
    detail: str = ""
    attempts: int = 1


class ProbeTransport(ABC):
    @abstractmethod
    def send(self, request: ProbeRequest, *, retry_safe: bool) -> RawResult: ...


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None  # urllib then raises HTTPError carrying the 3xx


#: Failures where the request provably never reached the server.
_BEFORE_THE_SERVER = (ConnectionRefusedError, socket.gaierror)


class UrllibTransport(ProbeTransport):
    def __init__(
        self,
        *,
        allowed: frozenset[tuple[str, int | None]],
        timeout: float = 10.0,
        max_bytes: int = 64 * 1024,
        ssl_context: ssl.SSLContext | None = None,
    ) -> None:
        self._allowed = frozenset((host.lower(), port) for host, port in allowed)
        self._timeout = timeout
        self._max_bytes = max_bytes
        self._opener = urllib.request.build_opener(
            _NoRedirect,
            urllib.request.HTTPSHandler(context=ssl_context or ssl.create_default_context()),
        )

    def _pinned(self, request: ProbeRequest) -> bool:
        split = urlsplit(request.url)
        if split.scheme != "https" or not split.hostname:
            return False
        target = (split.hostname.lower(), split.port)
        return target == (request.host.lower(), request.port) and target in self._allowed

    def send(self, request: ProbeRequest, *, retry_safe: bool) -> RawResult:
        if not self._pinned(request):
            return RawResult(failure=TransportClass.REFUSED, detail="host is not a pinned EPS base")
        result = self._once(request)
        if (
            retry_safe
            and result.failure is TransportClass.NETWORK_ERROR
            and result.detail.startswith("before-server:")
        ):
            retried = self._once(request)
            return RawResult(
                retried.status, retried.body, retried.truncated, retried.failure,
                retried.detail, attempts=2,
            )
        return result

    def _once(self, request: ProbeRequest) -> RawResult:
        wire = urllib.request.Request(
            request.url,
            method=request.method,
            headers=net_headers(
                **{
                    name: value.reveal() if isinstance(value, Secret) else value
                    for name, value in request.headers
                }
            ),
        )
        try:
            with self._opener.open(wire, timeout=self._timeout) as response:
                return self._read(response.status, response)
        except urllib.error.HTTPError as exc:
            if 300 <= exc.code < 400:
                return RawResult(
                    status=exc.code, failure=TransportClass.REFUSED,
                    detail="redirect not followed",
                )
            return self._read(exc.code, exc)
        except urllib.error.URLError as exc:
            return self._failure(exc.reason)
        except (TimeoutError, OSError) as exc:
            return self._failure(exc)

    def _read(self, status: int, stream) -> RawResult:
        # The server answered, so the request landed: nothing here is ever a
        # "before-server" failure. Caught in full because an exception escaping
        # this method -- `IncompleteRead` is not an OSError -- used to leave the
        # claim open forever.
        try:
            body = stream.read(self._max_bytes + 1)
        except TimeoutError:
            return RawResult(status=status, failure=TransportClass.TIMEOUT, detail="read timed out")
        except (OSError, http.client.HTTPException) as exc:
            return RawResult(
                status=status,
                failure=TransportClass.NETWORK_ERROR,
                detail=f"read failed: {type(exc).__name__}",
            )
        truncated = len(body) > self._max_bytes
        return RawResult(status=status, body=body[: self._max_bytes], truncated=truncated)

    @staticmethod
    def _failure(reason: object) -> RawResult:
        name = type(reason).__name__
        text = redact(str(reason))[:160]
        if isinstance(reason, TimeoutError | socket.timeout):
            return RawResult(failure=TransportClass.TIMEOUT, detail=f"{name}: {text}")
        if isinstance(reason, ssl.SSLError | ssl.CertificateError):
            return RawResult(failure=TransportClass.TLS_ERROR, detail=f"{name}: {text}")
        if isinstance(reason, _BEFORE_THE_SERVER):
            return RawResult(
                failure=TransportClass.NETWORK_ERROR, detail=f"before-server: {name}: {text}"
            )
        return RawResult(failure=TransportClass.NETWORK_ERROR, detail=f"{name}: {text}")
