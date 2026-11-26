"""MIME parsing, the filesystem provider, and the Gmail adapter.

The Gmail tests use an injected transport, so the whole adapter is exercised
without a network or a mailbox.
"""

from __future__ import annotations

import base64
import io
import json

import pytest

from app.domain.errors import ProviderError
from app.emailing.base import AmbiguousSend, EmailProvider, SendStatus
from app.emailing.filesystem import FilesystemProvider
from app.emailing.gmail import SCOPES, GmailProvider
from app.emailing.mime import (
    build_reply_message,
    decode_b64url,
    encode_b64url,
    parse_rfc822,
    strip_html,
)

RAW = b"""From: partner@example.com
To: eps.support@eko.co.in
Subject: PAN API failing
Date: Mon, 01 Sep 2026 10:00:00 +0530
Content-Type: multipart/mixed; boundary=BOUND

--BOUND
Content-Type: text/plain

user_code: 12345678
--BOUND
Content-Type: image/png
Content-Disposition: attachment; filename="shot.png"
Content-Transfer-Encoding: base64

""" + base64.b64encode(b"\x89PNG\r\n\x1a\npayload") + b"""
--BOUND--
"""


# -- MIME -------------------------------------------------------------------
def test_parses_body_attachments_and_payloads():
    message, payloads = parse_rfc822(RAW, "m1", our_addresses={"eps.support@eko.co.in"})
    assert "user_code: 12345678" in message.body
    assert message.subject == "PAN API failing"
    assert message.timestamp.startswith("2026-09-01")
    assert [a.filename for a in message.attachments] == ["shot.png"]
    assert payloads[message.attachments[0].attachment_id].startswith(b"\x89PNG")


def test_our_own_messages_are_marked_outbound():
    raw = RAW.replace(b"From: partner@example.com", b"From: Eko <eps.support@eko.co.in>")
    message, _ = parse_rfc822(raw, "m1", our_addresses={"eps.support@eko.co.in"})
    assert message.outbound


def test_inline_images_are_kept_as_attachments():
    """The commonest way a partner shares a screenshot."""
    raw = RAW.replace(b'Content-Disposition: attachment; filename="shot.png"', b"")
    message, payloads = parse_rfc822(raw, "m1", our_addresses=set())
    assert len(message.attachments) == 1
    assert payloads


def test_html_only_mail_is_reduced_to_text():
    raw = b"""From: p@example.com
Subject: x
Content-Type: text/html

<div>URL: https://staging.eko.in/x</div><br><p>user_code: 12345678</p>
"""
    message, _ = parse_rfc822(raw, "m1", our_addresses=set())
    assert "https://staging.eko.in/x" in message.body
    assert "user_code: 12345678" in message.body


def test_block_tags_become_newlines_so_a_curl_does_not_collapse():
    text = strip_html("<div>curl --location 'x' \\</div><div>--header 'a: b'</div>")
    assert "\n" in text.strip()


def test_base64url_round_trips_without_padding():
    assert decode_b64url(encode_b64url(b"\x00\x01hello")) == b"\x00\x01hello"


def test_reply_message_threads_correctly():
    raw = build_reply_message(
        to="p@example.com", subject="Re: x", body="hello", in_reply_to="<abc@mail>"
    )
    assert b"In-Reply-To: <abc@mail>" in raw
    assert b"References: <abc@mail>" in raw


def _headers_of(raw: bytes) -> list[bytes]:
    # `In-Reply-To:` contains "To: ", so every header is matched at line start.
    return raw.split(b"\n\n", 1)[0].splitlines()


def test_a_reply_addresses_its_sender_and_copies_nobody_by_default():
    """`cc` defaults to empty, so a caller that omits it replies to the sender.

    The default is what keeps the reply-all change from being able to break the
    two-party case: no Cc argument, no Cc header.
    """
    raw = build_reply_message(
        to="p@example.com", subject="Re: x", body="hello", in_reply_to="<abc@mail>"
    )
    headers = _headers_of(raw)
    assert [h for h in headers if h.startswith(b"To:")] == [b"To: p@example.com"]
    assert not any(h.startswith(b"Cc:") for h in headers)


