from __future__ import annotations

import json

import pytest

from app.apidocs.registry import EndpointRegistry
from app.apidocs.source import LocalFileSource, validate_bundle
from app.domain.errors import DocumentationError


def test_resolves_documented_endpoint(registry):
    spec = registry.lookup("/tools/kyc/pan-advanced", "POST")
    assert spec is not None
    assert spec.method == "POST"
    assert {h.name for h in spec.required_headers()} == {
        "developer_key",
        "secret-key",
        "secret-key-timestamp",
        "content-type",
    }
    assert {p.name for p in spec.required_params()} == {"initiator_id", "pan", "name"}


def test_documented_max_length_is_read_from_the_description(registry):
    spec = registry.lookup("/tools/kyc/pan-advanced", "POST")
    assert spec.param("client_ref_id").max_length == 20
    # Nothing is invented where the docs are silent.
    assert spec.param("pan").max_length is None


def test_path_lookup_ignores_method_so_wrong_verbs_still_resolve(registry):
    """Resolving by (path, method) would mask a wrong-method error as an
    unknown endpoint."""
    assert registry.lookup("/tools/kyc/pan-advanced", "GET") is not None
    assert registry.documented_methods("/tools/kyc/pan-advanced") == ("POST",)


def test_trailing_slash_and_case_are_tolerated(registry):
    assert registry.resolve_path("/tools/kyc/pan-advanced/")
    assert registry.resolve_path("/TOOLS/KYC/PAN-ADVANCED")


class TestTemplatedPaths:
    """43 of the 101 documented endpoints carry a ``{param}`` in the path.

    String equality can never join ``/agent/36855003/…`` to
    ``/agent/{user_code}/…``, so every one of them resolved to nothing --
    reported as "we cannot confirm this endpoint", which then suppressed the
    method check and the body check too, because both are answered from the
    spec.
    """

    @staticmethod
    def _registry():
        return EndpointRegistry.from_bundle(
            {
                "apis": [
                    {
                        "slug": "activate",
                        "method": "PUT",
                        "path": "/admin/network/agent/{user_code}/aeps-fingpay/activate",
                    },
                    {"slug": "refund", "method": "POST", "path": "/payment/refund/{tid}"},
                    {"slug": "refund-otp", "method": "POST", "path": "/payment/refund/{tid}/otp"},
                    {"slug": "literal", "method": "GET", "path": "/payment/refund/summary"},
                ]
            }
        )

    def test_a_value_in_the_path_resolves_to_its_template(self):
        found = self._registry().resolve_path(
            "/admin/network/agent/36855003/aeps-fingpay/activate"
        )
        assert [spec.slug for spec in found] == ["activate"]

    def test_a_parameter_never_swallows_a_slash(self):
        """`/refund/{tid}` must not claim `/refund/123/otp`, a different API."""
        registry = self._registry()
        assert [s.slug for s in registry.resolve_path("/payment/refund/123")] == ["refund"]
        assert [s.slug for s in registry.resolve_path("/payment/refund/123/otp")] == [
            "refund-otp"
        ]

    def test_a_literal_path_wins_over_a_template(self):
        found = self._registry().resolve_path("/payment/refund/summary")
        assert [spec.slug for spec in found] == ["literal"]

    def test_the_method_comes_from_the_matched_template(self):
        spec = self._registry().lookup(
            "/admin/network/agent/36855003/aeps-fingpay/activate", None
        )
        assert spec is not None and spec.method == "PUT"

    def test_a_wrong_number_of_segments_still_resolves_to_nothing(self):
        registry = self._registry()
        assert registry.resolve_path("/admin/network/agent/36855003/activate") == ()
        assert registry.resolve_path("/payment/refund") == ()


def test_unknown_endpoint_returns_none_not_a_guess(registry):
    assert registry.lookup("/tools/kyc/does-not-exist", "POST") is None
    assert registry.documented_methods("/tools/kyc/does-not-exist") == ()


def test_error_code_table_matches_documentation(registry):
    assert "secret-key" in registry.error_codes.http(403).meaning
    assert "URL" in registry.error_codes.http(404).meaning
    assert "method" in registry.error_codes.http(405).meaning.lower()
    assert "Content-Type" in registry.error_codes.http(415).meaning
    assert registry.error_codes.transaction(463).meaning == "User not found."
    assert registry.error_codes.http(999) is None


