"""Snap an OCR-mangled API path segment back onto a known one.

G2. ``ekoicici`` was transcribed as ``ekoicilc``, ``ekoicil``, ``ekolicic`` and
``ekoicid`` -- six wrong reads of fifteen, all one or two lookalike glyphs out
(``I``/``l``, ``O``/``0``, ``S``/``5``). Two layers then read that one string
differently: :func:`app.diagnosis.context._endpoint_path` strips any
``/<api>/v<n>`` prefix without complaint, so the endpoint resolves, while
``UrlApiVersionRule`` compares the prefix literally and fires **against the
partner** for a URL they wrote correctly. The corrected cURL reprinted the
mangled prefix on top of that, so the command we handed back 404'd.

Three properties this module deliberately has:

* **no default vocabulary.** ``known_prefixes`` defaults to ``()``, which means
  no repair. Only a caller that holds the real environment profiles supplies
  the pair, so nothing here can invent a prefix -- the duplication that
  ``scope.PRODUCTION_PATH_MARKERS`` already is;
* **the version is never touched.** ``v1``/``v3`` is edit distance 1 and v1 and
  v2 are *live in production*, so snapping the version would destroy the exact
  advisory ``UrlApiVersionRule`` exists to give;
* **no `difflib`.** ``SequenceMatcher.ratio()`` is not a metric and its
  behaviour has drifted across CPython releases, which is not something to pin
  a golden suite to. The distance below is a bounded Levenshtein with an early
  exit.

What it knowingly accepts: a screenshot-only view of a URL the partner really
did type wrong gets silently corrected. Accepted because the base URL is
copy-pasted from onboarding -- realistic mistakes are the version, the host or
the port, not the API name -- because nothing in the evidence separates that
from OCR noise, and because the alternative is not "report it correctly" but
"keep the current false accusation".
"""

from __future__ import annotations

import re

__all__ = ["MAX_DISTANCE", "distance", "known_api_names", "snap_path_prefix"]

#: A leading ``/<api>/v<n>`` prefix, captured in parts so the API segment can be
#: replaced while the version is carried through byte for byte.
_API_PREFIX = re.compile(r"^/([A-Za-z][A-Za-z0-9_-]*)(/v\d+)(?=/|$)", re.IGNORECASE)

#: Everything up to and including the authority of an absolute URL.
_AUTHORITY = re.compile(r"^[A-Za-z][A-Za-z0-9+.\-]*://[^/]*")

#: The furthest a candidate is ever considered. An early exit rather than a
#: cap on the answer: past this the distance is not worth computing, and every
#: real misread measured is 2 or less.
MAX_DISTANCE = 3

#: How many leading characters a candidate must share with the target. All six
#: real misreads keep ``eko``; nothing that does not is a transcription of it.
_SHARED_LEAD = 3

#: A runner-up this close makes the winner a coin toss. Abstain instead -- and
#: note that abstaining on *every* near-tie is what makes "never break a tie
#: toward production" true here: this module is not told which prefix is the
#: production one, so it cannot prefer it. Breaking one that way would flip
#: `classify_environment` and hand a staging partner production's expected
#: credentials, or the reverse.
_MIN_MARGIN = 2


def known_api_names(*version_prefixes: str) -> tuple[str, ...]:
    """The API-name segment of each ``/<api>/v<n>`` prefix, de-duplicated.

    The vocabulary a caller supplies to :func:`snap_path_prefix`, derived from
    the prefixes the environment profiles already hold rather than written down
    a second time. Order is preserved and duplicates collapse, so passing one
    prefix twice -- which is what happens when staging and production are
    configured the same way -- yields one candidate rather than a permanent
    near-tie that abstains on everything.
    """
    names = []
    for prefix in version_prefixes:
        segments = [segment for segment in (prefix or "").split("/") if segment]
        if segments:
            names.append(segments[0])
    return tuple(dict.fromkeys(names))