def test_a_reply_all_keeps_the_sender_in_to_and_the_rest_in_cc():
    raw = build_reply_message(
        to="p@example.com",
        subject="Re: x",
        body="hello",
        in_reply_to="<abc@mail>",
        cc=("lead@partner.example.com", "ops@partner.example.com"),
    )
    headers = _headers_of(raw)
    assert [h for h in headers if h.startswith(b"To:")] == [b"To: p@example.com"]
    assert [h for h in headers if h.startswith(b"Cc:")] == [
        b"Cc: lead@partner.example.com, ops@partner.example.com"
    ]


def test_the_recipient_is_never_also_copied():
    """Belt and braces over `recipient._cc_for`, which already excludes it.

    A header naming one person twice reads to the partner as a double-send, and
    it is the first thing a mistake in the Cc pipeline would produce.
    """
    raw = build_reply_message(
        to="p@example.com",
        subject="Re: x",
        body="hello",
        in_reply_to="<abc@mail>",
        cc=("P@Example.com", "lead@partner.example.com", "lead@partner.example.com"),
    )
    assert [h for h in _headers_of(raw) if h.startswith(b"Cc:")] == [
        b"Cc: lead@partner.example.com"
    ]


def test_a_reply_all_still_carries_no_bcc_or_forwarding_headers():
    """Copying the people on the thread is not reaching somebody who was not."""
    raw = build_reply_message(
        to="p@example.com",
        subject="Re: x",
        body="hello",
        in_reply_to="<abc@mail>",
        cc=("lead@partner.example.com",),
    )
    headers = _headers_of(raw)
    for header in (b"Bcc:", b"Reply-To:", b"Resent-From:", b"Resent-To:"):
        assert not any(h.startswith(header) for h in headers)


# -- the contract -----------------------------------------------------------
def test_the_provider_interface_exposes_exactly_one_outbound_operation():
    """`send_reply` and nothing else.

    The draft-only era got its guarantee from the *absence* of any outbound
    method. That is gone by owner decision, so the guarantee is now
    confinement: one method, which cannot address an arbitrary recipient
    because it takes a thread and an In-Reply-To, and no generic `send`,
    `send_message` or `forward` beside it that could.
    """
    names = set(dir(EmailProvider))
    for forbidden in (
        "send", "send_message", "reply", "forward", "send_draft",
        "send_email", "create_draft", "resend",
    ):
        assert forbidden not in names, f"{forbidden} is a second outbound path"
    assert {"get_thread", "get_messages", "get_attachment", "send_reply"} <= names


def test_send_reply_requires_a_recipient_and_a_message_id_by_signature():
    """Not merely by convention: `to` and `in_reply_to` are keyword-only.

    A positional recipient is one transposition away from mailing the subject
    line, and there is no default -- an empty recipient must be a bug at the
    call site rather than a mail that goes nowhere.
    """
    import inspect

    signature = inspect.signature(EmailProvider.send_reply)
    for name in ("to", "in_reply_to"):
        parameter = signature.parameters[name]
        assert parameter.kind is inspect.Parameter.KEYWORD_ONLY
        assert parameter.default is inspect.Parameter.empty

    # `cc` is keyword-only too, and is the one argument allowed a default: it
    # is an addition to a reply that is correct without it, so omitting it must
    # send to the partner alone rather than fail.
    copies = signature.parameters["cc"]
    assert copies.kind is inspect.Parameter.KEYWORD_ONLY
    assert copies.default == ()


# -- filesystem provider ----------------------------------------------------
def test_filesystem_provider_reads_a_multi_message_thread(tmp_path):
    (tmp_path / "t1.txt").write_text(
        "Subject: Failing\n\nfirst message\n-----\n[support]\nour reply\n-----\nsecond message",
        encoding="utf-8",
    )
    provider = FilesystemProvider(tmp_path, sent=tmp_path / "sent")
    thread = provider.get_thread("t1")
    assert len(thread.messages) == 3
    assert thread.messages[1].outbound
    assert not thread.messages[0].outbound


def test_filesystem_provider_reads_an_eml_with_attachments(tmp_path):
    (tmp_path / "t2.eml").write_bytes(RAW)
    provider = FilesystemProvider(tmp_path, sent=tmp_path / "sent")
    thread = provider.get_thread("t2")
    attachment = thread.messages[0].attachments[0]
    assert provider.get_attachment(thread.messages[0].message_id, attachment).startswith(b"\x89PNG")


