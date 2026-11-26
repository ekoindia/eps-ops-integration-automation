"""Turning "call the X API first" into something the partner can run.

Three rules now hand a partner a prerequisite call -- the lookup that supplies a
`state_id`, the District Discome call behind `district_discome`, and the
documented next step behind a sequencing response -- and *"call the Get States
API"* on its own leaves them to work out the host, the port, the path and three
headers, which is most of the work of the ticket.

One builder, because two spellings of "write a cURL for this endpoint" is two
answers to one question, and this codebase has already recorded a pair of those
diverging.

Everything it will not do is deliberate:

* **no real credential.** The three auth headers are placeholders. They are the
  partner's own values, we do not print them back, and a production signature
  is a disclosure that is stale on arrival anyway;
* **no invented value.** A path parameter we cannot fill from the request the
  partner sent becomes a visible `<...>` marker, in the same shape the
  corrected cURL uses -- never a guess, and never a bare `{customer_id}` left
  in a command presented as runnable;
* **nothing at all, rather than something wrong.** Every giving-up path returns
  `""`, and the caller renders no command.
"""

from __future__ import annotations

from app.apidocs.models import EndpointSpec
from app.diagnosis.context import DiagnosisContext

#: The credentials every Eko call needs, and which we never print real values
#: for. `initiator_id` is not here: it is the partner's own mobile, it is in the
#: request we are answering, and a command that asks them to look it up again is
#: the specific annoyance the credential extractor exists to prevent.
#: Written as complete `--header` flags, not as bare `name: value` lines. The
#: bare form rendered
#:
#:     curl --location '<url>' \
#:     developer_key: <your developer_key> \
#:
#: which is not a cURL command at all -- the shell reads those as positional
#: arguments and curl takes the first as a second URL. A command a partner
#: cannot run is the one thing this module exists to avoid producing.
#: The three headers every EPS call carries, as rendered `--header` flags.
#:
#: Public because `rules/payload.py` had a byte-identical copy inline: three
#: literal strings in two files, where changing the header set updates one and
#: leaves the other building a command that cannot run. They are flags here and
#: `(name, value)` pairs in `app/curlgen/reference.py`, which is a different
#: shape for a different job and deliberately not shared.
AUTH_HEADERS = (
    "--header 'developer_key: <your developer_key>'",
    "--header 'secret-key: <your secret-key>'",
    "--header 'secret-key-timestamp: <your secret-key-timestamp>'",
)

#: Fields we can fill from the request rather than ask for. Both are documented
#: on nearly every endpoint and both are already in front of us.
_CARRIED_FORWARD = ("initiator_id", "user_code")


def call_command(
    context: DiagnosisContext,
    spec: EndpointSpec,
    path_values: dict[str, str] | None = None,
) -> str:
    """A runnable call to ``spec``, or ``""``.

    The shape follows the documentation: a GET carries its parameters in the
    query string and a POST or PUT carries them in a JSON body. Getting that
    backwards produces a command that cannot work -- the same fault the
    corrected-cURL builder records for BBPS, where every parameter went into a
    `--data` body the API does not read.
    """
    initiator = _carried(context, "initiator_id")
    if not initiator:
        # Without it no Eko call runs, and inventing one is not an option.
        return ""
    path = _resolved_path(context, spec, path_values or {})
    if path is None:
        return ""

    documented = tuple(
        param
        for param in spec.required_params()
        if param.location != "path" and param.name != "initiator_id"
    )
    if spec.method == "GET":
        query = "&".join(
            [f"initiator_id={initiator}"]
            + [f"{p.name}=<your {p.name}>" for p in documented]
        )
        url = f"{context.profile.base_url()}{path}?{query}"
        lines = [f"curl --location '{url}'"]
    else:
        url = f"{context.profile.base_url()}{path}"
        fields = [f'"initiator_id": "{initiator}"'] + [
            f'"{p.name}": {_placeholder(p)}' for p in documented
        ]
        lines = [
            f"curl --location --request {spec.method} '{url}'",
            "--header 'Content-Type: application/json'",
            "--data '{" + ", ".join(fields) + "}'",
        ]
    return " \\\n".join([lines[0], *AUTH_HEADERS, *lines[1:]])


#: A JSON placeholder shaped like the documented type.
#:
#: `residence_address` is the case that forced it: the Guide's own ISSUES
#: section records that it is an **object**, not the array the published docs
#: used to show, and rendering it as `"<your residence_address>"` hands the
#: partner a command whose body is the wrong JSON type for the one field the
#: documentation has already been corrected about once.
_SHAPED_PLACEHOLDER = {
    "object": "{ ... }",
    "array": "[ ... ]",
    "number": "0",
    "integer": "0",
    "boolean": "false",
}


def _placeholder(param) -> str:
    shaped = _SHAPED_PLACEHOLDER.get((param.type_name or "").lower())
    return shaped if shaped else f'"<your {param.name}>"'


def _resolved_path(
    context: DiagnosisContext, spec: EndpointSpec, path_values: dict[str, str]
) -> str | None:
    """``spec.path`` with its ``{placeholders}`` filled in where we can.

    A value the partner's own request carries is used; anything else becomes a
    `<...>` marker the partner has to complete. Returns the path either way --
    a marked placeholder is honest, while a template left as `{customer_id}` in
    a command we call runnable is not.

    ``path_values`` is for a value the *calling rule* knows and the generic
    carry-forward cannot: the operator id behind a bill fetch is documented as
    `phone_operator_code` on the endpoint the partner called and as
    `operator_id` on the one we are pointing them at, so only the rule joining
    the two can supply it. Handing back a command reading
    `/operator/<your operator_id>/parameters` when the number is in the request
    we are answering is the specific annoyance this module exists to avoid.
    """
    path = spec.path
    for name in spec.path_template_params():
        supplied = str(path_values.get(name) or "").strip()
        carried = supplied or _carried(context, name)
        path = path.replace("{" + name + "}", carried or f"<your {name}>")
    return path


def _carried(context: DiagnosisContext, name: str) -> str:
    """A value from the request we are answering, if it holds one."""
    if name not in _CARRIED_FORWARD:
        return ""
    value = context.request.field_anywhere(name) or context.request.header(name)
    return str(value).strip() if value else ""
