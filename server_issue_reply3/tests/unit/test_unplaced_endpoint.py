"""An endpoint we could not place is recorded, not silently absorbed.

Every endpoint-scoped rule needs the spec -- the documented method, the
parameter set, the response table -- so when a path resolves to nothing they all
fall silent *at once*. The reply that goes out is thinner than one for the same
ticket on a known path, and until now nothing in the run said which it was. An
operator reading `runs.log` could not tell "we checked and found nothing wrong"
from "we could not check".

This changes no verdict. It is a line in the operator log -- and, since
2026-09-24, `SEND_BLOCKED_ENDPOINT_UNPLACED` in the send gate.

The two silences matter as much as the signal: a thread that named no path has
nothing to place (and `skipped_no_request_evidence` already owns the empty
case), and one whose endpoint came from the text rather than the URL resolved
fine -- a console screenshot naming the endpoint is not a gap.
"""

from __future__ import annotations

from app.apidocs.registry import EndpointRegistry
from app.diagnosis.context import build_context
from app.pipeline.orchestrator import _unplaced_endpoint
from tests.conftest import make_prod_profile, make_request

REGISTRY = EndpointRegistry.load("knowledge/eps_bundle.json")


def _context(url: str):
    return build_context(
        request=make_request(url=url, method="POST"),
        profile=make_prod_profile(),
        registry=REGISTRY,
    )


def test_an_undocumented_path_is_recorded():
    context = _context("https://api.eko.in:25002/ekoicici/v3/tools/kyc/no-such-endpoint")
    assert context.endpoint is None, "premise: this path is not documented"
    note = _unplaced_endpoint(context)
    assert note is not None
    assert "no-such-endpoint" in note
    assert "stayed silent" in note


def test_a_documented_path_is_not_recorded():
    context = _context("https://api.eko.in:25002/ekoicici/v3/tools/kyc/fetch-pan")
    assert context.endpoint is not None, "premise: fetch-pan is documented"
    assert _unplaced_endpoint(context) is None


def test_a_retired_path_is_not_recorded():
    """Phase C's aliases resolve it, so there is no gap to report. This is the
    test that ties the two changes together: without the alias map this path
    would resolve to nothing and earn a degradation."""
    context = _context("https://api.eko.in:25002/ekoicici/v3/tools/kyc/rc-verification")
    assert context.endpoint is not None, "premise: the alias resolves it"
    assert _unplaced_endpoint(context) is None


def test_no_url_at_all_is_not_recorded():
    """A response-only ticket is the most valuable shape there is and names no
    path. Reporting a gap there would be noise on every one of them."""
    assert _unplaced_endpoint(_context("")) is None


def test_a_bare_base_url_is_not_recorded():
    """A base URL with nothing after the version prefix names no endpoint."""
    assert _unplaced_endpoint(_context("https://api.eko.in:25002/ekoicici/v3/")) is None
