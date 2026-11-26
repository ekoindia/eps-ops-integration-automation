"""A file-backed provider.

Same interface as Gmail, reading saved emails from a directory and writing the
replies it "sends" to disk. It exists so the whole pipeline can be exercised on
real threads before anything is pointed at a live mailbox -- and so the test
suite never needs a network.

**This is the only implementation of the send path that touches nothing
outward, and it is what `--inbox` gives you.** A run against saved mail
therefore exercises the gate, the idempotency claim and the state transitions
end to end while delivering to a directory. The file it writes carries the
recipient and the ``In-Reply-To`` it was given, because those two values are
what a review of a send decision needs to check and neither is recorded
anywhere else.

Supported inputs: an ``.eml`` (raw RFC-822, attachments included) or a ``.txt``
where messages are separated by a line of five or more dashes and a leading
``[support]`` marks one of our own replies.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from email.utils import getaddresses, parsedate_to_datetime
from pathlib import Path

from app.domain.errors import ProviderError
from app.domain.models import Attachment, Message, Thread
from app.emailing.base import (
    EmailProvider,
    SendStatus,
    SentMessage,
    check_internal_recipients,
)
from app.emailing.mime import parse_rfc822

SEPARATOR = re.compile(r"^-{5,}\s*$", re.MULTILINE)
SUBJECT = re.compile(r"^Subject:\s*(.+)$", re.MULTILINE | re.IGNORECASE)

#: One header line of a saved ``.txt`` chunk's leading block.
#:
#: ``From`` and ``Message-ID`` are read because the recipient is resolved from
#: envelope metadata alone, so a ``.txt`` thread carrying neither could never
#: be replied to and ``--inbox`` could not exercise the send path at all. An
#: ``.eml`` has always carried both, through ``parse_rfc822``.
#:
#: ``To`` and ``Cc`` are read for the same reason one step on: they are where a
#: reply-all's copies come from, so a ``.txt`` thread that dropped them could
#: only ever produce a reply to the sender and the `--inbox` run would quietly
#: exercise the old behaviour. ``Bcc`` is parsed out of the body here and goes
#: no further -- a blind copy is not on the message as far as a reply is
#: concerned, and neither is the address in a ``Reply-To``.
#:
#: The other names are here so the block can be **removed from the body**, and
#: that is the load-bearing half. ``app/evidence/quoting.py`` treats a line
#: reading ``From: …`` as the start of a quoted chain and discards everything
#: after it -- correctly, for a real mail body, where the envelope is not in
#: the text. Leaving these lines in a ``.txt`` body made the whole message read
#: as somebody else's quoted text: adding a ``From:`` header to a fixture
#: turned a thread with a perfectly good cURL in it into
#: ``skipped_no_request_evidence``.
_TXT_HEADER = re.compile(
    r"^(From|To|Cc|Bcc|Reply-To|Date|Subject|Message-ID)\s*:\s*(.*?)\s*$",
    re.IGNORECASE,
)


def _inside(base: Path, name: str) -> Path:
    """``base / name``, refused unless it stays under ``base`` (M14).

    The thread id arrives from `run_pipeline.py --thread`, which the API's
    `POST /runs` fills from a request body. Joined raw, `../x` walked out of
    the directory and a leading `/` made `Path.__truediv__` discard the base
    entirely -- so `send_reply` would have written to a path of the caller's
    choosing.
    """
    if "/" in name or "\\" in name or "\0" in name:
        raise ProviderError(f"refusing a thread id that is not a plain name: {name!r}")
    candidate = base / name
    if not candidate.resolve().is_relative_to(base.resolve()):
        raise ProviderError(f"refusing a thread id that leaves {base}: {name!r}")
    return candidate


class FilesystemProvider(EmailProvider):
    name = "filesystem"

    def __init__(
        self,
        inbox: Path | str,
        sent: Path | str = "data/sent",
        *,
        our_addresses: set[str] | None = None,
        internal_recipients: Sequence[str] = (),
    ) -> None:
        self.inbox = Path(inbox)
        self.sent = Path(sent)
        self.our_addresses = our_addresses or set()
        self.internal_recipients = tuple(internal_recipients)
        self._payloads: dict[str, dict[str, bytes]] = {}

    def _path_for(self, thread_id: str) -> Path:
        if self.inbox.is_file():
            return self.inbox
        for suffix in (".eml", ".txt", ""):
            candidate = _inside(self.inbox, f"{thread_id}{suffix}")
            if candidate.is_file():
                return candidate
        raise FileNotFoundError(f"no saved email for thread {thread_id} under {self.inbox}")

    def list_thread_ids(self, query: str, limit: int) -> list[str]:
        if self.inbox.is_file():
            return [self.inbox.stem]
        files = sorted(
            (p for p in self.inbox.glob("*") if p.suffix in {".eml", ".txt"}),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        return [p.stem for p in files[:limit]]

    def get_thread(self, thread_id: str) -> Thread:
        path = self._path_for(thread_id)
        messages = self.get_messages(thread_id)
        subject_match = SUBJECT.search(path.read_text(encoding="utf-8", errors="replace"))
        subject = next((m.subject for m in messages if m.subject), "")
        if not subject and subject_match:
            subject = subject_match.group(1).strip()
        return Thread(
            thread_id=thread_id, messages=tuple(messages), subject=subject or thread_id
        )

    def get_messages(self, thread_id: str) -> list[Message]:
        path = self._path_for(thread_id)
        if path.suffix == ".eml":
            message, payloads = parse_rfc822(
                path.read_bytes(), f"{thread_id}-1", our_addresses=self.our_addresses
            )
            self._payloads[message.message_id] = payloads
            return [message]

        text = path.read_text(encoding="utf-8", errors="replace")
        chunks = [c.strip() for c in SEPARATOR.split(text) if c.strip()]
        messages: list[Message] = []
        for index, chunk in enumerate(chunks):
            outbound = chunk.lower().startswith("[support]")
            body = chunk.split("\n", 1)[1] if outbound and "\n" in chunk else chunk
            headers, body = _split_headers(body)
            messages.append(
                Message(
                    message_id=f"{thread_id}-{index + 1}",
                    body=body,
                    outbound=outbound,
                    sender=headers.get("from", ""),
                    rfc822_id=headers.get("message-id", ""),
                    subject=headers.get("subject", ""),
                    recipients=_addresses(headers),
                    timestamp=_timestamp(headers.get("date", "")),
                )
            )
        return messages

    def get_attachment(self, message_id: str, attachment: Attachment) -> bytes | None:
        return self._payloads.get(message_id, {}).get(attachment.attachment_id)

    def send_reply(
        self,
        thread_id: str,
        subject: str,
        body: str,
        *,
        to: str,
        in_reply_to: str,
        cc: Sequence[str] = (),
    ) -> SentMessage:
        """Write the reply to a file. Delivered, as far as this provider goes.

        The same argument check the Gmail adapter makes, for the same reason:
        every test that exercises the pipeline end to end runs through here, so
        a caller that stopped supplying a recipient must fail loudly in the
        suite rather than only in production.

        Overwriting an existing file is deliberate and harmless -- the
        idempotency store is what prevents a second send, and a provider that
        refused the write would move that guarantee somewhere it cannot be
        audited.
        """
        if not thread_id or not to or not in_reply_to:
            raise ProviderError(
                "send_reply needs a thread id, a recipient and an In-Reply-To; "
                "one of them was empty, which is a bug at the call site"
            )
        self.sent.mkdir(parents=True, exist_ok=True)
        path = _inside(self.sent, f"{thread_id}.sent.txt")
        lines = [f"To: {to}"]
        if cc:
            # Written out in full, unlike the Gmail adapter's log line: this
            # file *is* the review record for an `--inbox` run, and "who did
            # this reply copy?" is exactly the question a reply-all raises.
            lines.append("Cc: " + ", ".join(cc))
        lines += [f"Subject: {subject}", f"In-Reply-To: {in_reply_to}"]
        header = "\n".join(lines)
        path.write_text(header + "\n\n" + body, encoding="utf-8")
        return SentMessage(
            status=SendStatus.SENT, message_id=str(path), thread_id=thread_id
        )

    def send_internal(
        self,
        subject: str,
        body: str,
        *,
        to: str,
        cc: Sequence[str] = (),
        chain_thread_id: str = "",
    ) -> SentMessage:
        """Write a staff notice to ``sent/internal-<n>.txt``.

        Its own name, never ``<thread_id>.sent.txt``: a notice about a thread
        written under that thread's name would overwrite the reply file an
        ``--inbox`` review reads. The recipient check is the Gmail adapter's,
        so the suite fails here exactly where production would. A reply into a
        notice chain records the chain as a ``Chain:`` line; a new notice starts
        chain ``chain-<n>``, which is the id handed back as its thread.
        """
        check_internal_recipients([to, *cc], self.internal_recipients)
        self.sent.mkdir(parents=True, exist_ok=True)
        number = len(list(self.sent.glob("internal-*.txt"))) + 1
        path = self.sent / f"internal-{number}.txt"
        chain = chain_thread_id or f"chain-{number}"
        lines = [f"To: {to}"]
        if cc:
            lines.append("Cc: " + ", ".join(cc))
        lines.append(f"Subject: {subject}")
        lines.append(f"Chain: {chain}")
        path.write_text("\n".join(lines) + "\n\n" + body, encoding="utf-8")
        return SentMessage(status=SendStatus.SENT, message_id=str(path), thread_id=chain)


def _timestamp(date: str) -> str:
    """A ``Date:`` header as the ISO string `Message.timestamp` carries, or ""."""
    if not date:
        return ""
    try:
        return parsedate_to_datetime(date).isoformat()
    except (TypeError, ValueError):
        return ""


def _addresses(headers: dict[str, str]) -> tuple[str, ...]:
    """The ``To`` and ``Cc`` of a saved chunk, in ``Message.recipients`` shape.

    Deliberately only those two, matching what `parse_rfc822` collects for an
    ``.eml``: the two providers must hand the recipient module the same thing,
    or a thread behaves differently depending on which file it was saved as.
    """
    values = [headers[name] for name in ("to", "cc") if headers.get(name)]
    return tuple(
        address.lower() for _name, address in getaddresses(values) if address
    )


def _split_headers(chunk: str) -> tuple[dict[str, str], str]:
    """The leading header block, and the body with it removed.

    Only the **leading run** of recognised header lines is consumed, and the
    first line that is not one ends the block. Bounding it that way rather than
    at the first blank line is what makes it impossible to eat content: a
    quoted chain further down cannot supply a sender, and a chunk whose first
    line is prose keeps every character it had.

    A chunk with no header block yields no sender, and the recipient gate then
    withholds the reply -- the correct answer for a saved mail that records
    nobody to answer.
    """
    lines = chunk.splitlines()
    found: dict[str, str] = {}
    index = 0
    for index, line in enumerate(lines):
        match = _TXT_HEADER.match(line)
        if match is None:
            break
        found.setdefault(match.group(1).lower(), match.group(2))
    else:
        index = len(lines)
    return found, "\n".join(lines[index:]).lstrip("\n")
