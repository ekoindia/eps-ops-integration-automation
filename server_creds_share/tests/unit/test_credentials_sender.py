"""The credential mail has its own mailbox since 2026-10-12; the approval inbox does not move.

* the approval mail is still read from ``eps.support@eko.co.in`` (``GMAIL_ACCOUNT``);
* the partner's credential mail is created and sent IN ``do.not.reply@eko.co.in``
  (``CREDENTIALS_SENDER``), with that mailbox's own token (``CREDENTIALS_GMAIL_TOKEN_PATH``);
* the reply-all on the onboarding thread still goes out from ``eps.support@eko.co.in``.

A "Send mail as" alias was the first design and could not be finished: Gmail verifies an alias by
mailing it a link, and do.not.reply receives no mail. Two mailboxes means a draft id resolves in
only one of them, and asking the other answers 404 -- which the no-double-send check reads as
"already sent". Most of what follows is about that. Everything runs offline against fakes.
"""

from __future__ import annotations

import ast
import base64
import sqlite3
from contextlib import contextmanager
from email import message_from_bytes
from pathlib import Path
from typing import Any

import pytest

from eko_provision.cli import _credentials_port_or_reason
from eko_provision.config import Config
from eko_provision.errors import ConfigError, TransientError
from eko_provision.gmail.drafts import DraftBuilder, require_credentials_mailbox
from eko_provision.models import Stage
from eko_provision.pipeline import Pipeline, Result
from eko_provision.redact import REDACTOR
from eko_provision.state import SCHEMA_VERSION, StateStore

from .test_pipeline import (
    CSP,
    SELF,
    SENDER,
    FakeDb,
    FakeGmail,
    FakeProvisioner,
    _row_at_creds_sent,
    _walk_past_the_credential_mail,
    store,  # noqa: F401  (a fixture)
)

CREDS_FROM = "do.not.reply@eko.co.in"
SRC = Path(__file__).resolve().parents[2] / "src" / "eko_provision"


class Mailbox(FakeGmail):
    """One Gmail mailbox: its own address, its own draft ids, its own Sent."""

    def __init__(self, address: str, prefix: str) -> None:
        super().__init__()
        self.address = address
        self.prefix = prefix
        self.queries: list[str] = []

    def list_messages(self, query: str, max_results: int = 25) -> list[str]:
        self.queries.append(query)
        return super().list_messages(query, max_results)

    def create_draft(self, raw_message: str, thread_id: str | None = None) -> str:
        self.drafts.append({"raw": raw_message, "threadId": thread_id})
        draft_id = f"{self.prefix}-{len(self.drafts)}"
        self.live_drafts[draft_id] = {"id": draft_id, "message": {"labelIds": ["DRAFT"]}}
        return draft_id

    def get_profile_address(self) -> str:
        return self.address


def _env(valid_env: dict[str, str], tmp_path: Path, **extra: str) -> dict[str, str]:
    return {
        **valid_env,
        "STATE_DB_PATH": str(tmp_path / "state.sqlite3"),
        "CREDENTIALS_SENDER": CREDS_FROM,
        "CREDENTIALS_GMAIL_TOKEN_PATH": str(tmp_path / "creds_token.json"),
        **extra,
    }


@pytest.fixture
def two_cfg(valid_env: dict[str, str], tmp_path: Path) -> Config:
    """Production's shape: two mailboxes, sending on."""
    return Config.load(env=_env(valid_env, tmp_path, ALLOW_EMAIL_SEND="1"))


def _pipeline(
    cfg: Config,
    store: StateStore,  # noqa: F811
    *,
    creds: Mailbox | None,
    main: Mailbox | None = None,
    provisioner: FakeProvisioner | None = None,
    creds_error: str | None = None,
) -> tuple[Pipeline, Mailbox, FakeProvisioner]:
    main = main or Mailbox(SELF, "main")
    provisioner = provisioner or FakeProvisioner()

    @contextmanager
    def factory() -> Any:
        yield FakeDb()

    pipeline = Pipeline(
        cfg,
        store,
        main,  # type: ignore[arg-type]
        factory,
        provisioner=provisioner,  # type: ignore[arg-type]
        credentials_gmail=creds,  # type: ignore[arg-type]
        credentials_gmail_error=creds_error,
    )
    return pipeline, main, provisioner


def _parsed(mailbox: Mailbox, index: int = 0) -> Any:
    raw = mailbox.drafts[index]["raw"]
    return message_from_bytes(base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4)))


# -- configuration ------------------------------------------------------------------------------


