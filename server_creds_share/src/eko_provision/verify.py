"""Pre-send verification: prove the rendered mail carries the right credentials.

This is the last gate before a credential leaves the system. Today "leaves" means *a draft is
created*; when sending lands it will mean *sent*, and the gate belongs in the same place either
way -- immediately before the irreversible act, not at startup.

Why this exists when ``compose._preflight`` already runs: ``_preflight`` checks the values it was
*handed* (non-blank, not a spec sample, URLs look like URLs). It cannot detect the two failures
that actually matter here, because it never reads the rendered output:

1. **A substitution went to the wrong place.** A template edit that swaps two labels, or an HTML
   part that keeps a stale variable, produces a mail where ``Developer Key:`` shows the
   authenticator or where the text and HTML parts disagree. Both parts are sent together, so a
   partner reading the HTML gets a different key from one reading plain text.
2. **A value is not the authoritative one.** The bundle is assembled from three sources
   (decision D9) and only the DB and 3scale are authoritative. Comparing the *rendered* mail back
   against those sources closes the loop -- if the mail says something the sources do not, the mail
   is wrong, whatever produced it.

It also catches the cross-partner case that INV-3's fixture guard is written against: a second,
unexpected 32-hex value in the body means a key that is not this partner's is in the mail.

**No value is ever named in a problem string.** Problems carry the field label and a fingerprint,
because the exception text reaches logs, ``Outcome.detail`` and the API.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Final

from .errors import QuarantineError
from .models import CredentialBundle, DerivedIdentity, Stage
from .state import fingerprint

#: The three credential fields, in the order they appear in the mail.
CREDENTIAL_FIELDS: Final = ("user_key", "initiator_id", "authenticator_key")

#: The only field a repair may refresh. The User Key can legitimately rotate in 3scale between
#: HARVEST and COMPOSE, and re-reading it is idempotent (which is why KEY_HARVESTED -> KEY_HARVESTED
#: is a legal transition). The other two come from the DB and the mail: if either is wrong, nothing
#: this process can re-read will fix it, so retrying would only burn attempts on an ambiguity.
REPAIRABLE_FIELDS: Final = frozenset({"user_key"})

#: Plain-text labels. Anchored to the line so a mention of "Developer Key" in prose cannot match.
_TEXT_PATTERNS: Final = {
    "user_key": re.compile(r"^Developer Key:[ \t]*(\S+)[ \t]*$", re.M),
    "initiator_id": re.compile(r"^Initiator ID:[ \t]*(\S+)[ \t]*$", re.M),
    "authenticator_key": re.compile(r"^Authenticator Key:[ \t]*(\S+)[ \t]*$", re.M),
}

#: HTML labels. The template wraps each value in a <code> element immediately after the label.
_HTML_PATTERNS: Final = {
    "user_key": re.compile(r"Developer Key:\s*<code[^>]*>([^<]+)</code>", re.I),
    "initiator_id": re.compile(r"Initiator ID:\s*<code[^>]*>([^<]+)</code>", re.I),
    "authenticator_key": re.compile(r"Authenticator Key:\s*<code[^>]*>([^<]+)</code>", re.I),
}

#: A User Key's shape. Used to detect a *second* one, not to validate the first.
_HEX32: Final = re.compile(r"\b[0-9a-fA-F]{32}\b")


@dataclass(frozen=True)
class Verification:
    """The outcome of one verification pass.

    ``fields`` is what makes a bounded repair possible: the pipeline can ask "is everything that
    went wrong something a re-harvest could fix?" without parsing the problem strings.
    """

    problems: tuple[str, ...]
    fields: frozenset[str]

    @property
    def ok(self) -> bool:
        return not self.problems

    @property
    def repairable(self) -> bool:
        """True when every implicated field is one a re-read could legitimately change."""
        return bool(self.problems) and self.fields <= REPAIRABLE_FIELDS

    def summary(self) -> str:
        return "; ".join(self.problems)


def _extract(patterns: dict[str, re.Pattern[str]], body: str) -> dict[str, str | None]:
    return {
        field: (match.group(1).strip() if (match := pattern.search(body)) else None)
        for field, pattern in patterns.items()
    }


def verify_rendered_credentials(
    bundle: CredentialBundle,
    identity: DerivedIdentity,
    text: str,
    html: str,
    *,
    csp_code: str,
    recipient: str,
    expected_recipient: str,
    authoritative_user_key: str | None = None,
) -> Verification:
    """Check the rendered mail against the bundle and against the authoritative sources.

    Pure and offline: it reads strings, so every case is unit-testable without a browser, a DB or
    a mailbox. ``authoritative_user_key`` is the caller's *fresh* read from 3scale — the caller does
    the I/O, this function only compares.

    Passing it is what closes the last hole: without it, a bundle whose key rotated in 3scale after
    HARVEST is internally consistent with the mail rendered from it, so every other check passes and
    the partner receives a key that no longer works.
    """
    expected = {
        "user_key": bundle.user_key.get_secret_value(),
        "initiator_id": bundle.initiator_id,
        "authenticator_key": bundle.authenticator_key.get_secret_value(),
    }
    in_text = _extract(_TEXT_PATTERNS, text)
    in_html = _extract(_HTML_PATTERNS, html)

    problems: list[str] = []
    fields: set[str] = set()

    def fail(field: str, problem: str) -> None:
        problems.append(problem)
        fields.add(field)

    # 1-3. Every field must appear in BOTH parts and equal the bundle in both. Checking each part
    # separately rather than comparing the parts to each other means a mail where both parts are
    # consistently wrong still fails.
    for field in CREDENTIAL_FIELDS:
        want = expected[field]
        for part_name, found in (("text", in_text[field]), ("html", in_html[field])):
            if found is None:
                fail(field, f"{field} is missing from the {part_name} part")
            elif found != want:
                fail(
                    field,
                    f"{field} in the {part_name} part does not match the bundle "
                    f"(part={fingerprint(found)}, bundle={fingerprint(want)})",
                )

    # 4. The two values the DB owns must still be the DB's. The bundle is built a stage earlier, so
    # this catches a bundle rebuilt from the wrong identity as well as a mangled one.
    if bundle.initiator_id != identity.initiator_id:
        fail(
            "initiator_id",
            "initiator_id does not match the DB-derived identity "
            f"(bundle={fingerprint(bundle.initiator_id)}, "
            f"db={fingerprint(identity.initiator_id)})",
        )
    if bundle.authenticator_key.get_secret_value() != str(identity.authenticator_key):
        fail(
            "authenticator_key",
            "authenticator_key does not match the DB-derived identity "
            f"(bundle={fingerprint(bundle.authenticator_key.get_secret_value())}, "
            f"db={fingerprint(str(identity.authenticator_key))})",
        )

    # 4b. The User Key's authority is 3scale, not the bundle. This is the only check that can catch
    # a rotation between HARVEST and COMPOSE, and it is the reason a repair exists at all.
    if (
        authoritative_user_key is not None
        and bundle.user_key.get_secret_value() != authoritative_user_key
    ):
        fail(
            "user_key",
            "user_key does not match the current 3scale value "
            f"(bundle={fingerprint(bundle.user_key.get_secret_value())}, "
            f"3scale={fingerprint(authoritative_user_key)})",
        )

    # 5. Mis-addressing is as damaging as a wrong key: the wrong partner receives live credentials.
    if recipient != expected_recipient:
        fail(
            "recipient",
            f"recipient {recipient!r} is not the configured address {expected_recipient!r}",
        )

    # 6. The partner is told which id to test with; a blank or foreign one is a support ticket.
    if f"cspid: {csp_code}" not in text:
        fail("csp_code", f"the text part does not name cspid {csp_code}")

    # 7. Exactly one 32-hex value may appear, and it must be this partner's key. A second one means
    # another partner's key reached this mail -- unrecoverable if it is sent.
    strays = {value for value in _HEX32.findall(text) if value != expected["user_key"]}
    if strays:
        fail(
            "user_key",
            f"the text part carries {len(strays)} unexpected 32-hex value(s) "
            f"({', '.join(sorted(fingerprint(s) for s in strays))})",
        )

    return Verification(problems=tuple(problems), fields=frozenset(fields))


def assert_ready_to_send(
    bundle: CredentialBundle,
    identity: DerivedIdentity,
    text: str,
    html: str,
    *,
    csp_code: str,
    recipient: str,
    expected_recipient: str,
    authoritative_user_key: str | None = None,
) -> None:
    """Raise ``QuarantineError`` unless the rendered mail verifies.

    Quarantine rather than a retryable failure, per INV-4: a credential that does not match its
    source is an ambiguity, and retrying an ambiguity means guessing at a credential.
    """
    result = verify_rendered_credentials(
        bundle,
        identity,
        text,
        html,
        csp_code=csp_code,
        recipient=recipient,
        expected_recipient=expected_recipient,
        authoritative_user_key=authoritative_user_key,
    )
    if not result.ok:
        raise QuarantineError(
            f"the rendered credential mail failed verification: {result.summary()}",
            stage=Stage.KEY_HARVESTED.value,
            csp_code=csp_code,
        )
