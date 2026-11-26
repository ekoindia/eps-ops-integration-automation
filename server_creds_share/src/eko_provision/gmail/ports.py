"""The seam between "what we do with Gmail" and "how we talk to Gmail".

Every test mocks at this boundary, which is what lets the whole suite run with no network and no
credentials.

The protocol carries exactly one sending verb, ``send_draft``, and deliberately not a
``send_message``: a mail can only be sent by first existing as a draft.  That is what makes the
crash window between "built it" and "sent it" recoverable -- see ``drafts.py`` and
``docs/PHASE_SEND_PROMPT.md`` section 3.  ``get_draft`` is the read that makes that recoverable
window safe to re-enter -- see there.  Still absent, and meant to stay absent: anything that
trashes, deletes, relabels or modifies mail.
"""

from __future__ import annotations

from typing import Any, Protocol


class GmailPort(Protocol):
    """The only Gmail operations this pipeline performs.

    Two write verbs: ``create_draft`` and ``send_draft``.  Sending is gated in the layer above
    (``Config.require_email_send``), never here -- a protocol cannot express "only if allowed", and
    pretending otherwise would put the guarantee somewhere untestable.
    """

    def list_messages(self, query: str, max_results: int = 25) -> list[str]:
        """Return message ids matching a Gmail search query, newest first."""
        ...

    def get_message(self, message_id: str) -> dict[str, Any]:
        """Return the full raw message resource for ``message_id``."""
        ...

    def create_draft(self, raw_message: str, thread_id: str | None = None) -> str:
        """Create a draft from a base64url-encoded RFC 2822 message.  Returns the draft id."""
        ...

    def get_draft(self, draft_id: str) -> dict[str, Any] | None:
        """Return a draft's resource, or ``None`` if Gmail no longer holds that id.

        Read-only, and the one question the no-double-send rule cannot answer from the store
        alone: *is the draft we recorded still an unsent draft?*  Sending **consumes** a draft, so
        an id that no longer resolves is evidence the mail already went out -- by our hand or
        somebody else's.  ``None`` is therefore an ordinary answer here, not a failure.

        The resource is returned whole rather than as a bool because a trashed draft still
        resolves by id: the caller has to read ``message.labelIds`` to tell "still waiting" from
        "thrown away".
        """
        ...

    def send_draft(self, draft_id: str) -> str:
        """Send an existing draft.  Returns the id of the sent message.

        Promotes the draft rather than composing afresh, so threading, the UTF-8 charset handling
        and the multipart/alternative structure are inherited from ``create_draft`` instead of
        reimplemented.  The returned message id is the only proof of send that the state store
        records -- a draft id is not proof, because a draft can exist unsent.
        """
        ...

    def get_profile_address(self) -> str:
        """Return the authenticated account's own email address.

        Needed by the reply-all builder: our own address must be removed from To and Cc, and
        taking it from the credential rather than from config means the two cannot drift apart.
        """
        ...
