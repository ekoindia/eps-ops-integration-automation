"""Resolving a partner's question against the documentation — and refusing.

The three refusals here are each a real incident, so they are tested as
behaviour rather than trusted to the wording of a prompt.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from app.apidocs.registry import EndpointRegistry
from app.domain.enums import RuleAuthority
from app.pipeline.question import (
    MAX_PER_REFUSAL,
    QuestionKind,
    Refusal,
    resolve,
)
from tests.conftest import make_prod_profile

BUNDLE = Path("knowledge/eps_bundle.json")
needs_bundle = pytest.mark.skipif(not BUNDLE.exists(), reason="pinned bundle not present")


@pytest.fixture(scope="module")
def pinned() -> EndpointRegistry:
    return EndpointRegistry.load(BUNDLE)


def _resolve(text: str, registry: EndpointRegistry):
    return resolve(text, registry, profile=make_prod_profile())


# -- refusal 1: an undocumented code is never explained ---------------------


@needs_bundle
@pytest.mark.parametrize("code", [1367, 2137])
def test_an_undocumented_code_is_refused_never_explained(
    pinned: EndpointRegistry, code: int
):
    """Neither appears in the bundle nor in `production_status_codes.json`.

    `1367` hit three partners on three endpoints in one week and `2137` blocks
    a live PPI integration. Inventing a meaning for a number our own platform
    returned is the most confident kind of wrong.
    """
    result = _resolve(f"The API keeps returning response_type_id {code}. Why?", pinned)
    assert not any(f.kind is QuestionKind.RESPONSE_CODE for f in result.facts)
    assert any(
        u.refusal is Refusal.UNDOCUMENTED_CODE for u in result.unanswered
    ), f"{code} must be refused"


@needs_bundle
def test_a_documented_code_is_answered_from_the_published_table(
    pinned: EndpointRegistry,
):
    """347 is in the bundle's own sixteen-code table."""
    result = _resolve("we are getting status 347 on every payment", pinned)
    facts = [f for f in result.facts if f.kind is QuestionKind.RESPONSE_CODE]
    assert facts, "347 is documented"
    assert "balance" in facts[0].statement.lower()
    assert facts[0].authority is RuleAuthority.DOCUMENTATION


# -- refusal 2: an example is not an accepted value -------------------------


@needs_bundle
def test_a_documented_example_never_becomes_an_accepted_value(
    pinned: EndpointRegistry,
):
    """`modelname`'s example is `Morpho 1300E3`, and `MANTRA` is what works.

    `CLAUDE.md` records a successful activation with bare `MANTRA`, and
    `endpoint_field_values.json` exists precisely because the published example
    is not what the API takes. The resolver may never read `ParamSpec.example`
    to answer "what does this field accept".
    """
    text = (
        "PUT /admin/network/agent/{user_code}/aeps-fingpay/activate returns "
        "invalid_params modelname. What is the accepted value for modelname?"
    )
    result = _resolve(text, pinned)
    assert result.endpoint is not None
    assert result.endpoint.slug == "activate-aeps-fingpay"
    for fact in result.facts:
        assert "Morpho 1300E3" not in fact.statement


@needs_bundle
def test_an_accepted_value_fact_is_a_business_rule_and_cites_no_page(
    pinned: EndpointRegistry,
):
    """Citing the documentation for a value it contradicts is a false citation.

    `Fact.__post_init__` refuses the combination outright rather than leaving it
    to a reviewer to notice.
    """
    from app.pipeline.question import Fact

    with pytest.raises(ValueError):
        Fact(
            QuestionKind.FIELD_ACCEPTED_VALUE,
            subject="modelname",
            statement="MANTRA",
            authority=RuleAuthority.BUSINESS_RULE,
            docs_url="https://eps.eko.in/docs/activate-aeps-fingpay",
        )


# -- refusal 3: account state is not a documentation fact -------------------


@needs_bundle
@pytest.mark.parametrize(
    "text",
    [
        "Is AePS enabled for our production account?",
        "Please confirm server IP 145.50.60.226 is whitelisted",
        "We have not received the production credentials, please reissue",
    ],
)
def test_account_state_is_always_routed_to_a_person(
    pinned: EndpointRegistry, text: str
):
    result = _resolve(text, pinned)
    assert any(
        u.refusal is Refusal.NOT_A_DOCUMENTATION_FACT for u in result.unanswered
    ), text


# -- retrieval is the gate --------------------------------------------------


@needs_bundle
def test_a_billing_chase_up_resolves_to_nothing(pinned: EndpointRegistry):
    """"Month Invoice" out-scores a real docs question on ask-phrases.

    Which is exactly why phrasing is not the gate. It must produce no facts, so
    the caller falls through to the paths that already exist.
    """
    text = (
        "Hi, Please share the invoices for June 2026, July 2026 and August 2026 "
        "against the amount utilised. User Code: 22130001. Kindly send them at "
        "your earliest convenience."
    )
    result = _resolve(text, pinned)
    assert result.facts == ()
    assert not result.answerable


def test_empty_text_resolves_to_nothing(pinned: EndpointRegistry):
    assert resolve("", pinned).facts == ()
    assert resolve("   \n  ", pinned).facts == ()


