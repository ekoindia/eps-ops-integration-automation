"""Normalised documentation models.

The published EPS documentation already ships as structured JSON, so these are a
thin, validated projection of it rather than the output of an HTML parser.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any

from app.domain.enums import RuleAuthority

#: A `{name}` placeholder in a documented path. 43 of the 101 endpoints carry
#: one, and a parameter never spans a `/`.
_PATH_PARAM = re.compile(r"\{([^/{}]+)\}")

#: A media type inside a documented description or example.
_MEDIA_TYPE = re.compile(r"\b([a-z]+/[a-z0-9.+-]+)", re.IGNORECASE)


@dataclass(frozen=True, slots=True)
class HeaderSpec:
    name: str
    required: bool
    description: str = ""
    example: str | None = None


@dataclass(frozen=True, slots=True)
class ParamSpec:
    name: str
    type_name: str
    required: bool
    description: str = ""
    example: Any | None = None

    #: Documented constraints we can check. Populated only where the published
    #: description states one explicitly -- never inferred.
    max_length: int | None = None

    #: ``body`` | ``query`` | ``path``, as the documentation states it.
    #:
    #: The loader used to drop everything that was not ``body``, which cost
    #: **98 required parameters across 59 of the 101 endpoints** -- every one of
    #: the 30 GET endpoints was unvalidatable on the payload side, and
    #: `bbps-fetch-bill` has eight required parameters of which *all eight* are
    #: query parameters. A partner missing seven of them was told about none.
    location: str = "body"


@dataclass(frozen=True, slots=True)
class DocumentedData:
    """What this endpoint's documented success response carries under ``data``.

    Read from `sampleSuccessResponse.data`, which 92 of the 101 endpoints
    carry. Deliberately a *shape*, never a schema: the bundle ships one worked
    example per endpoint, so the presence of a key proves the documentation
    shows it and the **absence** of a key proves nothing at all. Every consumer
    here is built on the first half only.
    """

    #: Top-level keys of the documented ``data`` object.
    fields: tuple[str, ...] = ()
    #: Keys whose documented value is a **non-empty list** -- a catalogue the
    #: documentation shows carrying rows. `get-all-services` documents
    #: `service_list` with four; `pan-bulk-status` documents `entries` with two.
    collections: tuple[str, ...] = ()

    @property
    def populated(self) -> bool:
        """Whether the documentation shows any payload under ``data`` at all.

        False for `activate-user-service` and `deactivate-user-service`, which
        document `"data": {}` -- so an empty `data` on those is the documented
        success and must never be read as a missing payload. This is the whole
        reason emptiness is compared against the documentation rather than
        assumed to be wrong.
        """
        return bool(self.fields)


@dataclass(frozen=True, slots=True)
class EndpointSpec:
    slug: str
    name: str
    method: str
    path: str
    summary: str = ""
    docs_url: str = ""
    category: str = ""
    headers: tuple[HeaderSpec, ...] = ()
    params: tuple[ParamSpec, ...] = ()
    #: This endpoint's own documented response codes. Endpoint-scoped, so
    #: `status: 97` can mean "invalid Aadhaar encryption" on one API and "a
    #: required field is missing" on another without either answer leaking on
    #: to the other -- which a single global table cannot express.
    response_types: tuple[ResponseType, ...] = ()
    error_scenarios: tuple[ErrorScenario, ...] = ()
    #: The `response_type_id` this endpoint's own documented *success* response
    #: carries, from `sampleSuccessResponse`. Named on 100 of the 101
    #: endpoints, and load-bearing: `responseTypes` mixes success and failure
    #: ids with no flag between them, so without this a partner pasting
    #: `status: 1259` -- "AePS Registration Successful" -- was told their
    #: activation had failed, against `expected: 0`. Twenty-seven of the
    #: documented types read as success.
    success_response_type_id: int | None = None
    #: The shape of the documented success response's ``data`` payload.
    #: Read by `RESPONSE.DATA_SHAPE`, which is the only rule that can speak
    #: when the request is correct and the complaint is about what came back.
    documented_data: DocumentedData = field(default_factory=DocumentedData)
    #: The documented example request, used by scripts/probe_staging.py.
    sample_request: tuple[tuple[str, object], ...] = ()

    # -- the prose half of the page ---------------------------------------
    #
    # Everything below was shipped in the bundle, parsed past and discarded.
    # The engine never needed it: a rule contradicts a request against a
    # contract, and prose cannot be contradicted. What needs it is answering a
    # partner who asked a question rather than sending a broken call -- and the
    # operational rules live *only* here. "A `client_ref_id` identifies one
    # payment attempt and must never be reused across retries" and "offline
    # takes a minimum of 6 **working** hours" are both `description` text on
    # `bbps-pay-bill`, and neither is expressible as a parameter.

    #: The long-form documentation prose. Markdown, and the only place the
    #: documented *operational* rules are stated.
    description: str = ""
    #: One sentence on what this endpoint is for. Answers "which API should we
    #: use for X?", which no other field can.
    best_for: str = ""
    #: The documented success-response reference, field by field.
    response_fields: tuple[ResponseField, ...] = ()
    #: The product this endpoint belongs to, e.g. `dmt` / `Domestic Money
    #: Transfer (DMT)`. Carried because a real ticket asks for *"every DMT and
    #: AePS endpoint"* -- a question about a product, which nothing in this
    #: model could previously answer.
    product_id: str = ""
    product_name: str = ""
    #: The bundle's own `H`/`M`/`L` ranking. Never a verdict: it orders a list
    #: where one must be ordered, and decides nothing.
    relevance: str = ""

    def required_headers(self) -> tuple[HeaderSpec, ...]:
        return tuple(h for h in self.headers if h.required)

    #: True where the documentation itself says the parameter set is open --
    #: BBPS bill-fetch and pay both say the fields "vary by operator" and name
    #: `Get Operator Parameters` as the source of truth. Read from the docs
    #: rather than kept in a hand-maintained list, and it is what stops
    #: `PAYLOAD.UNDOCUMENTED_FIELD` firing on a field the operator legitimately
    #: requires and the bundle cannot enumerate.
    parameters_vary: bool = False

    def required_params(self) -> tuple[ParamSpec, ...]:
        """Every required parameter, wherever it belongs."""
        return tuple(p for p in self.params if p.required)

    def params_in(self, location: str) -> tuple[ParamSpec, ...]:
        return tuple(p for p in self.params if p.location == location)

    def required_in(self, location: str) -> tuple[ParamSpec, ...]:
        return tuple(p for p in self.params if p.required and p.location == location)

    def required_body_params(self) -> tuple[ParamSpec, ...]:
        return self.required_in("body")

    def documented_content_type(self) -> str | None:
        """The media type this endpoint's documentation states, if it states one.

        One implementation, read by both the header rule and the cURL builder.
        Two spellings of "is this endpoint multipart?" is a reply that reports
        the right media type and then prints a JSON body underneath it.
        """
        for header in self.headers:
            if header.name.lower().replace("_", "-") != "content-type":
                continue
            for text in (header.example, header.description):
                match = _MEDIA_TYPE.search(str(text or ""))
                if match:
                    return match.group(1).lower()
        return None

    def is_multipart(self) -> bool:
        return self.documented_content_type() == "multipart/form-data"

    def file_params(self) -> tuple[ParamSpec, ...]:
        """Params documented as file uploads -- their own multipart parts."""
        return tuple(p for p in self.params if p.type_name == "file")

    def path_template_params(self) -> tuple[str, ...]:
        """The `{name}` placeholders in this endpoint's documented path."""
        return tuple(m.group(1) for m in _PATH_PARAM.finditer(self.path))

    def captured_path_params(self, actual: str) -> dict[str, str]:
        """Match a request path against this endpoint's template.

        ``/agent/36855003/aeps-fingpay/activate`` against
        ``/admin/network/agent/{user_code}/aeps-fingpay/activate`` yields
        ``{"user_code": "36855003"}``. Empty when the shapes do not line up,
        which is not an error: the registry resolves by template and a caller
        may hand us a path it matched some other way.
        """
        template = [seg for seg in self.path.strip("/").split("/")]
        segments = [seg for seg in (actual or "").strip("/").split("/")]
        if len(template) != len(segments):
            return {}
        captured: dict[str, str] = {}
        for expected, given in zip(template, segments, strict=True):
            match = _PATH_PARAM.fullmatch(expected)
            if match:
                captured[match.group(1)] = given
            elif expected.lower() != given.lower():
                return {}
        return captured

    def status_code(self, code: int, *, scope: str) -> StatusCode | None:
        """This endpoint's own documented meaning for a code, if it has one.

        Returns the same :class:`StatusCode` shape the global table returns, so
        every consumer downstream is unchanged: the endpoint is simply asked
        first.
        """
        if scope == "http":
            for scenario in self.error_scenarios:
                if scenario.http_status == code and code >= 400:
                    return StatusCode(code=code, scope="http", meaning=scenario.scenario)
            return None

        for entry in self.response_types:
            if entry.id != code:
                continue
            state = self._is_state(code)
            return StatusCode(
                code=code,
                scope="transaction",
                meaning=_plain(entry.meaning),
                informational=state,
                # A state's tail is integrator guidance -- "so branch on this
                # id rather than on `status`" -- and `partner_note` exists
                # precisely so that does not reach a reply. A *fault* keeps its
                # full meaning, because there the tail is the fix.
                partner_note=_outcome_only(entry.meaning) if state else "",
            )

        matching = [
            s for s in self.error_scenarios if s.body_status == code and code not in (0, 1)
        ]
        # Exactly one, or none. 31 of the 101 endpoints document two or more
        # distinct causes for one code -- `dmt-initiate-transfer` has four for
        # `status: 55`, from "OTP already consumed" to "sender monthly limit
        # exhausted" -- and returning the first states an arbitrary one as *the*
        # meaning. `status: 1` is excluded outright: it is the generic failure
        # marker on 81 of the 136 scenarios and names nothing.
        if len(matching) == 1:
            return StatusCode(
                code=code, scope="transaction", meaning=_plain(matching[0].scenario)
            )
        return None

    def _is_state(self, response_type_id: int) -> bool:
        """A code that is not a fault: the documented success id, or an outcome
        the platform reports inside a success envelope."""
        if self.success_response_type_id == response_type_id:
            return True
        return any(
            s.response_type_id == response_type_id and s.is_state_in_a_success_envelope
            for s in self.error_scenarios
        )

    def response_type(self, response_type_id: int) -> ResponseType | None:
        """The documented entry itself, for a caller that needs more than the
        slug -- `next_condition` in particular, which decides whether that slug
        is advice or only advice *in one case*."""
        for entry in self.response_types:
            if entry.id == response_type_id:
                return entry
        return None

    def param(self, name: str) -> ParamSpec | None:
        for p in self.params:
            if p.name == name:
                return p
        return None