def test_filesystem_send_writes_the_reply_with_its_envelope(tmp_path):
    (tmp_path / "t3.txt").write_text("hello", encoding="utf-8")
    provider = FilesystemProvider(tmp_path, sent=tmp_path / "sent")
    receipt = provider.send_reply(
        "t3", "Re: hello", "body text", to="p@example.com", in_reply_to="<a@b>"
    )
    written = (tmp_path / "sent" / "t3.sent.txt").read_text(encoding="utf-8")
    assert "body text" in written
    # The recipient and the In-Reply-To are recorded, because reviewing a send
    # decision means checking those two and nothing else records them.
    assert "To: p@example.com" in written
    assert "In-Reply-To: <a@b>" in written
    assert receipt.ok and receipt.thread_id == "t3"


def test_filesystem_send_records_who_the_reply_copied(tmp_path):
    """The sent file is the whole review record for an `--inbox` run.

    "Who did this reply-all copy?" is the question the change raises, and
    nothing else on that path records it.
    """
    (tmp_path / "t3.txt").write_text("hello", encoding="utf-8")
    provider = FilesystemProvider(tmp_path, sent=tmp_path / "sent")
    provider.send_reply(
        "t3",
        "Re: hello",
        "body text",
        to="p@example.com",
        in_reply_to="<a@b>",
        cc=("lead@partner.example.com", "ops@partner.example.com"),
    )
    written = (tmp_path / "sent" / "t3.sent.txt").read_text(encoding="utf-8")
    assert "To: p@example.com" in written
    assert "Cc: lead@partner.example.com, ops@partner.example.com" in written


def test_a_saved_txt_thread_carries_the_people_it_was_addressed_to(tmp_path):
    """Without this an `--inbox` run can only ever exercise a reply-to-sender.

    `Bcc` and `Reply-To` are parsed out of the body and go no further: a blind
    copy is not on the message as far as a reply is concerned.
    """
    (tmp_path / "t5.txt").write_text(
        "From: partner@example.com\n"
        "To: support@eko.co.in, lead@partner.example.com\n"
        "Cc: Ops Team <ops@partner.example.com>\n"
        "Bcc: hidden@partner.example.com\n"
        "Message-ID: <real@partner>\n"
        "Subject: failing\n"
        "\nthe body",
        encoding="utf-8",
    )
    provider = FilesystemProvider(tmp_path, sent=tmp_path / "sent")
    message = provider.get_thread("t5").messages[0]
    assert message.recipients == (
        "support@eko.co.in",
        "lead@partner.example.com",
        "ops@partner.example.com",
    )
    assert "the body" in message.body


@pytest.mark.parametrize(
    ("thread_id", "to", "in_reply_to"),
    [("", "p@example.com", "<a@b>"), ("t3", "", "<a@b>"), ("t3", "p@example.com", "")],
)
def test_the_filesystem_provider_refuses_an_incomplete_envelope(
    tmp_path, thread_id, to, in_reply_to
):
    """Every end-to-end test in the suite goes through here.

    So a caller that stopped supplying a recipient must fail loudly in the
    suite rather than only against a real mailbox.
    """
    (tmp_path / "t3.txt").write_text("hello", encoding="utf-8")
    provider = FilesystemProvider(tmp_path, sent=tmp_path / "sent")
    with pytest.raises(ProviderError):
        provider.send_reply(thread_id, "Re: x", "body", to=to, in_reply_to=in_reply_to)


def test_a_saved_txt_thread_carries_its_sender_and_message_id(tmp_path):
    """Without these the recipient gate can never resolve a `--inbox` thread.

    And the header block is bounded at the first blank line, so a quoted chain
    further down the mail cannot supply the address we answer.
    """
    (tmp_path / "t4.txt").write_text(
        "From: partner@example.com\n"
        "Message-ID: <real@partner>\n"
        "Subject: failing\n"
        "\n"
        "our integration is broken\n"
        "From: someone.else@elsewhere.com\n"
        "Message-ID: <forged@elsewhere>\n",
        encoding="utf-8",
    )
    message = FilesystemProvider(tmp_path, sent=tmp_path / "sent").get_messages("t4")[0]
    assert message.sender == "partner@example.com"
    assert message.rfc822_id == "<real@partner>"


