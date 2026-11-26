"""INGEST: find candidate approval mail and turn a Gmail message resource into ``IncomingMessage``.

The fiddly part is not the API call, it is the message structure.  Gmail returns a recursive
``payload`` tree; the body may be in a top-level part, nested inside ``multipart/alternative``
inside ``multipart/mixed``, or absent from ``text/plain`` entirely and present only as HTML.  The
spec requires preferring ``text/plain`` and falling back to ``text/html``, so both are extracted
and the caller decides.

Header names are matched case-insensitively because Gmail does not normalise them -- ``Message-ID``
and ``Message-Id`` both occur, and getting that wrong breaks reply threading in a way that only
shows up in someone else's mail client.
"""

from __future__ import annotations

import base64
from email.utils import getaddresses, parseaddr
from typing import Any, Final

from pydantic import EmailStr, TypeAdapter, ValidationError

from ..logging_setup import get_logger
from ..models import IncomingMessage
from .ports import GmailPort

log = get_logger(__name__)


class GmailReader:
    """Reads approval candidates through a ``GmailPort``."""

    def __init__(self, port: GmailPort) -> None:
        self._port = port

    def search_query(self, sender: str, window: str, only_after: str | None = None) -> str:
        """Build the poll query.

        ``newer_than`` rather than a stored timestamp: a cron job that misses a day should catch
        up on its next run, and state already prevents reprocessing (INV-2), so a generous window
        costs nothing but is far more forgiving than a high-water mark that can drift.

        ``only_after`` (``PROCESS_ONLY_AFTER``, ``YYYY-MM-DD``) is a hard floor, applied server-side
        as Gmail's ``after:`` so it costs no extra fetches. It exists because state-based dedupe is
        only as good as the state file: the rack's store was created fresh while eleven approval
        mails sat in the window, and one run would have re-mailed live credentials to ten partners
        who already had them.
        """
        query = f"from:{sender} newer_than:{window}"
        if only_after:
            # Gmail wants slashes, not hyphens, and ignores a malformed date rather than erroring --
            # which would silently drop the floor. config.py validates the format for that reason.
            query = f"{query} after:{only_after.replace('-', '/')}"
        return query

    def find_candidates(
        self,
        sender: str,
        window: str,
        max_results: int = 25,
        only_after: str | None = None,
    ) -> list[str]:
        query = self.search_query(sender, window, only_after)
        ids = self._port.list_messages(query, max_results=max_results)
        if len(ids) >= max_results:
            # The cap is a silent truncation: Gmail returns the newest N and says nothing about the
            # rest, so the oldest approval in a busy week would vanish with no error. Same failure
            # shape the 3scale listing search was rewritten to avoid. Loud, not raised -- dropping
            # the whole cycle would be worse than processing the newest N and saying so.
            log.error(
                "poll hit the result cap; older approval mail in the window was NOT returned",
                extra={
                    "event": "ingest_poll_truncated",
                    "max_results": max_results,
                    "query": query,
                },
            )
        log.info(
            "polled for approval mail",
            extra={"event": "ingest_poll", "query": query, "found": len(ids)},
        )
        return ids

    def fetch(self, message_id: str) -> tuple[IncomingMessage, str | None]:
        """Return ``(message, html_body)``.

        ``html_body`` is returned separately rather than folded into the model because the parser
        only needs it when ``body_text`` is empty, and carrying HTML around in a frozen model that
        gets logged is a needless way to make log lines enormous.
        """
        return message_from_resource(self._port.get_message(message_id), fallback_id=message_id)


