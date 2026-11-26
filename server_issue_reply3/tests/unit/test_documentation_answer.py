"""Composing a reply that answers a documented question.

The safety argument for this path is that **nothing is generated** -- every
sentence is a projection of a hash-pinned document. These tests hold that
claim to its two consequences: no model may be reachable from the module, and
the same input must produce the same bytes.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest

from app.apidocs.registry import EndpointRegistry
from app.curlgen.reference import build_reference_curl
from app.domain.enums import RuleAuthority
from app.drafting.answer import build_answer
from app.drafting.outbound import validate as validate_outbound
from app.pipeline.question import (
    Fact,
    QuestionKind,
    Refusal,
    Resolution,
    Unanswered,
    resolve,
)
from tests.conftest import make_prod_profile

BUNDLE = Path("knowledge/eps_bundle.json")
needs_bundle = pytest.mark.skipif(not BUNDLE.exists(), reason="pinned bundle not present")

GSTIN_TICKET = (
    "We are integrating the GSTIN Verification API and every request to "
    "POST /tools/kyc/gstin returns an empty 204 with no body. Please confirm "
    "the exact required headers. Is our IP whitelisted? Is the account enabled?"
)


@pytest.fixture(scope="module")
def pinned() -> EndpointRegistry:
    return EndpointRegistry.load(BUNDLE)


def _answer(text: str, registry: EndpointRegistry):
    profile = make_prod_profile()
    resolution = resolve(text, registry, profile=profile)
    curl = (
        build_reference_curl(resolution.endpoint, profile)
        if resolution.endpoint is not None
        else ""
    )
    return build_answer(resolution, subject="Re: your question", curl=curl)


# -- nothing is generated ---------------------------------------------------


def test_no_model_is_reachable_from_this_module():
    """The whole safety argument, asserted on the AST rather than trusted.

    `information.py` may bypass the send gate because it states no findings.
    This module *does* state things, so what earns it the same route is that
    every sentence is a projection of a pinned document. An import of `app.llm`
    would end that argument silently.
    """
    source = Path("app/drafting/answer.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module)
    assert not any(name.startswith("app.llm") for name in imported)
    assert not any("llm" in name.lower() for name in imported)
    # Asserted on the imports, not by grepping the source: the module docstring
    # explains at length *why* no model is on this path, and a text search for
    # "llm" matches that explanation. A test that fails on its own rationale is
    # a test somebody deletes.
    assert not any(
        isinstance(node, ast.Call)
        and getattr(getattr(node, "func", None), "attr", "") == "complete"
        for node in ast.walk(tree)
    )


@needs_bundle
def test_the_same_thread_produces_the_same_bytes(pinned: EndpointRegistry):
    """A dry run is only a review if what was reviewed is what gets sent."""
    first = _answer(GSTIN_TICKET, pinned)
    second = _answer(GSTIN_TICKET, pinned)
    assert first.body == second.body


# -- it is sendable ---------------------------------------------------------


@needs_bundle
def test_the_body_passes_the_outbound_validator(pinned: EndpointRegistry):
    answer = _answer(GSTIN_TICKET, pinned)
    verdict = validate_outbound(answer.body)
    assert verdict.ok, verdict.summary


@needs_bundle
def test_the_reply_carries_the_contract_curl(pinned: EndpointRegistry):
    """Owner rule: a partner reply carries a command they can run."""
    answer = _answer(GSTIN_TICKET, pinned)
    assert "curl --location" in answer.body
    assert "business_name" in answer.body, "the required field they were omitting"
    assert "<your developer_key>" in answer.body
    # And the note that the slot is not an invitation to email us the real one.
    assert "do not send your developer_key" in answer.body


# -- an answer, or nothing --------------------------------------------------


def test_no_facts_means_no_reply_at_all():
    """A mail whose only content is "a person will look" is the ask's job.

    Returning a body here would put this module in competition with
    `information.py` for the same thread.
    """
    resolution = Resolution(
        unanswered=(
            Unanswered(
                QuestionKind.ACCOUNT_STATE, "is it enabled?", Refusal.NOT_A_DOCUMENTATION_FACT
            ),
        )
    )
    answer = build_answer(resolution)
    assert not answer.applies
    assert answer.body == ""
    assert answer.declined


@needs_bundle
def test_a_billing_chase_up_produces_no_reply(pinned: EndpointRegistry):
    answer = _answer(
        "Please share the invoices for June, July and August against the amount "
        "utilised. User Code: 22130001.",
        pinned,
    )
    assert not answer.applies


# -- the mixed ticket -------------------------------------------------------


@needs_bundle
def test_a_partial_answer_names_what_it_could_not_settle(pinned: EndpointRegistry):
    """Silence on the rest would read as though the silence were an answer."""
    answer = _answer(GSTIN_TICKET, pinned)
    assert answer.partial
    assert "We have not answered the following" in answer.body
    assert "a member of our team is checking it" in answer.body
    assert "We will come back to you" in answer.body


def test_one_sentence_per_reason_however_often_it_was_asked():
    """Three excerpts of "is this enabled?" are one thing to tell the partner.

    The first cut deduplicated on the excerpt, so a long mail rendered the same
    sentence three times over -- which is how a reply stops being read.
    """
    resolution = Resolution(
        # A response-code fact, not the generic header list: an answer built
        # only from the four header names with no endpoint is deliberately not
        # answerable at all (see `Resolution.answerable`).
        facts=(Fact(QuestionKind.RESPONSE_CODE, "347", "Insufficient balance."),),
        unanswered=tuple(
            Unanswered(QuestionKind.ACCOUNT_STATE, f"quote {n}", Refusal.NOT_A_DOCUMENTATION_FACT)
            for n in range(3)
        ),
    )
    body = build_answer(resolution).body
    assert body.count("a member of our team is checking it") == 1
    assert "2." not in body.split("We have not answered")[1]


def test_a_complete_answer_does_not_promise_a_follow_up():
    resolution = Resolution(
        facts=(Fact(QuestionKind.RESPONSE_CODE, "347", "Insufficient balance."),)
    )
    body = build_answer(resolution).body
    assert "We will come back to you" not in body
    assert "tell us and we will look again" in body


# -- citations --------------------------------------------------------------


def test_a_business_rule_fact_cites_no_documentation_page():
    """Citing the docs for a value they contradict would be a false citation."""
    resolution = Resolution(
        facts=(
            Fact(
                QuestionKind.FIELD_ACCEPTED_VALUE,
                subject="modelname",
                statement="MANTRA",
                authority=RuleAuthority.BUSINESS_RULE,
            ),
        )
    )
    body = build_answer(resolution).body
    assert "MANTRA" in body
    assert "Reference:" not in body


@needs_bundle
def test_each_documentation_page_is_linked_once(pinned: EndpointRegistry):
    answer = _answer(GSTIN_TICKET, pinned)
    assert answer.body.count("https://eps.eko.in/docs/verify-gstin") == 1


# -- nothing partner-facing is assembled at a call site ---------------------


def _declared_sentences() -> set[str]:
    """Every partner-facing string the module declares, flattened."""
    import app.drafting.answer as answer_module

    out: set[str] = set()
    for name in dir(answer_module):
        if name.startswith("__"):
            continue
        value = getattr(answer_module, name)
        if isinstance(value, str) and len(value) > 3:
            out.add(value)
        elif isinstance(value, dict):
            out.update(v for v in value.values() if isinstance(v, str))
    return out


@needs_bundle
def test_every_prose_line_traces_to_a_declared_sentence(pinned: EndpointRegistry):
    """No sentence is assembled at a call site.

    The safety argument for this path is that every sentence is a projection of
    a pinned document -- and a sentence built inline, from an f-string halfway
    down a function, is one no reviewer can find and no test can pin. The
    catalogue is the whole surface a person has to read to know what a partner
    will receive.

    Lines carrying *data* -- a fact, a cURL, a numbered refusal -- are excluded:
    those are the projection, and their content is pinned by the resolver's own
    tests.
    """
    answer = _answer(GSTIN_TICKET, pinned)
    declared = _declared_sentences()
    headings = {f"{h}:" for h in _headings()}

    for raw in answer.body.splitlines():
        if raw.startswith("  "):
            continue  # an indented fact line -- data, not prose
        line = raw.strip()
        if not line:
            continue
        if line in answer.curl:
            continue  # any line of the command, including its closing brace
        if line.startswith(("Dear ", "Regards,", "Eko Support")):
            continue  # greeting and sign-off
        if line in headings:
            continue
        if re.match(r"^\d+\.\s", line):
            continue  # a numbered refusal; its text is pinned by `_REFUSAL_TEXT`
        assert any(line in sentence for sentence in declared), (
            f"line is not traceable to a declared sentence: {line!r}"
        )


def _headings() -> set[str]:
    import app.drafting.answer as answer_module

    return set(answer_module._HEADINGS.values())


def test_the_catalogue_is_the_whole_partner_facing_surface():
    """An f-string in the renderer would defeat the test above.

    Asserted on the source: the only formatted strings `answer.py` may build
    are the ones that interpolate *data* -- a fact's subject and statement, a
    numbered refusal -- never prose.
    """
    import ast
    from pathlib import Path as _Path

    tree = ast.parse(_Path("app/drafting/answer.py").read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if not isinstance(node, ast.JoinedStr):
            continue
        literal = "".join(
            part.value for part in node.values if isinstance(part, ast.Constant)
        )
        # Whatever prose survives an f-string must be punctuation and spacing,
        # never a sentence a partner reads.
        assert len(literal.strip(" :.{}")) <= 2, (
            f"prose built inline rather than declared: {literal!r}"
        )


@needs_bundle
def test_a_staging_built_example_says_it_is_staging(pinned: EndpointRegistry):
    """With production never established the command is the UAT one, and says so."""
    profile = make_prod_profile()
    resolution = resolve(GSTIN_TICKET, pinned, profile=profile)
    assert resolution.endpoint is not None
    curl = build_reference_curl(resolution.endpoint, profile)
    labelled = build_answer(resolution, subject="Re: q", curl=curl, uat_example=True)
    plain = build_answer(resolution, subject="Re: q", curl=curl)
    assert "staging (UAT) environment" in labelled.body
    assert "On production the host, port and path prefix differ" in labelled.body
    assert "staging (UAT)" not in plain.body
