"""The "we have your email and will get back to you" reply (added 2026-10-07).

Owner request: a partner who has had no answer -- from the bot or from a
person -- within 24 hours gets a short, professional acknowledgement instead of
silence. Wording approved by the owner on 2026-10-07.

The safety argument is the same one `information.py` makes, only stronger:
**the body is a constant.** Nothing from the thread, the partner, a diagnosis
or a model reaches it -- the subject line is the only variable, and it is the
partner's own subject with ``Re:`` in front. It states no finding, promises no
time, and asks for nothing, so it cannot be wrong about their problem.
"""

from __future__ import annotations

from dataclasses import dataclass

from app.drafting.templates import GREETING, SIGN_OFF

BODY = f"""{GREETING}

Thank you for writing to us. We have received your email and our team is looking into it.

We will get back to you with an update as soon as possible. If you have any new details in \
the meantime, please reply on this same email.

{SIGN_OFF}"""


@dataclass(frozen=True, slots=True)
class HoldingReply:
    subject: str
    body: str


def build_holding_reply(subject: str) -> HoldingReply:
    """The acknowledgement for a thread with this subject. Pure."""
    subject = (subject or "").strip()
    reply_subject = subject if subject.lower().startswith("re:") else f"Re: {subject}".strip()
    return HoldingReply(subject=reply_subject or "Re: your email to Eko", body=BODY)
