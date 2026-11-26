"""The generated 3scale account password.

Worth being explicit about what this password is *for*, because it is easy to over-think: it is
never sent to anyone.  It does not appear in the credential email, the partner never receives
it, and nothing in the pipeline reads it back.  It exists solely because the 3scale "Add an
account" form requires the field.  So the only real requirements are: satisfy the portal's
policy, be unguessable, and never be reused.

That means we can afford to be strict about the character set.  Ambiguous glyphs are excluded
not for the partner's benefit but for ours -- if a human ever has to read one off a screen
during debugging, ``l`` versus ``1`` is a wasted afternoon.
"""

from __future__ import annotations

import secrets
import string
from typing import Final

from ..errors import ProvisionError

#: Characters that look like each other in most fonts.  Excluded from every class below.
AMBIGUOUS: Final = frozenset("0O1lI|`'\"")

LOWER: Final = tuple(c for c in string.ascii_lowercase if c not in AMBIGUOUS)
UPPER: Final = tuple(c for c in string.ascii_uppercase if c not in AMBIGUOUS)
DIGITS: Final = tuple(c for c in string.digits if c not in AMBIGUOUS)

#: Punctuation limited to characters that survive a form post, a shell echo, and a CSV export
#: without quoting games.  Deliberately excludes quotes, backslash, and the shell metacharacters.
SYMBOLS: Final = tuple("!@#$%^&*()-_=+[]{}:.,?")

ALPHABET: Final = LOWER + UPPER + DIGITS + SYMBOLS

#: One character from each class is forced, so the result always satisfies a "must contain
#: upper, lower, digit, symbol" policy rather than satisfying it with probability.
_CLASSES: Final = (LOWER, UPPER, DIGITS, SYMBOLS)

MIN_LENGTH: Final = len(_CLASSES)


def generate_password(length: int = 15) -> str:
    """Return a fresh CSPRNG password of exactly ``length`` characters.

    Guarantees at least one character from each of lower, upper, digit, and symbol -- forced
    rather than sampled, then shuffled, so class coverage is not left to chance on a short
    length.
    """
    if length < MIN_LENGTH:
        raise ProvisionError(
            f"password length {length} cannot satisfy all {MIN_LENGTH} character classes"
        )

    chars = [secrets.choice(cls) for cls in _CLASSES]
    chars.extend(secrets.choice(ALPHABET) for _ in range(length - MIN_LENGTH))

    # Fisher-Yates with a CSPRNG: without this the first four positions would always be
    # lower, upper, digit, symbol in that order -- a free hint to anyone guessing.
    for i in range(len(chars) - 1, 0, -1):
        j = secrets.randbelow(i + 1)
        chars[i], chars[j] = chars[j], chars[i]

    return "".join(chars)


def describe_policy(length: int = 15) -> str:
    """A human-readable summary for the dry-run plan.

    Exists so ``dry-run`` can say what *would* be generated without generating it -- printing a
    real password into a plan that gets pasted into a ticket is exactly the INV-3 leak we are
    avoiding.
    """
    return (
        f"{length} chars, CSPRNG, >=1 each of lower/upper/digit/symbol, "
        f"ambiguous characters ({''.join(sorted(AMBIGUOUS))}) excluded"
    )
