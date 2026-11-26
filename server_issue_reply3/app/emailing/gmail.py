"""Gmail, over the REST API using only the standard library.

No SDK, so the project stays dependency-free and deploys by copying a directory.
The HTTP transport is injectable, which makes the whole adapter testable without
a network or a real mailbox.

**On the send guarantee, which is now about confinement rather than absence.**
Until 2026-09-09 this adapter had no send request builder at all and the
pipeline stopped at a draft. The owner reversed that: an approved reply is now
delivered directly. What holds the risk down is that the capability exists in
exactly one method, reachable through exactly one interface method, called from
exactly one place -- and ``tests/unit/test_send_boundary.py`` fails the build if
any of those three stops being true.

Three implementation decisions worth not re-litigating:

* **``messages.send``, not ``drafts.create`` then ``drafts.send``.** Two calls
  means a window in which a draft exists and has not been sent, and a crash in
  that window leaves an artefact whose status cannot be read back reliably --
  ``drafts.get`` resolves a *trashed* draft perfectly well, so "the fetch
  succeeded" proves nothing about whether it went out. One call has one
  outcome, and the outcome is what the state store records.
* **``threadId`` *and* the RFC-822 threading headers.** Gmail needs both.
  ``threadId`` alone puts the message in the conversation on our side while the
  partner's client, which has never heard of a Gmail thread id, files a reply
  with no ``In-Reply-To`` as a new conversation. And ``threadId`` is rejected
  outright if the subject does not match the thread, which is why the subject
  is passed through rather than regenerated here.
* **A timeout is not a failure.** ``urlopen`` raising ``URLError`` on a request
  that Gmail may already have accepted is the one case where retrying costs a
  duplicate mail to a partner, so it raises
  :class:`~app.emailing.base.AmbiguousSend` and the caller records an ambiguous
  state instead of guessing.

The scopes are the narrowest that work: read-only for messages, plus
``gmail.send``. ``gmail.compose`` is deliberately **dropped** -- it grants
draft creation, and there are no drafts any more. ``gmail.modify`` is still
refused: it grants relabelling and trashing the whole mailbox this pipeline
reads from.

**A refresh token cannot acquire a scope it was not minted with.** Adding
``gmail.send`` to :data:`SCOPES` does not add it to the stored token;
``scripts/gmail_authorize.py`` has to be run again so a human re-consents. The
old token keeps working for reads and fails only at the send call, which is why
:meth:`GmailProvider.send_reply` names that as the fix in its error.
"""

from __future__ import annotations

import json
import logging
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import NoReturn

from app.domain.errors import ProviderError
from app.domain.models import Attachment, Message, Thread
from app.emailing.base import (
    INTERNAL_NOTICE_HEADER,
    AmbiguousSend,
    ChainUnavailable,
    EmailProvider,
    SendStatus,
    SentMessage,
    check_internal_recipients,
    notice_chain_headers,
)
from app.emailing.mime import (
    build_internal_message,
    build_reply_message,
    decode_b64url,
    encode_b64url,
    parse_rfc822,
)
from app.net import headers as net_headers

logger = logging.getLogger(__name__)

API = "https://gmail.googleapis.com/gmail/v1/users/me"
TOKEN_URL = "https://oauth2.googleapis.com/token"

#: Read messages, and send a reply. Nothing here needs write access to mail
#: itself, and `gmail.modify` is deliberately not requested -- it would grant
#: relabelling and trashing the mailbox this pipeline reads its work from.
#:
#: `gmail.compose` was dropped when drafting was: it authorises draft creation,
#: and a scope granting a capability the code no longer has is a capability
#: waiting for somebody to re-add.
SCOPES = (
    "https://www.googleapis.com/auth/gmail.readonly",
    "https://www.googleapis.com/auth/gmail.send",
)

#: Refresh this long before Google says the access token expires, so a request
#: built just under the wire does not reach Gmail carrying a dead token.
TOKEN_EXPIRY_MARGIN_S = 60

#: What a token response without `expires_in` is assumed to last. Google's
#: documented lifetime; a shorter guess only costs an extra refresh.
DEFAULT_TOKEN_LIFETIME_S = 3600

#: Seconds to wait before each re-attempt of a *read* that Gmail refused for
#: quota. The limit is per user per minute and the mailbox is shared with other
#: jobs, so the waits add up to most of a minute -- enough for the window to
#: roll over, short enough that a cron run still finishes. Sends never retry on
#: quota: `_send` treats a refused send under its own, stricter rules.
QUOTA_BACKOFF_S = (5.0, 20.0, 40.0)

