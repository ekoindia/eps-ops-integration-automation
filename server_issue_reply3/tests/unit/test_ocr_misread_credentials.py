"""G3 -- a misread credential must be abstained on, never accused at CONFIRMED.

Every request here is built through `normalize_messages` from a synthetic thread
carrying an `ATTACHMENT_OCR` attachment, because that is the only way
`Evidence.ocr_only` can be true: `tests/conftest.py`'s `evidence_for` stamps
`EMAIL_BODY` on every fixture reference, so a hand-built request cannot reach
this path at all.

Measured against the 39 real transcriptions in `data/ocr_cache/`: the
`developer_key` was read wrong on **2 of the 4** images carrying one, and both
misreads were the wrong length. Two screenshots of one request gave signing
secrets differing in five characters.
"""

from __future__ import annotations

import pytest

from app.config.environments import CREDENTIALS
from app.diagnosis.context import build_context
from app.diagnosis.engine import diagnose
from app.diagnosis.registry import production_registry
from app.domain.enums import Confidence, EvidenceSource, ValidationStatus
from app.domain.models import Attachment, Message
from app.evidence.normalizer import normalize_messages
from tests.conftest import (
    PROD_DEVELOPER_KEY,
    PROD_INITIATOR,
    PROD_NOW,
    PROD_TIMESTAMP,
    make_prod_profile,
    prod_secret_key,
)
from tests.golden.cases import PROD_PARTNER

#: One lookalike glyph short of `PROD_DEVELOPER_KEY`: 31 characters, still hex.
#: This is the real failure shape -- both measured misreads were mis-lengthed.
MISREAD_KEY = PROD_DEVELOPER_KEY[:31]


def thread(screenshot: str, *, typed: str = "The PAN call is failing.") -> list[Message]:
    """One message: prose the partner typed, plus one OCR'd screenshot."""
    return [
        Message(
            message_id="m1",
            body=typed,
            attachments=(
                Attachment(
                    attachment_id="a1",
                    filename="postman.png",
                    text=screenshot,
                    source=EvidenceSource.ATTACHMENT_OCR,
                ),
            ),
        )
    ]


def shot(**headers: str) -> str:
    lines = ["POST https://api.eko.in:25002/ekoicici/v3/tools/kyc/pan-advanced"]
    lines += [f"{name}: {value}" for name, value in headers.items()]
    lines.append(f"initiator_id: {PROD_INITIATOR}")
    return "\n".join(lines) + "\n"


def diagnose_prod(messages, registry):
    request, response = normalize_messages(messages, registry.endpoints())
    context = build_context(
        request=request,
        profile=make_prod_profile(PROD_PARTNER.credentials),
        registry=registry,
        response=response,
        partner=PROD_PARTNER,
        now=PROD_NOW,
    )
    return context, diagnose(context, production_registry())


# -- the flag itself --------------------------------------------------------
def test_a_value_seen_only_in_a_screenshot_is_marked_ocr_only():
    request, _ = normalize_messages(thread(shot(developer_key=MISREAD_KEY)))
    assert request.evidence.is_ocr_only("developer_key")
    # ...and not `ambiguous`: nothing disagreed with it. The two flags answer
    # near-opposite questions and overloading one would have capped every URL
    # finding on every screenshot ticket.
    assert not request.evidence.is_ambiguous("developer_key")


def test_a_typed_copy_beside_the_screenshot_clears_the_flag():
    """Corroboration is the whole test. With a typed copy present the ordinary
    verdict must still be reachable, or a screenshot would disable diagnosis."""
    messages = thread(
        shot(developer_key=PROD_DEVELOPER_KEY),
        typed=f"The PAN call is failing. developer_key: {PROD_DEVELOPER_KEY}",
    )
    request, _ = normalize_messages(messages)
    assert not request.evidence.is_ocr_only("developer_key")


# -- the shape predicates ---------------------------------------------------
def test_only_the_three_certain_shapes_are_declared():
    """`user_code` is textual (`C7728001` is real) and `initiator_id` is a
    mobile number, so a shape test on either would abstain on correct values."""
    declared = {s.canonical for s in CREDENTIALS if s.shape is not None}
    assert declared == {"developer_key", "secret_key", "secret_key_timestamp"}


def test_well_formed_is_three_valued():
    by_name = {s.canonical: s for s in CREDENTIALS}
    assert by_name["developer_key"].well_formed(PROD_DEVELOPER_KEY) is True
    assert by_name["developer_key"].well_formed(MISREAD_KEY) is False
    # No declared shape, and no value at all, are both "nothing to say" -- not
    # "malformed". A boolean here would make every unshaped credential read as
    # a misread.
    assert by_name["user_code"].well_formed("anything") is None
    assert by_name["developer_key"].well_formed(None) is None


