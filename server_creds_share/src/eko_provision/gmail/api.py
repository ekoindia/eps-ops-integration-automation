"""The real ``GmailPort``: a thin wrapper over the Google API client.

Thin on purpose.  Everything with logic lives above the port and is tested offline; this file is
the only place that touches the network, so it is the only place that cannot be.

Two write calls in here: ``users().drafts().create()`` and ``users().drafts().send()``.  The
third drafts call, ``get()``, is a read and is what stops a draft being sent twice.  There is
still no code path to ``users().messages().send()``, and a source-scan test asserts that for the
whole tree -- sending only ever promotes a draft that already exists, which is what keeps the
"built it" / "sent it" distinction recoverable after a crash.
"""

from __future__ import annotations

from typing import Any

from ..errors import ProvisionError, TransientError
from ..logging_setup import get_logger

log = get_logger(__name__)

#: HTTP statuses worth another attempt. 403 is deliberately absent: from Gmail it usually means a
#: missing scope, and retrying a scope problem just burns quota.
_RETRYABLE_STATUS = frozenset({429, 500, 502, 503, 504})


def _status_of(error: Any) -> int:
    """The HTTP status behind an ``HttpError``, or ``0`` when the client did not attach one."""
    return int(getattr(getattr(error, "resp", None), "status", 0) or 0)


class GmailApi:
    """Implements ``GmailPort`` against a built Gmail service."""

    def __init__(self, service: Any, user_id: str = "me") -> None:
        self._service = service
        self._user_id = user_id

    def list_messages(self, query: str, max_results: int = 25) -> list[str]:
        response = self._call(
            self._service.users()
            .messages()
            .list(userId=self._user_id, q=query, maxResults=max_results)
        )
        return [m["id"] for m in response.get("messages", []) or []]

    def get_message(self, message_id: str) -> dict[str, Any]:
        return self._call(
            self._service.users()
            .messages()
            .get(userId=self._user_id, id=message_id, format="full")
        )

    def create_draft(self, raw_message: str, thread_id: str | None = None) -> str:
        """Build the mail.  Does not send it -- see ``send_draft``."""
        message: dict[str, Any] = {"raw": raw_message}
        if thread_id:
            message["threadId"] = thread_id
        response = self._call(
            self._service.users().drafts().create(userId=self._user_id, body={"message": message})
        )
        draft_id = response.get("id")
        if not draft_id:
            raise ProvisionError("Gmail accepted the draft but returned no draft id")
        return str(draft_id)

    def get_draft(self, draft_id: str) -> dict[str, Any] | None:
        """Fetch a draft, or ``None`` if Gmail no longer holds that id.

        ``format="minimal"`` is enough and is the cheapest: the caller needs ``labelIds`` and
        nothing else, and a credential mail's body is the last thing worth pulling over the wire
        again.

        **404 is a real answer, not a failure.**  ``drafts.send`` deletes the draft it sends, so an
        id that stopped resolving means the mail is gone from the drafts folder -- which is exactly
        what the caller is asking about.  Every other status still raises, classified by ``_call``:
        a 503 must not be read as "already sent".
        """
        from googleapiclient.errors import HttpError

        try:
            return self._call(
                self._service.users()
                .drafts()
                .get(userId=self._user_id, id=draft_id, format="minimal")
            )
        except ProvisionError as e:
            cause = e.__cause__
            if isinstance(cause, HttpError) and _status_of(cause) == 404:
                return None
            raise

    def send_draft(self, draft_id: str) -> str:
        """Send an existing draft.  Returns the sent message id.

        A 403 here almost always means the token predates ``gmail.send`` in ``SCOPES``.  403 is
        deliberately not retryable (see ``_RETRYABLE_STATUS``): no amount of retrying adds a scope
        to a refresh token.  ``auth.assert_send_scope`` is meant to catch that before any mail is
        built; this is the backstop.
        """
        response = self._call(
            self._service.users().drafts().send(userId=self._user_id, body={"id": draft_id})
        )
        message_id = response.get("id")
        if not message_id:
            # Ambiguous on purpose: Gmail may well have sent it. Not retryable -- a retry here is
            # how a partner receives live credentials twice.
            raise ProvisionError(
                f"Gmail accepted the send of draft {draft_id} but returned no message id; "
                "check the Sent folder before retrying -- the mail may have gone out"
            )
        return str(message_id)

    def get_profile_address(self) -> str:
        response = self._call(self._service.users().getProfile(userId=self._user_id))
        address = response.get("emailAddress")
        if not address:
            raise ProvisionError("Gmail returned no emailAddress for the authenticated account")
        return str(address)

    def _call(self, request: Any) -> dict[str, Any]:
        """Execute a request, classifying failures by whether a retry could help."""
        from googleapiclient.errors import HttpError

        try:
            result: dict[str, Any] = request.execute()
            return result
        except HttpError as e:
            status = _status_of(e)
            if status in _RETRYABLE_STATUS:
                raise TransientError(f"Gmail returned {status}; worth retrying") from e
            raise ProvisionError(f"Gmail request failed with status {status}") from e
        except OSError as e:
            raise TransientError(f"network error talking to Gmail ({type(e).__name__})") from e