def test_unset_means_one_mailbox_exactly_as_before(cfg: Config) -> None:
    """A deploy that forgets the new keys changes nothing -- it does not block every partner."""
    assert cfg.email.credentials_sender == cfg.gmail.account == SELF
    assert not cfg.separate_credentials_mailbox
    assert cfg.credentials_gmail() is cfg.gmail


def test_the_credential_mailbox_reuses_the_main_client_by_default(two_cfg: Config) -> None:
    creds = two_cfg.credentials_gmail()
    assert two_cfg.separate_credentials_mailbox
    assert creds.account == CREDS_FROM
    assert creds.token_path == two_cfg.gmail.credentials_token_path
    assert creds.client_id == two_cfg.gmail.client_id
    # ...and the main mailbox is untouched: the approval inbox stays eps.support.
    assert two_cfg.gmail.account == SELF and two_cfg.gmail.token_path != creds.token_path


def test_the_credential_mailbox_can_have_its_own_oauth_client(
    valid_env: dict[str, str], tmp_path: Path
) -> None:
    cfg = Config.load(
        env=_env(
            valid_env,
            tmp_path,
            CREDENTIALS_GMAIL_CLIENT_ID="800000008240-x.apps.googleusercontent.com",
            CREDENTIALS_GMAIL_CLIENT_SECRET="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",
        )
    )
    creds = cfg.credentials_gmail()
    assert creds.client_id == "800000008240-x.apps.googleusercontent.com"
    assert creds.client_secret.get_secret_value() == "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"
    assert creds.client_secrets_path is None
    # The new secret is a secret like the others: registered, so no log line can carry it.
    assert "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" not in REDACTOR.scrub(
        "refresh failed for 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"
    )


def test_a_separate_mailbox_without_a_token_path_refuses(
    valid_env: dict[str, str], tmp_path: Path
) -> None:
    """Never a quiet fallback to eps.support's token -- that would send from the wrong mailbox."""
    env = _env(valid_env, tmp_path)
    del env["CREDENTIALS_GMAIL_TOKEN_PATH"]
    cfg = Config.load(env=env)
    with pytest.raises(ConfigError, match="CREDENTIALS_GMAIL_TOKEN_PATH"):
        cfg.credentials_gmail()


def test_a_malformed_credential_sender_refuses_to_load(
    valid_env: dict[str, str], tmp_path: Path
) -> None:
    with pytest.raises((ConfigError, ValueError)):
        Config.load(env=_env(valid_env, tmp_path, CREDENTIALS_SENDER="not an address"))


def test_cli_does_not_die_when_the_credential_token_is_missing(two_cfg: Config) -> None:
    """Ingest and every other partner keep working; each new credential mail is BLOCKED."""
    port, reason = _credentials_port_or_reason(two_cfg)
    assert port is None and reason


def test_cli_opens_no_second_mailbox_when_there_is_none(cfg: Config) -> None:
    assert _credentials_port_or_reason(cfg) == (None, None)


# -- the whole run: who reads, who sends what ---------------------------------------------------


def test_approval_mail_is_still_read_from_eps_support(
    two_cfg: Config,
    store: StateStore,  # noqa: F811
) -> None:
    creds = Mailbox(CREDS_FROM, "creds")
    pipeline, main, _ = _pipeline(two_cfg, store, creds=creds)

    assert pipeline.poll() == ["msg-1"]
    assert main.queries and main.queries[0].startswith(f"from:{SENDER} ")
    assert creds.queries == []  # do.not.reply's inbox is never read


def test_a_sending_run_sends_each_mail_from_its_own_mailbox(
    two_cfg: Config,
    store: StateStore,  # noqa: F811
) -> None:
    creds = Mailbox(CREDS_FROM, "creds")
    pipeline, main, _ = _pipeline(two_cfg, store, creds=creds)

    outcome = pipeline.process("msg-1")

    assert outcome.result is Result.COMPLETED, outcome.detail
    # Email A: built and sent in do.not.reply, to the partner, a new conversation.
    assert len(creds.drafts) == 1 and creds.sent == ["creds-1"]
    mail_a = _parsed(creds)
    assert mail_a["From"] == CREDS_FROM and mail_a["To"] == "partner@example.com"
    assert creds.drafts[0]["threadId"] is None

    # Email B: built and sent in eps.support, reply-all on the onboarding thread, text unchanged.
    assert len(main.drafts) == 1 and main.sent == ["main-1"]
    mail_b = _parsed(main)
    assert mail_b["From"] == SELF
    assert mail_b["To"] == SENDER and mail_b["Cc"] == "priya.mehta@eko.co.in"
    assert mail_b["In-Reply-To"] == "<abc@mail.gmail.com>"
    assert mail_b["References"].endswith("<abc@mail.gmail.com>")
    assert main.drafts[0]["threadId"] == "thread-1"
    body = mail_b.get_payload(decode=True).decode("utf-8")
    assert body.startswith("Hi Team,\nCredentials have been shared.")

    row = store.get(CSP)
    assert row is not None and row.stage is Stage.COMPLETED
    assert row.credentials_mailbox == CREDS_FROM
    assert row.credentials_message_id == "sent-creds-1"
    assert row.reply_message_id == "sent-main-1"


