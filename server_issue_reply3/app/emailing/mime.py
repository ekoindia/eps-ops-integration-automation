"""MIME parsing and reply construction, on top of the standard library.

The package is named ``emailing`` rather than ``email`` precisely so that this
module can import the stdlib ``email`` package without ambiguity.
"""

from __future__ import annotations

import base64
from collections.abc import Sequence
from email.message import EmailMessage
from email.parser import BytesParser
from email.policy import default as default_policy
from email.utils import getaddresses, parseaddr, parsedate_to_datetime

from app.domain.enums import EvidenceSource
from app.domain.models import Attachment, Message

_TEXT_TYPES = {"text/plain", "text/html"}


def decode_b64url(data: str) -> bytes:
    """Gmail returns URL-safe base64 with the padding stripped."""
    padding = "=" * (-len(data) % 4)
    return base64.urlsafe_b64decode(data + padding)


def encode_b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def parse_rfc822(
    raw: bytes, message_id: str, *, our_addresses: set[str], is_draft: bool = False
) -> tuple[Message, dict[str, bytes]]:
    """Turn a raw RFC-822 message into our model, plus its attachment payloads.

    Returning the bytes here means one fetch per message rather than an extra
    API call per attachment: a raw message already carries its attachments
    inline, so asking for them again would be pure waste.
    """
    parsed = BytesParser(policy=default_policy).parsebytes(raw)
    sender = str(parsed.get("From", ""))
    timestamp = ""
    if parsed.get("Date"):
        try:
            timestamp = parsedate_to_datetime(parsed["Date"]).isoformat()
        except (TypeError, ValueError):
            timestamp = str(parsed["Date"])

    body, attachments, payloads = _walk(parsed, message_id)
    message = Message(
        message_id=message_id,
        rfc822_id=str(parsed.get("Message-ID", "")).strip(),
        body=body,
        sender=sender,
        timestamp=timestamp,
        subject=str(parsed.get("Subject", "")),
        attachments=tuple(attachments),
        outbound=_is_ours(sender, our_addresses) or is_draft,
        is_draft=is_draft,
        recipients=_recipients(parsed),
    )
    return message, payloads


def address_of(value: str) -> str:
    """The bare address from a ``Name <addr>`` header value, lowercased."""
    return parseaddr(value)[1].strip().lower()


def _recipients(parsed) -> tuple[str, ...]:
    values = [str(v) for v in (parsed.get_all("To") or []) + (parsed.get_all("Cc") or [])]
    return tuple(
        address.lower() for _name, address in getaddresses(values) if address
    )


def _is_ours(sender: str, our_addresses: set[str]) -> bool:
    """Whether we wrote this message.

    Matches the whole domain, not just the shared mailbox address. A colleague
    answering a ticket from their own address is still one of us -- treating
    their reply as partner evidence would be wrong, and treating the thread as
    unanswered would mean drafting on top of a human's reply.
    """
    lowered = sender.lower()
    for address in our_addresses:
        if not address:
            continue
        address = address.lower()
        if address in lowered:
            return True
        domain = address.rpartition("@")[2]
        if domain and f"@{domain}" in lowered:
            return True
    return False


def _walk(parsed, message_id: str) -> tuple[str, list[Attachment], dict[str, bytes]]:
    """Collect the best text body and every attachment.

    Inline images count as attachments. They are the commonest way a partner
    shares a screenshot, and treating them as decoration loses the evidence.
    """
    texts: list[str] = []
    html_fallback: list[str] = []
    attachments: list[Attachment] = []
    payloads: dict[str, bytes] = {}

    for index, part in enumerate(parsed.walk()):
        if part.is_multipart():
            continue
        content_type = part.get_content_type()
        filename = part.get_filename() or ""
        disposition = (part.get_content_disposition() or "").lower()
        is_attachment = disposition == "attachment" or bool(filename) or (
            content_type.startswith("image/")
        )

        if is_attachment:
            attachment_id = part.get("X-Attachment-Id") or f"{message_id}-part{index}"
            payload = part.get_payload(decode=True)
            if payload:
                payloads[attachment_id] = payload
            attachments.append(
                Attachment(
                    attachment_id=attachment_id,
                    filename=filename or f"inline-{index}",
                    content_type=content_type,
                    text=None,
                    source=EvidenceSource.ATTACHMENT_TEXT,
                )
            )
            continue

        if content_type in _TEXT_TYPES:
            try:
                content = part.get_content()
            except (LookupError, ValueError):
                continue
            if content_type == "text/plain":
                texts.append(content)
            else:
                html_fallback.append(strip_html(content))

    body = "\n".join(texts).strip() or "\n".join(html_fallback).strip()
    return body, attachments, payloads


