"""The "we fixed it on our side, please retry" reply (owner, 2026-10-07).

Sent only after `server_creds_share/bin/sync_developer_key.py` reported that it
**saved or replaced** the partner's Developer Key in ekodb and read it back --
so the sentence "we have fixed it from our backend" is a fact this run made
true, not a promise. That is what separates it from the standing rule "never
reply when the fix is ours": that rule forbids promising a fix nobody has made;
here the fix is made, and the reply says only that.

**What the body may hold:** the owner's wording, and -- by the owner's rule
that every partner reply carries a cURL -- the documented reference command for
the endpoint they called, built from the endpoint contract with placeholder
credentials. Nothing from the thread, the diagnosis or a model, and no key or
part of one: the partner is not told what changed, only that it did.
"""

from __future__ import annotations

from app.curlgen.builder import CurlPair
from app.drafting.drafter import Draft
from app.drafting.templates import GREETING, SIGN_OFF

INTRO = (
    "Thank you for reporting the 401 (Unauthorized) error. We found the cause on our "
    "side and have fixed it from our backend."
)

ASK = (
    "Please retry your request now. If you still get the same error, reply on this "
    "same email with the full request (URL, headers and body) and the response you "
    "receive, and we will check it again."
)


def build_key_fixed_reply(
    subject: str, *, curl: str = "", endpoint_name: str = "", docs_url: str = ""
) -> Draft:
    """The reply for a thread with this subject. Pure."""
    subject = (subject or "").strip()
    reply_subject = subject if subject.lower().startswith("re:") else f"Re: {subject}".strip()
    parts = [GREETING, INTRO, ASK]
    if curl:
        label = f"the {endpoint_name} API" if endpoint_name else "this API"
        parts.append(f"For reference, this is the request format for {label}:\n\n{curl}")
    if docs_url:
        # The same sentence every other reply links its endpoint page with.
        label = endpoint_name or "this API"
        parts.append(f"The full specification for {label} is documented here: {docs_url}")
    parts.append(SIGN_OFF)
    return Draft(
        subject=reply_subject or "Re: your email to Eko",
        body="\n\n".join(parts),
        curls=CurlPair(original="", corrected=None),
        source="template",
    )