@needs_bundle
def test_the_gstin_ticket_states_the_required_field(pinned: EndpointRegistry):
    """The live diagnosis, reached from the documentation alone.

    `business_name` is `required: true` and the partner was sending "". The
    resolver identifies the endpoint from its slug and states the contract.
    """
    text = (
        "We are integrating the GSTIN Verification API (tools/kyc/gstin) and "
        "every request returns an empty 204 with no body."
    )
    result = _resolve(text, pinned)
    assert result.endpoint is not None and result.endpoint.slug == "verify-gstin"
    required = [f for f in result.facts if "required" in f.subject.lower()]
    assert required and "business_name" in required[0].statement


@needs_bundle
def test_an_endpoint_named_only_by_its_path_still_resolves(pinned: EndpointRegistry):
    """A question pastes the documented path and nothing else identifying."""
    result = _resolve(
        "validation error on PUT /admin/network/agent/{user_code}/aeps-fingpay/activate",
        pinned,
    )
    assert result.endpoint is not None
    assert result.endpoint.slug == "activate-aeps-fingpay"
    assert result.endpoint_basis == "path"


@needs_bundle
def test_two_endpoints_in_one_text_identify_neither(pinned: EndpointRegistry):
    """Ambiguity refuses, exactly as `identify` refuses. Picking one is a guess."""
    result = _resolve(
        "we call /tools/kyc/gstin and also /tools/kyc/pan-advanced", pinned
    )
    assert result.endpoint is None


# -- the reply stays readable -----------------------------------------------


@needs_bundle
def test_repeated_mentions_collapse_to_a_few_lines(pinned: EndpointRegistry):
    """XEOTEC's real ticket produced 30 account-state matches before this.

    Thirty closing bullets is how a reply stops being read, and the partner
    gains nothing from the twenty-ninth.
    """
    text = (
        "Please confirm AePS is enabled. Confirm DMT is enabled. "
        "Is BBPS enabled? Confirm the IP is whitelisted. "
        "Please reissue the credentials. Confirm activation. "
        "Is it approved? Confirm provisioning. Please reissue again."
    )
    result = _resolve(text, pinned)
    by_refusal = [u for u in result.unanswered if u.refusal is Refusal.NOT_A_DOCUMENTATION_FACT]
    assert 0 < len(by_refusal) <= MAX_PER_REFUSAL


@needs_bundle
def test_auth_headers_are_answered_from_the_topic_page(pinned: EndpointRegistry):
    result = _resolve("Please confirm the exact required headers.", pinned)
    facts = [f for f in result.facts if f.kind is QuestionKind.AUTH_HEADERS]
    assert facts
    assert "developer_key" in facts[0].statement
    assert facts[0].docs_url == "https://eps.eko.in/docs/how-auth-works"


# -- the bar for answering is higher than the bar for diagnosing -------------


@needs_bundle
@pytest.mark.parametrize(
    ("text", "wrongly_matched"),
    [
        (
            (
                "I am trying to log in to the EPS Developer Console to top up my "
                "wallet but the OTP verification keeps failing with OTP_INVALID."
            ),
            "ppi-digikhata-generate-sender-otp",
        ),
        (
            (
                "I am writing regarding KYC-verification API calls that were "
                "charged to my wallet but never completed. Kindly reverse them."
            ),
            "get-refund-otp",
        ),
        (
            (
                "We are trying to open and esign the agreement document but it "
                "keeps showing Transaction Failed, Karza Esign Session Failed."
            ),
            "bbps-pay-bill",
        ),
    ],
)
def test_a_prose_match_alone_never_identifies_an_endpoint(
    pinned: EndpointRegistry, text: str, wrongly_matched: str
):
    """All three are real threads that resolved to the wrong API on `summary`.

    A console login problem matched the PPI OTP endpoint, a refund request
    matched `get-refund-otp`, an e-sign failure matched `bbps-pay-bill` -- each
    scoring well because the words overlap. On the diagnosis path a weak signal
    is corrected by the rest of the ticket; here the identification *is* the
    answer, so it would have produced a confident reply about an API the
    partner never called.
    """
    from app.apidocs.identify import identify

    loose = identify(pinned.endpoints(), text)
    if loose is not None:
        # Whatever it picked, it picked it on prose -- which is the signal the
        # answering path refuses. (`wrongly_matched` records what the *full*
        # thread resolved to; a shortened excerpt may score differently.)
        assert loose.basis in {"summary", "name"}, loose.basis

    assert _resolve(text, pinned).endpoint is None
    assert wrongly_matched  # documented above for the reader


@needs_bundle
def test_the_header_list_alone_is_not_an_answer(pinned: EndpointRegistry):
    """It fired on our *own* outgoing credential mails, which name the headers.

    A reply saying only "here are the four headers" to someone who did not ask
    is noise wearing the shape of an answer.
    """
    ours = (
        "Below are the API credentials and configuration details. "
        "Developer Key: ... Initiator ID: ... Use the Authenticator Key to "
        "generate your Secret Key and Secret Key Timestamp."
    )
    result = _resolve(ours, pinned)
    assert result.endpoint is None
    assert result.facts, "the auth topic does resolve"
    assert not result.answerable, "but it is not worth a partner's attention"