# -- the credential rule ----------------------------------------------------
def test_a_misread_developer_key_is_unconfirmed_not_a_false_accusation(registry):
    _context, result = diagnose_prod(thread(shot(developer_key=MISREAD_KEY)), registry)
    issue = result.by_rule("AUTH.DEVELOPER_KEY")[0]
    assert issue.confidence is Confidence.UNCONFIRMED
    assert issue.status is ValidationStatus.UNCONFIRMED
    assert "read from a screenshot" in issue.explanation
    assert "is incorrect" not in issue.explanation
    # Not the masked copy: that says "was masked in your email", which is false
    # about a value the partner never redacted.
    assert "masked" not in issue.explanation


def test_a_well_formed_key_from_a_screenshot_is_still_judged(registry):
    """The gate needs OCR **and** shape-fail. A 32-hex key we read cleanly out
    of a screenshot and that does not match is still a real finding -- gating on
    OCR alone would abstain on every screenshot ticket in the mailbox."""
    foreign = "0" * 32
    _context, result = diagnose_prod(thread(shot(developer_key=foreign)), registry)
    issue = result.by_rule("AUTH.DEVELOPER_KEY")[0]
    assert issue.confidence is Confidence.CONFIRMED
    assert "is incorrect" in issue.explanation


def test_a_misread_secret_key_is_unverifiable_not_malformed(registry):
    """`_malformed` says "not a base64 value" at CONFIRMED. Base64 is exactly
    where OCR's lookalike glyphs land, so about a value we transcribed
    ourselves that is a false accusation."""
    messages = thread(
        shot(
            developer_key=PROD_DEVELOPER_KEY,
            **{
                "secret-key": "not+base64+at+all??",
                "secret-key-timestamp": PROD_TIMESTAMP,
            },
        )
    )
    _context, result = diagnose_prod(messages, registry)
    issue = result.by_rule("AUTH.SECRET_KEY")[0]
    assert issue.confidence is Confidence.UNCONFIRMED
    assert "read from a screenshot" in issue.explanation


def test_a_genuinely_malformed_typed_secret_key_is_still_confirmed(registry):
    messages = thread(
        shot(
            developer_key=PROD_DEVELOPER_KEY,
            **{"secret-key-timestamp": PROD_TIMESTAMP},
        ),
        typed="The PAN call is failing. secret-key: not+base64+at+all??",
    )
    _context, result = diagnose_prod(messages, registry)
    issue = result.by_rule("AUTH.SECRET_KEY")[0]
    assert issue.confidence is Confidence.CONFIRMED
    assert "base64" in issue.explanation


# -- the foreign-credential refusal ----------------------------------------
def test_two_misread_keys_do_not_refuse_the_whole_thread(registry):
    """`PARTNER.FOREIGN_CREDENTIAL` refuses the draft outright, so firing on a
    misread throws away every provable fault on the ticket to report a second
    partner who was never there. A shape gate cannot save it -- `1`/`7` and
    `0`/`8` misreads stay 32-hex."""
    screenshot = (
        shot(developer_key=PROD_DEVELOPER_KEY)
        + f"developer_key: {PROD_DEVELOPER_KEY[:-1]}7\n"
    )
    request, _ = normalize_messages(thread(screenshot), registry.endpoints())
    assert request.evidence.is_ambiguous("developer_key")
    assert request.evidence.is_ocr_only("developer_key")

    _context, result = diagnose_prod(thread(screenshot), registry)
    assert not result.by_rule("PARTNER.FOREIGN_CREDENTIAL")


def test_a_typed_second_key_still_refuses(registry):
    """The rule must survive its guard: two keys where one was typed is exactly
    the shape it was written for."""
    messages = thread(
        shot(developer_key=PROD_DEVELOPER_KEY),
        typed=f"The PAN call is failing. developer_key: {'1' * 32}",
    )
    request, _ = normalize_messages(messages, registry.endpoints())
    assert request.evidence.is_ambiguous("developer_key")
    assert not request.evidence.is_ocr_only("developer_key")


# -- nothing reaches a partner-facing surface -------------------------------
@pytest.mark.parametrize(
    "key",
    [MISREAD_KEY, PROD_DEVELOPER_KEY[:-1] + "7"],
    ids=["short", "same-length"],
)
def test_no_abstention_states_a_correct_credential(registry, key):
    _context, result = diagnose_prod(thread(shot(developer_key=key)), registry)
    blob = result.to_json()
    assert PROD_DEVELOPER_KEY not in blob
    assert prod_secret_key() not in blob


def test_the_corrected_command_never_reprints_a_misread_credential(registry):
    """Found by reading a drafted body, not by a test failing.

    The abstention is right and it moved the finding out of `withheld`, so the
    substitution the builder applies to a *masked* credential stopped happening
    -- and the command headed "Corrected request" carried the 31-character
    misread under a finding that had just said we could not check it. A partner
    running that gets back the exact error they wrote in about.
    """
    from app.curlgen.builder import build_pair

    context, result = diagnose_prod(thread(shot(developer_key=MISREAD_KEY)), registry)
    pair = build_pair(context, result)
    assert pair.corrected is not None
    assert MISREAD_KEY not in pair.corrected
    # Named, not merely omitted: a credential the reply calls unverifiable and
    # the command below leaves out entirely reads as though we did not notice.
    assert "developer_key" in pair.corrected
    assert any("developer_key" in note for note in pair.placeholders), pair.placeholders
