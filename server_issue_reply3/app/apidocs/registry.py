"""The endpoint registry: deterministic, offline lookup of documented API facts.

The engine never asks a model "is this endpoint valid?". It asks this registry,
which answers from a pinned local snapshot or says it does not know.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from app.apidocs import field_expectations, field_values, path_aliases, recipes, topics
from app.apidocs.field_expectations import FieldExpectationTable
from app.apidocs.field_values import FieldValueTable
from app.apidocs.models import (
    DocumentedData,
    EndpointSpec,
    ErrorCodeTable,
    ErrorScenario,
    HeaderSpec,
    ParamSpec,
    ResponseField,
    ResponseType,
    StatusCode,
)
from app.apidocs.topics import TopicTable
from app.domain.errors import DocumentationError

#: Documented length constraints are stated in prose, e.g. "(max 20 characters)".
#: Only an explicit statement counts -- nothing is inferred.
_MAX_LEN = re.compile(r"max(?:imum)?\s+(\d+)\s+characters", re.IGNORECASE)


def config_digest(paths: tuple[Path, ...] | None = None) -> str:
    """Eight hex characters over the reviewed config files that change verdicts.

    Over their *content* -- parsed and re-serialised with sorted keys, as `bundle_sha256` does --
    so reformatting a file is not a knowledge change. A missing file is part of the digest too:
    running without one is a different configuration.
    """
    import hashlib

    from app.apidocs import status_codes

    chosen = paths if paths is not None else (
        field_expectations.DEFAULT_PATH,
        field_values.DEFAULT_PATH,
        path_aliases.DEFAULT_PATH,
        status_codes.DEFAULT_PATH,
    )
    digest = hashlib.sha256()
    for path in chosen:
        try:
            raw = Path(path).read_text(encoding="utf-8")
        except FileNotFoundError:
            material = "absent"
        else:
            try:
                material = json.dumps(json.loads(raw), sort_keys=True, separators=(",", ":"))
            except json.JSONDecodeError:
                material = raw
        digest.update(f"{Path(path).name}\0{material}\0".encode())
    return digest.hexdigest()[:8]


def pin_path(snapshot: Path) -> Path:
    """Where the snapshot's hash is kept: beside it, never inside it."""
    return snapshot.with_name(f"{snapshot.stem}.sha256")


def _verify_pin(snapshot: Path, payload: Any, bundle: Any) -> None:
    """Fail closed unless the snapshot hashes to the pin kept **beside** it.

    The snapshot is the canonical EPS knowledge and a committed file, which is what makes a
    diagnosis reproducible -- and also what makes it a file somebody can open and edit, and a
    hand-edited fact reaching a partner is exactly what the review gates elsewhere exist to stop.

    **Two holes until 2026-09-22 (M2).** The hash lived *inside* the JSON envelope it guards, so
    one edit could change a fact and its hash together; and an absent hash meant no check at all,
    on the theory that such a snapshot was old rather than tampered with. `test_snapshot_pin.py`
    already asserted the committed snapshot always carries one, so the lenient branch protected
    no legitimate file -- it only let a stripped one through. Now the pin is its own file
    (`knowledge/eps_bundle.sha256`), written by `snapshot_docs.py` alongside the snapshot, and
    both a missing pin and a disagreement with the embedded copy are refusals.
    """
    from app.apidocs.snapshot import bundle_sha256

    pin = pin_path(snapshot)
    try:
        pinned = pin.read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        pinned = ""
    if not pinned:
        raise DocumentationError(
            f"snapshot at {snapshot} has no pin at {pin}. Refusing to load unverified "
            "documentation. Re-run: python scripts/snapshot_docs.py"
        )
    actual = bundle_sha256(bundle)
    if actual != pinned:
        raise DocumentationError(
            f"snapshot at {snapshot} does not match its recorded hash "
            f"(recorded {pinned} in {pin.name}, computed {actual}). The file has been edited by "
            "hand, or written by a different tool. Re-run: python scripts/snapshot_docs.py"
        )
    embedded = payload.get("snapshot_sha256") if isinstance(payload, dict) else None
    if embedded and embedded != pinned:
        raise DocumentationError(
            f"snapshot at {snapshot} carries a hash that disagrees with {pin.name}. "
            "Re-run: python scripts/snapshot_docs.py"
        )


