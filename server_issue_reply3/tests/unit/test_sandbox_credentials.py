"""The sandbox credentials, sent to production -- and the grid they arrived in.

Both halves come from one live ticket (thread ``1a0481cc50b91416``), and neither
was reachable before it. The partner attached two Postman screenshots: a headers
grid with all four headers filled in, and a body pane whose response said, in the
API's own words, **"Kindly use your production key"**.

What the reply said instead was that the `secret-key`, its timestamp and the
`Content-Type` "were not present in what you shared", and it printed a corrected
command carrying the very UAT credentials that had just been refused.

Two independent failures, one per module:

* `app.evidence.extractor` had no scanner for a **grid**. Every header reader in
  it keys on a separator -- `:` in a cURL or a raw HTTP block, `=` in a query
  string, JSON punctuation in a header map -- and a table cell has none;
* `app.diagnosis` had no rule that could say *these are the sandbox
  credentials*. Every credential rule asks "does this match what we expect?",
  and for an unidentified production partner the answer is "we hold nothing to
  compare against" -- so the one provable fact on the ticket went unsaid.
"""

from __future__ import annotations

from app.config.environments import looks_masked, looks_truncated, strip_truncation
from app.curlgen.builder import PRODUCTION_CREDENTIAL, SIGN_PRODUCTION, build_pair
from app.diagnosis.context import build_context
from app.diagnosis.engine import diagnose
from app.diagnosis.registry import production_registry
from app.domain.enums import Confidence, ValidationStatus
from app.domain.models import Message
from app.drafting import templates
from app.evidence.extractor import extract_from_thread
from app.partners.models import PartnerResolution
from tests.conftest import (
    FIXTURE_CREDENTIALS,
    PROD_NOW,
    make_prod_profile,
    make_prod_request,
    prod_headers,
)

# The grid exactly as OCR flattened it, blank Description column and all.
POSTMAN_GRID = """https://api.eko.in/ekoicici/v3/tools/kyc/rc-verification
POST
https://api.eko.in/ekoicici/v3/tools/kyc/rc-verification
Docs Params Authorization Headers 13 Body Scripts Settings
Headers 9 hidden
Key Value Description
Content-Type application/json
developer_key becbbce45f79c6f5109f848acd540567
secret-key 12ePTZolsOAaZbXd7qaA+7hUIJT+TjbUXbV...
secret-key-timestamp 1788512400000
Key Value Description
"""

_UNRESOLVED = PartnerResolution.insufficient(("your Eko code (CSP code)",))


def _fields(text: str) -> dict[str, str]:
    message = Message(message_id="m1", body=text, sender="partner@example.com")
    return {c.field_name: c.value for c in extract_from_thread([message])}


# -- the grid ---------------------------------------------------------------
def test_every_header_in_the_grid_is_read():
    found = _fields(POSTMAN_GRID)
    assert found["header:Content-Type"] == "application/json"
    assert found["header:developer_key"] == "becbbce45f79c6f5109f848acd540567"
    assert found["header:secret-key"].startswith("12ePTZolsOAaZbXd7qaA")
    assert found["header:secret-key-timestamp"] == "1788512400000"


def test_prose_about_a_header_is_not_read_as_one():
    """The reason the rule is two tokens and not "name, then the rest".

    A reply of ours quoted back, or the partner's own sentence, mentions these
    names constantly. Reading "secret-key is missing from the request" as a
    header whose value is "is" would put a garbage credential into the corrected
    command and into a finding.
    """
    found = _fields(
        "Key Value Description\n"
        "secret-key is missing from the request\n"
        "developer_key was not shared with us\n"
    )
    assert "header:secret-key" not in found
    assert "header:developer_key" not in found


def test_a_documentation_table_is_not_read_as_a_request():
    """`developer_key string required` is a spec, not a value somebody sent."""
    found = _fields("Key Value\ndeveloper_key required\nsecret-key string\n")
    assert "header:developer_key" not in found
    assert "header:secret-key" not in found


def test_an_unrecognised_two_token_line_is_ignored():
    found = _fields("Key Value Description\nWed 12\nTotal 4200\n")
    assert not [name for name in found if name.startswith("header:")]


# -- a clipped value --------------------------------------------------------
def test_a_clipped_value_is_treated_as_incomplete_not_as_wrong():
    """`_MASKED` needs four dots; a UI clips with three.

    Without this the corrected command would compare a string the column cut
    short against the whole one and tell the partner their key is wrong -- a
    false accusation produced entirely by the width of a table.
    """
    clipped = "12ePTZolsOAaZbXd7qaA+7hUIJT+TjbUXbV..."
    assert looks_truncated(clipped)
    assert looks_masked(clipped)
    assert strip_truncation(clipped) == "12ePTZolsOAaZbXd7qaA+7hUIJT+TjbUXbV"
    # An ordinary sentence's full stop is not a clip, and a redaction still is.
    assert not looks_truncated("the key is wrong.")
    assert looks_masked("becb**************40567")


# -- the rule ---------------------------------------------------------------
def _production_with(registry, profile, **header_overrides):
    context = build_context(
        request=make_prod_request(headers=prod_headers(**header_overrides)),
        profile=make_prod_profile(),
        registry=registry,
        partner=_UNRESOLVED,
        now=PROD_NOW,
        staging_reference=profile,
    )
    return context, diagnose(context, production_registry())


