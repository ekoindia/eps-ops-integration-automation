"""Normalise the typographic damage that email does to pasted code.

A request pasted into a rich-text mail client does not survive intact. Rendering
the HTML back to text leaves non-breaking spaces where the indentation was, and
Word-style autocorrect turns ``"`` into ``"``. Both are invisible to the person
who sent it and fatal to a parser: ``json.loads`` rejects U+00A0 as whitespace,
and ``shlex`` does not recognise a curly quote as a quote.

A real ticket lost its entire request body to a single ``\\xa0`` -- the reply
would have told the partner that fields they had plainly sent were missing.

Only characters that are invisible or typographic substitutes are touched;
nothing that could be part of a credential or a URL.
"""

from __future__ import annotations

#: Unicode spaces that should read as an ordinary space.
_SPACES = "               　"

#: Zero-width characters, which are pure noise in pasted code.
_INVISIBLE = "\u200b‌‍⁠﻿"

_TRANSLATION = {
    **{ord(ch): " " for ch in _SPACES},
    **{ord(ch): None for ch in _INVISIBLE},
    ord("‘"): "'",
    ord("’"): "'",
    ord("‚"): "'",
    ord("“"): '"',
    ord("”"): '"',
    ord("„"): '"',
    ord("–"): "-",
    ord("—"): "-",
}


def normalise(text: str) -> str:
    """Replace invisible and typographic characters with their plain equivalents."""
    if not text:
        return text
    return text.translate(_TRANSLATION)


#: Below this many characters, a transcription cannot carry a URL, a header or
#: a credential -- the only things anything downstream reads out of one.
MIN_USEFUL_CHARS = 3

#: What a model returns when it was told to answer with "an empty string" and
#: complied *literally*: the two quote characters, as text. `"\"\"".strip()` is
#: truthy, so every emptiness check in the project passed on these and two
#: blank reads were cached forever and reported as successes (G1).
_DEGENERATE = frozenset(('""', "''", '""""', "''''", '"', "'", "``"))


def looks_textless(text: str | None) -> bool:
    """Whether a transcription carries no usable text at all.

    Stricter than ``not text.strip()`` on purpose, and the strictness is the
    whole point: the failure this exists to catch is a *non-empty* string that
    means "empty".
    """
    if not text:
        return True
    stripped = text.strip()
    if stripped in _DEGENERATE:
        return True
    return len(stripped) < MIN_USEFUL_CHARS
