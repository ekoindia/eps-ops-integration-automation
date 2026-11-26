"""A runnable cURL for an endpoint, built from its **contract**.

`builder.build_pair` renders the command a partner sent and the command they
should have sent, and both are assembled from *fired rules* -- it needs a
`DiagnosisContext` and a `DiagnosisResult` and cannot be called without them.
That is the right shape for answering a broken call and the wrong shape for two
other jobs:

* answering a partner who sent **no call at all** and asked a question, which
  has no findings by construction; and
* the defect recorded against the existing command -- built from what a rule
  happened to fire on rather than from what the endpoint requires, so a sampled
  set of production commands omitted required fields the diagnosis had no
  reason to mention.

This module answers "what does a correct call to X look like?" from the
documentation alone. `render_curl` is reused verbatim: the *renderer* was never
the findings-coupled half, only the assembly above it.

**No value here is ever a real credential.** The documented `sampleRequest`
carries worked examples, and for a credential field a worked example is a real
partner's mobile number or a key-shaped string -- so every credential-bearing
field is rendered as an angle-bracket placeholder instead, the same convention
`rules/commands.py` already uses. `outbound.validate` refuses `${VAR}`,
`%(name)s` and `{{jinja}}` and deliberately not this shape.
"""

from __future__ import annotations

import json
from typing import Any
from urllib.parse import quote

from app.apidocs.models import EndpointSpec, ParamSpec
from app.apidocs.renamed_fields import real_names
from app.config.environments import EnvironmentProfile
from app.curlgen.builder import render_curl
from app.domain.models import NormalizedRequest

#: Fields whose documented example is a credential, a secret, or somebody's real
#: mobile number. Rendered as a placeholder however the bundle exemplifies them.
#:
#: `initiator_id` is the sharpest: its documented example is a ten-digit mobile
#: that belongs to an actual account, and a command handing one partner another
#: partner's initiator id is both wrong and a disclosure.
CREDENTIAL_FIELDS = frozenset(
    {
        "initiator_id",
        "user_code",
        "developer_key",
        "secret_key",
        "secret-key",
        "access_key",
        "auth_key",
        "aadhar",
        "aadhaar",
        "piddata",
    }
)

#: The auth headers every documented call carries, as placeholders. Spelled
#: exactly as `topics.auth` names them.
_AUTH_HEADERS: tuple[tuple[str, str], ...] = (
    ("developer_key", "<your developer_key>"),
    ("secret-key", "<your secret-key>"),
    ("secret-key-timestamp", "<your secret-key-timestamp>"),
)

#: The same three names, for a caller that fills in real values --
#: `app.execution.request` builds the request it actually sends from these.
AUTH_HEADER_NAMES: tuple[str, ...] = tuple(name for name, _ in _AUTH_HEADERS)


def _placeholder(name: str, *, in_url: bool = False) -> str:
    """`<your developer_key>` in a header or body, `<your_developer_key>` in a URL.

    Two spellings on purpose. The spaced form is the convention
    `rules/commands.py` already puts in front of partners and it must not
    diverge -- but a space inside a URL is either an encoding artefact
    (`<your+initiator_id>`) or an invalid character, and a "copy-pasteable"
    command carrying either is not one. Only the position changes; the shape
    still reads as a slot to fill.
    """
    spaced = f"<your {name}>" if name in CREDENTIAL_FIELDS else f"<{name}>"
    return spaced.replace(" ", "_") if in_url else spaced