def test_the_sandbox_secret_key_on_production_is_confirmed(registry, profile):
    _context, result = _production_with(
        registry, profile, **{"secret-key": FIXTURE_CREDENTIALS["secret_key"]}
    )
    issue = result.by_rule("AUTH.SANDBOX_CREDENTIAL")[0]
    assert issue.confidence is Confidence.CONFIRMED
    assert issue.status is ValidationStatus.INVALID
    assert "staging.eko.in" in issue.explanation


def test_a_clipped_sandbox_secret_key_still_fires(registry, profile):
    """The evidence is a screenshot, so the value arrives cut short.

    Requiring exact equality would lose the finding on precisely the shape that
    carries it -- which is how the live ticket produced no finding at all.
    """
    clipped = FIXTURE_CREDENTIALS["secret_key"][:28] + "..."
    _context, result = _production_with(registry, profile, **{"secret-key": clipped})
    assert result.by_rule("AUTH.SANDBOX_CREDENTIAL")


def test_a_short_prefix_is_not_evidence(registry, profile):
    _context, result = _production_with(
        registry, profile, **{"secret-key": FIXTURE_CREDENTIALS["secret_key"][:6] + "..."}
    )
    assert not result.by_rule("AUTH.SANDBOX_CREDENTIAL")


def test_a_correct_production_request_says_nothing(registry, profile):
    _context, result = _production_with(registry, profile)
    assert not result.by_rule("AUTH.SANDBOX_CREDENTIAL")


def test_staging_judged_against_staging_never_fires(registry, profile):
    """The trap `scope._uses_staging_credentials` documents, from the other side.

    A UAT request carrying the UAT constants is **correct**. Firing here would
    report every healthy sandbox call as a misdirected one.
    """
    from tests.conftest import good_body, good_headers, make_context, make_request

    context = make_context(
        registry, profile, request=make_request(headers=good_headers(), body=good_body())
    )
    assert not diagnose(context).by_rule("AUTH.SANDBOX_CREDENTIAL")


def test_nothing_is_recorded_without_a_reference_set(registry):
    """`VALID` with nothing to compare against is the false-`VERIFIED` mistake."""
    context = build_context(
        request=make_prod_request(),
        profile=make_prod_profile(),
        registry=registry,
        partner=_UNRESOLVED,
        now=PROD_NOW,
    )
    result = diagnose(context, production_registry())
    assert not [c for c in result.checks if c.rule_id == "AUTH.SANDBOX_CREDENTIAL"]


# -- the corrected command --------------------------------------------------
def test_the_corrected_command_does_not_reprint_the_sandbox_credentials(
    registry, profile
):
    """The command that produced the 403, handed back under "Corrected request"."""
    context, result = _production_with(
        registry, profile, **{"secret-key": FIXTURE_CREDENTIALS["secret_key"]}
    )
    corrected = build_pair(context, result).corrected
    assert corrected is not None
    assert FIXTURE_CREDENTIALS["secret_key"] not in corrected
    assert SIGN_PRODUCTION in corrected
    assert PRODUCTION_CREDENTIAL.format(field="developer_key") in corrected


def test_no_uat_identity_value_survives_into_the_production_command(
    registry, profile
):
    """`initiator_id` and `user_code` are the half that was still being reprinted.

    Neither is secret, so neither is in `_SANDBOX_PROVING` and neither can help
    *detect* the fault -- but a partner who changed the URL and nothing else is
    carrying the sandbox pair too, and a command headed "Corrected request:"
    that hands them back is the same failure as handing back the key.
    """
    context, result = _production_with(
        registry,
        profile,
        **{
            "secret-key": FIXTURE_CREDENTIALS["secret_key"],
            "initiator_id": FIXTURE_CREDENTIALS["initiator_id"],
            "user_code": FIXTURE_CREDENTIALS["user_code"],
        },
    )
    corrected = build_pair(context, result).corrected
    assert corrected is not None
    for name in ("secret_key", "initiator_id", "user_code", "secret_key_timestamp"):
        assert FIXTURE_CREDENTIALS[name] not in corrected, name


def test_a_production_identity_value_is_left_alone(registry, profile):
    """A mixed request is real, and blanking what they got right is a false lead."""
    context, result = _production_with(
        registry, profile, **{"secret-key": FIXTURE_CREDENTIALS["secret_key"]}
    )
    corrected = build_pair(context, result).corrected
    assert corrected is not None
    # `prod_headers`/`prod_body` carry the partner's own production initiator_id.
    from tests.conftest import PROD_INITIATOR

    assert PROD_INITIATOR in corrected


def test_the_signature_help_still_prints_beside_the_production_marker(
    registry, profile
):
    context, result = _production_with(
        registry, profile, **{"secret-key": FIXTURE_CREDENTIALS["secret_key"]}
    )
    body = templates.render(result, build_pair(context, result))
    assert "How to generate the secret-key and secret-key-timestamp" in body
    # And the finding leads with a heading, not with our own field name.
    assert "sandbox_credential" not in body
    assert "Credentials for the Wrong Environment" in body
