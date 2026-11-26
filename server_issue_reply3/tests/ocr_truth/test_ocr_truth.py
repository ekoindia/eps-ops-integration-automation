"""Decision accuracy on a misread transcription.

Every case is diagnosed twice -- once from the hand-typed truth, once from what
OCR actually returned -- and the two sets of findings must agree, allowing only
a declared credential abstention. See `truth.py` for why that, and not
character accuracy, is the property worth holding.

    python -m pytest tests/ocr_truth -q
    python -m pytest tests/ocr_truth -q -s        # prints the CER table
"""

from __future__ import annotations

import pytest

from tests.conftest import PROD_NOW, make_prod_profile
from tests.golden.cases import PROD_PARTNER
from tests.ocr_truth.truth import (
    CASE_DIR,
    TruthCase,
    cases,
    character_error_rate,
    decision_diff,
    findings,
    rule_for,
)

ALL = cases()


@pytest.fixture
def prod_profile():
    return make_prod_profile(PROD_PARTNER.credentials)


def run(text: str, registry, prod_profile) -> dict[str, str]:
    return findings(text, registry, prod_profile, PROD_PARTNER, PROD_NOW)


# -- the harness has cases at all ------------------------------------------
def test_the_case_directory_is_not_empty():
    """A suite that silently measures nothing looks exactly like a passing one.

    The same reason the sibling project's corpus audit fails rather than passes
    when it finds nothing to scan.
    """
    assert CASE_DIR.exists()
    assert len(ALL) >= 6, [c.name for c in ALL]


def test_every_case_declares_a_reason_for_existing():
    for case in ALL:
        assert case.notes.strip(), f"{case.name} has no notes"
        assert case.truth.strip() and case.read.strip(), case.name


# -- the property ----------------------------------------------------------
@pytest.mark.parametrize("case", ALL, ids=lambda c: c.name)
def test_a_misread_does_not_change_what_we_tell_the_partner(
    case: TruthCase, registry, prod_profile
):
    truth_findings = run(case.truth, registry, prod_profile)
    read_findings = run(case.read, registry, prod_profile)
    diff = decision_diff(
        truth_findings, read_findings, case.expect_abstentions, case.known_limits
    )

    assert not diff.extra, (
        f"{case.name}: the misread invented {diff.extra} -- a partner told about a "
        f"fault that is not there"
    )
    assert not diff.missing, (
        f"{case.name}: the misread lost {diff.missing} -- a fault we stopped reporting"
    )
    assert not diff.hardened, (
        f"{case.name}: the misread stated {diff.hardened} *more* firmly than the "
        f"correct read, which is exactly the shape G3 was"
    )


@pytest.mark.parametrize("case", ALL, ids=lambda c: c.name)
def test_each_declared_abstention_actually_happens(
    case: TruthCase, registry, prod_profile
):
    """The intent, asserted independently of the comparison above.

    `decision_diff` *permits* a declared abstention; it does not require one. A
    case that declared `developer_key` and then silently stopped abstaining
    would pass the property test while having lost the behaviour it exists for.
    """
    if not case.expect_abstentions:
        return
    read_findings = run(case.read, registry, prod_profile)
    for canonical in case.expect_abstentions:
        rule_id = rule_for(canonical)
        assert rule_id in read_findings, (
            f"{case.name}: expected {rule_id} to abstain, got "
            f"{sorted(read_findings)}"
        )
        assert read_findings[rule_id] == "UNCONFIRMED", (
            f"{case.name}: {rule_id} is {read_findings[rule_id]}, not an abstention"
        )


@pytest.mark.parametrize("case", ALL, ids=lambda c: c.name)
def test_each_declared_limit_is_still_a_limit(case: TruthCase, registry, prod_profile):
    """A limit is asserted to still fire, so a fix cannot pass unnoticed.

    This is what separates `known_limits` from an ignore-list. The day a
    base64-shaped signature misread stops being accused at CONFIRMED, this test
    fails and says to delete the declaration -- rather than the record quietly
    outliving the problem it describes.
    """
    if not case.known_limits:
        return
    truth_findings = run(case.truth, registry, prod_profile)
    read_findings = run(case.read, registry, prod_profile)
    for rule_id in case.known_limits:
        assert truth_findings.get(rule_id) != read_findings.get(rule_id), (
            f"{case.name}: {rule_id} now decides the same either way -- the limit is "
            f"fixed, so remove it from known_limits"
        )


@pytest.mark.parametrize("case", ALL, ids=lambda c: c.name)
def test_an_abstention_is_never_declared_where_the_read_is_clean(
    case: TruthCase, registry, prod_profile
):
    """The other direction: a clean read must reach a full verdict.

    Without this, abstaining on *everything* from a screenshot would pass every
    other test here -- and it is the failure mode the shape gate exists to
    prevent, because most of the mailbox is screenshots.
    """
    if case.truth != case.read:
        return
    assert not case.expect_abstentions, (
        f"{case.name}: the read is identical to the truth, so nothing can be a misread"
    )
    read_findings = run(case.read, registry, prod_profile)
    assert not [
        rule_id
        for rule_id, confidence in read_findings.items()
        if rule_id.startswith("AUTH.") and confidence == "UNCONFIRMED"
    ], read_findings


# -- the number, reported and deliberately not asserted --------------------
def test_the_character_error_rate_is_reported_not_gated(capsys):
    """Printed for a human, with no threshold attached.

    100% transcription is unreachable -- the information is not in the pixels --
    so a CER gate would either be so loose it never fires or would fail the
    build for a misread the decision layer already handles correctly. What it
    is good for is noticing a *regression*: a provider or prompt change that
    makes reads suddenly much worse shows up here first.
    """
    with capsys.disabled():
        print(
            "\n  case                                                   CER   "
            "abstains       known limit"
        )
        for case in ALL:
            rate = character_error_rate(case.truth, case.read)
            allowed = ",".join(case.expect_abstentions) or "-"
            limits = ",".join(case.known_limits) or "-"
            print(f"  {case.name:52s} {rate:5.1%}   {allowed:14s} {limits}")
    for case in ALL:
        assert 0.0 <= character_error_rate(case.truth, case.read) <= 1.0


def test_the_error_rate_measures_what_it_claims_to():
    assert character_error_rate("ekoicici", "ekoicici") == 0.0
    assert character_error_rate("ekoicici", "ekoicilc") == pytest.approx(2 / 8)
    assert character_error_rate("", "") == 0.0
    assert character_error_rate("", "x") == 1.0