def message_from_resource(
    resource: dict[str, Any], *, fallback_id: str = ""
) -> tuple[IncomingMessage, str | None]:
    """Convert one Gmail message resource into ``(message, html_body)``.  Pure; no I/O.

    Split out of :meth:`GmailReader.fetch` so a caller holding a whole *thread* can convert the
    messages it already has. Phase 2 gets threads from ``CorpusGmailPort.get_thread`` and needs
    correct reply headers from the last inbound message; without this it would re-implement header
    mapping, address splitting and MIME-part walking, and the second copy is the one that drifts.

    ``fetch`` keeps its signature and behaviour -- this is an extraction, not a change.
    """
    payload = resource.get("payload", {}) or {}
    headers = _header_map(payload.get("headers", []) or [])

    text_body = _find_body(payload, "text/plain")
    html_body = _find_body(payload, "text/html")

    from_header = headers.get("from", "")
    display, address = parseaddr(from_header)

    message = IncomingMessage(
        message_id=resource.get("id", fallback_id),
        thread_id=resource.get("threadId", ""),
        rfc822_message_id=headers.get("message-id", ""),
        references=headers.get("references"),
        in_reply_to=headers.get("in-reply-to"),
        date_header=headers.get("date"),
        from_addr=address or from_header,
        from_display=display or None,
        to=_addresses(headers.get("to", ""), header="to"),
        cc=_addresses(headers.get("cc", ""), header="cc"),
        subject=headers.get("subject", ""),
        body_text=text_body or "",
    )
    return message, html_body


def _header_map(headers: list[dict[str, str]]) -> dict[str, str]:
    """Lower-case the header names.  Gmail does not normalise them."""
    return {str(h.get("name", "")).lower(): str(h.get("value", "")) for h in headers}


#: The model's own validator, so "would ``IncomingMessage`` accept this?" is asked of the exact rule
#: that would otherwise refuse the whole message -- a hand-rolled regex here would drift from it.
_EMAIL: Final = TypeAdapter(EmailStr)


def _addresses(header_value: str, *, header: str = "") -> tuple[str, ...]:
    """Split a recipient header into bare addresses, dropping any that will not parse.

    **"Will not parse" means "``EmailStr`` refuses it", not merely "``getaddresses`` found
    nothing".**  ``getaddresses`` returns ``sales@eko``, ``a..b@eko.co.in`` and ``x@corp.local``
    happily, and ``IncomingMessage`` then refused the *whole mail* over one of them: a pydantic
    ``ValidationError`` that no handler in ``pipeline.process`` caught, so it escaped ``run_once``
    and killed every run for as long as that mail sat in the 7-day window -- one onboarding
    colleague's typo in a Cc line stopping every partner's credentials.

    Dropping is safe for To and Cc and for nothing else, which is why only they come through here.
    They decide who the reply-all is copied to, and an address no mail server would accept is not
    a recipient anybody loses. ``From`` is the trust boundary (``APPROVAL_SENDER``) and the
    credential recipient is parsed from the body -- neither is ever dropped or reinterpreted, so a
    bad value there still fails, visibly, where it always did.
    """
    if not header_value:
        return ()
    kept: list[str] = []
    dropped: list[str] = []
    for _display, addr in getaddresses([header_value]):
        if not addr:
            continue
        try:
            _EMAIL.validate_python(addr)
        except ValidationError:
            dropped.append(addr)
            continue
        kept.append(addr)
    if dropped:
        log.warning(
            "dropped recipient addresses the message model would refuse",
            extra={
                "event": "ingest_recipient_dropped",
                "header": header,
                "dropped": [d[:120] for d in dropped],
                "kept": len(kept),
            },
        )
    return tuple(kept)


def _find_body(payload: dict[str, Any], mime_type: str) -> str | None:
    """Walk the part tree for the first body of ``mime_type``.

    Depth-first and iterative: a deeply nested forward would blow a recursive walk's stack, and
    forwarded approval mail is the normal case rather than the exception.
    """
    stack: list[dict[str, Any]] = [payload]
    while stack:
        part = stack.pop()
        if part.get("mimeType") == mime_type:
            decoded = _decode(part.get("body", {}) or {})
            if decoded:
                return decoded
        children = part.get("parts") or []
        # Reversed so that, popping from the end, siblings are visited in their original order --
        # multipart/alternative lists parts worst-to-best, and order carries meaning.
        stack.extend(reversed(children))
    return None


def _decode(body: dict[str, Any]) -> str | None:
    data = body.get("data")
    if not data:
        return None
    # Gmail uses base64url, and omits padding; b64decode is strict about length.
    padded = data + "=" * (-len(data) % 4)
    try:
        raw = base64.urlsafe_b64decode(padded)
    except (ValueError, TypeError):
        return None
    return raw.decode("utf-8", errors="replace")
