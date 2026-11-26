"""Has the partner told us, in their own words, that we never issued them keys?

A sibling of `environment_statement.py`, and written for the same reason: the
partner's prose carries a fact no rule can read off the request. There it is
which environment they are on; here it is whether they hold credentials for it
at all.

**Why this has to exist.** A partner who has not been provisioned for
production sends production calls with the only credentials they have -- the
UAT ones the console shows them -- and gets `403 Kindly use your production
key`. Every credential rule then fires, correctly and uselessly: the developer
key *is* wrong, the initiator id *is* wrong, the signature *is* wrong. The
reply that follows lists four corrections the partner cannot make, because the
values it asks for do not exist yet. It reads as blaming them for our own
provisioning gap, and it costs a round trip to discover that.

The standing owner rule covers exactly this case -- *never reply when the
problem or the fix is ours* -- but nothing could reach it, because "we have not
issued this partner production credentials" is account state and the engine
sees only documentation and a request.

**What it deliberately does not do.** It never decides the *diagnosis*. The
findings stand and are recorded in full; what changes is whether a reply built
from them may be sent unattended. A person reading the thread still sees every
verdict.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

#: The partner saying they hold no production credentials, or hold only UAT
#: ones. Each pattern is a sentence a real partner wrote, not a paraphrase.
#:
#: Narrow on purpose. "credentials" alone appears in every onboarding thread
#: there is; what earns a match is a statement of **absence** -- not received,
#: not issued, only UAT, please issue.
_NOT_ISSUED = (
    re.compile(
        r"\b(?:console|portal|dashboard)\b[^.\n]{0,60}\b(?:only|just)\b[^.\n]{0,30}"
        r"\b(?:uat|sandbox|staging|test)\b[^.\n]{0,30}\bcredential",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:have not|haven'?t|not yet|did not|didn'?t|never)\s+"
        r"(?:received|been (?:issued|given|provided|sent))\b[^.\n]{0,60}"
        r"\bcredential",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:issuance|reissue|re-issue)\b[^.\n]{0,40}"
        r"\b(?:fresh|new)?\s*production\s+(?:api\s+)?credential",
        re.IGNORECASE,
    ),
    # `issue`, `share` and `send` only with `fresh`/`new`: bare, they are every
    # ordinary complaint -- "an issue with production credentials", "we share
    # the production credential in the header" -- and a match withholds the
    # reply as `refused_credentials_not_issued`, so the partner gets nothing.
    re.compile(
        r"\b(?:issue|share|send)\b[^.\n]{0,40}"
        r"\b(?:fresh|new)\s+production\s+(?:api\s+)?credential",
        re.IGNORECASE,
    ),
    re.compile(
        r"\bproduction\s+(?:api\s+)?credentials?\b[^.\n]{0,40}"
        r"\b(?:not received|pending|awaited|not yet)\b",
        re.IGNORECASE,
    ),
)

#: Our own platform telling them the same thing, quoted back in the ticket. A
#: 403 carrying this message is the platform saying "these are not production
#: keys", which is the same fact from the other side.
_PLATFORM_SAID = re.compile(
    r"kindly use your production key|use your production key",
    re.IGNORECASE,
)


@dataclass(frozen=True, slots=True)
class CredentialStatement:
    """What the thread says about whether production credentials exist."""

    not_issued: bool = False
    #: The sentence that carried it, for the operator log. Never a credential:
    #: the patterns match statements of absence, not values.
    excerpt: str = ""

    def __bool__(self) -> bool:
        return self.not_issued


def read(text: str) -> CredentialStatement:
    """Does this thread state that production credentials were never issued?

    Requires the partner's own statement. The platform's `403` message alone is
    **not** enough: a partner who holds production keys and pasted a UAT one by
    mistake sees the identical error, and that is a real partner-side fault the
    credential rules answer correctly. Only a statement of absence changes who
    the fix belongs to.
    """
    if not text:
        return CredentialStatement()
    for pattern in _NOT_ISSUED:
        found = pattern.search(text)
        if found is not None:
            return CredentialStatement(
                not_issued=True,
                excerpt=" ".join(found.group(0).split())[:120],
            )
    return CredentialStatement()


def corroborated(text: str) -> bool:
    """True when our own platform said it too. Operator detail, not a gate."""
    return bool(text) and _PLATFORM_SAID.search(text) is not None
