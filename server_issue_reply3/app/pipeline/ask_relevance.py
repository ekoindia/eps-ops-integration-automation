"""Is this thread one we may ask for a request and a response?

`app.drafting.information` composes an honest message: *we could not work this
out, please send us the URL, the method, the body and the response.* Its safety
argument is that it states no findings, and that argument is sound -- but it is
an argument about being **wrong**, not about being **relevant**, and the two
came apart the moment the feature was measured.

Of the seven threads that would have been asked on the live mailbox:

* one partner was asking us to *provide* something (the AePS production RSA
  public key). There is no failing request to describe;
* four were ops requests -- a bank-account change, a retailer registration, a
  backend approval, an e-sign failure -- carrying no API call at all.

"Please send us your request and response" is not a harmless message to any of
those five. It reads as not having been read, and it costs the partner a round
trip to say so.

**Two signals, and both are required.**

The thread must be *about an API call* -- a resolvable endpoint, one of our API
hosts, or a reported status code -- **and** it must report *something going
wrong*. Either alone is not enough: our own credential mails quote the
production base URL, and an ops request routinely says "unable to register".

Deliberately conservative in the direction that costs least. A thread wrongly
held back is answered by a person, which is what happens today; a thread wrongly
asked is a partner told we did not read their mail.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

#: The thread is about an API call: one of our hosts or path prefixes, or the
#: vocabulary that only appears in an integration ticket.
#:
#: Hosts alone were not enough. The suite's own "nothing to diagnose" fixture
#: reads *"our integration using the developer_key you issued has not been
#: working"* -- a real ticket shape, naming no host and no path, and exactly
#: what this feature exists to answer. What separates it from an ops request is
#: the **technical** vocabulary: a bank-account change names a user code and a
#: retailer, never a `developer_key` or a cURL.
#:
#: `relevance.assess` is deliberately not reused for this. Its marker clause
#: matches `eko.in` -- our own mail domain -- so it is true of every thread in
#: the mailbox and separates nothing.
_API_SURFACE = re.compile(
    r"\bapi\.eko\.in|\bstaging\.eko\.in|/ekoicici|/ekoapi\b"
    r"|\bdeveloper[_ ]key\b|\bsecret[-_ ]key\b|\binitiator[_ ]id\b"
    r"|\bcurl\b|\bpostman\b|\binvalid_params\b"
    r"|\bapi\s+(?:call|request|response|endpoint)\b",
    re.IGNORECASE,
)

#: A reported status or response-type value. The *number* is not read here --
#: its presence is the signal that an API answered them at all.
_REPORTED_CODE = re.compile(
    r"\b(?:response[_ ]?type[_ ]?id|status(?:_code)?|response[_ ]?status[_ ]?id)\b"
    r"[\"'\s:=]{0,6}\d{2,4}\b",
    re.IGNORECASE,
)

#: Something going wrong, in the partner's words. Broad on purpose: this half
#: is a *necessary* condition, not a sufficient one, so a loose match costs
#: nothing on its own -- the API-surface signal still has to agree.
_REPORTS_A_FAILURE = re.compile(
    r"\b(error|failing|failed|fails|rejected|refused|returns?|returning|"
    r"invalid|exception|timeout|[45]\d\d)\b"
    # "has not been working" is the commonest phrasing there is and does not
    # match a literal "not working".
    r"|\bnot\s+(?:been\s+|yet\s+)?working\b|\bstopped\s+working\b",
    re.IGNORECASE,
)


@dataclass(frozen=True, slots=True)
class AskRelevance:
    """Whether asking this thread for request evidence makes sense."""

    worth_asking: bool
    #: Operator-facing, and the reason a decline is legible in the run log.
    reason: str = ""

    def __bool__(self) -> bool:
        return self.worth_asking


def assess(text: str, *, endpoint_resolved: bool = False) -> AskRelevance:
    """Both signals, or no ask.

    ``endpoint_resolved`` lets a caller that has already identified an endpoint
    say so, rather than this module re-deriving it from prose -- the registry
    is the authority on that and this module deliberately imports nothing.
    """
    if not text or not text.strip():
        return AskRelevance(False, "the thread carries no readable text")

    about_the_api = (
        endpoint_resolved
        or _API_SURFACE.search(text) is not None
        or _REPORTED_CODE.search(text) is not None
    )
    reports_a_failure = _REPORTS_A_FAILURE.search(text) is not None

    if about_the_api and reports_a_failure:
        return AskRelevance(True)

    if not about_the_api and not reports_a_failure:
        return AskRelevance(
            False,
            "the thread names no API call and reports nothing failing — asking "
            "for a request and a response would not be about what they wrote",
        )
    if not about_the_api:
        return AskRelevance(
            False,
            "the thread reports a problem but names no API call — it reads as "
            "an account or onboarding request, not an integration fault",
        )
    return AskRelevance(
        False,
        "the thread names our API but reports nothing failing — it reads as a "
        "request for something from us, not a fault to diagnose",
    )