def test_the_gate_off_builds_both_drafts_in_their_mailboxes_and_sends_nothing(
    valid_env: dict[str, str],
    tmp_path: Path,
    store: StateStore,  # noqa: F811
) -> None:
    cfg = Config.load(env=_env(valid_env, tmp_path))  # ALLOW_EMAIL_SEND unset
    creds = Mailbox(CREDS_FROM, "creds")
    pipeline, main, _ = _pipeline(cfg, store, creds=creds)

    pipeline.process("msg-1")

    assert len(creds.drafts) == 1 and len(main.drafts) == 1
    assert creds.sent == [] and main.sent == []
    row = store.get(CSP)
    assert row is not None and row.credentials_message_id is None and row.reply_message_id is None


def test_a_dry_run_sends_nothing_writes_nothing_and_shows_both_senders(
    two_cfg: Config,
    store: StateStore,  # noqa: F811
) -> None:
    creds = Mailbox(CREDS_FROM, "creds")
    pipeline, main, provisioner = _pipeline(two_cfg, store, creds=creds)

    outcome = pipeline.process("msg-1", dry_run=True)

    assert outcome.result is Result.DRY_RUN
    assert creds.drafts == creds.sent == main.drafts == main.sent == []
    assert store.get(CSP) is None and provisioner.provision_calls == 0
    assert outcome.plan is not None
    rendered = outcome.plan.render()
    assert f"Draft 1  from: {CREDS_FROM}" in rendered
    assert f"Draft 2  from: {SELF}" in rendered


def test_one_mailbox_mode_still_sends_both_from_eps_support(
    valid_env: dict[str, str],
    tmp_path: Path,
    store: StateStore,  # noqa: F811
) -> None:
    """The rollback switch: CREDENTIALS_SENDER = GMAIL_ACCOUNT."""
    cfg = Config.load(
        env={**valid_env, "ALLOW_EMAIL_SEND": "1", "STATE_DB_PATH": str(tmp_path / "s.db")}
    )
    pipeline, main, _ = _pipeline(cfg, store, creds=None)

    assert pipeline.process("msg-1").result is Result.COMPLETED
    assert sorted(main.sent) == ["main-1", "main-2"]
    assert {_parsed(main, 0)["From"], _parsed(main, 1)["From"]} == {SELF}


# -- recipient overrides are untouched by the sender change ---------------------------------------


def test_the_testing_override_redirects_only_the_recipient(
    valid_env: dict[str, str],
    tmp_path: Path,
    store: StateStore,  # noqa: F811
) -> None:
    cfg = Config.load(
        env=_env(
            valid_env, tmp_path, ALLOW_EMAIL_SEND="1", CREDENTIAL_RECIPIENT_OVERRIDE="t@eko.co.in"
        )
    )
    creds = Mailbox(CREDS_FROM, "creds")
    pipeline, main, _ = _pipeline(cfg, store, creds=creds)

    pipeline.process("msg-1")

    assert _parsed(creds)["To"] == "t@eko.co.in" and _parsed(creds)["From"] == CREDS_FROM
    assert _parsed(main)["To"] == SENDER


def test_a_per_partner_address_override_still_applies(
    valid_env: dict[str, str],
    tmp_path: Path,
    store: StateStore,  # noqa: F811
) -> None:
    cfg = Config.load(
        env=_env(
            valid_env,
            tmp_path,
            ALLOW_EMAIL_SEND="1",
            CREDENTIAL_EMAIL_OVERRIDES=f"{CSP}=right.person@example.com",
        )
    )
    creds = Mailbox(CREDS_FROM, "creds")
    pipeline, _main, provisioner = _pipeline(cfg, store, creds=creds)

    pipeline.process("msg-1")

    assert _parsed(creds)["To"] == "right.person@example.com"
    assert provisioner.provisioned_email == "right.person@example.com"


# -- fail safe: a broken credential mailbox is refused before any 3scale work ----------------------