#: How Gmail says "slow down": a 429, or a 403 whose body names a rate or quota
#: limit. A 403 that names neither is a permission problem and is not retried.
_QUOTA_MARKERS = ("quota exceeded", "ratelimitexceeded", "userratelimitexceeded")


class GmailProvider(EmailProvider):
    name = "gmail"

    def __init__(
        self,
        *,
        client_id: str,
        client_secret: str,
        refresh_token: str,
        account: str = "",
        internal_recipients: Sequence[str] = (),
        timeout: int = 30,
        opener=None,
        clock=time.monotonic,
        sleep=time.sleep,
    ) -> None:
        self.client_id = client_id
        self.client_secret = client_secret
        self.refresh_token = refresh_token
        self.account = account
        #: The only addresses `send_internal` may write to. Empty means it can
        #: write to nobody, which is the default for every caller but the factory.
        self.internal_recipients = tuple(internal_recipients)
        self.timeout = timeout
        self._opener = opener or urllib.request.urlopen
        self._access_token: str | None = None
        #: When `_access_token` stops being usable, on `clock`. The token was
        #: cached for the life of the process until 2026-09-24, and it lives
        #: an hour: a run long enough -- OCR on a screenshot-heavy inbox, the
        #: Claude CLI per reply -- turned every read after that into a failure
        #: and every send into a confirmed FAILED.
        self._token_expires_at = 0.0
        self._clock = clock
        self._sleep = sleep
        #: message_id -> {attachment_id: bytes}, filled while reading a thread.
        self._payloads: dict[str, dict[str, bytes]] = {}

    # -- auth --------------------------------------------------------------
    def _token(self) -> str:
        if self._access_token and self._clock() < self._token_expires_at:
            return self._access_token
        body = urllib.parse.urlencode(
            {
                "client_id": self.client_id,
                "client_secret": self.client_secret,
                "refresh_token": self.refresh_token,
                "grant_type": "refresh_token",
            }
        ).encode()
        request = urllib.request.Request(
            TOKEN_URL, data=body, method="POST", headers=net_headers()
        )
        try:
            with self._opener(request, timeout=self.timeout) as response:
                payload = json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")[:200]
            raise ProviderError(
                f"Gmail token refresh failed (HTTP {exc.code}). "
                "Re-run scripts/gmail_authorize.py. Detail: " + detail
            ) from exc
        except (urllib.error.URLError, OSError) as exc:
            raise ProviderError(f"Gmail token refresh failed: {exc}") from exc

        token = payload.get("access_token")
        if not token:
            raise ProviderError("Gmail token refresh returned no access_token")
        try:
            lifetime = float(payload.get("expires_in") or DEFAULT_TOKEN_LIFETIME_S)
        except (TypeError, ValueError):
            lifetime = DEFAULT_TOKEN_LIFETIME_S
        self._access_token = token
        self._token_expires_at = self._clock() + max(0.0, lifetime - TOKEN_EXPIRY_MARGIN_S)
        return token

    def _forget_token(self) -> None:
        """Drop the cached token so the next request refreshes it."""
        self._access_token = None
        self._token_expires_at = 0.0

    def _call(self, path: str, *, params: dict | None = None, body: dict | None = None) -> dict:
        url = f"{API}{path}"
        if params:
            url = f"{url}?{urllib.parse.urlencode(params)}"
        data = json.dumps(body).encode() if body is not None else None
        # Once more on a 401 with a fresh token: the expiry above is Google's
        # estimate, and a token revoked or expired early is the ordinary cause.
        # Twice is the limit -- a second 401 is a credential problem, not a clock.
        #
        # A read refused for quota waits and tries again, up to
        # `QUOTA_BACKOFF_S`. Before 2026-10-01 one such refusal failed the
        # thread, and a busy hour on the shared mailbox lost several in a row.
        refreshed = False
        backoff = iter(QUOTA_BACKOFF_S if data is None else ())
        while True:
            request = urllib.request.Request(
                url,
                data=data,
                method="POST" if data else "GET",
                headers=net_headers(
                    Authorization=f"Bearer {self._token()}",
                    **({"Content-Type": "application/json"} if data else {}),
                ),
            )
            try:
                with self._opener(request, timeout=self.timeout) as response:
                    return json.loads(response.read().decode("utf-8"))
            except urllib.error.HTTPError as exc:
                if exc.code == 401 and not refreshed:
                    refreshed = True
                    self._forget_token()
                    continue
                detail = exc.read().decode("utf-8", errors="replace")[:300]
                if _is_quota_refusal(exc.code, detail):
                    wait = next(backoff, None)
                    if wait is not None:
                        logger.warning(
                            "Gmail %s refused for quota (HTTP %s); retrying in %.0fs",
                            path,
                            exc.code,
                            wait,
                        )
                        self._sleep(wait)
                        continue
                raise ProviderError(f"Gmail {path} failed (HTTP {exc.code}): {detail}") from exc
            except (urllib.error.URLError, OSError) as exc:
                # A *read* whose connection dropped ("Remote end closed
                # connection without response") is safe to repeat; it failed
                # whole threads on the rack until 2026-10-06. Never a send:
                # `data` is set there, so `backoff` is empty.
                wait = next(backoff, None)
                if wait is not None:
                    logger.warning("Gmail %s connection failed (%s); retrying in %.0fs",
                                   path, exc, wait)
                    self._sleep(wait)
                    continue
                raise ProviderError(f"Gmail {path} failed: {exc}") from exc

    # -- reading -----------------------------------------------------------
    def list_thread_ids(self, query: str, limit: int) -> list[str]:
        """Up to ``limit`` thread ids for ``query``, following Gmail's pages.

        Gmail returns at most 500 per page and says so with `nextPageToken`,
        which was never read: a limit above one page silently stopped at it.
        """
        ids: list[str] = []
        token = ""
        while len(ids) < limit:
            params: dict[str, object] = {"q": query, "maxResults": max(1, min(limit - len(ids), 500))}
            if token:
                params["pageToken"] = token
            payload = self._call("/threads", params=params)
            ids.extend(thread["id"] for thread in payload.get("threads", []))
            token = payload.get("nextPageToken", "")
            if not token:
                break
        return ids[:limit]

    def get_thread(self, thread_id: str) -> Thread:
        messages = self.get_messages(thread_id)
        subject = ""
        for message in messages:
            if message.subject:
                subject = message.subject
                break
        return Thread(thread_id=thread_id, messages=tuple(messages), subject=subject)

    def get_messages(self, thread_id: str) -> list[Message]:
        """Fetch a thread as raw RFC-822, one message at a time.

        ``threads.get`` does **not** support ``format=raw`` -- only
        ``messages.get`` does; asking a thread for raw returns HTTP 400. So the
        thread is listed with ``format=minimal`` to get its message ids, then
        each message is fetched raw.

        The extra round trip is worth it: a raw message carries its attachments
        inline, so this is 1 + N requests, whereas ``format=full`` would be
        1 request plus one *more* per attachment, and would need a second
        MIME-walking implementation for Gmail's own part structure.
        """
        listing = self._call(f"/threads/{thread_id}", params={"format": "minimal"})
        ours = {self.account} if self.account else set()
        messages: list[Message] = []

        for entry in listing.get("messages", []):
            message_id = entry.get("id")
            if not message_id:
                continue
            detail = self._call(f"/messages/{message_id}", params={"format": "raw"})
            raw = detail.get("raw")
            if not raw:
                logger.warning("message %s returned no raw content", message_id)
                continue
            labels = set(entry.get("labelIds") or []) | set(detail.get("labelIds") or [])
            message, payloads = parse_rfc822(
                decode_b64url(raw),
                message_id,
                our_addresses=ours,
                is_draft="DRAFT" in labels,
            )
            self._payloads[message_id] = payloads
            messages.append(message)

        return _in_thread_order(messages)

    def get_attachment(self, message_id: str, attachment: Attachment) -> bytes | None:
        """Bytes for an attachment, taken from the raw message already fetched."""
        cached = self._payloads.get(message_id, {}).get(attachment.attachment_id)
        if cached is not None:
            return cached
        logger.warning(
            "no payload cached for attachment %s on message %s",
            attachment.attachment_id,
            message_id,
        )
        return None

    # -- sending -----------------------------------------------------------
    #: HTTP statuses on which the request may have been accepted anyway. A 5xx
    #: from Google's front end says nothing about whether the message was
    #: enqueued behind it, and 429 can be returned after acceptance. Retrying
    #: either costs a partner a second copy of the same reply, so both are
    #: ambiguous rather than failed.
    _AMBIGUOUS_STATUSES = frozenset({429, 500, 502, 503, 504})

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
        """Send one reply into this thread. The only outbound call in the system.

        Arguments are validated here as well as at the gate, and deliberately:
        this method is one import away from any future code, and a guarantee
        that lives only in the caller is a guarantee that lasts until the second
        caller. An empty recipient reaching Gmail is a message that goes
        nowhere; an empty ``in_reply_to`` is a reply that starts its own thread.
        """
        if not thread_id or not to or not in_reply_to:
            raise ProviderError(
                "send_reply needs a thread id, a recipient and an In-Reply-To; "
                "one of them was empty, which is a bug at the call site"
            )
        raw = build_reply_message(
            to=to, subject=subject, body=body, in_reply_to=in_reply_to, cc=cc
        )
        payload = self._send(
            "/messages/send",
            {"threadId": thread_id, "raw": encode_b64url(raw)},
        )
        message_id = payload.get("id", "")
        landed = payload.get("threadId", "")
        if not message_id:
            # Gmail answered 200 and named no message. Nothing can be concluded
            # from that, so it is not reported as either outcome.
            raise AmbiguousSend(
                "Gmail returned success with no message id; delivery is unconfirmed"
            )
        if landed and landed != thread_id:
            # The message exists, so this is not a failure -- but it is not on
            # the conversation we answered, and saying "sent" would file it
            # under a thread that does not hold it.
            logger.error(
                "reply landed on thread %s, not %s", landed, thread_id
            )
            raise AmbiguousSend(
                f"the reply was accepted onto thread {landed}, not {thread_id}"
            )
        # No recipient, no subject, no body -- and no Cc addresses either, only
        # how many there were. The thread id resolves to the people for anyone
        # who needs them, and this line is kept far longer than the mail is.
        logger.info(
            "sent reply %s on thread %s, copying %d", message_id, thread_id, len(cc)
        )
        return SentMessage(
            status=SendStatus.SENT,
            message_id=message_id,
            thread_id=landed or thread_id,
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
        """Send a staff notice: a new message, or a reply in its notice chain.

        The same `messages/send` request as `send_reply`. With no
        ``chain_thread_id`` there is no ``threadId`` and no threading header, so
        Gmail starts a conversation of its own. With one, the chain is read
        first and :func:`notice_chain_headers` refuses it unless every message
        in it is one of our notices or a staff reply -- so a partner's
        conversation can never be named, whatever value arrives. The recipients
        are checked before anything is built.
        """
        check_internal_recipients([to, *cc], self.internal_recipients)
        in_reply_to = references = ""
        if chain_thread_id:
            try:
                chain = self.get_messages(chain_thread_id)
            except ProviderError as exc:
                raise ChainUnavailable(f"could not read the notice chain: {exc}") from exc
            in_reply_to, references = notice_chain_headers(chain)
        raw = build_internal_message(
            to=to, subject=subject, body=body, cc=cc, header=INTERNAL_NOTICE_HEADER,
            in_reply_to=in_reply_to, references=references,
        )
        request = {"raw": encode_b64url(raw)}
        if chain_thread_id:
            request["threadId"] = chain_thread_id
        payload = self._send("/messages/send", request)
        message_id = payload.get("id", "")
        if not message_id:
            raise AmbiguousSend(
                "Gmail returned success with no message id; delivery is unconfirmed"
            )
        logger.info(
            "sent staff notice %s%s, copying %d",
            message_id, " in its chain" if chain_thread_id else "", len(cc),
        )
        return SentMessage(
            status=SendStatus.SENT,
            message_id=message_id,
            thread_id=payload.get("threadId", ""),
        )

    def _send(self, path: str, body: dict) -> dict:
        """``_call`` for the one request whose failure modes are not all equal.

        ``_call`` maps every transport error onto :class:`ProviderError`, which
        is correct for a read -- a failed read is retried and costs nothing. It
        is wrong here: a ``URLError`` on a send is the exact case where "try
        again" mails the partner twice. So the split lives in its own method
        rather than as a flag on the shared one, because a flag defaulting to
        the read behaviour is one forgotten argument away from this hazard.
        """
        url = f"{API}{path}"
        data = json.dumps(body).encode()
        try:
            return self._post_send(url, data)
        except urllib.error.HTTPError as exc:
            if exc.code != 401:
                self._send_refused(path, exc)
            # **The one retry a send may take.** A 401 is Google refusing the
            # bearer token before the request is processed, so nothing was
            # accepted and a second attempt cannot duplicate a mail -- unlike a
            # 5xx or a timeout, which may have been accepted behind the front
            # end and never reach here. Once, with a freshly refreshed token;
            # a second 401 is reported as the refusal it is.
            self._forget_token()
            try:
                return self._post_send(url, data)
            except urllib.error.HTTPError as again:
                self._send_refused(path, again)
            except json.JSONDecodeError as parse:
                raise AmbiguousSend(f"Gmail {path} returned an unreadable response") from parse
            except (urllib.error.URLError, TimeoutError, OSError) as lost:
                raise AmbiguousSend(f"Gmail {path} did not answer: {lost}") from lost
        except json.JSONDecodeError as exc:
            # The request completed; we cannot read the answer. Unconfirmed,
            # not failed.
            raise AmbiguousSend(f"Gmail {path} returned an unreadable response") from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise AmbiguousSend(f"Gmail {path} did not answer: {exc}") from exc

    def _post_send(self, url: str, data: bytes) -> dict:
        request = urllib.request.Request(
            url,
            data=data,
            method="POST",
            headers=net_headers(
                Authorization=f"Bearer {self._token()}",
                **{"Content-Type": "application/json"},
            ),
        )
        with self._opener(request, timeout=self.timeout) as response:
            return json.loads(response.read().decode("utf-8"))

    def _send_refused(self, path: str, exc: urllib.error.HTTPError) -> NoReturn:
        """Raise the right error for an HTTP status on the send."""
        detail = exc.read().decode("utf-8", errors="replace")[:300]
        if exc.code in self._AMBIGUOUS_STATUSES:
            raise AmbiguousSend(
                f"Gmail {path} answered HTTP {exc.code}; delivery is unconfirmed"
            ) from exc
        if _is_quota_refusal(exc.code, detail):
            # Not a scope problem: the per-minute quota on a shared mailbox.
            # Reported as a plain refusal, so the next run's one retry takes it.
            raise ProviderError(
                f"Gmail {path} was refused for quota (HTTP {exc.code}); nothing was "
                f"sent, and the next run retries. Detail: {detail}"
            ) from exc
        if exc.code in (401, 403):
            raise ProviderError(
                f"Gmail {path} was refused (HTTP {exc.code}). The stored token may "
                "predate the gmail.send scope -- a refresh cannot acquire a scope it "
                "was not minted with, so re-run scripts/gmail_authorize.py. "
                f"Detail: {detail}"
            ) from exc
        raise ProviderError(f"Gmail {path} failed (HTTP {exc.code}): {detail}") from exc


def _is_quota_refusal(code: int, detail: str) -> bool:
    """Whether an HTTP error is Gmail asking us to slow down rather than refusing us."""
    if code == 429:
        return True
    lowered = detail.lower()
    return code == 403 and any(marker in lowered for marker in _QUOTA_MARKERS)


def _instant(stamp: str) -> datetime | None:
    """The absolute instant a message was sent, or None if the Date is unusable.

    ``Message.timestamp`` keeps the sender's own UTC offset, so the strings are
    not comparable to each other -- ``2026-09-01T13:49:06+00:00`` sorts before
    ``2026-09-01T19:02:27+05:30`` although it happened seventeen minutes later.
    Comparing instants is the only correct order.
    """
    if not stamp:
        return None
    try:
        parsed = datetime.fromisoformat(stamp)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=UTC)
    return parsed


def _in_thread_order(messages: list[Message]) -> list[Message]:
    """Oldest first, by real instant, with Gmail's order as the fallback.

    Gmail already returns a thread oldest-first, so this is a defensive sort --
    but a *wrong* defensive sort is worse than none. The previous version
    compared the ISO strings directly and so ignored the offset entirely, which
    moved a partner's 19:19 IST message ahead of our own 19:02 IST reply on the
    same thread. ``answered.py`` reads that positionally, saw an outbound
    message after the last inbound one, and skipped a live unanswered ticket as
    "already answered".

    A message whose Date header cannot be parsed inherits the instant of the
    message before it, so it stays where Gmail put it rather than being flung to
    the front by an empty sort key. The index tiebreaker keeps the sort stable.
    """
    decorated: list[tuple[datetime, int, Message]] = []
    carried = datetime.min.replace(tzinfo=UTC)
    for index, message in enumerate(messages):
        instant = _instant(message.timestamp)
        if instant is None:
            instant = carried
        else:
            carried = instant
        decorated.append((instant, index, message))
    decorated.sort(key=lambda item: (item[0], item[1]))
    return [message for _, _, message in decorated]
