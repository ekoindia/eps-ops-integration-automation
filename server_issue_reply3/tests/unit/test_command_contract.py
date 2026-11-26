"""H3 — a corrected command carries everything the contract requires.

The builder wrote a field only when a rule fired about it, so a field no rule
reported simply never appeared: 12 of 12 measured production commands omitted
a documented required field, and the suite stayed green because nothing
compared the command with the endpoint it was for.
"""

from __future__ import annotations

import pytest

from app.curlgen.builder import PLACEHOLDER, SIGN_HERE, build_pair
from app.diagnosis.context import build_context
from app.diagnosis.engine import diagnose
from tests.conftest import good_body, good_headers, make_context, make_request
from tests.golden.cases import ALL_CASES
from tests.golden.test_golden import _diagnose


def _context_for(case, registry, profile):
    """The context `_diagnose` builds, which `build_pair` needs as well."""
    from tests.conftest import PROD_NOW, make_prod_profile
    from tests.golden.test_golden import _UNRESOLVED

    if case.environment != "production":
        return build_context(
            request=case.request, profile=profile, registry=registry, response=case.response
        )
    partner = case.partner if case.partner is not None else _UNRESOLVED
    return build_context(
        request=case.request,
        profile=make_prod_profile(partner.credentials),
        registry=registry,
        response=case.response,
        partner=partner,
        now=PROD_NOW,
        staging_reference=profile,
        foreign_credential_owners=case.foreign_credential_owners,
    )


def _missing_from(command: str, endpoint) -> list[str]:
    lowered = command.lower()
    missing = []
    for header in endpoint.required_headers():
        name = header.name.lower()
        if name == "content-type" and endpoint.is_multipart():
            continue
        spellings = {name, name.replace("_", "-"), name.replace("-", "_")}
        if not any(f"'{s}:" in lowered or f'"{s}:' in lowered for s in spellings):
            missing.append(header.name)
    for param in endpoint.required_params():
        if param.location == "path" or param.type_name == "file":
            continue
        if param.name not in command:
            missing.append(param.name)
    return missing


@pytest.mark.parametrize("case", ALL_CASES, ids=lambda c: c.name)
def test_every_golden_command_meets_its_contract(case, registry, profile):
    context = _context_for(case, registry, profile)
    if context.endpoint is None:
        pytest.skip("no resolved endpoint: completing an unknown one is guessing")
    result = _diagnose(case, registry, profile)
    pair = build_pair(context, result)
    if pair.corrected is None:
        pytest.skip("no corrected command offered")
    assert _missing_from(pair.corrected, context.endpoint) == []


class TestTheCompletionPass:
    def test_an_absent_required_field_gets_a_placeholder(self, registry, profile):
        body = good_body()
        required = [p.name for p in make_context(
            registry, profile, make_request(body=body)
        ).endpoint.required_body_params()]
        target = next(n for n in required if n not in ("initiator_id", "user_code"))
        body.pop(target)
        context = make_context(registry, profile, make_request(body=body))
        pair = build_pair(context, diagnose(context))
        assert pair.corrected is not None and target in pair.corrected

    def test_it_never_overwrites_a_value_the_partner_sent(self, registry, profile):
        body = good_body(name="R K Sharma")
        context = make_context(registry, profile, make_request(body=body))
        pair = build_pair(context, diagnose(context))
        if pair.corrected is not None:
            assert "R K Sharma" in pair.corrected

    def test_an_absent_signature_gets_the_generation_instruction(
        self, registry, prod_profile, prod_partner
    ):
        from tests.conftest import make_prod_context, make_prod_request, prod_headers

        headers = prod_headers()
        for name in list(headers):
            if name.lower() == "secret-key":
                headers.pop(name)
        context = make_prod_context(
            registry, prod_profile, prod_partner, request=make_prod_request(headers=headers)
        )
        pair = build_pair(context, diagnose(context))
        assert pair.corrected is not None
        assert SIGN_HERE in pair.corrected
        assert f"'secret-key: {PLACEHOLDER}'" not in pair.corrected

    def test_an_unknown_endpoint_is_never_completed(self, registry, profile):
        url = "https://staging.eko.in:25004/ekoapi/v3/no/such/endpoint"
        context = make_context(
            registry, profile, make_request(url=url, headers=good_headers(), body={"x": "1"})
        )
        assert context.endpoint is None
        pair = build_pair(context, diagnose(context))
        assert "required by the documentation" not in " ".join(pair.changes)