def _plain(text: str) -> str:
    """Documentation text with its markdown backticks removed.

    The bundle wraps field and id references in backticks. They read as noise
    in an email, and nothing downstream renders markdown.
    """
    return (text or "").replace("`", "").strip()


#: Where a documented meaning stops stating the outcome and starts telling the
#: integrator what to do about it. Every one of the 41 meanings follows the same
#: shape: the outcome, then an em dash or a full stop, then guidance.
_OUTCOME_END = re.compile(r"\s+[\u2014\u2013-]\s+|(?<=\.)\s+")


def _outcome_only(text: str) -> str:
    """The outcome a documented meaning states, without the guidance after it.

    "Districts could not be fetched. The envelope still carries `status: 0`, so
    branch on this id rather than on `status`." becomes "Districts could not be
    fetched." -- true, complete, and free of an instruction addressed to
    somebody writing the integration rather than reading the reply.
    """
    plain = _plain(text)
    return _OUTCOME_END.split(plain, maxsplit=1)[0].strip() if plain else plain


@dataclass(frozen=True, slots=True)
class ResponseField:
    """One documented field of a success response, and its children.

    The bundle ships a full response reference per endpoint -- name, type,
    description and a worked example for each field, nested one level for
    objects -- and the loader parsed past all of it. `DocumentedData` carries
    the *shape* of `data` for `RESPONSE.DATA_SHAPE` to compare against; this
    carries what each field **means**, which is what answers "what does
    `last_used_okekey` tell me?" without a person reading the page.

    Deliberately a projection, never a schema: the same rule `DocumentedData`
    records applies here. One worked example proves a field is documented; its
    absence proves nothing.
    """

    name: str
    type_name: str = ""
    description: str = ""
    example: Any | None = None
    children: tuple[ResponseField, ...] = ()

    def walk(self) -> Iterator[ResponseField]:
        """This field and every field beneath it, depth first."""
        yield self
        for child in self.children:
            yield from child.walk()