def distance(left: str, right: str, limit: int = MAX_DISTANCE) -> int:
    """Levenshtein distance, or ``limit + 1`` once it is certainly past ``limit``.

    Bounded because the answer is only ever compared against a small threshold:
    a caller does not need to know whether two strings are 9 or 14 edits apart.
    """
    if left == right:
        return 0
    if abs(len(left) - len(right)) > limit:
        return limit + 1

    previous = list(range(len(right) + 1))
    for i, lch in enumerate(left, start=1):
        current = [i]
        for j, rch in enumerate(right, start=1):
            current.append(
                min(
                    previous[j] + 1,          # deletion
                    current[j - 1] + 1,       # insertion
                    previous[j - 1] + (lch != rch),  # substitution
                )
            )
        if min(current) > limit:
            return limit + 1
        previous = current
    return previous[-1]


def snap_path_prefix(
    url: str | None,
    known_prefixes: tuple[str, ...] = (),
    corroborated: str = "",
) -> tuple[str, str | None]:
    """``(url, note)``: the URL to carry forward, and what to record about it.

    ``note`` is ``None`` for the ordinary case -- no prefix, a prefix that is
    already one of ``known_prefixes``, or nothing close enough to be a misread
    of one. Where it is a sentence, it is operator-facing and says which of two
    things happened: a segment was snapped, or a near-miss was left alone.

    ``known_prefixes`` are API-name segments (``"ekoapi"``, ``"ekoicici"``),
    not whole prefixes: the version travels separately and is never a candidate
    for repair.

    ``corroborated`` is any text in the thread that did **not** come from OCR.
    Where two known prefixes are both within threshold, the target has to
    appear there for the snap to happen -- a second, independent sighting of
    the literal, rather than a preference between two guesses.
    """
    if not url or not known_prefixes:
        return url, None

    authority = _AUTHORITY.match(url)
    head = authority.group(0) if authority else ""
    path = url[len(head) :]
    found = _API_PREFIX.match(path)
    if found is None:
        return url, None

    segment = found.group(1)
    lowered = segment.lower()
    if any(lowered == p.lower() for p in known_prefixes):
        return url, None  # already one of ours; nothing to repair

    near = sorted(
        (distance(lowered, p.lower()), p)
        for p in known_prefixes
        if _plausible(lowered, p)
    )
    if not near:
        return url, None

    best_distance, best = near[0]
    if len(near) > 1 and near[1][0] - best_distance < _MIN_MARGIN:
        return url, (
            f"the path segment {segment!r} is a near-tie between {near[0][1]!r} and "
            f"{near[1][1]!r}, so it was left exactly as read"
        )
    if len(near) > 1 and best.lower() not in corroborated.lower():
        return url, (
            f"the path segment {segment!r} reads as {best!r} but nothing outside the "
            f"screenshot names {best!r}, so it was left exactly as read"
        )

    repaired = f"{head}/{best}{found.group(2)}{path[found.end() :]}"
    return repaired, (
        f"the path segment {segment!r} was read from a screenshot and snapped to "
        f"{best!r} ({best_distance} character(s) apart)"
    )


def _plausible(segment: str, prefix: str) -> bool:
    """Whether ``prefix`` is close enough to ``segment`` to be what was meant.

    Two independent gates. The **threshold scales with the target** --
    ``max(1, len // 4)`` is 2 for ``ekoicici`` and 1 for ``ekoapi`` -- because
    a longer name has more places for a glyph to go wrong and a short one has
    fewer edits between it and something else entirely. The **shared lead** is
    a floor under that: it is what keeps ``ekoicid`` from being read as a
    two-edit variant of some unrelated three-letter name.
    """
    if segment[:_SHARED_LEAD].lower() != prefix[:_SHARED_LEAD].lower():
        return False
    threshold = max(1, len(prefix) // 4)
    return distance(segment, prefix.lower(), threshold) <= threshold