def test_docs_version_is_recorded(registry):
    assert registry.docs_version == "test-fixture-1"


def test_missing_snapshot_names_the_fix(tmp_path):
    with pytest.raises(DocumentationError, match="snapshot_docs.py"):
        EndpointRegistry.load(tmp_path / "absent.json")


def test_corrupt_snapshot_is_a_typed_error(tmp_path):
    path = tmp_path / "bad.json"
    path.write_text("{not json", encoding="utf-8")
    with pytest.raises(DocumentationError, match="corrupt"):
        EndpointRegistry.load(path)


@pytest.mark.parametrize(
    "payload, expected",
    [
        ([], "must be a JSON object"),
        ({"meta": {}}, "missing top-level keys"),
        # `recipes` joined the required set on 2026-09-22, when the sequencing
        # rule started reading step cadence out of it. A bundle without it is a
        # bundle this build cannot answer "how often" from, and silently
        # degrading to "the documentation does not say" would look identical to
        # a step the documentation genuinely leaves open.
        ({"meta": {}, "topics": {}, "apis": [{}]}, "missing top-level keys"),
        ({"meta": {}, "topics": {}, "apis": [], "recipes": []}, "non-empty list"),
    ],
)
def test_bundle_shape_is_validated_loudly(payload, expected):
    with pytest.raises(DocumentationError, match=expected):
        validate_bundle(payload)


def test_local_file_source_validates(tmp_path):
    path = tmp_path / "b.json"
    path.write_text(json.dumps({"meta": {}, "topics": {}, "apis": []}), encoding="utf-8")
    with pytest.raises(DocumentationError):
        LocalFileSource(str(path)).fetch()


class TestAPathOnlyRequestResolvesItsEndpoint:
    """Live thread ``1a05c7c63de1155f``: the partner pasted
    ``Request: GET /ekoicici/v1/customer/payment/bbps/bill?…`` and never
    repeated the base URL they configured months ago.

    `parsed_url` returns `None` without a hostname, so `_endpoint_path` gave up
    and the status was `MISSING` -- which `METHOD.MATCH` reads as "no URL at
    all" and stays silent about, while every payload rule needs the spec. The
    environment gate already read that same path and classified the ticket
    production; only endpoint resolution did not.
    """

    @staticmethod
    def _context(profile, url, method="GET"):
        """The **real** pinned bundle, not the three-endpoint fixture.

        These tests are about resolving genuinely documented paths, and the
        shared `registry` fixture holds three PAN endpoints. Still offline and
        still deterministic: `knowledge/eps_bundle.json` is a pinned snapshot.
        """
        from app.apidocs.registry import EndpointRegistry
        from app.diagnosis.context import build_context
        from tests.conftest import make_request

        return build_context(
            request=make_request(url=url, method=method),
            profile=profile,
            registry=EndpointRegistry.load("knowledge/eps_bundle.json"),
        )

    def test_a_host_less_path_resolves(self, profile):
        from app.domain.enums import ValidationStatus

        context = self._context(
            profile, "/ekoicici/v1/customer/payment/bbps/bill?initiator_id=6000030224"
        )
        assert context.endpoint is not None
        assert context.endpoint.slug == "bbps-fetch-bill"
        assert context.endpoint_status is ValidationStatus.VALID
        assert context.endpoint_path == "/customer/payment/bbps/bill"

    def test_a_path_with_no_version_prefix_at_all_resolves(self, profile):
        """The registry's own documented paths carry no prefix, so a partner who
        pasted only the endpoint still resolves. Returning `None` made the
        status `MISSING`; a path we cannot place is honestly `UNCONFIRMED`."""
        context = self._context(profile, "/tools/kyc/pan-advanced", method="POST")
        assert context.endpoint is not None
        assert context.endpoint.slug == "pan-advanced"

    def test_an_unplaceable_path_is_unconfirmed_not_missing(self, profile):
        from app.domain.enums import ValidationStatus

        context = self._context(profile, "/not/an/eko/endpoint")
        assert context.endpoint is None
        assert context.endpoint_status is ValidationStatus.UNCONFIRMED

    def test_no_url_at_all_is_still_missing(self, profile):
        from app.domain.enums import ValidationStatus

        context = self._context(profile, None)
        assert context.endpoint_status is ValidationStatus.MISSING

    def test_the_method_is_now_judged_on_a_host_less_path(self, profile):
        """The point of the change: `MISSING` suppressed the method check, so a
        partner who pasted a real path and the wrong verb was told nothing."""
        from app.apidocs.registry import EndpointRegistry
        from app.diagnosis.context import build_context
        from app.diagnosis.engine import diagnose
        from app.diagnosis.registry import production_registry
        from app.partners.models import PartnerCredentials
        from tests.conftest import make_prod_profile, make_request

        # `/ekoicici/` classifies the ticket production, so it must be judged by
        # the production profile -- otherwise the engine's environment gate
        # refuses the whole thing before any rule runs, which is what it is for.
        context = build_context(
            request=make_request(
                url="/ekoicici/v1/customer/payment/bbps/bill", method="POST"
            ),
            profile=make_prod_profile(PartnerCredentials()),
            registry=EndpointRegistry.load("knowledge/eps_bundle.json"),
        )
        assert context.environment.is_production
        assert context.endpoint is not None and context.endpoint.slug == "bbps-fetch-bill"
        result = diagnose(context, production_registry())
        issue = result.by_rule("METHOD.MATCH")
        assert issue, "the method must now be judged"
        assert issue[0].expected_value.startswith("GET")