@pytest.mark.parametrize(
    ("creds", "error"),
    [
        (None, "no Gmail OAuth token at .secrets/gmail_token_do_not_reply.json"),
        (Mailbox(SELF, "creds"), None),  # a token minted signed in as the wrong account
        (Mailbox("someone@eko.co.in", "creds"), None),
    ],
    ids=["token-missing", "token-is-eps-support", "token-is-someone-else"],
)
def test_a_broken_credential_mailbox_blocks_before_anything_irreversible(
    two_cfg: Config,
    store: StateStore,  # noqa: F811
    creds: Mailbox | None,
    error: str | None,
) -> None:
    pipeline, main, provisioner = _pipeline(two_cfg, store, creds=creds, creds_error=error)

    outcome = pipeline.process("msg-1")

    assert outcome.result is Result.BLOCKED
    if error:
        assert error in (outcome.detail or "")
    assert provisioner.provision_calls == 0 and provisioner.accept_calls == 0
    assert main.drafts == [] and main.sent == []
    assert creds is None or (creds.drafts == [] and creds.sent == [])
    row = store.get(CSP)
    assert row is not None and row.stage is Stage.BLOCKED
    assert row.attempts == 0  # the first refusal is a work-queue entry, not a spent attempt


def test_fixing_the_token_lets_the_blocked_request_complete(
    two_cfg: Config,
    store: StateStore,  # noqa: F811
) -> None:
    pipeline, _main, _ = _pipeline(two_cfg, store, creds=None, creds_error="token revoked")
    assert pipeline.process("msg-1").result is Result.BLOCKED

    creds = Mailbox(CREDS_FROM, "creds")
    pipeline, main, _ = _pipeline(two_cfg, store, creds=creds)
    outcome = pipeline.process("msg-1")

    assert outcome.result is Result.COMPLETED, outcome.detail
    assert creds.sent == ["creds-1"] and main.sent == ["main-1"]


# -- no double send ---------------------------------------------------------------------------


class _ReplySendFailsOnce(Mailbox):
    def __init__(self) -> None:
        super().__init__(SELF, "main")
        self.failed = False

    def send_draft(self, draft_id: str) -> str:
        if not self.failed:
            self.failed = True
            raise TransientError("Gmail returned 503; worth retrying")
        return super().send_draft(draft_id)


def test_a_failed_reply_all_never_resends_the_credential_mail(
    two_cfg: Config,
    store: StateStore,  # noqa: F811
) -> None:
    creds = Mailbox(CREDS_FROM, "creds")
    main = _ReplySendFailsOnce()
    prov = FakeProvisioner(existing=True)
    pipeline, _, _ = _pipeline(two_cfg, store, creds=creds, main=main, provisioner=prov)

    first = pipeline.process("msg-1")
    assert first.result is Result.FAILED
    row = store.get(CSP)
    assert row is not None and row.credentials_message_id == "sent-creds-1"
    assert row.reply_message_id is None

    second = pipeline.process("msg-1")

    assert second.result is Result.COMPLETED, second.detail
    assert creds.sent == ["creds-1"]  # the credential mail: exactly once
    assert main.sent == ["main-1"]  # the reply-all: sent on the resume, from eps.support
    assert len(creds.drafts) == 1 and len(main.drafts) == 1  # nothing rebuilt


def test_a_resume_past_a_sent_credential_mail_needs_no_credential_mailbox(
    two_cfg: Config,
    store: StateStore,  # noqa: F811
) -> None:
    """Nothing is left to build or send there, so a broken token must not block the reply-all."""
    prov = FakeProvisioner(existing=True)
    pipeline, main, _ = _pipeline(two_cfg, store, creds=None, creds_error="x", provisioner=prov)
    _walk_past_the_credential_mail(pipeline, store, sent=True)

    outcome = pipeline.process("msg-1")

    assert outcome.result is Result.COMPLETED, outcome.detail
    assert main.sent == ["main-1"]


def test_an_unsent_draft_from_before_the_change_is_never_retired_or_sent(
    two_cfg: Config,
    store: StateStore,  # noqa: F811
    message: Any,
) -> None:
    """The trap two mailboxes create: asking do.not.reply about an eps.support draft answers 404,
    and 404 reads as "already sent". The partner would silently never get their credentials."""
    _row_at_creds_sent(store, message, credentials_draft_id="draft-1", credentials_message_id=None)
    creds = Mailbox(CREDS_FROM, "creds")
    pipeline, main, _ = _pipeline(two_cfg, store, creds=creds)
    main.live_drafts["draft-1"] = {"id": "draft-1", "message": {"labelIds": ["DRAFT"]}}
    builder = DraftBuilder(creds, CREDS_FROM, two_cfg)  # type: ignore[arg-type]

    with pytest.raises(ConfigError, match="draft-1"):
        pipeline._deliver(CSP, kind="credentials", builder=builder)

    assert creds.draft_lookups == []  # never asked the wrong mailbox
    assert creds.sent == [] and main.sent == []
    row = store.get(CSP)
    assert row is not None
    assert row.credentials_message_id is None and row.credentials_draft_gone_at is None