# -- Gmail adapter ----------------------------------------------------------
class FakeResponse(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def fake_transport(routes: dict[str, dict]):
    calls: list[str] = []

    def opener(request, timeout=None):
        url = request.full_url
        calls.append(url)
        for fragment, payload in routes.items():
            if fragment in url:
                return FakeResponse(json.dumps(payload).encode())
        raise AssertionError(f"unexpected request: {url}")

    opener.calls = calls
    return opener


def gmail(routes) -> GmailProvider:
    return GmailProvider(
        client_id="id",
        client_secret="secret",
        refresh_token="refresh",
        account="eps.support@eko.co.in",
        opener=fake_transport(routes),
    )


def test_gmail_lists_threads_and_reads_messages():
    provider = gmail(
        {
            "oauth2.googleapis.com": {"access_token": "tok"},
            "/threads?": {"threads": [{"id": "T1"}]},
            "/threads/T1": {"messages": [{"id": "M1"}]},
            "/messages/M1": {"raw": encode_b64url(RAW)},
        }
    )
    assert provider.list_thread_ids("is:unread", 10) == ["T1"]
    thread = provider.get_thread("T1")
    assert thread.subject == "PAN API failing"
    assert "user_code: 12345678" in thread.messages[0].body


def test_threads_are_never_asked_for_raw_format():
    """`threads.get` rejects format=raw with HTTP 400 -- only messages.get
    supports it. This cost a failed first live run."""
    provider = gmail(
        {
            "oauth2.googleapis.com": {"access_token": "tok"},
            "/threads/T1": {"messages": [{"id": "M1"}]},
            "/messages/M1": {"raw": encode_b64url(RAW)},
        }
    )
    provider.get_messages("T1")
    thread_calls = [u for u in provider._opener.calls if "/threads/" in u]
    assert thread_calls and all("format=raw" not in u for u in thread_calls)
    assert any("/messages/M1" in u and "format=raw" in u for u in provider._opener.calls)


MIXED_OFFSET_PARTNER = b"""From: contact@coastpay.com
To: eps.support@eko.co.in
Subject: For 403 Forbidden Error (UAT Environment)
Date: Tue, 01 Sep 2026 13:49:06 +0000
Content-Type: text/plain

for the bank account verification, txn success but response showing as 0
"""

MIXED_OFFSET_OURS = b"""From: EPS Support <eps.support@eko.co.in>
To: contact@coastpay.com
Subject: Re: For 403 Forbidden Error (UAT Environment)
Date: Tue, 01 Sep 2026 19:02:27 +0530
Content-Type: text/plain

The API method should be POST, not GET.
"""


def test_a_thread_is_ordered_by_instant_not_by_the_iso_string():
    """The offset is part of the timestamp, and a string sort throws it away.

    Live thread 1a04dffbf162e2d0: our reply went at 19:02 +0530 and the partner
    answered it at 13:49 +0000 -- 19:19 IST, seventeen minutes later. Compared
    as text, "13:49" sorts before "19:02", so the partner's newest message was
    filed *before* the reply it was quoting.
    """
    provider = gmail(
        {
            "oauth2.googleapis.com": {"access_token": "tok"},
            "/threads/T1": {"messages": [{"id": "OURS"}, {"id": "PARTNER"}]},
            "/messages/OURS": {"raw": encode_b64url(MIXED_OFFSET_OURS)},
            "/messages/PARTNER": {"raw": encode_b64url(MIXED_OFFSET_PARTNER)},
        }
    )
    messages = provider.get_messages("T1")
    assert [m.outbound for m in messages] == [True, False], (
        "the partner's 19:19 IST message must come after our 19:02 IST reply"
    )


def test_an_unparseable_date_keeps_its_place_instead_of_jumping_to_the_front():
    """An empty sort key used to fling such a message to position zero."""
    undated = MIXED_OFFSET_PARTNER.replace(b"Date: Tue, 01 Sep 2026 13:49:06 +0000\n", b"")
    provider = gmail(
        {
            "oauth2.googleapis.com": {"access_token": "tok"},
            "/threads/T1": {"messages": [{"id": "OURS"}, {"id": "PARTNER"}]},
            "/messages/OURS": {"raw": encode_b64url(MIXED_OFFSET_OURS)},
            "/messages/PARTNER": {"raw": encode_b64url(undated)},
        }
    )
    messages = provider.get_messages("T1")
    assert [m.outbound for m in messages] == [True, False]


def test_gmail_attachment_bytes_come_from_the_raw_message():
    """One fetch per message, not an extra call per attachment."""
    provider = gmail(
        {
            "oauth2.googleapis.com": {"access_token": "tok"},
            "/threads/T1": {"messages": [{"id": "M1"}]},
            "/messages/M1": {"raw": encode_b64url(RAW)},
        }
    )
    thread = provider.get_thread("T1")
    attachment = thread.messages[0].attachments[0]
    assert provider.get_attachment("M1", attachment).startswith(b"\x89PNG")


def test_gmail_sends_the_reply_through_messages_send():
    provider = gmail(
        {
            "oauth2.googleapis.com": {"access_token": "tok"},
            "/messages/send": {"id": "MSG1", "threadId": "T1"},
        }
    )
    receipt = provider.send_reply(
        "T1", "Re: x", "body", to="p@example.com", in_reply_to="<abc@partner>"
    )
    assert receipt.status is SendStatus.SENT
    assert receipt.message_id == "MSG1"
    assert receipt.ok
    assert any("/messages/send" in url for url in provider._opener.calls)
    # `drafts.create` then `drafts.send` is the shape this deliberately does
    # NOT use: two calls leave a window in which a draft exists unsent, and
    # `drafts.get` resolves a trashed draft, so its status proves nothing.
    assert not any("/drafts" in url for url in provider._opener.calls)


def test_a_sent_reply_stays_in_its_conversation():
    """`threadId` and the RFC-822 headers, both. Gmail needs both.

    `threadId` alone files the message in the conversation on our side while
    the partner's client -- which has never heard of a Gmail thread id -- sees
    a reply with no In-Reply-To and starts a new conversation.
    """
    captured: dict[str, object] = {}

    def opener(request, timeout=None):
        if "oauth2" in request.full_url:
            return FakeResponse(json.dumps({"access_token": "tok"}).encode())
        captured["body"] = json.loads(request.data)
        captured["url"] = request.full_url
        return FakeResponse(json.dumps({"id": "MSG1", "threadId": "T1"}).encode())

    provider = GmailProvider(
        client_id="i", client_secret="s", refresh_token="r", opener=opener
    )
    provider.send_reply(
        "T1", "Re: x", "body", to="p@example.com", in_reply_to="<abc@partner>"
    )

    assert "/messages/send" in captured["url"]
    assert captured["body"]["threadId"] == "T1"
    raw = decode_b64url(captured["body"]["raw"])
    assert b"In-Reply-To: <abc@partner>" in raw
    assert b"References: <abc@partner>" in raw
    assert b"To: p@example.com" in raw


def test_a_reply_landing_on_another_thread_is_ambiguous_not_success():
    """The message exists, and not where we answered.

    Not a failure -- something was delivered -- and not a success either, and
    calling it one would file a sent mail under a conversation that does not
    hold it.
    """
    provider = gmail(
        {
            "oauth2.googleapis.com": {"access_token": "tok"},
            "/messages/send": {"id": "MSG1", "threadId": "SOMEWHERE_ELSE"},
        }
    )
    with pytest.raises(AmbiguousSend, match="SOMEWHERE_ELSE"):
        provider.send_reply("T1", "Re: x", "b", to="p@example.com", in_reply_to="<a@b>")


def test_success_with_no_message_id_is_ambiguous():
    """A 200 naming no message says nothing about whether anything was sent."""
    provider = gmail(
        {
            "oauth2.googleapis.com": {"access_token": "tok"},
            "/messages/send": {"threadId": "T1"},
        }
    )
    with pytest.raises(AmbiguousSend):
        provider.send_reply("T1", "Re: x", "b", to="p@example.com", in_reply_to="<a@b>")


@pytest.mark.parametrize("status", [429, 500, 502, 503, 504])
def test_a_5xx_on_send_is_ambiguous_never_a_failure(status):
    """The request may have been accepted behind the front end.

    Reported as a failure it would be retried, and a retry of an accepted send
    is a second copy in the partner's inbox.
    """
    import urllib.error

    def opener(request, timeout=None):
        if "oauth2" in request.full_url:
            return FakeResponse(json.dumps({"access_token": "tok"}).encode())
        raise urllib.error.HTTPError(
            request.full_url, status, "err", {}, io.BytesIO(b"{}")
        )

    provider = GmailProvider(client_id="i", client_secret="s", refresh_token="r", opener=opener)
    with pytest.raises(AmbiguousSend):
        provider.send_reply("T1", "Re: x", "b", to="p@example.com", in_reply_to="<a@b>")


def test_a_timeout_on_send_is_ambiguous_never_a_failure():
    import urllib.error

    def opener(request, timeout=None):
        if "oauth2" in request.full_url:
            return FakeResponse(json.dumps({"access_token": "tok"}).encode())
        raise urllib.error.URLError(TimeoutError("timed out"))

    provider = GmailProvider(client_id="i", client_secret="s", refresh_token="r", opener=opener)
    with pytest.raises(AmbiguousSend):
        provider.send_reply("T1", "Re: x", "b", to="p@example.com", in_reply_to="<a@b>")


@pytest.mark.parametrize("status", [401, 403])
def test_a_refused_send_names_the_reconsent_as_the_fix(status):
    """A refresh cannot acquire a scope the token was not minted with.

    So a token predating `gmail.send` reads the mailbox happily and fails only
    here -- and the error has to say so, or the cause looks like a Gmail
    outage.
    """
    import urllib.error

    def opener(request, timeout=None):
        if "oauth2" in request.full_url:
            return FakeResponse(json.dumps({"access_token": "tok"}).encode())
        raise urllib.error.HTTPError(
            request.full_url, status, "denied", {}, io.BytesIO(b"{}")
        )

    provider = GmailProvider(client_id="i", client_secret="s", refresh_token="r", opener=opener)
    with pytest.raises(ProviderError, match="gmail_authorize"):
        provider.send_reply("T1", "Re: x", "b", to="p@example.com", in_reply_to="<a@b>")


@pytest.mark.parametrize(
    ("thread_id", "to", "in_reply_to"),
    [("", "p@example.com", "<a@b>"), ("T1", "", "<a@b>"), ("T1", "p@example.com", "")],
)
def test_gmail_refuses_an_incomplete_envelope_before_any_request(
    thread_id, to, in_reply_to
):
    """Checked in the adapter as well as at the gate, deliberately.

    This method is one import away from any future code, and a guarantee that
    lives only in the caller lasts until the second caller.
    """
    provider = gmail({"oauth2.googleapis.com": {"access_token": "tok"}})
    with pytest.raises(ProviderError):
        provider.send_reply(thread_id, "Re: x", "b", to=to, in_reply_to=in_reply_to)
    assert not any("/messages/send" in url for url in provider._opener.calls)


def test_gmail_scopes_are_the_narrowest_that_work():
    """readonly + send. `compose` went when drafting did.

    A scope granting a capability the code no longer has is a capability
    waiting for somebody to re-add, and `gmail.modify` is still refused: it
    grants relabelling and trashing the mailbox this pipeline reads from.
    """
    assert any("gmail.readonly" in scope for scope in SCOPES)
    assert any("gmail.send" in scope for scope in SCOPES)
    assert not any("gmail.compose" in scope for scope in SCOPES)
    assert not any("gmail.modify" in scope or "mail.google.com" in scope for scope in SCOPES)


def test_a_failed_token_refresh_names_the_fix():
    import urllib.error

    def opener(request, timeout=None):
        raise urllib.error.HTTPError(request.full_url, 400, "Bad Request", {}, io.BytesIO(b"{}"))

    provider = GmailProvider(
        client_id="id", client_secret="s", refresh_token="r", opener=opener
    )
    with pytest.raises(ProviderError, match="gmail_authorize"):
        provider.list_thread_ids("is:unread", 1)


# -- reply threading --------------------------------------------------------
def test_the_rfc822_message_id_is_captured():
    raw = RAW.replace(b"Subject: PAN API failing", b"Message-ID: <abc123@partner>\nSubject: PAN API failing")
    message, _ = parse_rfc822(raw, "M1", our_addresses=set())
    assert message.rfc822_id == "<abc123@partner>"


def test_a_reply_built_without_a_message_id_carries_no_threading_headers():
    """The builder tolerates it; the gate is what refuses to send it.

    Two different jobs: `build_reply_message` must not produce an empty
    `In-Reply-To:` header, and `sendgate` is what stops an unthreadable reply
    ever reaching the provider (`SEND_BLOCKED_RECIPIENT_UNRESOLVED`).
    """
    raw = build_reply_message(to="p@example.com", subject="Re: x", body="body")
    assert b"In-Reply-To" not in raw
    assert b"References" not in raw
    assert b"Subject: Re: x" in raw
