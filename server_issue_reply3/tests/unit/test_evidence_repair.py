"""`app/evidence/repair.py` on its own, against the six real misreads.

The misreads and their counts come from the 41 transcriptions in
`data/ocr_cache/`: `ekoicici` 11 correct, `ekoicil` 2, `ekoicilc` 2, `ekolicic`
1, `ekoicid` 1 -- 6 wrong of 17 sightings, 65%. `ekoapi` was read correctly 6
times out of 6.
"""

from __future__ import annotations

import pytest

from app.evidence.repair import MAX_DISTANCE, distance, snap_path_prefix

#: The real vocabulary: the two API names this project's two environments serve.
KNOWN = ("ekoapi", "ekoicici")

#: Every wrong read of `ekoicici` in the cache.
MISREADS = ("ekoicil", "ekoicilc", "ekolicic", "ekoicid")


def url_with(segment: str, version: str = "v3") -> str:
    return f"https://api.eko.in:25002/{segment}/{version}/tools/kyc/pan-advanced"


def segment_of(url: str) -> str:
    return url.split("/")[3]


# -- the distance ----------------------------------------------------------
def test_distance_is_a_metric_on_the_cases_that_matter():
    assert distance("ekoicici", "ekoicici") == 0
    assert distance("ekoicic", "ekoicici") == 1
    assert distance("ekoicilc", "ekoicici") == 2
    # Symmetric, unlike `SequenceMatcher.ratio()`, which is why this is not
    # `difflib`.
    for a, b in (("ekoicil", "ekoicici"), ("ekoapi", "ekoicici")):
        assert distance(a, b) == distance(b, a)


def test_distance_exits_early_rather_than_computing_a_large_answer():
    """`limit + 1` means "further than you asked about", not a real distance."""
    assert distance("ekoapi", "ekoicici") == MAX_DISTANCE + 1
    assert distance("a", "z" * 40) == MAX_DISTANCE + 1
    assert distance("ekoicici", "ekoapi", limit=1) == 2


# -- every real misread snaps ---------------------------------------------
@pytest.mark.parametrize("misread", MISREADS)
def test_each_measured_misread_snaps_to_ekoicici(misread):
    repaired, note = snap_path_prefix(url_with(misread), KNOWN)
    assert segment_of(repaired) == "ekoicici"
    assert note is not None and misread in note and "snapped" in note


@pytest.mark.parametrize("misread", MISREADS)
def test_no_measured_misread_is_within_reach_of_ekoapi(misread):
    """The other direction of the same fact: `ekoapi` is 3 or more edits away
    from every one of them, so there was never a competing candidate."""
    assert distance(misread, "ekoapi") >= 3


# -- what must not be touched ---------------------------------------------
@pytest.mark.parametrize("segment", ["ekoicici", "ekoapi", "EkoIcici"])
def test_a_correct_segment_is_left_alone(segment):
    url = url_with(segment)
    assert snap_path_prefix(url, KNOWN) == (url, None)


@pytest.mark.parametrize("version", ["v1", "v2", "v3"])
def test_the_version_is_carried_through_byte_for_byte(version):
    """`v1` and `v3` are one edit apart and both are live in production, so
    snapping the version would destroy the advisory `UrlApiVersionRule` exists
    to give."""
    repaired, _note = snap_path_prefix(url_with("ekoicilc", version), KNOWN)
    assert f"/ekoicici/{version}/" in repaired


def test_an_unrelated_api_name_is_not_snapped():
    """The shared-lead floor. A name that does not even start `eko` is not a
    transcription of one that does."""
    for segment in ("payments", "wallet", "internal"):
        url = url_with(segment)
        assert snap_path_prefix(url, KNOWN) == (url, None)


def test_a_path_with_no_version_prefix_is_not_touched():
    for url in (
        "https://api.eko.in:25002/tools/kyc/pan-advanced",
        "https://api.eko.in:25002/",
        "https://api.eko.in:25002",
        "/ekoicilc",  # a segment, but no /vN after it
    ):
        assert snap_path_prefix(url, KNOWN) == (url, None)


def test_only_the_first_segment_is_considered():
    """A later segment that happens to look like an API name is a path, not a
    prefix."""
    url = "https://api.eko.in:25002/ekoicici/v3/ekoicilc/pan"
    assert snap_path_prefix(url, KNOWN) == (url, None)


# -- default-off ----------------------------------------------------------
def test_no_vocabulary_means_no_repair():
    """The safety property: nothing here holds a prefix of its own, so a caller
    that does not supply the environment profiles gets no rewriting at all."""
    url = url_with("ekoicilc")
    assert snap_path_prefix(url) == (url, None)
    assert snap_path_prefix(url, ()) == (url, None)
    assert snap_path_prefix(None, KNOWN) == (None, None)
    assert snap_path_prefix("", KNOWN) == ("", None)


# -- a rooted path, which is how BBPS tickets arrive ----------------------
def test_a_host_less_path_is_repaired_in_place():
    repaired, note = snap_path_prefix("/ekoicilc/v3/customer/payment", KNOWN)
    assert repaired == "/ekoicici/v3/customer/payment"
    assert note is not None


# -- the abstentions, on an adversarial vocabulary -----------------------
#: Two names 2 edits apart, which the real pair is not: `ekoapi` and `ekoicici`
#: are 4 apart with thresholds of 1 and 2, so nothing can be within reach of
#: both and these branches are unreachable on real input. They exist for a
#: vocabulary that gains a third environment or a renamed prefix, and they are
#: tested where they can actually fire.
ADVERSARIAL = ("ekoalphabetsoupa", "ekoalphabetsou")


def test_a_near_tie_abstains_rather_than_guessing():
    url = url_with("ekoalphabetsoupb")
    repaired, note = snap_path_prefix(url, ("ekoalpha", "ekoalphb"))
    assert repaired == url
    repaired, note = snap_path_prefix(url_with("ekoalch"), ("ekoalpha", "ekoalphb"))
    assert segment_of(repaired) == "ekoalch"
    assert note is not None and "near-tie" in note


def test_a_clear_winner_among_two_candidates_still_needs_corroboration():
    url = url_with("ekoalphabetsoupab")
    repaired, note = snap_path_prefix(url, ADVERSARIAL)
    assert repaired == url
    assert note is not None and "nothing outside the screenshot" in note


def test_corroboration_from_the_typed_text_unlocks_that_snap():
    url = url_with("ekoalphabetsoupab")
    typed = "we are calling https://api.eko.in:25002/ekoalphabetsoupa/v3/x"
    repaired, note = snap_path_prefix(url, ADVERSARIAL, typed)
    assert segment_of(repaired) == "ekoalphabetsoupa"
    assert note is not None and "snapped" in note


def test_corroboration_cannot_break_a_near_tie():
    """Order matters: a tie is refused before corroboration is consulted, so a
    thread naming both prefixes cannot talk us into picking one."""
    url = url_with("ekoalch")
    both = "we use ekoalpha on staging and ekoalphb on production"
    repaired, note = snap_path_prefix(url, ("ekoalpha", "ekoalphb"), both)
    assert repaired == url
    assert note is not None and "near-tie" in note