def test_a_recorded_draft_in_the_credential_mailbox_is_sent_once_from_there(
    two_cfg: Config,
    store: StateStore,  # noqa: F811
    message: Any,
) -> None:
    _row_at_creds_sent(store, message, credentials_draft_id="creds-1", credentials_message_id=None)
    store.record(CSP, credentials_mailbox=CREDS_FROM)
    creds = Mailbox(CREDS_FROM, "creds")
    creds.live_drafts["creds-1"] = {"id": "creds-1", "message": {"labelIds": ["DRAFT"]}}
    pipeline, main, _ = _pipeline(two_cfg, store, creds=creds)
    builder = DraftBuilder(creds, CREDS_FROM, two_cfg)  # type: ignore[arg-type]

    pipeline._deliver(CSP, kind="credentials", builder=builder)
    pipeline._deliver(CSP, kind="credentials", builder=builder)

    assert creds.sent == ["creds-1"] and main.sent == []
    assert creds.draft_lookups == ["creds-1"]  # asked the mailbox that holds it


def test_a_credential_draft_sent_by_hand_in_do_not_reply_is_not_sent_again(
    two_cfg: Config,
    store: StateStore,  # noqa: F811
    message: Any,
) -> None:
    _row_at_creds_sent(store, message, credentials_draft_id="creds-1", credentials_message_id=None)
    store.record(CSP, credentials_mailbox=CREDS_FROM)
    creds = Mailbox(CREDS_FROM, "creds")  # the draft is gone: somebody pressed Send
    pipeline, _main, _ = _pipeline(two_cfg, store, creds=creds)
    builder = DraftBuilder(creds, CREDS_FROM, two_cfg)  # type: ignore[arg-type]

    pipeline._deliver(CSP, kind="credentials", builder=builder)

    assert creds.sent == []
    row = store.get(CSP)
    assert row is not None and row.credentials_draft_gone_at is not None


# -- the pieces --------------------------------------------------------------------------------


def test_require_credentials_mailbox_matches_case_insensitively() -> None:
    require_credentials_mailbox("Do.Not.Reply@eko.co.in", CREDS_FROM)
    with pytest.raises(ConfigError, match="CREDENTIALS_SENDER"):
        require_credentials_mailbox(SELF, CREDS_FROM)


def test_a_builder_on_the_wrong_mailbox_never_creates_the_credential_draft(
    two_cfg: Config,
) -> None:
    wrong = Mailbox(SELF, "main")
    builder = DraftBuilder(wrong, SELF, two_cfg)  # type: ignore[arg-type]

    with pytest.raises(ConfigError):
        builder.create_credentials_draft("partner@example.com", "s", "t", "<p>h</p>")

    assert wrong.drafts == []


def test_the_mailbox_check_precedes_the_credential_draft_creation() -> None:
    """The same shape the send gate is held to: a comment claiming "checked" is worth nothing."""
    tree = ast.parse((SRC / "gmail" / "drafts.py").read_text(encoding="utf-8"))
    method = next(
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.FunctionDef) and node.name == "create_credentials_draft"
    )
    checks = [
        n.lineno
        for n in ast.walk(method)
        if isinstance(n, ast.Call)
        and isinstance(n.func, ast.Name)
        and n.func.id == "require_credentials_mailbox"
    ]
    creates = [
        n.lineno
        for n in ast.walk(method)
        if isinstance(n, ast.Call)
        and isinstance(n.func, ast.Attribute)
        and n.func.attr == "create_draft"
    ]
    assert checks and creates and min(checks) < min(creates)


def test_a_v4_store_gains_the_mailbox_column_and_nothing_is_backfilled(
    tmp_path: Path, message: Any
) -> None:
    path = tmp_path / "old.sqlite3"
    old = StateStore(path)
    old.begin(CSP, message)
    with sqlite3.connect(path) as conn:
        conn.execute("ALTER TABLE requests DROP COLUMN credentials_mailbox")
        conn.execute("PRAGMA user_version=4")

    reopened = StateStore(path)
    row = reopened.get(CSP)

    assert row is not None and row.credentials_mailbox is None
    with sqlite3.connect(path) as conn:
        assert int(conn.execute("PRAGMA user_version").fetchone()[0]) == SCHEMA_VERSION == 5