def _value_for(
    param: ParamSpec,
    sample: dict[str, object],
    *,
    in_url: bool = False,
    accepted: dict[str, str] | None = None,
) -> Any:
    """The documented example, unless naming it would disclose something.

    The documented **type** is preserved -- `amount` is a number in the bundle
    and a reference command that quotes it as a string is a command this
    project's own `PAYLOAD.TYPE` rule would then flag. That holds for a dict or
    a list too, which is returned **as** one: serialising it here made every
    JSON body carry the object as a *string* (`"entries": "[{...}]"` on
    pan-bulk-verify, `residence_address` on onboard-user), which `PAYLOAD.TYPE`
    flagged on our own command, and the multipart form part encoded
    `office_address` twice. Only a position that cannot carry a type -- the
    query string, a form field -- turns it into text, and `_query_value` and
    `render_curl` each do that for their own position.
    """
    if param.name in CREDENTIAL_FIELDS:
        return _placeholder(param.name, in_url=in_url)
    # A reviewed accepted value beats the documented example, and on the one
    # endpoint where they differ the example is *known to be refused*. Printing
    # it inside a command captioned "a complete request" would hand the partner
    # our own wrong answer.
    if accepted and param.name in accepted:
        return accepted[param.name]
    documented = sample.get(param.name, param.example)
    if documented is None or documented == "":
        return _placeholder(param.name, in_url=in_url)
    return documented


def _query_value(
    param: ParamSpec, sample: dict[str, object], accepted: dict[str, str] | None = None
) -> str:
    value = _value_for(param, sample, in_url=True, accepted=accepted)
    text = value if isinstance(value, str) else json.dumps(value)
    return text if text.startswith("<") else quote(str(text), safe="")


def _path_with_params(spec: EndpointSpec, sample: dict[str, object]) -> str:
    """The documented path, with each `{param}` replaced by a placeholder.

    Left as a placeholder rather than filled from the example: a path parameter
    is the partner's own agent or customer, and the bundle's example is one
    specific value. A command carrying it would run against somebody else.
    """
    path = spec.path
    for name in spec.path_template_params():
        path = path.replace("{" + name + "}", _placeholder(name, in_url=True))
    return path


def build_reference_curl(
    spec: EndpointSpec,
    profile: EnvironmentProfile,
    *,
    field_values: Any | None = None,
) -> str:
    """A copy-pasteable command for `spec` against `profile`.

    Every documented **required** parameter is present, in the location the
    documentation puts it -- which is the whole point, and the thing the
    findings-driven builder cannot guarantee.
    """
    sample = dict(spec.sample_request)
    accepted: dict[str, str] = {}
    if field_values is not None:
        for entry in getattr(field_values, "values", ()):
            if entry.endpoint == spec.path and entry.accepted:
                accepted[entry.field_name] = entry.accepted[0]

    url = profile.base_url().rstrip("/") + _path_with_params(spec, sample)

    query = list(spec.required_in("query"))
    if query:
        # Built by hand rather than with `urlencode`, which percent-encodes the
        # angle brackets and turns a placeholder's underscore-joined words into
        # `+`. A reference command is read before it is run.
        pairs = "&".join(
            f"{quote(p.name, safe='')}={_query_value(p, sample, accepted)}" for p in query
        )
        url = f"{url}?{pairs}"

    headers: list[tuple[str, str]] = list(_AUTH_HEADERS)
    documented_type = spec.documented_content_type()
    if documented_type and not spec.is_multipart():
        headers.append(("content-type", documented_type))

    # A field the API reads under another name than the documented one is
    # written under the real name (`app/apidocs/renamed_fields.py`): a sample
    # carrying `pan` to pan-advanced is answered `pan_missing`.
    renamed = real_names(spec.slug)
    body = tuple(
        (renamed.get(p.name, p.name), _value_for(p, sample, accepted=accepted))
        for p in spec.required_in("body")
    )

    files: tuple[str, ...] = ()
    if spec.is_multipart():
        files = tuple(sorted(p.name for p in spec.file_params()))

    request = NormalizedRequest(
        url=url,
        method=spec.method or None,
        headers=tuple(headers),
        body=body,
        body_is_multipart=bool(files),
    )
    return render_curl(request, multipart_files=files)


def missing_from(spec: EndpointSpec, sent: NormalizedRequest) -> tuple[str, ...]:
    """Required body fields the documentation names and this request does not.

    Not a rule and not a finding -- `PAYLOAD.REQUIRED_FIELD` owns that verdict.
    This is the question a *reference* command answers: "what does the contract
    require that my call is not carrying?", asked of the contract directly
    rather than of whatever happened to fire.
    """
    present = {name for name, _ in sent.body}
    return tuple(
        p.name for p in spec.required_in("body") if p.name not in present
    )