#: ``if `data.reason` is 'Please complete bank eKYC…'`` -- the one documented
#: shape a conditional next-step is written in. Straight and curly quotes both,
#: because a documentation tool autocorrects one into the other and nobody
#: notices until the rule stops firing.
_NEXT_CONDITION = re.compile(
    r"\bif\s+`(?P<field>[\w.]+)`\s+is\s+['\u2018\u2019\"\u201c\u201d](?P<value>[^'\u2018\u2019\"\u201c\u201d]+)",
    re.IGNORECASE,
)


@dataclass(frozen=True, slots=True)
class ResponseType:
    """One documented ``response_type_id`` for one endpoint.

    The bundle carries 41 of these across 25 endpoints and nothing read them,
    so every response verdict was answered from a **global** sixteen-code table
    plus nine hand-transcribed Guide codes -- while the documentation knew, per
    endpoint, what each id means and what to do next.
    """

    id: int
    meaning: str
    #: The endpoint slug the documentation says to call next. 31 of the 41
    #: entries carry one, which together form a documented sequencing graph.
    next_slug: str = ""

    @property
    def next_condition(self) -> tuple[str, str] | None:
        """``(field path, expected value)`` where the next step is conditional.

        **One of the 31 next-steps is not unconditional and reading it as though
        it were mailed a partner the wrong instruction on 2026-09-16.**
        `aeps-fingpay-daily-auth`'s 1714 reads: *"Daily KYC failed — if
        `data.reason` is 'Please complete bank eKYC to process the transaction.',
        re-run the full eKYC from Send OTP"*. The `next` is what to do **in that
        one case**; for every other reason behind a failed daily KYC, re-running
        the whole eKYC is wrong and expensive advice.

        Parsed rather than listed, so a second conditional added upstream is
        caught instead of being silently read as unconditional. Deliberately
        narrow: it matches only the exact shape the documentation uses, a
        backticked field path followed by ``is`` and a quoted value. Anything
        else returns ``None`` and the caller treats the step as unconditional,
        which is the behaviour every other entry needs.
        """
        match = _NEXT_CONDITION.search(self.meaning)
        if match is None:
            return None
        return match.group("field"), match.group("value")