def _response_fields(raw: Any) -> tuple[ResponseField, ...]:
    """The documented response reference, nested one level as the bundle nests it.

    Recursive because `data` carries `children`, and a documented field two
    levels down (`address.city` on `pan-advanced`) is as documented as one at
    the top. Depth is whatever the bundle ships; nothing here caps it.
    """
    if not isinstance(raw, list):
        return ()
    fields: list[ResponseField] = []
    for entry in raw:
        if not isinstance(entry, dict) or not entry.get("name"):
            continue
        fields.append(
            ResponseField(
                name=str(entry.get("name", "")),
                type_name=str(entry.get("type", "")),
                description=str(entry.get("description", "")),
                example=entry.get("example"),
                children=_response_fields(entry.get("children")),
            )
        )
    return tuple(fields)


def _normalise_path(path: str) -> str:
    path = path.strip()
    if not path.startswith("/"):
        path = f"/{path}"
    if len(path) > 1 and path.endswith("/"):
        path = path[:-1]
    return path


#: One ``{placeholder}`` segment in a documented path.
_PATH_PARAM = re.compile(r"\{[^/{}]+\}")


def _template_pattern(path: str) -> re.Pattern[str]:
    """A documented path with ``{params}`` compiled to match a real URL path.

    A parameter matches one non-empty segment and never a ``/``: without that,
    ``/refund/{tid}`` would swallow ``/refund/123/otp``, which is a *different*
    documented endpoint.
    """
    parts = []
    for segment in path.split("/"):
        if _PATH_PARAM.fullmatch(segment):
            parts.append(r"[^/]+")
        else:
            parts.append(re.escape(segment))
    return re.compile("^" + "/".join(parts) + "$", re.IGNORECASE)


def template_for(path: str, endpoints: Iterable[EndpointSpec]) -> str | None:
    """The documented path template `path` resolves to, or ``None``.

    A literal documented path wins over a template, for the same reason
    `EndpointRegistry.resolve_path` prefers one: `/refund/{tid}` must not claim
    a path that is documented in its own right.

    Exists because comparing **literal** paths reads two calls to one endpoint
    as two endpoints. 43 of the 101 documented paths carry a `{param}`, so
    `/sender/9999999999` and `/sender/8888888888` are one documented call with
    two parameter values -- the "works for this biller, fails for that one"
    shape, on a templated endpoint. Anything counting endpoints has to ask the
    documentation what an endpoint *is*.
    """
    target = (path.rstrip("/") or "/").lower()
    templated: list[str] = []
    for spec in endpoints:
        documented = spec.path.rstrip("/") or "/"
        if documented.lower() == target:
            return documented
        if _PATH_PARAM.search(documented):
            templated.append(documented)
    for documented in templated:
        if _template_pattern(documented).match(target):
            return documented
    return None


