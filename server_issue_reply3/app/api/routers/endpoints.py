"""``/endpoints`` -- the documented EPS endpoints, as the engine sees them.

Served because "what does this system think it knows?" is a question the
dashboard should be able to answer without an SSH session. It is the pinned
snapshot in ``knowledge/eps_bundle.json``, which is the same registry every rule
reads -- so a partner reply citing an endpoint and this listing cannot disagree.

It served an ``enumerates_parameters`` flag until 2026-09-21, for the Integration
Guide's entries, which stated one primary input rather than a whole parameter set.
The Guide layer is gone and the bundle enumerates every endpoint it carries, so the
flag was true on every row and said nothing.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Path, Query

from app.api.deps import Paging, State
from app.api.paging import Page
from app.api.problems import not_found
from app.api.schemas import EndpointOut
from app.apidocs.models import EndpointSpec

router = APIRouter(prefix="/endpoints", tags=["endpoints"])


def _to_endpoint(spec: EndpointSpec) -> EndpointOut:
    return EndpointOut(
        slug=spec.slug,
        name=spec.name,
        method=spec.method,
        path=spec.path,
        summary=spec.summary,
        category=spec.category,
        docs_url=spec.docs_url,
        required_headers=[header.name for header in spec.required_headers()],
        # Location included, because "required" means a different act for a
        # path parameter than for a body field -- which is the whole reason
        # `PAYLOAD.REQUIRED_FIELD`, `REQUIRED_QUERY_PARAM` and
        # `REQUIRED_PATH_PARAM` are three rules rather than one.
        required_params=[
            f"{param.name} ({param.location})" for param in spec.params if param.required
        ],
    )


@router.get("", response_model=Page[EndpointOut], summary="Documented endpoints")
def list_endpoints(
    state: State,
    paging: Paging,
    q: Annotated[
        str | None, Query(max_length=120, description="substring of slug, name or path")
    ] = None,
    category: Annotated[str | None, Query(max_length=80)] = None,
) -> Page[EndpointOut]:
    specs = list(state.registry().endpoints())
    if category:
        specs = [spec for spec in specs if spec.category.lower() == category.lower()]
    if q:
        needle = q.lower()
        specs = [
            spec
            for spec in specs
            if needle in spec.slug.lower()
            or needle in spec.name.lower()
            or needle in spec.path.lower()
        ]
    specs.sort(key=lambda spec: (spec.category, spec.slug))
    window = specs[paging.offset : paging.offset + paging.limit]
    return Page.build(
        [_to_endpoint(spec) for spec in window],
        total=len(specs),
        page=paging.page,
        page_size=paging.page_size,
    )


@router.get("/{slug}", response_model=EndpointOut, summary="One documented endpoint")
def get_endpoint(
    state: State, slug: Annotated[str, Path(min_length=1, max_length=120)]
) -> EndpointOut:
    for spec in state.registry().endpoints():
        if spec.slug == slug:
            return _to_endpoint(spec)
    raise not_found(f"no documented endpoint with slug {slug!r} in this snapshot")
