"""The canonical request: what we would send, built from the contract.

**Never a replay of the partner's cURL.** Every part of the request comes from
somewhere we trust, and the partner's evidence supplies only the values that
are theirs to supply:

* scheme, host, port and version prefix -- the loaded profile, and nothing
  else. A partner pointing at the wrong host is a finding, not an instruction;
* method and path template -- the documented `EndpointSpec`;
* path and query values -- the partner's, but only for parameters the spec
  declares, only in a safe shape, and never read solely off a screenshot;
* credentials -- the profile. Staging's are fixed published constants;
  production's are the resolved partner's own, and the `secret-key` is derived
  here from their Authenticator Key and the current time;
* headers -- the documented auth set, never the partner's.

**Secrets stay `Secret` until the transport.** `ProbeRequest.headers` holds
them unrevealed, so a repr, a log line or a traceback of this object prints
``***``. Only `UrllibTransport.send` calls `reveal()`.

The same object renders the partner-facing command, through the shared
`render_curl`, so the cURL in the reply is exactly the call that was made --
with each value the partner may not see replaced by the placeholder the rest of
the system already uses.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from urllib.parse import quote

from app.apidocs.models import EndpointSpec
from app.config.environments import EnvironmentProfile
from app.config.masking import Secret, register_secret
from app.curlgen.builder import PRODUCTION_CREDENTIAL, SIGN_PRODUCTION, STAMP_HERE, render_curl
from app.curlgen.reference import AUTH_HEADER_NAMES
from app.domain.models import NormalizedRequest
from app.signing.eps import compute_secret_key

#: Query fields the profile answers, never the thread.
_PROFILE_QUERY_FIELDS = frozenset({"initiator_id"})

#: A path segment we will put in a URL: no slash, no dot-dot, no placeholder,
#: no whitespace. Anything else is treated as not supplied.
_PATH_VALUE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._@:+-]{0,127}")
#: A query value: printable, bounded, and not a placeholder someone forgot.
_QUERY_VALUE = re.compile(r"[^\s<>{}\x00-\x1f]{1,256}")


@dataclass(frozen=True, slots=True)
class ProbeInputs:
    path_values: dict[str, str] = field(default_factory=dict)
    query_values: dict[str, str] = field(default_factory=dict)
    #: Required parameters the thread does not supply in a usable shape.
    missing: tuple[str, ...] = ()
    #: Parameters whose only source is a screenshot, or which have two values.
    untrusted: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class ProbeRequest:
    method: str
    host: str
    port: int | None
    #: The full URL, query included. Built from the profile and the spec.
    url: str
    #: The wire headers. Values that are secrets stay `Secret`.
    headers: tuple[tuple[str, Secret | str], ...]
    #: The partner-facing view of the same request.
    shown: NormalizedRequest
    #: sha256 over the method, template, environment and the **non-secret**
    #: inputs. Never over a credential, the timestamp or the signature.
    fingerprint: str

    def curl(self) -> str:
        return render_curl(self.shown)

    def __repr__(self) -> str:  # never the URL: it can carry customer values
        return f"<ProbeRequest {self.method} {self.fingerprint[:12]}>"


def gather_inputs(
    spec: EndpointSpec,
    endpoint_path: str | None,
    request: NormalizedRequest,
    profile: EnvironmentProfile,
) -> ProbeInputs:
    """The partner-supplied values this call needs, and which are unusable."""
    missing: list[str] = []
    untrusted: list[str] = []
    url_untrusted = request.evidence.is_ocr_only("url") or request.evidence.is_ambiguous("url")

    path_values: dict[str, str] = {}
    captured = spec.captured_path_params(endpoint_path or "")
    for name in spec.path_template_params():
        value = captured.get(name, "")
        if not _PATH_VALUE.fullmatch(value) or value.lower() == name.lower():
            missing.append(name)
        elif url_untrusted:
            untrusted.append(name)
        else:
            path_values[name] = value

    query_values: dict[str, str] = {}
    for param in (p for p in spec.params if p.location == "query"):
        if param.name in _PROFILE_QUERY_FIELDS:
            continue
        if param.name == "user_code" and profile.name == "staging":
            continue  # the fixed UAT user_code, from the profile
        raw = request.field_anywhere(param.name)
        value = "" if raw is None else str(raw).strip()
        if not value:
            if param.required:
                missing.append(param.name)
            continue
        if not _QUERY_VALUE.fullmatch(value):
            if param.required:
                missing.append(param.name)
            continue
        if (
            request.evidence.is_ocr_only(param.name)
            or request.evidence.is_ambiguous(param.name)
            or (param.name in request.query_params() and url_untrusted)
        ):
            untrusted.append(param.name)
            continue
        query_values[param.name] = value
    return ProbeInputs(path_values, query_values, tuple(missing), tuple(untrusted))


def credentials_available(profile: EnvironmentProfile) -> bool:
    """Whether the profile holds every value a signed call needs."""
    if profile.expected_credential("developer_key").is_empty:
        return False
    if profile.expected_credential("initiator_id").is_empty:
        return False
    if profile.name == "production":
        return not profile.access_key.is_empty
    return not (
        profile.expected_credential("secret_key").is_empty
        or profile.expected_credential("secret_key_timestamp").is_empty
    )


def build_probe_request(
    spec: EndpointSpec,
    profile: EnvironmentProfile,
    inputs: ProbeInputs,
    *,
    share_secrets: bool,
    clock_ms: Callable[[], int],
) -> ProbeRequest:
    """The request we send, and the command we show for it."""
    production = profile.name == "production"

    path = spec.path
    for name, value in inputs.path_values.items():
        path = path.replace("{" + name + "}", quote(value, safe=""))
    base = profile.base_url().rstrip("/") + path

    wire_query: list[tuple[str, str | Secret]] = []
    shown_query: list[tuple[str, str]] = []
    for param in (p for p in spec.params if p.location == "query"):
        if param.name == "initiator_id":
            value = profile.expected_credential("initiator_id")
            wire_query.append((param.name, value))
            shown_query.append(
                (param.name, value.reveal() if share_secrets else "<your_initiator_id>")
            )
        elif param.name == "user_code" and not production:
            value = profile.expected_credential("user_code")
            wire_query.append((param.name, value))
            shown_query.append(
                (param.name, value.reveal() if share_secrets else "<your_user_code>")
            )
        elif param.name in inputs.query_values:
            wire_query.append((param.name, inputs.query_values[param.name]))
            shown_query.append((param.name, inputs.query_values[param.name]))

    developer_key = profile.expected_credential("developer_key")
    if production:
        timestamp = str(clock_ms())
        signature = Secret(compute_secret_key(profile.access_key.reveal(), timestamp))
        # Registered so the log filter masks it if it ever reaches a record.
        register_secret(signature)
        secret_key, stamp = signature, Secret(timestamp)
        shown_auth = {
            "developer_key": PRODUCTION_CREDENTIAL.format(field="developer_key"),
            "secret-key": SIGN_PRODUCTION,
            "secret-key-timestamp": STAMP_HERE,
        }
    else:
        secret_key = profile.expected_credential("secret_key")
        stamp = profile.expected_credential("secret_key_timestamp")
        shown_auth = {
            "developer_key": developer_key.reveal() if share_secrets else "<your developer_key>",
            "secret-key": secret_key.reveal() if share_secrets else "<your secret-key>",
            "secret-key-timestamp": (
                stamp.reveal() if share_secrets else "<your secret-key-timestamp>"
            ),
        }
    wire_auth = {"developer_key": developer_key, "secret-key": secret_key,
                 "secret-key-timestamp": stamp}

    headers: list[tuple[str, Secret | str]] = [(n, wire_auth[n]) for n in AUTH_HEADER_NAMES]
    shown_headers: list[tuple[str, str]] = [(n, shown_auth[n]) for n in AUTH_HEADER_NAMES]
    documented_type = spec.documented_content_type()
    if documented_type and not spec.is_multipart():
        headers.append(("content-type", documented_type))
        shown_headers.append(("content-type", documented_type))

    def _join(pairs: list[tuple[str, str]]) -> str:
        if not pairs:
            return base
        return base + "?" + "&".join(
            f"{quote(k, safe='')}={v if v.startswith('<') else quote(v, safe='')}"
            for k, v in pairs
        )

    wire_url = _join(
        [(k, v.reveal() if isinstance(v, Secret) else v) for k, v in wire_query]
    )
    shown = NormalizedRequest(
        url=_join(shown_query),
        method=spec.method,
        headers=tuple(shown_headers),
    )
    return ProbeRequest(
        method=spec.method,
        host=profile.base_host,
        port=profile.base_port,
        url=wire_url,
        headers=tuple(headers),
        shown=shown,
        fingerprint=request_fingerprint(spec, profile.name, inputs),
    )


def request_fingerprint(spec: EndpointSpec, environment: str, inputs: ProbeInputs) -> str:
    """sha256 over what identifies the call -- never a credential or a timestamp.

    Separate from `build_probe_request` so a stored result can be found
    *before* deciding whether this run may spend a live call on it.
    """
    material = "\n".join(
        [spec.method, spec.path, environment]
        + [f"path:{k}={v}" for k, v in sorted(inputs.path_values.items())]
        + [f"query:{k}={v}" for k, v in sorted(inputs.query_values.items())]
    )
    return hashlib.sha256(material.encode("utf-8")).hexdigest()[:32]