class EndpointRegistry:
    """Documented endpoints, indexed by path.

    Lookup is **by path only**. Resolving by (path, method) would be a subtle
    bug: a partner using GET on a POST endpoint would resolve to nothing, and
    we would report "endpoint unconfirmed" instead of "wrong HTTP method".

    **Paths carrying parameters are matched by template, and 43 of the 101
    documented endpoints have one.** A partner calls
    ``/admin/network/agent/36855003/aeps-fingpay/activate``; the documentation
    says ``/admin/network/agent/{user_code}/aeps-fingpay/activate``. String
    equality can never join those, so every DMT sender call, every PPI call and
    every AePS customer call resolved to nothing -- reported as "we cannot
    confirm this endpoint", which then suppressed the method check and the body
    check as well, because both are answered from the spec. A literal path is
    still tried first and always wins; a template is the fallback.
    """

    def __init__(
        self,
        endpoints: tuple[EndpointSpec, ...],
        error_codes: ErrorCodeTable,
        docs_version: str,
    ) -> None:
        self._endpoints = endpoints
        self._by_path: dict[str, list[EndpointSpec]] = {}
        for spec in endpoints:
            self._by_path.setdefault(_normalise_path(spec.path), []).append(spec)
        for specs in self._by_path.values():
            specs.sort(key=lambda s: (s.method, s.slug))
        # Fewest parameters first, then the longer path, then alphabetically:
        # the most specific template wins and the order is total, so a URL that
        # two templates could match resolves the same way on every run.
        self._templates: tuple[tuple[re.Pattern[str], str], ...] = tuple(
            sorted(
                (
                    (_template_pattern(path), path)
                    for path in self._by_path
                    if _PATH_PARAM.search(path)
                ),
                key=lambda item: (
                    len(_PATH_PARAM.findall(item[1])),
                    -len(item[1]),
                    item[1],
                ),
            )
        )
        self.error_codes = error_codes
        self.docs_version = docs_version
        #: The bundle's topic pages — auth, environments, pricing, getting
        #: started. Empty unless `from_bundle` filled it, so a registry built
        #: from a hand-made fixture answers nothing extra, exactly like the two
        #: reviewed tables below.
        self.topics = TopicTable()
        #: The documented multi-step flows. Answers how often a step is
        #: done; never produces a finding of its own.
        self.recipes = recipes.RecipeTable()
        #: Retired paths -> documented paths. Consulted by `resolve_path`
        #: **last**, so it can never shadow a path the bundle carries.
        self.path_aliases = path_aliases.PathAliasTable({})
        #: Reviewed per-field expectations. Empty unless `load` filled it, so a
        #: registry built straight from a bundle in a test says nothing extra.
        self.field_expectations = FieldExpectationTable()
        #: Reviewed accepted values, and other known causes of one status code
        #: per endpoint. Empty unless `load` filled it, for the same reason.
        self.field_values = FieldValueTable()

    # -- construction ------------------------------------------------------
    @classmethod
    def from_bundle(cls, raw: dict[str, Any]) -> EndpointRegistry:
        endpoints: list[EndpointSpec] = []
        for api in raw.get("apis", []):
            endpoints.append(
                EndpointSpec(
                    slug=api.get("slug", ""),
                    name=api.get("name", ""),
                    method=(api.get("method") or "").upper(),
                    path=_normalise_path(api.get("path", "")),
                    summary=api.get("summary", ""),
                    docs_url=api.get("docsUrl", ""),
                    category=api.get("category", ""),
                    sample_request=tuple(
                        sorted((api.get("sampleRequest") or {}).items())
                    ),
                    headers=tuple(
                        HeaderSpec(
                            name=h.get("name", ""),
                            required=bool(h.get("required")),
                            description=h.get("description", ""),
                            example=h.get("example"),
                        )
                        for h in api.get("headers", [])
                    ),
                    # **Every** parameter, wherever the documentation puts it.
                    # Filtering to `in == "body"` discarded 98 required
                    # parameters across 59 of the 101 endpoints: all 45 path
                    # parameters and all 88 query parameters. Every one of the
                    # 30 GET endpoints was therefore unvalidatable on the
                    # payload side -- `bbps-fetch-bill` documents eight
                    # required parameters and all eight are query parameters,
                    # so a partner who sent one of them was told about none.
                    params=tuple(
                        ParamSpec(
                            name=p.get("name", ""),
                            type_name=(p.get("type") or "").lower(),
                            required=bool(p.get("required")),
                            description=p.get("description", ""),
                            example=p.get("example"),
                            max_length=_documented_max_length(p.get("description", "")),
                            location=_location(p),
                        )
                        for p in api.get("requestParams", [])
                    ),
                    parameters_vary=_parameters_vary(api),
                    response_types=tuple(_response_types(api)),
                    error_scenarios=tuple(_error_scenarios(api)),
                    success_response_type_id=_success_response_type(api),
                    documented_data=_documented_data(api),
                    description=str(api.get("description", "")),
                    best_for=str(api.get("bestFor", "")),
                    response_fields=_response_fields(api.get("responseFields")),
                    product_id=str(api.get("productId", "")),
                    product_name=str(api.get("productName", "")),
                    relevance=str(api.get("relevance", "")),
                )
            )

        codes = tuple(
            StatusCode(
                code=int(entry["code"]),
                scope=str(entry.get("scope", "http")),
                meaning=str(entry.get("meaning", "")),
            )
            for entry in raw.get("topics", {}).get("errors", {}).get("codes", [])
            if isinstance(entry.get("code"), int)
        )

        version = str(raw.get("meta", {}).get("bundleVersion", "unknown"))
        registry = cls(tuple(endpoints), ErrorCodeTable(codes), version)
        # The same `topics` block the codes above came out of. Read once, here,
        # rather than by each consumer: `ErrorCodeTable` stays the only code
        # table in the process, and `topics` carries the four pages it is not.
        registry.topics = topics.from_bundle(raw)
        registry.recipes = recipes.from_bundle(raw)
        return registry

    @classmethod
    def load(cls, path: Path | str) -> EndpointRegistry:
        snapshot = Path(path)
        if not snapshot.exists():
            raise DocumentationError(
                f"documentation snapshot not found at {snapshot}. "
                "Run: python scripts/snapshot_docs.py"
            )
        try:
            payload = json.loads(snapshot.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise DocumentationError(f"snapshot at {snapshot} is corrupt: {exc}") from exc
        bundle = payload.get("bundle", payload)
        _verify_pin(snapshot, payload, bundle)
        registry = cls.from_bundle(bundle)
        registry.field_expectations = field_expectations.load()
        registry.field_values = field_values.load()
        registry.path_aliases = path_aliases.load(normalise=_normalise_path)
        # M3: the version a verdict is recorded against has to name everything that decided it.
        # It named the bundle alone, while these four reviewed files change verdicts too -- flip
        # one entry to `reviewed: true` and every reply changed while every stored row and
        # dashboard entry read the same version. `<bundle>+<config digest>`, the shape the
        # Guide-era `<bundle>+<guide>` had. It is folded into `diagnosis_id`, so a config change
        # re-diagnoses once, exactly as a bundle refresh already does.
        registry.docs_version = f"{registry.docs_version}+{config_digest()}"
        return registry

    # -- lookup ------------------------------------------------------------
    def resolve_path(self, path: str) -> tuple[EndpointSpec, ...]:
        """Every documented endpoint at this path, regardless of method."""
        if not path:
            return ()
        target = _normalise_path(path)
        found = self._by_path.get(target)
        if found:
            return tuple(found)
        lowered = target.lower()
        for known, specs in sorted(self._by_path.items()):
            if known.lower() == lowered:
                return tuple(specs)
        for pattern, documented in self._templates:
            if pattern.match(target):
                return tuple(self._by_path[documented])
        # Last, and only now. A retired path resolves to the endpoint that
        # replaced it so the method and payload checks have a contract to work
        # against -- a partner on an old URL used to get a visibly thinner reply
        # for a reason nothing in it explained. Placed after every other attempt
        # so an alias cannot shadow a path the bundle actually documents, and it
        # asserts nothing about whether the old path still routes.
        documented = self.path_aliases.documented_for(target)
        if documented is not None and (aliased := self._by_path.get(documented)):
            return tuple(aliased)
        return ()

    def by_name(self, name: str) -> EndpointSpec | None:
        """The documented endpoint with this exact name, if there is one.

        Used to turn "call the Get States API" into a command the partner can
        run: the name is what the *other* field's documentation calls it, so
        this is the only join between the two.
        """
        for spec in self._endpoints:
            if spec.name.strip().lower() == name.strip().lower():
                return spec
        return None

    def endpoints(self) -> tuple[EndpointSpec, ...]:
        """Every documented endpoint, for callers that match on text rather than
        path -- see :mod:`app.apidocs.identify`."""
        return self._endpoints

    def documented_methods(self, path: str) -> tuple[str, ...]:
        return tuple(sorted({spec.method for spec in self.resolve_path(path)}))

    def lookup(self, path: str, method: str | None) -> EndpointSpec | None:
        """Best spec for this path, preferring one matching ``method``."""
        specs = self.resolve_path(path)
        if not specs:
            return None
        if method:
            wanted = method.upper()
            for spec in specs:
                if spec.method == wanted:
                    return spec
        return specs[0]

    def __len__(self) -> int:
        return len(self._endpoints)



def _response_types(api: dict[str, Any]) -> list[ResponseType]:
    parsed: list[ResponseType] = []
    for entry in api.get("responseTypes") or []:
        code = entry.get("id")
        if not isinstance(code, int):
            continue
        parsed.append(
            ResponseType(
                id=code,
                meaning=str(entry.get("meaning") or ""),
                next_slug=str(entry.get("next") or ""),
            )
        )
    return parsed


def _error_scenarios(api: dict[str, Any]) -> list[ErrorScenario]:
    parsed: list[ErrorScenario] = []
    for entry in api.get("errorScenarios") or []:
        example = entry.get("example") if isinstance(entry.get("example"), dict) else {}
        parsed.append(
            ErrorScenario(
                scenario=str(entry.get("scenario") or ""),
                http_status=_as_int(entry.get("statusCode")),
                body_status=_as_int(example.get("status")),
                response_type_id=_as_int(example.get("response_type_id")),
            )
        )
    return parsed


def _success_response_type(api: dict[str, Any]) -> int | None:
    """The `response_type_id` of this endpoint's documented success response.

    `responseTypes` mixes success and failure ids with no flag between them, so
    without this a partner pasting a *successful* response was told it failed:
    `status: 1259` on `activate-aeps-fingpay` is "AePS Registration
    Successful". Named on 100 of the 101 endpoints.
    """
    sample = api.get("sampleSuccessResponse")
    if not isinstance(sample, dict):
        return None
    return _as_int(sample.get("response_type_id"))


def _documented_data(api: dict[str, Any]) -> DocumentedData:
    """The shape of `sampleSuccessResponse.data`, where the endpoint has one.

    92 of the 101 endpoints document a `data` object. Only two facts are taken
    from it, and both are facts about the *documentation* rather than readings
    of it: which keys it shows, and which of those it shows as a **non-empty
    list**. Nothing here treats the example as a schema -- an absent key means
    the example did not need it, which is why `RESPONSE.DATA_SHAPE` never
    reports one missing.

    `"data": {}` yields an empty `DocumentedData`, and that is load-bearing:
    `activate-user-service` documents exactly that, so an empty `data` there is
    the documented success and reporting it as a missing payload would tell a
    partner their working activation had returned nothing.
    """
    sample = api.get("sampleSuccessResponse")
    if not isinstance(sample, dict):
        return DocumentedData()
    data = sample.get("data")
    if not isinstance(data, dict) or not data:
        return DocumentedData()
    return DocumentedData(
        fields=tuple(sorted(data)),
        collections=tuple(
            sorted(
                key
                for key, value in data.items()
                if isinstance(value, list) and value
            )
        ),
    )


def _as_int(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


#: Locations the documentation uses. Anything else is treated as a body
#: parameter, which is what the bundle's own default was.
_LOCATIONS = ("body", "query", "path")


def _location(param: dict[str, Any]) -> str:
    stated = str(param.get("in") or "body").strip().lower()
    return stated if stated in _LOCATIONS else "body"


#: The documentation saying, in its own words, that it cannot enumerate the
#: parameter set. BBPS bill-fetch and pay both say the fields "vary by
#: operator" and name `Get Operator Parameters` as the source of truth.
#:
#: Detected from the text rather than kept in a hand-maintained list, because a
#: list is a second place to forget -- and this is the guard that stops
#: `PAYLOAD.UNDOCUMENTED_FIELD` reporting a field the operator legitimately
#: requires and the bundle simply does not know about.
_OPEN_PARAMETER_SET = re.compile(r"vary by operator|additional paramet", re.IGNORECASE)


def _parameters_vary(api: dict[str, Any]) -> bool:
    haystack = " ".join(
        [str(api.get("description") or ""), str(api.get("summary") or "")]
        + [str(p.get("description") or "") for p in api.get("requestParams") or []]
    )
    return bool(_OPEN_PARAMETER_SET.search(haystack))


def _documented_max_length(description: str) -> int | None:
    match = _MAX_LEN.search(description or "")
    return int(match.group(1)) if match else None
