"""Who counts as us.

One place, because two of them disagree eventually and the disagreement is
silent: `app.pipeline.recipient` uses this to avoid addressing a reply to
ourselves, and `app.evidence.quoting` uses it to decide whether a forwarded
block is the partner's own words or our previous answer coming back. A domain
added to one list and not the other would make the second question answerable
in a way the first is not.
"""

from __future__ import annotations

import re

#: Our own domains. Anyone here is us, per the standing rule that a colleague
#: replying from their own address is still the support team -- so a thread
#: whose only "inbound" message came from inside the company has no partner to
#: answer.
OUR_DOMAINS = ("eko.co.in", "eko.in")

_ANGLE_ADDRESS = re.compile(r"<([^<>]+)>")
#: Outlook's quoted-reply header: ``From: Eko Support [mailto:support@eko.co.in]``.
_MAILTO_ADDRESS = re.compile(r"\[\s*mailto:\s*([^\[\]\s]+)\s*\]", re.IGNORECASE)
#: What counts as an address once the wrapper is gone: something@domain.tld.
_BARE_ADDRESS = re.compile(r"[^\s@<>\[\]]+@([A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+)")


def is_our_domain(domain: str) -> bool:
    """Whether a bare domain is ours, subdomains included."""
    domain = domain.strip().lower()
    return domain in OUR_DOMAINS or any(domain.endswith(f".{d}") for d in OUR_DOMAINS)


def is_our_address(value: str) -> bool:
    """Whether a ``From``-style value names somebody inside the company.

    Takes the display-name form (``Priya Mehta <priya.mehta@eko.co.in>``) as
    well as a bare address, because the callers read both. A value that carries
    no address at all is **not** ours -- the caller decides what to do with an
    unattributable line, and answering "ours" here would make an unparseable
    header indistinguishable from the support mailbox.
    """
    if not value:
        return False
    address = parse_address(value)
    if address is not None:
        return is_our_domain(address.rpartition("@")[2])
    # No single sender. Any address of ours in the value still makes it ours:
    # both callers err safest that way -- no reply to ourselves, and no quoted
    # block read as the partner's.
    return any(is_our_domain(m.group(1)) for m in _BARE_ADDRESS.finditer(value))


def parse_address(value: str) -> str | None:
    """The one address a ``From``-style value carries, or ``None``.

    ``Name <a@b.c>``, Outlook's ``Name [mailto:a@b.c]`` and a bare ``a@b.c``.
    The ``mailto`` form used to fall through whole, so its domain read as
    ``eko.co.in]`` -- not ours -- and our own quoted reply was taken for the
    partner's words.
    """
    if not value:
        return None
    wrapped = _ANGLE_ADDRESS.search(value) or _MAILTO_ADDRESS.search(value)
    if wrapped:
        match = _BARE_ADDRESS.fullmatch(wrapped.group(1).strip())
        return match.group(0) if match else None
    # Unwrapped: exactly one address in the line (`Ravi Kumar ravi@x.com`). Two
    # is not one sender, and guessing which is the one this must not do.
    found = {m.group(0).rstrip(".,;:") for m in _BARE_ADDRESS.finditer(value)}
    return found.pop() if len(found) == 1 else None