@dataclass(frozen=True, slots=True)
class ErrorScenario:
    """A documented failure shape for one endpoint, with its example.

    136 of these across 59 endpoints. The example is what makes them useful:
    it says whether the failure arrives as an HTTP status or inside an HTTP
    200, and which ``status`` / ``response_type_id`` it carries.
    """

    scenario: str
    http_status: int | None = None
    body_status: int | None = None
    response_type_id: int | None = None

    @property
    def is_state_in_a_success_envelope(self) -> bool:
        """A non-success outcome the platform reports with ``status: 0``.

        `bbps-district-discome`'s 2434 is the clearest: *"Districts could not
        be fetched. The envelope still carries `status: 0`, so branch on this
        id rather than on `status`."* Fifteen of the 136 scenarios are this
        shape, and reporting one as a fault against `expected: 0` would tell a
        partner their working call had failed -- the same mistake the
        `informational` flag was added for.

        Derived from the example rather than from the prose, so it is a fact
        about the documentation and not a reading of it.
        """
        return self.body_status == 0


@dataclass(frozen=True, slots=True)
class StatusCode:
    code: int
    scope: str  # "http" | "transaction"
    meaning: str
    #: A non-zero code that reports **state**, not a fault the partner must fix.
    #: `1295 "This service already exist for the user code"` is the case that
    #: forced it: the engine reported it as `expected='0'`, so a reply told a
    #: partner their already-working activation had failed.
    informational: bool = False
    #: What to tell the **partner**, where that differs from `meaning`.
    #: `meaning` is written for whoever is reading the diagnosis and carries
    #: operator detail -- "read data.service_status_desc" -- which has no place
    #: in a support reply. Empty means the two audiences want the same sentence.
    partner_note: str = ""
    #: The code is generic and the real cause travels **inside the response**
    #: (`461` -> `invalid_params`). Where that key is absent from what the
    #: partner pasted and no rule could name a cause, the reply asks for the
    #: raw response body specifically -- see `aggregation._asks`.
    cause_in_response: bool = False
    #: Where this code's meaning comes from. `DOCUMENTATION` for the sixteen in
    #: the published bundle's `topics.errors`; `GUIDE` for the nine in
    #: `config/production_status_codes.json`, which were transcribed by hand
    #: from `docs/API_Integration_Guide.txt`'s own worked failure responses.
    #:
    #: The distinction is not cosmetic. A `DOCUMENTATION` finding can cite a
    #: page a partner may be linked to; a `GUIDE` one cannot, and saying
    #: otherwise dressed a hand transcription up as published documentation.
    authority: RuleAuthority = RuleAuthority.DOCUMENTATION


@dataclass(frozen=True, slots=True)
class ErrorCodeTable:
    codes: tuple[StatusCode, ...] = ()

    def http(self, code: int) -> StatusCode | None:
        for entry in self.codes:
            if entry.scope == "http" and entry.code == code:
                return entry
        return None

    def transaction(self, code: int) -> StatusCode | None:
        for entry in self.codes:
            if entry.scope == "transaction" and entry.code == code:
                return entry
        return None
