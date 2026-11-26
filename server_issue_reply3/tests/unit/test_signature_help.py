"""A production request that carries no signature at all.

The live ticket behind this file (thread `1a0481cc50b91416`, "api issue"): the
partner reported HTTP 403, the reply correctly said 403 means *incorrect
secret-key or timestamp* -- and the "Corrected request:" underneath it carried
**neither header**. Copy it, run it, get the same 403.

The wrong-value path already had the answer. `_apply_corrections` substitutes
`SIGN_HERE` and `STAMP_HERE` for a signature it cannot supply, and production
never can: `expected_credential` cannot reach the Authenticator Key. But that
branch keys on the *confirmed* findings, and a header that is simply absent
arrives `MISSING`/`UNCONFIRMED`, so it landed in the "supply what is simply
absent" block below -- which read `expected.is_empty`, found nothing to write,
and skipped. Absent plus nothing-to-substitute produced silence.

Two halves are pinned here: the command carries the instruction, and the reply
says how to act on it.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.curlgen.builder import SIGN_HERE, STAMP_HERE, build_pair
from app.diagnosis.engine import diagnose
from app.diagnosis.registry import production_registry
from app.drafting import templates
from app.drafting.guard import FORBIDDEN
from app.partners.models import PartnerIdentity, PartnerResolution, ResolutionOutcome
from tests.conftest import (
    PROD_CSP,
    make_prod_context,
    make_prod_profile,
    make_prod_request,
    prod_headers,
)


def _unsigned(registry, **header_overrides):
    """A production request with the signature headers left out entirely."""
    headers = prod_headers()
    for name in header_overrides:
        headers.pop(name, None)
    partner = PartnerResolution(
        ResolutionOutcome.PARTNER_IDENTIFIED, identity=PartnerIdentity(PROD_CSP)
    )
    context = make_prod_context(
        registry,
        make_prod_profile(),
        partner,
        request=make_prod_request(headers=headers),
    )
    return context, diagnose(context, production_registry())


# -- the command ------------------------------------------------------------
def test_an_absent_secret_key_becomes_a_generation_instruction(registry):
    context, result = _unsigned(registry, **{"secret-key": ""})
    corrected = build_pair(context, result).corrected
    assert corrected is not None
    assert f"--header 'secret-key: {SIGN_HERE}'" in corrected


def test_an_absent_timestamp_becomes_a_generation_instruction(registry):
    context, result = _unsigned(registry, **{"secret-key-timestamp": ""})
    corrected = build_pair(context, result).corrected
    assert corrected is not None
    assert f"--header 'secret-key-timestamp: {STAMP_HERE}'" in corrected


def test_the_403_ticket_gets_a_command_that_could_actually_succeed(registry):
    """Both headers gone -- the shape the live ticket arrived in."""
    context, result = _unsigned(
        registry, **{"secret-key": "", "secret-key-timestamp": ""}
    )
    pair = build_pair(context, result)
    assert pair.corrected is not None
    assert "secret-key:" in pair.corrected
    assert "secret-key-timestamp:" in pair.corrected
    # And it says so, rather than leaving the partner to notice.
    assert any("secret-key" in change for change in pair.changes)
    assert any("secret-key" in placeholder for placeholder in pair.placeholders)


# -- the prose --------------------------------------------------------------
def test_the_reply_explains_how_to_produce_the_pair(registry):
    context, result = _unsigned(
        registry, **{"secret-key": "", "secret-key-timestamp": ""}
    )
    body = templates.render(result, build_pair(context, result))
    assert "How to generate the secret-key and secret-key-timestamp" in body
    assert templates._AUTH_DOCS_URL in body


def test_the_help_is_silent_when_the_command_carries_real_values(registry, profile):
    """Staging holds fixed constants, so there is a literal value to give.

    The standing rule -- state the value, never the derivation -- applies
    wherever a value exists, and this is the gate that keeps the two apart.
    """
    from tests.conftest import good_body, good_headers, make_context, make_request

    headers = good_headers()
    headers.pop("secret-key", None)
    context = make_context(
        registry,
        profile,
        request=make_request(headers=headers, body=good_body()),
    )
    result = diagnose(context)
    pair = build_pair(context, result)
    if pair.corrected is not None:
        assert SIGN_HERE not in pair.corrected
    body = templates.render(result, pair)
    assert "How to generate the secret-key" not in body


def test_the_help_survives_the_fact_guard(registry):
    """It must not name the algorithm, and the reason is not only the owner rule.

    `guard.check` rejects a rewrite containing `hmac` or `sha256`. A baseline
    carrying the formula would therefore make **every** faithful LLM rewrite of
    a production reply illegal, because a faithful rewrite reproduces its
    baseline -- silently disabling the rewrite path for exactly the tickets that
    reach this block. The link carries the derivation instead.
    """
    context, result = _unsigned(
        registry, **{"secret-key": "", "secret-key-timestamp": ""}
    )
    body = templates.render(result, build_pair(context, result))
    for term, pattern in FORBIDDEN:
        assert not pattern.search(body), f"the reply names {term!r}"


def test_the_docs_url_is_the_one_the_bundle_publishes():
    """Hard-coded, so it has to be pinned to what the bundle actually says.

    Skipped where the snapshot is absent: `data/` is gitignored and the suite is
    offline, so this cannot be a hard dependency -- but on any machine that has
    run the pipeline it catches the link going stale, which is the failure mode
    a hard-coded URL has. The test fixture bundle carries endpoints only, so it
    cannot answer for `topics`.
    """
    snapshot = Path("knowledge/eps_bundle.json")
    if not snapshot.exists():
        pytest.skip("no local docs snapshot; nothing to pin the URL against")
    bundle = json.loads(snapshot.read_text(encoding="utf-8"))["bundle"]
    assert bundle["topics"]["auth"]["docsUrl"] == templates._AUTH_DOCS_URL
