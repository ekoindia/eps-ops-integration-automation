"""Strip quoted reply chains before extracting evidence.

This is not cosmetic. A partner who replies "we applied your changes but it
still fails" typically quotes our previous reply -- including the corrected cURL
we sent them, with every value correct. Extracting from that text reads our own
answer back and reports that the request is fine, while the actual wrong value
sits in the two lines the partner typed themselves.

That failure is silent and confidently wrong, which makes it worse than finding
nothing: a missing value produces an honest "please share it", whereas a value
lifted from our own reply produces "everything looks correct".

So quoted text is excluded, and the trade is accepted: a partner who pastes
their request *inside* a quote block loses it from evidence and gets asked for
it again.

**A forward is the exception, and it is not a small one.** Until 2026-09-15 a
``---------- Forwarded message ---------`` line ended the read exactly like a
reply attribution, which threw away the whole of every forwarded ticket: the
partner's own mail, sent to us a second time, read as an empty message. One
live thread ("Fwd: GSTIN Verification API returning empty 204 in production")
carried the endpoint, the method, the body, a full ``HTTP/1.1 204`` response
and five questions, and was skipped hourly as ``NO_REQUEST_EVIDENCE`` -- a log
line that blames the partner for something we did.

The distinction that makes the exception safe is *whose* words were forwarded,
which the forwarded ``From:`` states. A partner forwarding their own mail is
handing us evidence. Somebody forwarding **our** reply back is the original
hazard wearing a different marker, so that still ends the read -- as does a
forward whose ``From:`` we cannot parse, because an unattributable block is
exactly the one we should not be guessing about.
"""

from __future__ import annotations

import re

from app.domain.identity import is_our_address, parse_address

#: Lines a mail client prefixes to quoted text.
_QUOTED_LINE = re.compile(r"^\s*>+")

#: The line a client writes above a forwarded message. Handled before
#: :data:`_ATTRIBUTION` and deliberately not part of it -- see the module
#: docstring for why a forward is read rather than dropped.
_FORWARD_MARKER = re.compile(
    r"""^\s*(?:
          -{2,}\s*Forwarded\s+message\s*-{2,}
        | \*?Begin\s+forwarded\s+message:?\*?
    )\s*$""",
    re.IGNORECASE | re.VERBOSE,
)

#: Attribution lines that introduce a quoted message. Everything from here on is
#: someone else's text, whoever's client wrote the marker.
_ATTRIBUTION = re.compile(
    r"""^\s*(?:
          On\s.{0,120}?\swrote:
        | -{2,}\s*Original\s+Message\s*-{2,}
        | _{10,}
        | From:\s.+
        | Sent\s+from\s+my\s+\w+
        | \*?From:\*?\s.+
    )\s*$""",
    re.IGNORECASE | re.VERBOSE,
)

#: The headers a client writes under a forward marker. Bold markers because
#: every one of these arrives through the HTML-to-text conversion as often as
#: it arrives plain.
_FORWARD_HEADER = re.compile(
    r"^\s*\*?(From|Date|Sent|Subject|To|Cc|Bcc|Reply-To)\*?\s*:\s*(.*)$",
    re.IGNORECASE,
)

#: A forwarded header block is five or six lines. The cap exists so that a
#: message whose block never ends -- no blank line, no recognisable header --
#: cannot swallow the body it was supposed to introduce.
_MAX_FORWARD_HEADER_LINES = 20


def _forwarded_header(lines: list[str], start: int) -> tuple[dict[str, str], int]:
    """Read the header block under a forward marker.

    Returns the headers found and the index of the first body line. A wrapped
    value (a long ``Subject`` is the one that actually happens) continues the
    header above it, which is why this cannot simply match each line
    independently.
    """
    headers: dict[str, str] = {}
    last_key = ""
    index = start
    limit = min(len(lines), start + _MAX_FORWARD_HEADER_LINES)
    while index < limit:
        line = lines[index]
        if not line.strip():
            # The blank line that separates the block from the message. Eat any
            # run of them so the body starts at text.
            while index < len(lines) and not lines[index].strip():
                index += 1
            return headers, index
        match = _FORWARD_HEADER.match(line)
        if match:
            last_key = match.group(1).lower()
            headers[last_key] = match.group(2).strip()
            index += 1
            continue
        if last_key:
            headers[last_key] = f"{headers[last_key]} {line.strip()}".strip()
            index += 1
            continue
        # A marker with no header under it at all. The body starts here.
        return headers, index
    return headers, index


