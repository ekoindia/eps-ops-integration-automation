"""Offline tests for the Gmail adapter, mocked at the GmailPort boundary.

No network, no credentials.  The fake port records every call, which is how the sending guarantees
get tested behaviourally as well as statically: with ``ALLOW_EMAIL_SEND`` off a full run must
produce exactly two ``create_draft`` calls and no ``send_draft`` at all, and with it on exactly two
of each -- in create-then-send order, never a send without its create.
"""

from __future__ import annotations

import base64
import json
from email import message_from_bytes
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from eko_provision.config import Config
from eko_provision.errors import ConfigError, ProvisionError, TransientError
from eko_provision.gmail.drafts import DraftBuilder, decode, encode
from eko_provision.gmail.reader import GmailReader
from eko_provision.models import ReplyPlan

SELF = "eps.support@eko.co.in"


def b64(text: str) -> str:
    """Gmail's base64url, unpadded — which is how it actually arrives."""
    return base64.urlsafe_b64encode(text.encode()).decode().rstrip("=")


class FakePort:
    """Implements GmailPort, records calls, touches nothing."""

    def __init__(self, messages: dict[str, dict[str, Any]] | None = None) -> None:
        self.messages = messages or {}
        self.calls: list[tuple[str, tuple[Any, ...]]] = []
        self.drafts: list[dict[str, Any]] = []
        self.sent: list[str] = []
        self.live_drafts: dict[str, dict[str, Any]] = {}

    def list_messages(self, query: str, max_results: int = 25) -> list[str]:
        self.calls.append(("list_messages", (query, max_results)))
        return list(self.messages)

    def get_message(self, message_id: str) -> dict[str, Any]:
        self.calls.append(("get_message", (message_id,)))
        return self.messages[message_id]

    def create_draft(self, raw_message: str, thread_id: str | None = None) -> str:
        self.calls.append(("create_draft", (thread_id,)))
        self.drafts.append({"raw": raw_message, "threadId": thread_id})
        draft_id = f"draft-{len(self.drafts)}"
        self.live_drafts[draft_id] = {"id": draft_id, "message": {"labelIds": ["DRAFT"]}}
        return draft_id

    def get_draft(self, draft_id: str) -> dict[str, Any] | None:
        self.calls.append(("get_draft", (draft_id,)))
        return self.live_drafts.get(draft_id)

    def send_draft(self, draft_id: str) -> str:
        """Records the intent to send. Never sends -- there is nothing here to send to."""
        self.calls.append(("send_draft", (draft_id,)))
        self.live_drafts.pop(draft_id, None)
        self.sent.append(draft_id)
        return f"sent-{draft_id}"

    def get_profile_address(self) -> str:
        self.calls.append(("get_profile_address", ()))
        return SELF


def _resource(**overrides: Any) -> dict[str, Any]:
    resource: dict[str, Any] = {
        "id": "msg-1",
        "threadId": "thread-1",
        "payload": {
            "mimeType": "text/plain",
            "headers": [
                {"name": "From", "value": "Onboarding <onboarding.teamsupport@eko.co.in>"},
                {"name": "To", "value": "Sales Engineer <eps.support@eko.co.in>"},
                {"name": "Cc", "value": "priya.mehta@eko.co.in, neha.rani@eko.co.in"},
                {"name": "Subject", "value": "Re: Request to Activate Account_ACME LTD_41570001"},
                {"name": "Message-ID", "value": "<abc@mail.gmail.com>"},
                {"name": "Date", "value": "Mon, 3 Aug 2026 10:00:00 +0530"},
            ],
            "body": {"data": b64("Dear Team,\nI have approved this account\n")},
        },
    }
    resource.update(overrides)
    return resource


# -- reader: the query --------------------------------------------------------------------------


def test_search_query_shape() -> None:
    reader = GmailReader(FakePort())
    assert reader.search_query("a@b.com", "7d") == "from:a@b.com newer_than:7d"


