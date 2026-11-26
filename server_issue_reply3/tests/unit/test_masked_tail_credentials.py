"""A credential named by its **tail**: ``Developer Key: ending ...04a3``.

The shape arrived on a live production BBPS ticket (V SOFTWARE CONSULTING,
49430001) and nothing in the pipeline could see it. Two independent faults,
each of which alone was enough to lose the evidence:

* ``_MASKED`` requires four dots and ``_TRUNCATED`` anchors its three to the
  **end** of the value, so a *leading* ellipsis matched neither. The value read
  as not-masked-at-all, ``visible_edges`` returned ``None``, and the verdict
  came back ``UNKNOWN`` -- "we could not check it" -- about four characters the
  partner had shown us on purpose.
* the labelled-prose extractor captured the word ``ending`` as the developer
  key, and its value class excluded ``*`` so the canonical
  ``c1a4c*********04a3`` stopped at the first star, discarding both the mask
  and the visible tail.

The asymmetry the fix has to preserve is the one :class:`MaskedMatch`
documents: a visible character that *disagrees* is proof the value is wrong,
while every visible character agreeing proves nothing about the hidden run.
Four characters of a 32-hex key confirm nothing and never become ``VALID``.
"""

from __future__ import annotations

import pytest

from app.config.environments import (
    MIN_VISIBLE_CHARS,
    MaskedMatch,
    compare_masked,
    compare_masked_to_edges,
    looks_masked,
    looks_tail_visible,
    looks_truncated,
    visible_edges,
)
from app.config.masking import Secret
from app.evidence.extractor import _clean_labelled_value
from app.evidence.normalizer import normalize
from tests.unit.test_evidence_extraction import thread_of

#: The real key for 49430001. Its last four characters are what the partner
#: chose to show, and the mail said only "ending ...04a3".
KEY = Secret("c1a4c4e72348111e01485652fe8a04a3")


@pytest.mark.parametrize("written", ["...04a3", "…04a3", "... 04a3"])
def test_a_leading_ellipsis_is_a_mask(written: str) -> None:
    assert looks_masked(written)
    assert looks_tail_visible(written)
    assert visible_edges(written) == ("", "04a3")


@pytest.mark.parametrize("written", ["c1a4c4…04a3", "c1a4c4...04a3"])
def test_an_ellipsis_between_visible_runs_is_a_mask(written: str) -> None:
    """Read as a whole value it first crashed the constant-time compare on `…`,
    and without the crash reported a key right at both ends as CONFIRMED wrong."""
    assert looks_masked(written)
    assert visible_edges(written) == ("c1a4c4", "04a3")
    assert compare_masked(written, KEY) is MaskedMatch.AGREES
    assert compare_masked("c1a4c4…9999", KEY) is MaskedMatch.DIFFERS


def test_a_leading_ellipsis_is_not_a_trailing_clip() -> None:
    """``looks_truncated`` must stay prefix-shaped.

    ``_matches_possibly_truncated`` compares its visible run with
    ``startswith``, so folding the leading form in there would hand a suffix to
    a caller reading it as a prefix -- and the sandbox-credential rule would
    then judge ``04a3`` as the *opening* of the UAT secret-key.
    """
    assert not looks_truncated("...04a3")
    assert looks_truncated("12ePTZolsOAaZbXd7qaA...")


def test_the_visible_tail_agrees_with_the_key_we_hold() -> None:
    assert compare_masked("...04a3", KEY) is MaskedMatch.AGREES


def test_a_visible_tail_that_disagrees_is_proof() -> None:
    """The direction that is a real verdict: they showed us these characters."""
    assert compare_masked("...9999", KEY) is MaskedMatch.DIFFERS


def test_too_few_visible_characters_prove_nothing() -> None:
    assert MIN_VISIBLE_CHARS == 4
    assert compare_masked("...4a3", KEY) is MaskedMatch.UNKNOWN


def test_the_tail_is_judged_against_a_ledger_edge_record_too() -> None:
    """The production Developer Key case: neither side is whole."""
    assert compare_masked_to_edges("...04a3", "c1a4c…04a3") is MaskedMatch.AGREES
    assert compare_masked_to_edges("...9999", "c1a4c…04a3") is MaskedMatch.DIFFERS


def test_a_prose_qualifier_is_not_the_credential() -> None:
    """`ending` was emitted as the developer key itself."""
    request, _ = normalize(thread_of("Developer Key: ending ...04a3\n"))
    assert request.header("developer_key") == "...04a3"


@pytest.mark.parametrize(
    "line",
    [
        "Developer Key: ends with 04a3",
        "developer key: last 4 digits are 04a3",
    ],
)
def test_the_tail_is_read_without_an_ellipsis_at_all(line: str) -> None:
    request, _ = normalize(thread_of(f"{line}\n"))
    assert request.header("developer_key") == "04a3"


def test_a_mask_run_survives_the_labelled_prose_path() -> None:
    """It stopped at the first ``*``, so the tail never reached a rule."""
    request, _ = normalize(thread_of("developer_key: c1a4c*****************04a3\n"))
    provided = request.header("developer_key")
    assert provided == "c1a4c*****************04a3"
    assert visible_edges(provided) == ("c1a4c", "04a3")
    assert compare_masked(provided, KEY) is MaskedMatch.AGREES


@pytest.mark.parametrize(
    ("raw", "cleaned"),
    [
        # Markdown bold is symmetric; a mask run is not, and that is the only
        # thing separating these two.
        ("**c1a4c4e72348111e01485652fe8a04a3**", "c1a4c4e72348111e01485652fe8a04a3"),
        ("****04a3", "****04a3"),
        # Markers that carry the evidence, and must not be stripped.
        ("...04a3", "...04a3"),
        ("12ePTZolsOAaZbXd7qaA...", "12ePTZolsOAaZbXd7qaA..."),
        # Punctuation that belongs to the sentence, not to the value.
        ("9000023811.", "9000023811"),
        ("20810200,", "20810200"),
    ],
)
def test_cleaning_strips_the_wrapper_and_keeps_the_marker(raw: str, cleaned: str) -> None:
    assert _clean_labelled_value(raw) == cleaned


def test_markdown_closing_a_label_is_still_eaten() -> None:
    """`*HTTP Method:* GET` -- the star is punctuation around the label.

    Distinguished from a mask by the space after it: a mask run abuts its own
    visible characters.
    """
    request, _ = normalize(thread_of("*HTTP Method:* GET\n*URL:* https://api.eko.in:25002/x\n"))
    assert request.method == "GET"