def test_a_named_endpoint_beats_an_unresolvable_url(profile):
    """Found in review. Returning the raw path instead of `None` also disabled
    `build_context`'s fallback to the endpoint the partner *named*, which was
    gated on `endpoint_path in (None, "/")`.

    So a gateway or proxy URL beat the endpoint identified from a screenshot,
    and the method and every payload check went silent again -- the exact
    suppression the change was meant to lift. The fallback is now tried
    whenever the URL did not *resolve*, not only when it was absent.
    """
    from app.apidocs.registry import EndpointRegistry
    from app.diagnosis.context import build_context
    from app.domain.models import NormalizedRequest

    context = build_context(
        request=NormalizedRequest.build(
            url="https://gateway.partner.example/proxy/eko/pan",
            method="POST",
            identified_endpoint_path="/tools/kyc/pan-advanced",
            # Named outright. Since H8 a prose match may not override a stated
            # path -- see the test below.
            identified_endpoint_basis="slug",
        ),
        profile=profile,
        registry=EndpointRegistry.load("knowledge/eps_bundle.json"),
    )
    assert context.endpoint is not None
    assert context.endpoint.slug == "pan-advanced"
    assert context.endpoint_from_text
    assert context.stated_endpoint_path  # the partner's own path is kept


@pytest.mark.parametrize("basis", ["summary", "name", ""])
def test_a_prose_match_does_not_override_a_stated_path(profile, basis):
    """H8. Word overlap is not enough to replace a path the partner actually
    sent: that is how a reply came to be about an API they never called. The
    endpoint stays unplaced, and the operator log says so."""
    from app.apidocs.registry import EndpointRegistry
    from app.diagnosis.context import build_context
    from app.domain.models import NormalizedRequest
    from app.pipeline.orchestrator import _unplaced_endpoint

    context = build_context(
        request=NormalizedRequest.build(
            url="https://gateway.partner.example/proxy/eko/pan",
            method="POST",
            identified_endpoint_path="/tools/kyc/pan-advanced",
            identified_endpoint_basis=basis,
        ),
        profile=profile,
        registry=EndpointRegistry.load("knowledge/eps_bundle.json"),
    )
    assert context.endpoint is None
    assert not context.endpoint_from_text
    note = _unplaced_endpoint(context)
    assert note and "could not be placed" in note


def test_with_no_stated_path_a_prose_match_is_still_used(profile):
    """A console screenshot showing only the base URL: nothing to override."""
    from app.apidocs.registry import EndpointRegistry
    from app.diagnosis.context import build_context
    from app.domain.models import NormalizedRequest

    context = build_context(
        request=NormalizedRequest.build(
            url="https://staging.eko.in:25004/ekoapi/v3",
            method="POST",
            identified_endpoint_path="/tools/kyc/pan-advanced",
            identified_endpoint_basis="summary",
        ),
        profile=profile,
        registry=EndpointRegistry.load("knowledge/eps_bundle.json"),
    )
    assert context.endpoint is not None and context.endpoint.slug == "pan-advanced"


