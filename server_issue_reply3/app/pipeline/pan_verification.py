"""Does the partner report a PAN verification failure during onboarding? (2026-12-07)

Nexone (thread `1a245b7b6970e053`) wrote "AEPS Onboarding – PAN Verification
Failed for Retailers": prose and a screenshot of their own portal saying "The bank
could not verify this PAN", and no request or response. Nothing in it is API
vocabulary, so the relevance gate turned it away and the ask declined it as
naming no API call; the partner got only the holding reply a day later.

The owner's decision: that one shape gets a fixed ask
(`Trigger.PAN_VERIFICATION_FAILED`), and nothing else changes. This module only
recognises the shape. It is pure -- no mailbox, no store, no clock -- and the
orchestrator reaches it only for a thread the keyword gate refused and that
carries no request or response.

Two signals, both required, read from the partner's own words (subject, body
with quoted chains removed, and attachment text -- the screenshot is often
where the error is):

* **a PAN verification failure**, said as a failure: "could not verify this
  PAN", "PAN verification failed", "PAN not verified". A mail that merely
  mentions a PAN, or asks how PAN verification works, is not one;
* **onboarding context**: onboarding, registration, AePS, retailer, agent, KYC.
  The PAN *APIs* (PAN Lite, PAN Advanced) fail with a request in the thread and
  are the rule engine's; without this signal a partner asking about those would
  be sent an onboarding ask.
"""

from __future__ import annotations

import re

from app.domain.models import Thread
from app.evidence.quoting import strip_quoted

_FLAGS = re.IGNORECASE

#: A PAN verification failure, said as one. Bounded within a sentence-ish span
#: so a "PAN" in one paragraph and a "failed" in another do not pair up.
_PAN_FAILURE = re.compile(
    # "could not / unable to / failed to verify (this) PAN"
    r"\b(?:could\s*n[o']?t|can\s*n[o']?t|unable\s+to|failed\s+to|not\s+able\s+to)\s+"
    r"(?:verify|validate)\s+(?:this\s+|the\s+|their\s+|your\s+|retailer'?s?\s+)?pan\b"
    # "PAN (card) verification failed / failure / error"
    r"|\bpan\s+(?:card\s+)?(?:verification|validation)\s+(?:has\s+|is\s+|was\s+)?"
    r"(?:failed|failure|failing|fails|error|rejected|unsuccessful|not\s+(?:done|successful|working))\b"
    # "PAN (number|card|details) is/was not verified"
    r"|\bpan(?:\s+(?:number|card|details))?\s+(?:is\s+|was\s+|are\s+|were\s+|could\s+)?not\s+"
    r"(?:be\s+)?(?:verified|validated)\b"
    # "verification of (the) PAN ... failed"
    r"|\b(?:verification|validation)\s+of\s+(?:the\s+)?pan\b[^.\n]{0,40}?\bfail",
    _FLAGS,
)

#: The flow it happened in. Onboarding a retailer or agent, by any name.
_ONBOARDING = re.compile(
    r"\b(?:on-?board\w*|registration|register(?:ed|ing)?|aeps|retailers?|agents?|e?kyc)\b",
    _FLAGS,
)


def _partner_text(thread: Thread) -> str:
    """Subject, inbound bodies without quoted chains, and attachment text.

    Our own messages are skipped: a reply of ours quoting the partner, or this
    very ask, must not count as the partner reporting it again.
    """
    parts: list[str] = [thread.subject or ""]
    for message in thread.messages:
        if message.outbound:
            continue
        parts.append(message.subject or "")
        parts.append(strip_quoted(message.body or ""))
        parts.extend(a.text or "" for a in message.attachments)
    # Collapse runs of whitespace (NBSP included) so a phrase wrapped across
    # lines or spaced by HTML still reads as one phrase.
    return re.sub(r"\s+", " ", "\n".join(parts))


def reported(thread: Thread) -> bool:
    """Whether the partner reports a PAN verification failure during onboarding."""
    text = _partner_text(thread)
    return bool(_PAN_FAILURE.search(text)) and bool(_ONBOARDING.search(text))