def test_find_candidates_passes_the_query_through() -> None:
    port = FakePort({"m1": _resource()})
    ids = GmailReader(port).find_candidates("a@b.com", "7d")
    assert ids == ["m1"]
    assert port.calls[0] == ("list_messages", ("from:a@b.com newer_than:7d", 25))


def test_the_floor_is_applied_server_side_with_slashes() -> None:
    """PROCESS_ONLY_AFTER becomes Gmail's `after:`, which wants slashes, not hyphens.

    Gmail ignores a malformed date rather than erroring, so a hyphenated one would silently drop the
    floor -- which is why config.py validates the format and this asserts the conversion.
    """
    reader = GmailReader(FakePort())
    assert (
        reader.search_query("a@b.com", "7d", "2026-08-06")
        == "from:a@b.com newer_than:7d after:2026/08/06"
    )


def test_no_floor_leaves_the_query_untouched() -> None:
    reader = GmailReader(FakePort())
    assert reader.search_query("a@b.com", "7d", None) == "from:a@b.com newer_than:7d"
    assert reader.search_query("a@b.com", "7d", "") == "from:a@b.com newer_than:7d"


def test_hitting_the_result_cap_is_logged_as_an_error(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A silent truncation would drop the OLDEST approval in a busy week, with no error.

    Same failure shape as the paginated 3scale listing: "no result" and "we stopped looking" must not
    be indistinguishable. Logged rather than raised -- killing the cycle is worse than processing the
    newest N and saying so.
    """
    port = FakePort({f"m{n}": _resource() for n in range(3)})
    with caplog.at_level("ERROR"):
        GmailReader(port).find_candidates("a@b.com", "7d", max_results=3)
    assert any("result cap" in r.message for r in caplog.records)


def test_a_normal_poll_does_not_warn_about_the_cap(caplog: pytest.LogCaptureFixture) -> None:
    port = FakePort({"m1": _resource()})
    with caplog.at_level("ERROR"):
        GmailReader(port).find_candidates("a@b.com", "7d", max_results=25)
    assert not [r for r in caplog.records if "result cap" in r.message]


# -- reader: header extraction ------------------------------------------------------------------


def test_headers_are_matched_case_insensitively() -> None:
    """Gmail returns Message-ID and Message-Id interchangeably; getting it wrong breaks threading
    in a way that only shows up in someone else's client."""
    resource = _resource()
    resource["payload"]["headers"] = [
        {"name": "message-id", "value": "<lower@case>"},
        {"name": "FROM", "value": "a@b.com"},
        {"name": "SuBjEcT", "value": "mixed"},
    ]
    message, _ = GmailReader(FakePort({"m1": resource})).fetch("m1")
    assert message.rfc822_message_id == "<lower@case>"
    assert message.subject == "mixed"


def test_display_name_and_address_are_split() -> None:
    message, _ = GmailReader(FakePort({"m1": _resource()})).fetch("m1")
    assert message.from_addr == "onboarding.teamsupport@eko.co.in"
    assert message.from_display == "Onboarding"


def test_recipient_lists_become_bare_addresses() -> None:
    message, _ = GmailReader(FakePort({"m1": _resource()})).fetch("m1")
    assert message.to == ("eps.support@eko.co.in",)
    assert message.cc == ("priya.mehta@eko.co.in", "neha.rani@eko.co.in")


def test_missing_optional_headers_are_none() -> None:
    message, _ = GmailReader(FakePort({"m1": _resource()})).fetch("m1")
    assert message.references is None
    assert message.in_reply_to is None


def test_date_header_is_captured_for_the_quote_block() -> None:
    message, _ = GmailReader(FakePort({"m1": _resource()})).fetch("m1")
    assert message.date_header == "Mon, 3 Aug 2026 10:00:00 +0530"


# -- reader: body extraction from the part tree -------------------------------------------------


def test_plain_body_at_the_top_level() -> None:
    message, html = GmailReader(FakePort({"m1": _resource()})).fetch("m1")
    assert "I have approved this account" in message.body_text
    assert html is None


def test_nested_multipart_alternative() -> None:
    resource = _resource()
    resource["payload"] = {
        "mimeType": "multipart/mixed",
        "headers": resource["payload"]["headers"],
        "parts": [
            {
                "mimeType": "multipart/alternative",
                "parts": [
                    {"mimeType": "text/plain", "body": {"data": b64("plain version")}},
                    {"mimeType": "text/html", "body": {"data": b64("<p>html version</p>")}},
                ],
            }
        ],
    }
    message, html = GmailReader(FakePort({"m1": resource})).fetch("m1")
    assert message.body_text == "plain version"
    assert html == "<p>html version</p>"


def test_html_only_body_leaves_text_empty() -> None:
    """The spec requires preferring text/plain and falling back to text/html."""
    resource = _resource()
    resource["payload"] = {
        "mimeType": "text/html",
        "headers": resource["payload"]["headers"],
        "body": {"data": b64("<div>EKO id : C7728001</div>")},
    }
    message, html = GmailReader(FakePort({"m1": resource})).fetch("m1")
    assert message.body_text == ""
    assert html is not None
    assert "C7728001" in html


def test_deeply_nested_body_is_found() -> None:
    """Forwarded approval mail is the normal case, not the exception."""
    depth = 25
    node: dict[str, Any] = {"mimeType": "text/plain", "body": {"data": b64("found me")}}
    for _ in range(depth):
        node = {"mimeType": "multipart/mixed", "parts": [node]}
    resource = _resource()
    node["headers"] = resource["payload"]["headers"]
    resource["payload"] = node
    message, _ = GmailReader(FakePort({"m1": resource})).fetch("m1")
    assert message.body_text == "found me"


def test_unpadded_base64url_decodes() -> None:
    """Gmail omits padding; b64decode is strict about length."""
    resource = _resource()
    resource["payload"]["body"] = {"data": b64("abcde")}  # length forces padding
    message, _ = GmailReader(FakePort({"m1": resource})).fetch("m1")
    assert message.body_text == "abcde"


def test_missing_body_data_is_empty_not_an_error() -> None:
    resource = _resource()
    resource["payload"]["body"] = {}
    message, _ = GmailReader(FakePort({"m1": resource})).fetch("m1")
    assert message.body_text == ""


def test_undecodable_body_does_not_raise() -> None:
    resource = _resource()
    resource["payload"]["body"] = {"data": "!!!not base64!!!"}
    message, _ = GmailReader(FakePort({"m1": resource})).fetch("m1")
    assert message.body_text == ""


# -- drafts: MIME correctness -------------------------------------------------------------------


@pytest.fixture
def builder(cfg: Config) -> tuple[DraftBuilder, FakePort]:
    """A builder with sending OFF -- the default, and the shape every MIME test below wants."""
    port = FakePort()
    return DraftBuilder(port, SELF, cfg), port


@pytest.fixture
def sending_builder(valid_env: dict[str, str]) -> tuple[DraftBuilder, FakePort]:
    """A builder with ALLOW_EMAIL_SEND on, for the send-path tests only."""
    cfg = Config.load(env={**valid_env, "ALLOW_EMAIL_SEND": "1"})
    port = FakePort()
    return DraftBuilder(port, SELF, cfg), port


def test_credentials_draft_is_multipart_alternative(
    builder: tuple[DraftBuilder, FakePort],
) -> None:
    b, port = builder
    b.create_credentials_draft(
        "partner@example.com", "Production Credentials for Eko API", "plain 🔑", "<p>html 🔑</p>"
    )
    parsed = message_from_bytes(decode(port.drafts[0]["raw"]))
    assert parsed.get_content_type() == "multipart/alternative"
    subtypes = {p.get_content_type() for p in parsed.walk() if not p.is_multipart()}
    assert subtypes == {"text/plain", "text/html"}


def test_emoji_survive_the_mime_round_trip(builder: tuple[DraftBuilder, FakePort]) -> None:
    """A partner receiving 'ð' instead of 🔑 is a support ticket."""
    b, port = builder
    b.create_credentials_draft("p@example.com", "s", "🔗 🔑 🧪 📧", "<p>🔗 🔑 🧪 📧</p>")
    parsed = message_from_bytes(decode(port.drafts[0]["raw"]))
    for part in parsed.walk():
        if part.is_multipart():
            continue
        text = part.get_payload(decode=True).decode(part.get_content_charset() or "utf-8")
        for emoji in ("🔗", "🔑", "🧪", "📧"):
            assert emoji in text


def test_credentials_draft_headers(builder: tuple[DraftBuilder, FakePort]) -> None:
    b, port = builder
    b.create_credentials_draft("partner@example.com", "Subject Here", "t", "<p>h</p>")
    parsed = message_from_bytes(decode(port.drafts[0]["raw"]))
    assert parsed["To"] == "partner@example.com"
    assert parsed["From"] == SELF
    assert parsed["Subject"] == "Subject Here"


def test_credentials_draft_has_no_thread_id(builder: tuple[DraftBuilder, FakePort]) -> None:
    """It starts a new conversation with the partner, so it must not join the onboarding thread."""
    b, port = builder
    b.create_credentials_draft("p@example.com", "s", "t", "<p>h</p>")
    assert port.drafts[0]["threadId"] is None


# -- drafts: the reply-all ----------------------------------------------------------------------


def _plan() -> ReplyPlan:
    return ReplyPlan(
        to=("onboarding.teamsupport@eko.co.in",),  # type: ignore[arg-type]
        cc=("priya.mehta@eko.co.in",),  # type: ignore[arg-type]
        subject="Re: Request to Activate Account_ACME LTD_41570001",
        thread_id="thread-1",
        in_reply_to="<abc@mail.gmail.com>",
        references="<older@mail.gmail.com> <abc@mail.gmail.com>",
        quoted_body="> original text",
    )


def test_reply_draft_sets_both_threading_mechanisms(
    builder: tuple[DraftBuilder, FakePort],
) -> None:
    """Gmail threads on threadId; every other client threads on In-Reply-To/References. Setting
    one and not the other means it looks threaded to us and orphaned to the onboarding team."""
    b, port = builder
    b.create_reply_all_draft(_plan(), "Hi Team,\n\nCredentials have been shared.\n")
    assert port.drafts[0]["threadId"] == "thread-1"
    parsed = message_from_bytes(decode(port.drafts[0]["raw"]))
    assert parsed["In-Reply-To"] == "<abc@mail.gmail.com>"
    assert parsed["References"].endswith("<abc@mail.gmail.com>")


def test_reply_draft_recipients(builder: tuple[DraftBuilder, FakePort]) -> None:
    b, port = builder
    b.create_reply_all_draft(_plan(), "body")
    parsed = message_from_bytes(decode(port.drafts[0]["raw"]))
    assert parsed["To"] == "onboarding.teamsupport@eko.co.in"
    assert parsed["Cc"] == "priya.mehta@eko.co.in"


def test_reply_body_precedes_the_quote(builder: tuple[DraftBuilder, FakePort]) -> None:
    b, port = builder
    b.create_reply_all_draft(_plan(), "Hi Team,\n\nCredentials have been shared.\n")
    parsed = message_from_bytes(decode(port.drafts[0]["raw"]))
    body = parsed.get_payload(decode=True).decode("utf-8")
    assert body.index("Credentials have been shared") < body.index("> original text")


def test_no_cc_header_when_cc_is_empty(builder: tuple[DraftBuilder, FakePort]) -> None:
    b, port = builder
    plan = _plan().model_copy(update={"cc": ()})
    b.create_reply_all_draft(plan, "body")
    parsed = message_from_bytes(decode(port.drafts[0]["raw"]))
    assert parsed["Cc"] is None


# -- the send gate, behaviourally ---------------------------------------------------------------


def test_a_full_draft_pair_makes_exactly_two_writes(
    builder: tuple[DraftBuilder, FakePort],
) -> None:
    """With the gate off, behaviour is byte-for-byte what it was before direct send landed.

    This is the regression that matters most to anyone debugging: two drafts, nothing sent, no
    send call attempted at all.
    """
    b, port = builder
    b.create_credentials_draft("p@example.com", "s", "t", "<p>h</p>")
    b.create_reply_all_draft(_plan(), "body")
    verbs = [name for name, _args in port.calls]
    assert verbs == ["create_draft", "create_draft"]
    assert port.sent == []


def test_send_refuses_when_the_gate_is_off(builder: tuple[DraftBuilder, FakePort]) -> None:
    """The gate is checked in `send`, so even a caller that skips the pipeline cannot send."""
    b, port = builder
    draft_id = b.create_credentials_draft("p@example.com", "s", "t", "<p>h</p>")
    with pytest.raises(ConfigError, match="ALLOW_EMAIL_SEND"):
        b.send_created_draft(draft_id, kind="credentials")
    assert port.sent == []


def test_send_promotes_the_draft_when_gated_on(
    sending_builder: tuple[DraftBuilder, FakePort],
) -> None:
    """Sending is create-then-send on the same draft id, and returns the sent message id."""
    b, port = sending_builder
    draft_id = b.create_credentials_draft("p@example.com", "s", "t", "<p>h</p>")
    message_id = b.send_created_draft(draft_id, kind="credentials")
    assert [name for name, _args in port.calls] == ["create_draft", "send_draft"]
    assert port.sent == [draft_id]
    assert message_id == f"sent-{draft_id}"


def test_a_sending_run_creates_then_sends_both_mails(
    sending_builder: tuple[DraftBuilder, FakePort],
) -> None:
    """Two creates and two sends, and never a send before its own create."""
    b, port = sending_builder
    creds = b.create_credentials_draft("p@example.com", "s", "t", "<p>h</p>")
    b.send_created_draft(creds, kind="credentials")
    reply = b.create_reply_all_draft(_plan(), "body")
    b.send_created_draft(reply, kind="reply_all")
    assert [name for name, _args in port.calls] == [
        "create_draft",
        "send_draft",
        "create_draft",
        "send_draft",
    ]
    assert port.sent == [creds, reply]


def test_the_gate_defaults_closed(valid_env: dict[str, str]) -> None:
    """An environment that says nothing about sending must not send.

    This is the test that catches a careless default flip in review: `_bool(..., False)` is the
    only thing standing between "someone forgot to set it" and a partner's inbox.
    """
    cfg = Config.load(env=valid_env)
    assert cfg.email.allow_email_send is False
    with pytest.raises(ConfigError, match="ALLOW_EMAIL_SEND"):
        cfg.require_email_send()


def test_encode_decode_round_trip() -> None:
    from email.message import EmailMessage

    message = EmailMessage()
    message["To"] = "a@b.com"
    message.set_content("hello 🔑", charset="utf-8")
    assert b"a@b.com" in decode(encode(message))


# -- the scope guards, against real token-file shapes --------------------------------------------
#
# These exist because both guards were vacuous in production. `Credentials.from_authorized_user_file
# (path, scopes=...)` sets `credentials.scopes` to the scopes *requested*, so a check reading that
# attribute compares our own SCOPES list against itself and can never fail. It passed on the rack
# against a token that demonstrably could not send. The guards now read the file; these pin that.


def _token_file(tmp_path: Path, scopes: list[str]) -> Path:
    path = tmp_path / "token.json"
    path.write_text(
        json.dumps(
            {
                "client_id": "cid",
                "client_secret": "secret",
                "refresh_token": "refresh",
                "token": "access",
                "token_uri": "https://oauth2.googleapis.com/token",
                "scopes": scopes,
            }
        ),
        encoding="utf-8",
    )
    return path


def test_granted_scopes_reads_the_file_not_our_request(tmp_path: Path) -> None:
    from eko_provision.gmail.auth import granted_scopes

    path = _token_file(
        tmp_path,
        [
            "https://www.googleapis.com/auth/gmail.readonly",
            "https://www.googleapis.com/auth/gmail.compose",
        ],
    )
    assert granted_scopes(path) == {
        "https://www.googleapis.com/auth/gmail.readonly",
        "https://www.googleapis.com/auth/gmail.compose",
    }


def test_send_guard_rejects_the_pre_direct_send_token(tmp_path: Path) -> None:
    """The exact shape of the token on the rack today: readonly + compose, no send.

    This is the regression. A guard that passes here is a guard that lets a run create an account,
    accept an application and build a draft before dying on a 403.
    """
    from eko_provision.gmail.auth import assert_send_scope

    path = _token_file(
        tmp_path,
        [
            "https://www.googleapis.com/auth/gmail.readonly",
            "https://www.googleapis.com/auth/gmail.compose",
        ],
    )
    with pytest.raises(ConfigError, match=r"gmail\.send"):
        assert_send_scope(path)


def test_send_guard_accepts_a_re_consented_token(tmp_path: Path) -> None:
    from eko_provision.gmail.auth import assert_send_scope

    path = _token_file(
        tmp_path,
        [
            "https://www.googleapis.com/auth/gmail.readonly",
            "https://www.googleapis.com/auth/gmail.compose",
            "https://www.googleapis.com/auth/gmail.send",
        ],
    )
    assert_send_scope(path)  # must not raise


def test_modify_scope_is_still_refused(tmp_path: Path) -> None:
    """A token minted for another project may carry modify -- which could trash the approval mail."""
    from eko_provision.errors import ProvisionError
    from eko_provision.gmail.auth import _assert_no_modify_scope, granted_scopes

    path = _token_file(
        tmp_path,
        [
            "https://www.googleapis.com/auth/gmail.readonly",
            "https://www.googleapis.com/auth/gmail.modify",
        ],
    )
    with pytest.raises(ProvisionError, match="never modifies"):
        _assert_no_modify_scope(granted_scopes(path), path)


def test_load_credentials_does_not_impose_our_scopes_on_the_token(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, valid_env: dict[str, str]
) -> None:
    """`from_authorized_user_file` must be called WITHOUT `scopes=`.

    Passing our SCOPES makes a refresh request scopes the token was never granted, and Google
    rejects the whole refresh with `invalid_scope: Bad Request`. That took every Gmail call in
    production down — ingest included — the moment the cached access token expired, because
    gmail.send had been added to SCOPES while the stored token still held only two scopes.
    """
    from google.oauth2 import credentials as google_credentials

    from eko_provision.gmail import auth

    path = _token_file(
        tmp_path,
        [
            "https://www.googleapis.com/auth/gmail.readonly",
            "https://www.googleapis.com/auth/gmail.compose",
        ],
    )
    captured: dict[str, Any] = {}

    class _Stub:
        valid = True

    def _fake(filename: str, scopes: Any = None) -> Any:
        captured["filename"] = filename
        captured["scopes"] = scopes
        return _Stub()

    monkeypatch.setattr(
        google_credentials.Credentials, "from_authorized_user_file", staticmethod(_fake)
    )

    cfg = Config.load(env={**valid_env, "GMAIL_TOKEN_PATH": str(path)}).gmail
    auth.load_credentials(cfg)

    assert captured["filename"] == str(path)
    assert captured["scopes"] is None, (
        "load_credentials passed a scope list to from_authorized_user_file; a refresh will then "
        "request scopes the token was not granted and fail with invalid_scope"
    )


# -- get_draft: 404 is an answer, every other status is a failure --------------------------------
#
# This is the one piece of logic in the adapter, and it decides whether a partner's credential mail
# is sent a second time. `_call` collapses every non-retryable status into one ProvisionError, so
# "no such draft" and "Gmail is unhappy" would be indistinguishable without this mapping.


class _StubRequest:
    def __init__(self, status: int) -> None:
        self._status = status

    def execute(self) -> dict[str, Any]:
        from googleapiclient.errors import HttpError

        raise HttpError(resp=SimpleNamespace(status=self._status, reason=""), content=b"")


class _StubDrafts:
    def __init__(self, status: int) -> None:
        self._status = status

    def get(self, **kwargs: Any) -> _StubRequest:
        return _StubRequest(self._status)


class _StubUsers:
    def __init__(self, status: int) -> None:
        self._status = status

    def drafts(self) -> _StubDrafts:
        return _StubDrafts(self._status)


class _StubService:
    def __init__(self, status: int) -> None:
        self._status = status

    def users(self) -> _StubUsers:
        return _StubUsers(self._status)


def test_get_draft_returns_none_when_the_draft_is_gone() -> None:
    """404 means the draft was consumed by a send -- the caller must read that, not raise."""
    from eko_provision.gmail.api import GmailApi

    assert GmailApi(_StubService(404)).get_draft("draft-1") is None


@pytest.mark.parametrize("status", [403, 500])
def test_get_draft_raises_on_anything_but_a_missing_draft(status: int) -> None:
    """A 500 read as "already sent" retires a mail nobody received; a 403 is a missing scope."""
    from eko_provision.gmail.api import GmailApi

    with pytest.raises((ProvisionError, TransientError)):
        GmailApi(_StubService(status)).get_draft("draft-1")


# -- M6: the credential mail is addressed to exactly one intended recipient --------------------


@pytest.mark.parametrize(
    "to",
    [
        "partner@example.com, someone.else@example.com",
        "partner@example.com; someone.else@example.com",
        "",
    ],
)
def test_a_credential_mail_that_would_reach_two_people_is_never_created(
    builder: tuple[DraftBuilder, FakePort], to: str
) -> None:
    """Checked on the encoded MIME itself. The recipient check in `verify.py` is fed the same
    variable twice at its only production call site, so it could not fire."""
    from eko_provision.errors import QuarantineError

    draft_builder, port = builder
    with pytest.raises(QuarantineError, match="exactly the intended recipient"):
        draft_builder.create_credentials_draft(to, "Your credentials", "text", "<p>html</p>")
    assert port.drafts == []


def test_a_plainly_addressed_credential_mail_is_created(
    builder: tuple[DraftBuilder, FakePort],
) -> None:
    draft_builder, port = builder
    draft_builder.create_credentials_draft(
        "Partner@Example.com", "Your credentials", "text", "<p>html</p>"
    )
    assert len(port.drafts) == 1


# -- reader: a recipient the model would refuse is dropped, the sender never is -------------------


@pytest.mark.parametrize("bad", ["sales@eko", "a..b@eko.co.in", "x@corp.local"])
def test_a_recipient_the_model_refuses_is_dropped_not_fatal(bad: str) -> None:
    """``getaddresses`` accepted these and ``IncomingMessage`` then refused the whole mail -- a
    ValidationError out of every poll cycle for the week the mail stayed in the window."""
    resource = _resource()
    headers = resource["payload"]["headers"]
    for header in headers:
        if header["name"] == "Cc":
            header["value"] = f"priya.mehta@eko.co.in, {bad}"
        if header["name"] == "To":
            header["value"] = f"Sales Engineer <eps.support@eko.co.in>, {bad}"
    message, _html = GmailReader(FakePort({"m1": resource})).fetch("m1")
    assert message.to == ("eps.support@eko.co.in",)
    assert message.cc == ("priya.mehta@eko.co.in",)


def test_a_sender_the_model_refuses_still_fails() -> None:
    """From is the trust boundary (APPROVAL_SENDER). It is never dropped or reinterpreted."""
    from pydantic import ValidationError

    resource = _resource()
    for header in resource["payload"]["headers"]:
        if header["name"] == "From":
            header["value"] = "Onboarding <onboarding.teamsupport@eko>"
    with pytest.raises(ValidationError):
        GmailReader(FakePort({"m1": resource})).fetch("m1")