#: Headers besides `From:` that make a bare block a forwarded message rather than
#: an attribution line. Two of them are required: one `From:` line on its own is
#: how a signature or a one-line attribution looks.
_BARE_FORWARD_COMPANIONS = frozenset({"sent", "date", "to", "subject"})


def _bare_forward(lines: list[str], index: int) -> tuple[str, int] | None:
    """A forwarded header block with no marker line above it (M9).

    Outlook and several webmail clients forward as ``From: / Sent: / To: /
    Subject:`` with nothing before it. `From:` matched :data:`_ATTRIBUTION`, so
    the read ended on the block's first line and the whole ticket was dropped --
    the 2026-09-15 failure through a different door. Outlook also *quotes a
    reply* this way, which is why the answer is the same one the marked forward
    gets: whose words they are. Ours ends the read; the partner's is read.

    Returns ``(sender, first body line)``, or ``None`` when this is not such a
    block.
    """
    match = _FORWARD_HEADER.match(lines[index])
    if match is None or match.group(1).lower() != "from":
        return None
    headers, body_start = _forwarded_header(lines, index)
    if len(_BARE_FORWARD_COMPANIONS & headers.keys()) < 2:
        return None
    return headers.get("from", ""), body_start


def strip_quoted(text: str) -> str:
    """Return the text the sender is putting in front of us in this message.

    Which is their own typing plus anything they forwarded that was not ours --
    and never a quoted reply chain.
    """
    if not text:
        return text
    lines = text.splitlines()
    kept: list[str] = []
    index = 0
    while index < len(lines):
        line = lines[index]
        if _FORWARD_MARKER.match(line):
            headers, body_start = _forwarded_header(lines, index + 1)
            sender = headers.get("from", "")
            if parse_address(sender) is None or is_our_address(sender):
                # Our own answer coming back, or a block nobody signed. Both
                # end the read, which is what this module did for every forward
                # before the distinction existed.
                break
            # Theirs. Skip the header block -- it is metadata, and a `To:`
            # line full of support addresses is not evidence about a request --
            # and keep reading the message underneath. Anything quoted *inside*
            # the forward still meets the checks below on the way past.
            index = body_start
            continue
        bare = _bare_forward(lines, index)
        if bare is not None:
            sender, body_start = bare
            # A parseable address, not merely a non-empty line. Outlook quotes
            # our own reply as `From: Eko Support` -- a display name and nothing
            # else -- and `not sender` let that through, so the corrected cURL
            # we had sent was read back as the partner's evidence.
            if parse_address(sender) is None or is_our_address(sender):
                break
            index = body_start
            continue
        if _ATTRIBUTION.match(line):
            break
        if _QUOTED_LINE.match(line):
            index += 1
            continue
        kept.append(line)
        index += 1
    return "\n".join(kept)


def has_quoted_content(text: str) -> bool:
    """Whether anything was quoted -- useful for logging why evidence is thin."""
    if not text:
        return False
    return any(
        _QUOTED_LINE.match(line)
        or _ATTRIBUTION.match(line)
        or _FORWARD_MARKER.match(line)
        for line in text.splitlines()
    )


def forwards_a_partner(text: str) -> bool:
    """Whether this text forwards a mail written by somebody outside Eko."""
    return forwarded_partner(text) is not None


def forwarded_partner(text: str) -> str | None:
    """The address of the first outside-Eko sender this text forwards, or None.

    The same header reading `strip_quoted` does: a forward of our own answer, or
    of a block nobody signed, is not a partner's question.
    """
    if not text:
        return None
    lines = text.splitlines()
    for index, line in enumerate(lines):
        sender = ""
        if _FORWARD_MARKER.match(line):
            headers, _start = _forwarded_header(lines, index + 1)
            sender = headers.get("from", "")
        else:
            bare = _bare_forward(lines, index)
            if bare is not None:
                sender = bare[0]
        if sender and parse_address(sender) is not None and not is_our_address(sender):
            return parse_address(sender)
    return None