def strip_html(html: str) -> str:
    """A deliberately small HTML-to-text pass.

    Enough to recover a request pasted into a rich-text mail; not a renderer.
    Block-level tags become newlines so a cURL split across ``<div>``s does not
    collapse onto one line and stop parsing.
    """
    import re

    text = re.sub(r"(?is)<(script|style).*?</\1>", " ", html)
    text = re.sub(r"(?i)<br\s*/?>", "\n", text)
    text = re.sub(r"(?i)</(p|div|tr|li|h[1-6])>", "\n", text)
    text = re.sub(r"<[^>]+>", "", text)
    replacements = {
        "&nbsp;": " ", "&lt;": "<", "&gt;": ">", "&amp;": "&",
        "&quot;": '"', "&#39;": "'", "&apos;": "'",
    }
    for entity, char in replacements.items():
        text = text.replace(entity, char)
    return re.sub(r"\n{3,}", "\n\n", text)


def build_internal_message(
    *,
    to: str,
    subject: str,
    body: str,
    cc: Sequence[str] = (),
    header: str = "",
    in_reply_to: str = "",
    references: str = "",
) -> bytes:
    """A plain-text staff notice: a new message, or a reply in a notice chain.

    Built on `build_reply_message`, so the one place that assembles our
    outbound MIME stays one place. ``in_reply_to``/``references`` are set only
    for a reply into a staff notice chain (2026-10-06), and come from that
    chain's own messages. ``header`` names a marker header set to ``1``, so a
    mail filter can recognise the notice without parsing its subject.
    """
    raw = build_reply_message(
        to=to, subject=subject, body=body, cc=cc, in_reply_to=in_reply_to,
        references=references,
    )
    if not header:
        return raw
    message = BytesParser(policy=default_policy).parsebytes(raw)
    message[header] = "1"
    return message.as_bytes()


def build_reply_message(
    *,
    to: str,
    subject: str,
    body: str,
    in_reply_to: str = "",
    cc: Sequence[str] = (),
    references: str = "",
) -> bytes:
    """A plain-text reply-all, ready to be handed to a provider.

    ``To`` carries exactly one address -- the partner who wrote in -- and
    ``Cc`` carries the people who were already on their message. Both are
    supplied by :mod:`app.pipeline.recipient`, which builds them from envelope
    headers alone; this function does no filtering of its own beyond dropping
    anything already in ``To``, and must not be handed an address that came out
    of a message body.

    There is still no ``Bcc`` and no ``Reply-To`` parameter, and still no
    ``Resent-*`` or forwarding header: copying the people on the thread is not
    the same as reaching somebody who was never on it.

    ``set_content`` is deliberately the plain-text form. An HTML alternative
    would mean rendering partner-supplied identifiers into markup, and the
    reply's cURL blocks and field names are exactly the strings that break
    under it.
    """
    message = EmailMessage()
    if to:
        message["To"] = to
    # Last-ditch dedup. `recipient._cc_for` has already done this properly; a
    # header naming one person twice is cheap to prevent and looks to the
    # partner like the automation double-sent.
    excluded = {to.strip().lower()}
    copied: list[str] = []
    for address in cc:
        cleaned = address.strip()
        if not cleaned or cleaned.lower() in excluded:
            continue
        excluded.add(cleaned.lower())
        copied.append(cleaned)
    if copied:
        message["Cc"] = ", ".join(copied)
    message["Subject"] = subject
    if in_reply_to:
        message["In-Reply-To"] = in_reply_to
        message["References"] = references or in_reply_to
    message.set_content(body)
    return message.as_bytes()