def test_an_adopted_endpoint_still_reports_the_path_it_replaced(profile):
    """The reply is about a different call than the partner's URL; say so."""
    from app.apidocs.registry import EndpointRegistry
    from app.diagnosis.context import build_context
    from app.domain.models import NormalizedRequest
    from app.pipeline.orchestrator import _unplaced_endpoint

    context = build_context(
        request=NormalizedRequest.build(
            url="https://gateway.partner.example/proxy/eko/pan",
            method="POST",
            identified_endpoint_path="/tools/kyc/pan-advanced",
            identified_endpoint_basis="slug",
        ),
        profile=profile,
        registry=EndpointRegistry.load("knowledge/eps_bundle.json"),
    )
    note = _unplaced_endpoint(context)
    assert note and "pan-advanced" in note and "identified from the text" in note


def test_a_resolvable_url_is_not_overridden_by_a_named_endpoint(profile):
    """The URL still wins when it resolves: it is what the partner actually
    sent, while a named endpoint is only ever a fallback."""
    from app.apidocs.registry import EndpointRegistry
    from app.diagnosis.context import build_context
    from app.domain.models import NormalizedRequest

    context = build_context(
        request=NormalizedRequest.build(
            url="https://staging.eko.in:25004/ekoapi/v3/tools/kyc/pan-lite",
            method="POST",
            identified_endpoint_path="/tools/kyc/pan-advanced",
        ),
        profile=profile,
        registry=EndpointRegistry.load("knowledge/eps_bundle.json"),
    )
    assert context.endpoint.slug == "pan-lite"
    assert not context.endpoint_from_text


class TestNoDocumentedParameterIsDiscarded:
    """The loader filtered `in == "body"`, which cost **98 required parameters
    across 59 of the 101 endpoints**: all 45 path parameters and all 88 query
    parameters.

    Every one of the 30 GET endpoints was therefore unvalidatable on the
    payload side, and `bbps-fetch-bill` documents eight required parameters of
    which *all eight* are query parameters -- so a partner who sent three was
    told about none of the other five.
    """

    @staticmethod
    def _real():
        from app.apidocs.registry import EndpointRegistry

        return EndpointRegistry.load("knowledge/eps_bundle.json")

    def test_every_endpoint_keeps_every_required_parameter(self):
        """The guard the whole change needs: a count nobody can fail is a count
        that stops being true."""
        import json
        from pathlib import Path

        raw = json.loads(Path("knowledge/eps_bundle.json").read_text(encoding="utf-8"))["bundle"]
        expected = {
            a["slug"]: sum(1 for p in a.get("requestParams", []) if p.get("required"))
            for a in raw["apis"]
        }
        # Bundle-sourced endpoints only. A Guide entry has no counterpart in
        # The filter this comment used to describe was for Guide-merged entries,
        # which the bundle does not document and which therefore had no entry in
        # `expected`. The Guide layer went on 2026-09-21, so every endpoint in the
        # registry now comes from the bundle and every one must be accounted for.
        lost = [
            (e.slug, expected[e.slug], len(e.required_params()))
            for e in self._real().endpoints()
            if len(e.required_params()) != expected[e.slug]
        ]
        assert lost == []
        assert sum(1 for e in self._real().endpoints()) == len(expected), (
            "an endpoint was dropped or duplicated at load"
        )

    def test_a_query_parameter_knows_it_is_one(self):
        endpoint = self._real().lookup("/customer/payment/bbps/bill", "GET")
        assert len(endpoint.required_in("query")) == 8
        assert endpoint.required_body_params() == ()

    def test_a_path_parameter_knows_it_is_one(self):
        endpoint = self._real().lookup(
            "/admin/network/agent/36855003/aeps-fingpay/activate", "PUT"
        )
        assert [p.name for p in endpoint.required_in("path")] == ["user_code"]

    def test_the_open_parameter_set_is_read_from_the_documentation(self):
        """BBPS bill-fetch and pay say the fields "vary by operator" in the
        bundle's own text. Detected there rather than kept in a list, because a
        list is a second place to forget."""
        real = self._real()
        assert real.lookup("/customer/payment/bbps/bill", "GET").parameters_vary
        assert real.lookup("/customer/payment/bbps", "POST").parameters_vary
        assert not real.lookup("/tools/kyc/pan-advanced", "POST").parameters_vary
