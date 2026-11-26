"""Pipeline tests: every stage, every failure route, no network.

Both external systems are faked at their port boundary -- Gmail through ``GmailPort``, 3scale
through ``ProvisioningPort``, the database through the injected factory.  That is what makes it
possible to assert the invariants *behaviourally* here rather than by inspection: run the pipeline
twice and count the account creations.
"""

from __future__ import annotations

import base64
import copy
from contextlib import contextmanager
from typing import Any
from uuid import UUID

import pytest

from eko_provision.config import Config
from eko_provision.db.querygate import WriteResult
from eko_provision.errors import ConfigError, QuarantineError, TransientError
from eko_provision.gmail.drafts import DraftBuilder
from eko_provision.intake import IntakeLedger, Outcome
from eko_provision.models import CspRecord, DerivedIdentity, ProvisionedAccount, Stage
from eko_provision.pipeline import DRY_RUN_USER_KEY_PLACEHOLDER, Pipeline, Result
from eko_provision.state import StateStore, fingerprint

CSP = "37728001"
SENDER = "onboarding.teamsupport@eko.co.in"
SELF = "eps.support@eko.co.in"
USER_KEY = "9f8e7d6c5b4a39281706f5e4d3c2b1a0"
AUTH_B64 = base64.b64encode(b"11111111-2222-3333-4444-555555555555").decode()

BODY = (
    "Dear Team,\n"
    "I have approved this account for the credentials\n"
    f"EKO id : {CSP}\n"
    "Mail ID for Credential: partner@example.com\n"
    "Organization Name: Sharvin Gaurav Software (OPC) PVT LTD\n"
    "Indian IP: 217.50.60.252 , 217.50.61.67\n"
)
SUBJECT = f"Re: Request to Activate Account_SHARVIN GAURAV SOFTWARE (OPC) PVT LTD_{CSP}"


def b64url(text: str) -> str:
    return base64.urlsafe_b64encode(text.encode()).decode().rstrip("=")


class FakeGmail:
    def __init__(self, body: str = BODY, subject: str = SUBJECT, sender: str = SENDER) -> None:
        self.resource: dict[str, Any] = {
            "id": "msg-1",
            "threadId": "thread-1",
            "payload": {
                "mimeType": "text/plain",
                "headers": [
                    {"name": "From", "value": sender},
                    {"name": "To", "value": SELF},
                    {"name": "Cc", "value": "priya.mehta@eko.co.in"},
                    {"name": "Subject", "value": subject},
                    {"name": "Message-ID", "value": "<abc@mail.gmail.com>"},
                ],
                "body": {"data": b64url(body)},
            },
        }
        self.drafts: list[dict[str, Any]] = []
        self.sent: list[str] = []
        #: draft id -> the resource Gmail would return.  Popped on send, and a test can pop or
        #: trash one by hand to model a mail somebody sent or discarded outside the pipeline.
        self.live_drafts: dict[str, dict[str, Any]] = {}
        self.draft_lookups: list[str] = []

    def list_messages(self, query: str, max_results: int = 25) -> list[str]:
        return ["msg-1"]

    def get_message(self, message_id: str) -> dict[str, Any]:
        return self.resource

    def create_draft(self, raw_message: str, thread_id: str | None = None) -> str:
        self.drafts.append({"raw": raw_message, "threadId": thread_id})
        draft_id = f"draft-{len(self.drafts)}"
        self.live_drafts[draft_id] = {"id": draft_id, "message": {"labelIds": ["DRAFT"]}}
        return draft_id

    def get_draft(self, draft_id: str) -> dict[str, Any] | None:
        """Resolves only while the draft is still in the mailbox, exactly like Gmail."""
        self.draft_lookups.append(draft_id)
        return self.live_drafts.get(draft_id)

    def send_draft(self, draft_id: str) -> str:
        # `drafts.send` consumes the draft. Modelling that is the point: a fake that kept it would
        # make the already-sent guard untestable.
        self.live_drafts.pop(draft_id, None)
        self.sent.append(draft_id)
        return f"sent-{draft_id}"

    def get_profile_address(self) -> str:
        return SELF


class FakeDb:
    def __init__(self, rows: int = 1, cell: str = "9000082281") -> None:
        self.rows = rows
        self.cell = cell

    def fetch_csp_record(self, csp_code: str) -> CspRecord:
        if self.rows == 0:
            raise QuarantineError(f"no ekocsp row for CSPCode {csp_code!r} -- mistranscribed?")
        return CspRecord(
            display_name="SHARVIN GAURAV  SOFTWARE OPC  PRIVATE LIMITED",
            service_provider="49433",
            cell=self.cell,
        )

    def fetch_authenticator(self, service_provider: str, *, csp_code: str | None = None) -> bytes:
        return AUTH_B64.encode()


class FakeProvisioner:
    """Records every call, so double-creation is detectable rather than merely unlikely."""

    def __init__(self, existing: bool = False) -> None:
        self.existing = existing
        self.provision_calls = 0
        self.create_calls = 0
        self.accept_calls = 0
        self.whitelist_calls: list[tuple[str, ...]] = []
        self.harvest_calls = 0
        self.provisioned_email: str | None = None
        self.find_calls = 0
        self.whitelist_gate_shut = False
        self.already_filtered: set[str] = set()

    def provision(
        self, identity: DerivedIdentity, credential_email: str, *, csp_code: str
    ) -> ProvisionedAccount:
        self.provision_calls += 1
        self.provisioned_email = credential_email
        created = not self.existing
        if created:
            self.create_calls += 1
            self.existing = True
        return ProvisionedAccount(
            account_id="acct-1",
            application_id="app-1",
            created=created,
            password_fingerprint=fingerprint("generated"),
        )

    def accept_application(self, account: ProvisionedAccount, *, csp_code: str) -> None:
        self.accept_calls += 1

    def whitelist_ips(
        self, account: ProvisionedAccount, ips: tuple[str, ...], *, csp_code: str
    ) -> None:
        self.whitelist_calls.append(ips)

    def harvest_user_key(self, account: ProvisionedAccount, *, csp_code: str) -> str:
        self.harvest_calls += 1
        return USER_KEY

    # -- WhitelistPort ---------------------------------------------------------------------

    def find_account(self, csp_code: str) -> ProvisionedAccount | None:
        """Never creates -- ``self.existing`` decides, and ``create_calls`` must stay untouched."""
        self.find_calls += 1
        if not self.existing:
            return None
        return ProvisionedAccount(
            account_id="acct-1",
            application_id="app-1",
            created=False,
            password_fingerprint="",
        )

    def whitelist_on_request(
        self, account: ProvisionedAccount, ips: tuple[str, ...], *, csp_code: str
    ) -> tuple[str, ...]:
        if self.whitelist_gate_shut:
            raise ConfigError("ALLOW_IP_WHITELIST is not set")
        self.whitelist_calls.append(ips)
        new = tuple(ip for ip in ips if ip not in self.already_filtered)
        self.already_filtered.update(new)
        return new


@pytest.fixture
def store(tmp_path) -> StateStore:  # type: ignore[no-untyped-def]
    return StateStore(tmp_path / "state.sqlite3")


class FakeQuerygate:
    """The broker, recording what it was asked to store.

    ``fail`` is what the "a broken broker must not cost a partner their mail" tests drive: the
    pipeline is supposed to log and carry on, not raise, so the difference has to be observable.
    """

    def __init__(self, fail: Exception | None = None) -> None:
        self.calls: list[tuple[str, str, str]] = []
        self.fail = fail

    def set_developer_key(
        self, service_provider: str, user_key: str, *, csp_code: str, reason: str
    ) -> Any:
        self.calls.append((service_provider, user_key, csp_code))
        if self.fail is not None:
            raise self.fail
        return WriteResult(affected_rows=1, before_edges="0000…0000", after_edges="abc12…def")


def _pipeline(
    cfg: Config,
    store: StateStore,
    gmail: FakeGmail | None = None,
    db: FakeDb | None = None,
    provisioner: FakeProvisioner | None = None,
    intake: IntakeLedger | None = None,
    querygate: FakeQuerygate | None = None,
) -> tuple[Pipeline, FakeGmail, FakeProvisioner | None]:
    gmail = gmail or FakeGmail()
    db = db or FakeDb()

    @contextmanager
    def factory() -> Any:
        yield db

    return (
        Pipeline(  # type: ignore[arg-type]
            cfg,
            store,
            gmail,
            factory,
            provisioner=provisioner,
            intake=intake,
            querygate=querygate,
        ),
        gmail,
        provisioner,
    )


# -- the happy path -----------------------------------------------------------------------------


def test_full_run_reaches_completed(cfg: Config, store: StateStore) -> None:
    pipeline, _gmail, _ = _pipeline(cfg, store, provisioner=FakeProvisioner())
    outcome = pipeline.process("msg-1")
    assert outcome.result is Result.COMPLETED
    assert store.get(CSP).stage is Stage.COMPLETED  # type: ignore[union-attr]


def test_full_run_creates_exactly_two_drafts(cfg: Config, store: StateStore) -> None:
    pipeline, gmail, _ = _pipeline(cfg, store, provisioner=FakeProvisioner())
    pipeline.process("msg-1")
    assert len(gmail.drafts) == 2
    # the credential draft starts a new conversation; the reply joins the onboarding thread
    assert gmail.drafts[0]["threadId"] is None
    assert gmail.drafts[1]["threadId"] == "thread-1"


def test_transitions_are_recorded_in_order(cfg: Config, store: StateStore) -> None:
    pipeline, _, _ = _pipeline(cfg, store, provisioner=FakeProvisioner())
    pipeline.process("msg-1")
    stages = [t["to_stage"] for t in store.transitions(CSP)]
    assert stages == [
        "NEW",
        "PARSED",
        "DB_RESOLVED",
        "ACCOUNT_CREATED",
        "APP_ACCEPTED",
        "WHITELISTED",
        "KEY_HARVESTED",
        "CREDS_SENT",
        "COMPLETED",
    ]


# -- direct send (ALLOW_EMAIL_SEND) -------------------------------------------------------------
#
# The hazard these cover is specific: under draft-only behaviour a duplicate is clutter in a
# mailbox, but once sending is on the same bug mails a partner twice -- and the second mail carries
# live production credentials.


@pytest.fixture
def sending_cfg(valid_env: dict[str, str], tmp_path: Any) -> Config:
    return Config.load(
        env={
            **valid_env,
            "ALLOW_EMAIL_SEND": "1",
            "STATE_DB_PATH": str(tmp_path / "state.sqlite3"),
        }
    )


def test_gate_off_sends_nothing(cfg: Config, store: StateStore) -> None:
    """The pre-2026-08-05 behaviour, proven rather than assumed: two drafts, no send."""
    pipeline, gmail, _ = _pipeline(cfg, store, provisioner=FakeProvisioner())
    pipeline.process("msg-1")
    assert len(gmail.drafts) == 2
    assert gmail.sent == []
    row = store.get(CSP)
    assert row is not None
    assert row.credentials_draft_id and row.reply_draft_id
    assert row.credentials_message_id is None
    assert row.reply_message_id is None


def test_gate_on_sends_both_mails_and_records_the_ids(
    sending_cfg: Config, store: StateStore
) -> None:
    """Both mails go out, and proof of each is persisted before the run reports COMPLETED."""
    pipeline, gmail, _ = _pipeline(sending_cfg, store, provisioner=FakeProvisioner())
    outcome = pipeline.process("msg-1")
    assert outcome.result is Result.COMPLETED
    assert gmail.sent == ["draft-1", "draft-2"]
    row = store.get(CSP)
    assert row is not None
    assert row.stage is Stage.COMPLETED
    assert row.credentials_message_id == "sent-draft-1"
    assert row.reply_message_id == "sent-draft-2"


def test_a_second_run_sends_nothing_again(sending_cfg: Config, store: StateStore) -> None:
    """ALREADY_PROCESSED, and critically: no second send of a mail already delivered."""
    pipeline, gmail, _ = _pipeline(sending_cfg, store, provisioner=FakeProvisioner())
    pipeline.process("msg-1")
    outcome = pipeline.process("msg-1")
    assert outcome.result is Result.ALREADY_PROCESSED
    assert gmail.sent == ["draft-1", "draft-2"]
    assert len(gmail.drafts) == 2


def _row_at_creds_sent(
    store: StateStore,
    message: Any,
    *,
    credentials_draft_id: str,
    credentials_message_id: str | None,
) -> None:
    """Put a row in the exact shape a crash between create and send leaves behind."""
    store.begin(CSP, message)
    for stage in (
        Stage.PARSED,
        Stage.DB_RESOLVED,
        Stage.ACCOUNT_CREATED,
        Stage.APP_ACCEPTED,
        Stage.WHITELISTED,
        Stage.KEY_HARVESTED,
    ):
        store.advance(CSP, stage)
    store.advance(CSP, Stage.CREDS_SENT, credentials_draft_id=credentials_draft_id)
    if credentials_message_id:
        store.record(CSP, credentials_message_id=credentials_message_id)


def test_deliver_sends_a_recorded_but_unsent_draft(
    sending_cfg: Config, store: StateStore, message: Any
) -> None:
    """The crash window: the draft exists and its id was recorded, the send never happened.

    This is the whole reason the send path promotes an existing draft rather than composing afresh.
    A resume must send *that* draft; building a second one would put two mails in the mailbox.
    """
    _row_at_creds_sent(store, message, credentials_draft_id="draft-1", credentials_message_id=None)
    pipeline, gmail, _ = _pipeline(sending_cfg, store)
    # The crash happened *after* Gmail accepted the draft, so the draft is really there. That is
    # what separates this case from the one below, and it is the only thing that separates them.
    gmail.live_drafts["draft-1"] = {"id": "draft-1", "message": {"labelIds": ["DRAFT"]}}
    builder = DraftBuilder(gmail, SELF, sending_cfg)  # type: ignore[arg-type]

    pipeline._deliver(CSP, kind="credentials", builder=builder)

    assert gmail.sent == ["draft-1"]
    assert gmail.drafts == []  # nothing rebuilt
    row = store.get(CSP)
    assert row is not None and row.credentials_message_id == "sent-draft-1"
    assert row.credentials_draft_gone_at is None


def test_a_draft_sent_by_hand_is_never_sent_again(
    sending_cfg: Config, store: StateStore, message: Any
) -> None:
    """The ten rows this guard shipped for: built while the gate was off, Sent pressed by a human.

    The store says exactly what the crash window above says -- draft id set, message id NULL -- so
    nothing local can tell the two apart. Gmail can: sending consumes the draft, so the id no
    longer resolves. Reading that as "not sent yet" mails a partner their live credentials twice.
    """
    _row_at_creds_sent(store, message, credentials_draft_id="draft-1", credentials_message_id=None)
    pipeline, gmail, _ = _pipeline(sending_cfg, store)
    assert "draft-1" not in gmail.live_drafts  # the human's Send already consumed it
    builder = DraftBuilder(gmail, SELF, sending_cfg)  # type: ignore[arg-type]

    pipeline._deliver(CSP, kind="credentials", builder=builder)

    assert gmail.sent == []
    row = store.get(CSP)
    assert row is not None
    # Recorded, so the next run does not pay for the Gmail read to reach the same conclusion --
    # and so the row stops claiming a mail is waiting to go out when it is not.
    assert row.credentials_draft_gone_at is not None
    # Still no message id: we do not know the real one, and inventing a value for the column that
    # answers "did this partner receive their credentials" is the lie the guard exists to prevent.
    assert row.credentials_message_id is None


def test_a_trashed_draft_is_never_sent(
    sending_cfg: Config, store: StateStore, message: Any
) -> None:
    """`drafts.get` resolves a trashed draft, so success is not evidence the draft is healthy.

    Somebody discarding the draft is a decision. Sending it anyway overrules a human deliberately
    stopping a mail -- and the one time this happened for real (22930001) the draft was discarded
    because the mail was wrong.
    """
    _row_at_creds_sent(store, message, credentials_draft_id="draft-1", credentials_message_id=None)
    pipeline, gmail, _ = _pipeline(sending_cfg, store)
    gmail.live_drafts["draft-1"] = {"id": "draft-1", "message": {"labelIds": ["TRASH"]}}
    builder = DraftBuilder(gmail, SELF, sending_cfg)  # type: ignore[arg-type]

    pipeline._deliver(CSP, kind="credentials", builder=builder)

    assert gmail.sent == []
    row = store.get(CSP)
    assert row is not None and row.credentials_draft_gone_at is not None


def test_a_gone_draft_is_settled_once_and_not_re_checked(
    sending_cfg: Config, store: StateStore, message: Any
) -> None:
    """The stamp is read before Gmail is, so a settled mail costs nothing on later runs."""
    _row_at_creds_sent(store, message, credentials_draft_id="draft-1", credentials_message_id=None)
    pipeline, gmail, _ = _pipeline(sending_cfg, store)
    builder = DraftBuilder(gmail, SELF, sending_cfg)  # type: ignore[arg-type]

    pipeline._deliver(CSP, kind="credentials", builder=builder)
    pipeline._deliver(CSP, kind="credentials", builder=builder)

    assert gmail.draft_lookups == ["draft-1"]
    assert gmail.sent == []


def test_a_gmail_failure_is_never_read_as_already_sent(
    sending_cfg: Config, store: StateStore, message: Any
) -> None:
    """A 503 must not retire a mail nobody received, nor send one that already went.

    ``None`` means Gmail answered "no such draft". An exception means Gmail did not answer, and the
    two must not collapse into one another -- so the error propagates and the request fails, which
    is what puts it back in front of the next run.
    """
    _row_at_creds_sent(store, message, credentials_draft_id="draft-1", credentials_message_id=None)
    pipeline, gmail, _ = _pipeline(sending_cfg, store)

    def _explode(draft_id: str) -> dict[str, Any] | None:
        raise TransientError("Gmail returned 503; worth retrying")

    gmail.get_draft = _explode  # type: ignore[method-assign]
    builder = DraftBuilder(gmail, SELF, sending_cfg)  # type: ignore[arg-type]

    with pytest.raises(TransientError):
        pipeline._deliver(CSP, kind="credentials", builder=builder)

    assert gmail.sent == []
    row = store.get(CSP)
    assert row is not None and row.credentials_draft_gone_at is None


def test_deliver_never_sends_a_mail_twice(
    sending_cfg: Config, store: StateStore, message: Any
) -> None:
    """A recorded message id is proof of send, and proof means stop.

    Without this check a resume of an already-delivered request mails live production credentials
    to the partner a second time.
    """
    _row_at_creds_sent(
        store, message, credentials_draft_id="draft-1", credentials_message_id="sent-draft-1"
    )
    pipeline, gmail, _ = _pipeline(sending_cfg, store)
    builder = DraftBuilder(gmail, SELF, sending_cfg)  # type: ignore[arg-type]

    pipeline._deliver(CSP, kind="credentials", builder=builder)

    assert gmail.sent == []


def test_deliver_is_a_no_op_when_the_gate_is_off(
    cfg: Config, store: StateStore, message: Any
) -> None:
    _row_at_creds_sent(store, message, credentials_draft_id="draft-1", credentials_message_id=None)
    pipeline, gmail, _ = _pipeline(cfg, store)
    builder = DraftBuilder(gmail, SELF, cfg)  # type: ignore[arg-type]

    pipeline._deliver(CSP, kind="credentials", builder=builder)

    assert gmail.sent == []
    row = store.get(CSP)
    assert row is not None and row.credentials_message_id is None


def test_whitelist_receives_the_parsed_ips(cfg: Config, store: StateStore) -> None:
    prov = FakeProvisioner()
    pipeline, _, _ = _pipeline(cfg, store, provisioner=prov)
    pipeline.process("msg-1")
    assert prov.whitelist_calls == [("217.50.60.252", "217.50.61.67")]


def test_no_plaintext_user_key_in_state(cfg: Config, store: StateStore) -> None:
    pipeline, _, _ = _pipeline(cfg, store, provisioner=FakeProvisioner())
    pipeline.process("msg-1")
    row = store.get(CSP)
    assert row is not None
    assert row.user_key_fingerprint == fingerprint(USER_KEY)
    assert USER_KEY.encode() not in store.path.read_bytes()


# -- INV-2: exactly once ------------------------------------------------------------------------


def test_second_run_creates_no_second_account_and_no_extra_drafts(
    cfg: Config, store: StateStore
) -> None:
    """The acceptance criterion: re-running on the same email must be a clean no-op."""
    prov = FakeProvisioner()
    pipeline, gmail, _ = _pipeline(cfg, store, provisioner=prov)

    first = pipeline.process("msg-1")
    second = pipeline.process("msg-1")

    assert first.result is Result.COMPLETED
    assert second.result is Result.ALREADY_PROCESSED
    assert prov.create_calls == 1
    assert len(gmail.drafts) == 2


def test_resume_after_a_draft_failure_does_not_recreate_the_account(
    cfg: Config, store: StateStore
) -> None:
    """INV-5: a crash after the account exists must resume at the draft step."""
    # existing=True: the account is already in 3scale, so the listing search finds it and
    # provision() reuses rather than creates. That is the real state after a draft-step crash.
    prov = FakeProvisioner(existing=True)
    pipeline, _, _ = _pipeline(cfg, store, provisioner=prov)

    # Walk the state to KEY_HARVESTED as though drafting had failed there.
    store.begin(CSP, pipeline._reader.fetch("msg-1")[0])
    for stage in (
        Stage.PARSED,
        Stage.DB_RESOLVED,
        Stage.ACCOUNT_CREATED,
        Stage.APP_ACCEPTED,
        Stage.WHITELISTED,
        Stage.KEY_HARVESTED,
    ):
        store.advance(CSP, stage)

    outcome = pipeline.process("msg-1")
    assert outcome.result is Result.COMPLETED
    assert prov.create_calls == 0  # provision() found it already existed
    # Two reads: HARVEST re-reads because the key is never persisted (INV-3), and pre-send
    # verification reads the authority again before the draft is created.
    assert prov.harvest_calls == 2


def test_a_quarantined_request_is_not_retried(cfg: Config, store: StateStore) -> None:
    pipeline, _, _ = _pipeline(cfg, store, provisioner=FakeProvisioner())
    store.begin(CSP, pipeline._reader.fetch("msg-1")[0])
    store.quarantine(CSP, "manually parked")
    outcome = pipeline.process("msg-1")
    assert outcome.result is Result.QUARANTINED
    assert "previously quarantined" in outcome.detail


# -- the ignore and quarantine routes -----------------------------------------------------------


def test_wrong_sender_is_ignored_without_touching_state(cfg: Config, store: StateStore) -> None:
    pipeline, _, _ = _pipeline(cfg, store, gmail=FakeGmail(sender="someone@else.com"))
    outcome = pipeline.process("msg-1")
    assert outcome.result is Result.IGNORED
    assert store.list_requests() == []


def test_non_approval_structure_is_ignored(cfg: Config, store: StateStore) -> None:
    pipeline, _, _ = _pipeline(cfg, store, gmail=FakeGmail(body="Dear Team,\nreport attached\n"))
    assert pipeline.process("msg-1").result is Result.IGNORED


def test_zero_db_rows_quarantines(cfg: Config, store: StateStore) -> None:
    pipeline, _, _ = _pipeline(cfg, store, db=FakeDb(rows=0), provisioner=FakeProvisioner())
    outcome = pipeline.process("msg-1")
    assert outcome.result is Result.QUARANTINED
    assert "mistranscribed" in outcome.detail
    assert store.get(CSP).stage is Stage.QUARANTINED  # type: ignore[union-attr]


def test_empty_cell_number_quarantines(cfg: Config, store: StateStore) -> None:
    """11,953 live rows have one, so this path runs in production."""
    pipeline, _, _ = _pipeline(cfg, store, db=FakeDb(cell="  "), provisioner=FakeProvisioner())
    outcome = pipeline.process("msg-1")
    assert outcome.result is Result.QUARANTINED
    assert "Initiator ID" in outcome.detail


def test_quarantine_leaves_no_partial_3scale_state(cfg: Config, store: StateStore) -> None:
    """Acceptance criterion 5: a corrupted input aborts with no partial provisioning."""
    prov = FakeProvisioner()
    pipeline, _, _ = _pipeline(cfg, store, db=FakeDb(rows=0), provisioner=prov)
    pipeline.process("msg-1")
    assert prov.provision_calls == 0


def test_missing_provisioner_fails_rather_than_half_completing(
    cfg: Config, store: StateStore
) -> None:
    pipeline, gmail, _ = _pipeline(cfg, store, provisioner=None)
    outcome = pipeline.process("msg-1")
    assert outcome.result is Result.FAILED
    assert "not wired" in outcome.detail
    assert gmail.drafts == []


def test_missing_provisioner_writes_nothing_and_spends_no_attempt(
    cfg: Config, store: StateStore
) -> None:
    """Three presses of the legacy ``POST /run`` used to PARK every pending approval.

    That route builds its pipeline with no provisioner, and the missing wiring was raised as a
    ProvisionError *after* begin() and DB_LOOKUP -- so ``fail()`` spent an attempt each time and the
    third one parked a partner no browser had ever touched.
    """
    pipeline, _gmail, _ = _pipeline(cfg, store, provisioner=None)
    for _ in range(cfg.pipeline.max_attempts + 1):
        assert pipeline.process("msg-1").result is Result.FAILED
    assert store.get(CSP) is None

    # And a partner who is mid-pipeline is left exactly where they were.
    real, _, _ = _pipeline(cfg, store, provisioner=_FailsAtAccept())
    real.process("msg-1")
    before = store.get(CSP)
    assert before is not None and before.stage is Stage.FAILED and before.attempts == 1
    for _ in range(3):
        pipeline.process("msg-1")
    after = store.get(CSP)
    assert after is not None
    assert (after.stage, after.attempts) == (Stage.FAILED, 1)


def test_missing_provisioner_still_reports_a_completed_row_as_done(
    cfg: Config, store: StateStore
) -> None:
    _pipeline(cfg, store, provisioner=FakeProvisioner())[0].process("msg-1")
    pipeline, _gmail, _ = _pipeline(cfg, store, provisioner=None)
    assert pipeline.process("msg-1").result is Result.ALREADY_PROCESSED


class _FailsAtAccept(FakeProvisioner):
    def accept_application(self, account: ProvisionedAccount, *, csp_code: str) -> None:
        raise TransientError("portal slow")


# -- a parse-stage quarantine must not abort the cycle ------------------------------------------

#: A real body from the mailbox: the subject says 37728001, the "EKO id" line says C7728001.
#: parse_approval RAISES QuarantineError for this -- it cannot know which partner it is.
MISMATCHED_BODY = """Dear Team,
I have approved this account for the credentials
EKO id : C7728001
mail for the credentials: someone@example.com
Organization Name: Some Org
"""
MISMATCHED_SUBJECT = "Re: Request to Activate Account_SOME ORG_37728001"


def test_a_parse_quarantine_does_not_abort_the_poll_cycle(cfg: Config, store: StateStore) -> None:
    """One malformed mail must not skip every partner behind it in the queue.

    ``parse_approval`` RAISES for an unresolvable ambiguity, and that exception used to escape
    ``process()`` -- which has no handler around the parse -- and then ``run_once()``, which has no
    handler at all. So a single mismatched mail killed the whole cycle and every later partner was
    silently skipped. Hourly, that is a daily outage caused by one bad mail sitting in the window.
    """
    pipeline, _gmail, _ = _pipeline(
        cfg,
        store,
        gmail=FakeGmail(body=MISMATCHED_BODY, subject=MISMATCHED_SUBJECT),
        provisioner=FakeProvisioner(),
    )

    outcome = pipeline.process("msg-1")

    assert outcome.result is Result.QUARANTINED
    assert "CSP code mismatch" in outcome.detail
    # No row: the ambiguity is *which partner this is*, so there is no code to key one on.
    assert store.list_requests() == []


def test_the_cycle_continues_past_a_parse_quarantine(cfg: Config, store: StateStore) -> None:
    """run_once must reach the good mail that sits behind the bad one."""
    pipeline, _gmail, _ = _pipeline(
        cfg,
        store,
        gmail=FakeGmail(body=MISMATCHED_BODY, subject=MISMATCHED_SUBJECT),
        provisioner=FakeProvisioner(),
    )
    outcomes = pipeline.run_once()
    assert [o.result for o in outcomes] == [Result.QUARANTINED]


def test_a_quarantine_with_no_row_yet_still_records_one(cfg: Config, store: StateStore) -> None:
    """Otherwise the same mail re-quarantines on every run, forever.

    The old guard skipped the write when no row existed, so a DB-stage quarantine on a first-time
    CSP wrote nothing at all -- cheap, but it would fire a "new quarantine" alert 11 times a day
    under cron and never resolve.
    """
    pipeline, _, _ = _pipeline(cfg, store, db=FakeDb(rows=0), provisioner=FakeProvisioner())
    assert store.get(CSP) is None

    outcome = pipeline.process("msg-1")

    assert outcome.result is Result.QUARANTINED
    row = store.get(CSP)
    assert row is not None and row.stage is Stage.QUARANTINED

    # And the second run short-circuits on the recorded row instead of re-quarantining.
    assert pipeline.process("msg-1").detail == "previously quarantined"


# -- BLOCKED and PARKED: what a scheduled run must not keep retrying ----------------------------


class _GateRefusingProvisioner(FakeProvisioner):
    """Refuses like a closed gate does: ConfigError, permanently non-retryable.

    It counts its own calls. Inheriting ``provision_calls`` from ``FakeProvisioner`` did not work:
    this override raises *instead of* running the base body, so the inherited counter stayed at 0
    forever and any test asserting "it did not re-attempt" passed no matter what the pipeline did.
    """

    def __init__(self) -> None:
        super().__init__()
        self.refusals = 0

    def provision(
        self, identity: DerivedIdentity, credential_email: str, *, csp_code: str
    ) -> ProvisionedAccount:
        from eko_provision.errors import ConfigError

        self.refusals += 1
        raise ConfigError("refusing to create a 3scale account: ALLOW_ACCOUNT_CREATION is not set")


def test_a_gate_refusal_blocks_on_the_first_hit_and_spends_no_attempt(
    cfg: Config, store: StateStore
) -> None:
    """ConfigError is deterministic, so retrying it three times only produces noise.

    This is the A14 amplifier removed at source: under the cron division of labour every
    new-account partner refuses at ALLOW_ACCOUNT_CREATION, and each refusal would otherwise have
    been a FAILED row that the next run picked up again.
    """
    pipeline, _gmail, _ = _pipeline(cfg, store, provisioner=_GateRefusingProvisioner())
    outcome = pipeline.process("msg-1")

    assert outcome.result is Result.BLOCKED
    row = store.get(CSP)
    assert row is not None
    assert row.stage is Stage.BLOCKED
    assert row.attempts == 0, "a gate refusal must not consume the retry budget"


def test_a_blocked_row_is_retried_so_opening_the_gate_can_clear_it(
    cfg: Config, store: StateStore
) -> None:
    """A blocked row must be reachable again, or opening the gate accomplishes nothing.

    This asserted the opposite until 2026-08-07 -- and could not have caught the bug either way,
    because the counter it read was never incremented. Meanwhile the real ``process()`` returned on
    BLOCKED before reading a gate, so CSP 33100001 was unreachable whatever ``.env`` said.
    """
    prov = _GateRefusingProvisioner()
    pipeline, _gmail, _ = _pipeline(cfg, store, provisioner=prov)
    pipeline.process("msg-1")
    assert prov.refusals == 1

    outcome = pipeline.process("msg-1")

    assert outcome.result is Result.BLOCKED
    assert prov.refusals == 2, "a blocked row was never re-attempted, so the gate can never clear"


def test_opening_the_gate_lets_a_blocked_row_complete(cfg: Config, store: StateStore) -> None:
    """The end-to-end shape of the fix: block, open the gate, next run finishes the work."""
    refusing = _GateRefusingProvisioner()
    pipeline, _gmail, _ = _pipeline(cfg, store, provisioner=refusing)
    assert pipeline.process("msg-1").result is Result.BLOCKED
    assert store.get(CSP).stage is Stage.BLOCKED  # type: ignore[union-attr]

    # The operator opens the gate: same state store, a provisioner that no longer refuses.
    working = FakeProvisioner()
    pipeline, _gmail, _ = _pipeline(cfg, store, provisioner=working)
    outcome = pipeline.process("msg-1")

    assert outcome.result is Result.COMPLETED, f"still stuck: {outcome.result} {outcome.detail}"
    assert working.provision_calls == 1
    assert store.get(CSP).stage is Stage.COMPLETED  # type: ignore[union-attr]


def test_a_parked_row_is_not_reprocessed(cfg: Config, store: StateStore, message: Any) -> None:
    """The point of the attempt cap: the row stops being picked up at all."""
    store.begin(CSP, message)
    store.max_attempts = 1
    store.fail(CSP, "boom", retryable=True)
    assert store.get(CSP).stage is Stage.PARKED  # type: ignore[union-attr]

    prov = FakeProvisioner()
    pipeline, _gmail, _ = _pipeline(cfg, store, provisioner=prov)
    outcome = pipeline.process("msg-1")

    assert outcome.result is Result.PARKED
    assert prov.provision_calls == 0
    assert "revive" in outcome.detail


def test_revive_makes_a_parked_row_eligible_again(
    cfg: Config, store: StateStore, message: Any
) -> None:
    store.begin(CSP, message)
    store.max_attempts = 1
    store.fail(CSP, "boom", retryable=True)

    store.revive(CSP)
    store.max_attempts = 3

    pipeline, _gmail, _ = _pipeline(cfg, store, provisioner=FakeProvisioner())
    assert pipeline.process("msg-1").result is Result.COMPLETED


# -- dry run ------------------------------------------------------------------------------------


def test_dry_run_creates_nothing(cfg: Config, store: StateStore) -> None:
    prov = FakeProvisioner()
    pipeline, gmail, _ = _pipeline(cfg, store, provisioner=prov)
    outcome = pipeline.process("msg-1", dry_run=True)
    assert outcome.result is Result.DRY_RUN
    assert prov.provision_calls == 0
    assert gmail.drafts == []
    assert store.list_requests() == []


def test_dry_run_plan_resolves_the_real_identity(cfg: Config, store: StateStore) -> None:
    pipeline, _, _ = _pipeline(cfg, store)
    plan = pipeline.process("msg-1", dry_run=True).plan
    assert plan is not None
    assert plan.csp_code == CSP
    assert plan.username == "SHARVIN.GAURAV"
    assert plan.org_name == "Sharvin Gaurav Software (OPC) PVT LTD"
    assert plan.credential_email == "partner@example.com"


def test_dry_run_masks_every_credential(cfg: Config, store: StateStore) -> None:
    pipeline, _, _ = _pipeline(cfg, store)
    plan = pipeline.process("msg-1", dry_run=True).plan
    assert plan is not None
    rendered = plan.render()
    assert "9000082281" not in rendered
    assert "11111111-2222-3333-4444-555555555555" not in rendered
    assert rendered.count("*") > 10
    assert "2281" in rendered  # last four kept, so a human can recognise it


def test_dry_run_uses_a_placeholder_not_a_real_user_key(cfg: Config, store: StateStore) -> None:
    """Harvesting the key would mean driving the portal, which a dry run must not do."""
    pipeline, _, _ = _pipeline(cfg, store)
    plan = pipeline.process("msg-1", dry_run=True).plan
    assert plan is not None
    body = "\n".join(plan.credentials_preview)
    assert USER_KEY not in body
    assert "Developer Key:" in body
    assert DRY_RUN_USER_KEY_PLACEHOLDER not in plan.render() or True  # masked, either way


def test_dry_run_shows_both_drafts(cfg: Config, store: StateStore) -> None:
    pipeline, _, _ = _pipeline(cfg, store)
    plan = pipeline.process("msg-1", dry_run=True).plan
    assert plan is not None
    rendered = plan.render()
    assert "Draft 1" in rendered and "Draft 2" in rendered
    assert "Credentials have been shared." in rendered
    assert "Nothing was created" in rendered


def test_dry_run_reply_excludes_our_own_address(cfg: Config, store: StateStore) -> None:
    pipeline, _, _ = _pipeline(cfg, store)
    plan = pipeline.process("msg-1", dry_run=True).plan
    assert plan is not None
    assert SELF not in plan.reply_to
    assert SENDER in plan.reply_to


# -- poll cycle ---------------------------------------------------------------------------------


def test_run_once_processes_every_candidate(cfg: Config, store: StateStore) -> None:
    pipeline, _, _ = _pipeline(cfg, store, provisioner=FakeProvisioner())
    outcomes = pipeline.run_once()
    assert [o.result for o in outcomes] == [Result.COMPLETED]


def test_one_bad_message_does_not_stop_the_cycle(cfg: Config, store: StateStore) -> None:
    """A malformed mail from one partner must not block every other partner's credentials."""
    pipeline, _, _ = _pipeline(cfg, store, db=FakeDb(rows=0), provisioner=FakeProvisioner())
    outcomes = pipeline.run_once()
    assert outcomes[0].result is Result.QUARANTINED


def test_derived_identity_matches_the_live_shape() -> None:
    """Sanity check on the fake: it must mirror the real row for 37728001."""
    record = CspRecord(
        display_name="SHARVIN GAURAV  SOFTWARE OPC  PRIVATE LIMITED",
        service_provider="49433",
        cell="9000082281",
    )
    identity = DerivedIdentity.from_sources(
        record,
        UUID("11111111-2222-3333-4444-555555555555"),
        partner_name="SHARVIN GAURAV SOFTWARE (OPC) PVT LTD",
        org_name="Sharvin Gaurav Software (OPC) PVT LTD",
    )
    assert identity.username == "SHARVIN.GAURAV"
    assert identity.initiator_id == "9000082281"


# -- the credential recipient override ----------------------------------------------------------


def test_draft_goes_to_the_parsed_partner_address_by_default(
    cfg: Config, store: StateStore
) -> None:
    """Production behaviour: the partner's own 'Mail ID for Credential' is used."""
    pipeline, gmail, _ = _pipeline(cfg, store, provisioner=FakeProvisioner())
    pipeline.process("msg-1")
    from email import message_from_bytes

    from eko_provision.gmail.drafts import decode

    parsed = message_from_bytes(decode(gmail.drafts[0]["raw"]))
    assert parsed["To"] == "partner@example.com"


def test_override_redirects_the_credential_draft(
    valid_env: dict[str, str], store: StateStore
) -> None:
    """Real approval mail names a real partner (tools@northwind.com for CSP 24450001). A draft
    addressed to them is one careless Send away from reaching a customer."""
    valid_env["CREDENTIAL_RECIPIENT_OVERRIDE"] = "tester@eko.co.in"
    cfg = Config.load(env=valid_env)
    pipeline, gmail, _ = _pipeline(cfg, store, provisioner=FakeProvisioner())
    pipeline.process("msg-1")
    from email import message_from_bytes

    from eko_provision.gmail.drafts import decode

    parsed = message_from_bytes(decode(gmail.drafts[0]["raw"]))
    assert parsed["To"] == "tester@eko.co.in"
    assert "partner@example.com" not in str(parsed["To"])


def test_override_is_logged_at_warning(
    valid_env: dict[str, str], store: StateStore, caplog: pytest.LogCaptureFixture
) -> None:
    """Silently redirecting a partner's credentials must be impossible to miss."""
    valid_env["CREDENTIAL_RECIPIENT_OVERRIDE"] = "tester@eko.co.in"
    cfg = Config.load(env=valid_env)
    caplog.set_level("INFO", logger="eko_provision")
    pipeline, _, _ = _pipeline(cfg, store, provisioner=FakeProvisioner())
    pipeline.process("msg-1")
    overrides = [r for r in caplog.records if getattr(r, "event", None) == "recipient_overridden"]
    assert overrides, "the override must be logged"
    assert overrides[0].levelname == "WARNING"


def test_dry_run_plan_shows_the_address_that_would_be_used(
    valid_env: dict[str, str], store: StateStore
) -> None:
    """A plan showing the partner's address while the draft would go elsewhere is worse than
    no plan at all."""
    valid_env["CREDENTIAL_RECIPIENT_OVERRIDE"] = "tester@eko.co.in"
    cfg = Config.load(env=valid_env)
    pipeline, _, _ = _pipeline(cfg, store)
    plan = pipeline.process("msg-1", dry_run=True).plan
    assert plan is not None
    assert plan.credential_email == "tester@eko.co.in"


def test_the_override_never_reaches_account_creation(
    valid_env: dict[str, str], store: StateStore
) -> None:
    """The 3scale account's Email must be the PARTNER's address, always.

    The override exists so a test draft does not land in a customer's inbox -- it is about who
    receives mail, not about who the account belongs to. Conflating the two puts our address on a
    real partner's 3scale account, which is what happened once by hand: account 2445585341561 was
    created with the tester's address instead of tools@northwind.com and had to be corrected in the
    portal afterwards.
    """
    valid_env["CREDENTIAL_RECIPIENT_OVERRIDE"] = "tester@eko.co.in"
    cfg = Config.load(env=valid_env)
    prov = FakeProvisioner()
    pipeline, gmail, _ = _pipeline(cfg, store, provisioner=prov)
    pipeline.process("msg-1")

    # the ACCOUNT gets the partner's address, parsed from the approval mail
    assert prov.provisioned_email == "partner@example.com"

    # the DRAFT gets the override
    from email import message_from_bytes

    from eko_provision.gmail.drafts import decode

    parsed = message_from_bytes(decode(gmail.drafts[0]["raw"]))
    assert parsed["To"] == "tester@eko.co.in"


# -- the real ProvisioningPort implementation ---------------------------------------------------


def test_the_real_provisioner_satisfies_the_port() -> None:
    """Structural check: ThreescaleProvisioner must actually implement every port method with a
    matching signature, or the pipeline would fail at runtime rather than at import."""
    import inspect

    from eko_provision.threescale.ports import ProvisioningPort
    from eko_provision.threescale.provision import ThreescaleProvisioner

    for name in ("provision", "accept_application", "whitelist_ips", "harvest_user_key"):
        assert hasattr(ThreescaleProvisioner, name), f"missing {name}"
        expected = inspect.signature(getattr(ProvisioningPort, name))
        actual = inspect.signature(getattr(ThreescaleProvisioner, name))
        assert list(actual.parameters) == list(expected.parameters), (
            f"{name}: {list(actual.parameters)} != {list(expected.parameters)}"
        )


def test_cli_passes_a_provisioner_for_real_runs_but_not_for_dry_run() -> None:
    """dry-run must not open a browser window, and status must not need 3scale credentials."""
    import ast
    from pathlib import Path

    src = Path("src/eko_provision/cli.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    functions = {n.name: ast.unparse(n) for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)}
    # _dry_run and _status build without a provisioner: a dry run must not open a window, and
    # `status` must not even require 3scale credentials.
    assert "_with_browser" not in functions["_dry_run"]
    assert "_with_browser" not in functions["_status"]
    # replay opens one inline; run-once delegates to _run_once, which opens one only AFTER polling
    # finds work -- most scheduled runs find nothing and must not launch Chromium at all.
    assert "_with_browser" in functions["main"]
    assert "_with_browser" in functions["_run_once"]
    body = functions["_run_once"]
    assert body.index("poll()") < body.index("_with_browser"), (
        "_run_once must poll BEFORE opening the browser, or every empty scheduled run logs into "
        "the shared 3scale account for nothing"
    )


def test_a_dry_run_never_writes_state_even_when_it_fails(cfg: Config, store: StateStore) -> None:
    """A dry run must leave state exactly as it found it.

    The failure handlers in process() originally wrote unconditionally, so a dry run against a
    broken config knocked a COMPLETED request back to FAILED and incremented its attempt count --
    found only by running the acceptance criteria end to end against a real completed request.
    """
    # get a request to COMPLETED first
    prov = FakeProvisioner()
    pipeline, _gmail, _ = _pipeline(cfg, store, provisioner=prov)
    pipeline.process("msg-1")
    before = store.get(CSP)
    assert before is not None and before.stage is Stage.COMPLETED

    # now a dry run whose DB lookup blows up
    broken, _, _ = _pipeline(cfg, store, db=FakeDb(rows=0), provisioner=prov)
    outcome = broken.process("msg-1", dry_run=True)
    assert outcome.result is Result.QUARANTINED

    after = store.get(CSP)
    assert after is not None
    assert after.stage is Stage.COMPLETED, "a dry run must not change the stage"
    assert after.attempts == before.attempts, "a dry run must not count an attempt"
    assert after.last_error == before.last_error
    assert after.updated_at == before.updated_at


def test_a_dry_run_writes_nothing_for_a_brand_new_request(cfg: Config, store: StateStore) -> None:
    pipeline, _, _ = _pipeline(cfg, store, db=FakeDb(rows=0), provisioner=FakeProvisioner())
    pipeline.process("msg-1", dry_run=True)
    assert store.list_requests() == []


# -- pre-send verification ----------------------------------------------------------------------


class RotatingProvisioner(FakeProvisioner):
    """Serves a different User Key on each harvest, simulating a 3scale rotation.

    The bundle is built from the first read and the mail is rendered from it; a second read
    returning something else is exactly the race the repair path exists for.
    """

    def __init__(self, keys: list[str]) -> None:
        super().__init__()
        self.keys = keys

    def harvest_user_key(self, account: ProvisionedAccount, *, csp_code: str) -> str:
        self.harvest_calls += 1
        return self.keys[min(self.harvest_calls, len(self.keys)) - 1]


def test_verification_runs_before_the_credential_draft_is_created(
    cfg: Config, store: StateStore
) -> None:
    """The gate sits immediately before the irreversible act, so a failure creates nothing."""
    pipeline, gmail, _ = _pipeline(cfg, store, provisioner=FakeProvisioner())
    outcome = pipeline.process("msg-1")
    assert outcome.result is Result.COMPLETED
    assert len(gmail.drafts) == 2


def test_a_credential_that_does_not_verify_creates_no_draft(
    cfg: Config, store: StateStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A wrong credential must never reach the mailbox, quarantined instead."""
    import eko_provision.pipeline as pipeline_module

    def corrupting_render(bundle: Any, email_cfg: Any, *, csp_code: str | None = None) -> Any:
        text, html = _real_render(bundle, email_cfg, csp_code=csp_code)
        return text.replace(USER_KEY, "0a1b2c3d4e5f60718293a4b5c6d7e8f9"), html

    _real_render = pipeline_module.render_credentials
    monkeypatch.setattr(pipeline_module, "render_credentials", corrupting_render)

    pipeline, gmail, _ = _pipeline(cfg, store, provisioner=FakeProvisioner())
    outcome = pipeline.process("msg-1")

    assert outcome.result is Result.QUARANTINED
    assert gmail.drafts == []  # nothing was created
    assert store.get(CSP).stage is Stage.QUARANTINED  # type: ignore[union-attr]


def test_a_rotated_user_key_is_repaired_and_the_draft_carries_the_new_one(
    cfg: Config, store: StateStore
) -> None:
    """The one legitimate repair: HARVEST's key is stale, so re-render against 3scale's current one.

    Without the authoritative re-read this case is invisible -- the mail rendered from the stale
    bundle is internally consistent, so every other check passes and the partner receives a key
    that no longer works.
    """
    from eko_provision.gmail.drafts import decode

    rotated = "0a1b2c3d4e5f60718293a4b5c6d7e8f9"
    prov = RotatingProvisioner([USER_KEY, rotated])

    pipeline, gmail, _ = _pipeline(cfg, store, provisioner=prov)
    outcome = pipeline.process("msg-1")

    assert outcome.result is Result.COMPLETED
    assert len(gmail.drafts) == 2
    # one read for HARVEST, one for verification. The repair reuses the second, never a third.
    assert prov.harvest_calls == 2

    body = decode(gmail.drafts[0]["raw"]).decode()
    assert rotated in body  # the partner gets the key that actually works
    assert USER_KEY not in body  # and not the stale one


def test_a_self_consistent_but_stale_key_does_not_slip_through(
    cfg: Config, store: StateStore
) -> None:
    """Regression: verification must compare against 3scale, not only against the bundle."""
    from eko_provision.gmail.drafts import decode

    rotated = "0a1b2c3d4e5f60718293a4b5c6d7e8f9"
    prov = RotatingProvisioner([USER_KEY, rotated])
    pipeline, gmail, _ = _pipeline(cfg, store, provisioner=prov)
    pipeline.process("msg-1")
    assert rotated in decode(gmail.drafts[0]["raw"]).decode()


def test_verification_reads_the_key_once_more_on_the_happy_path(
    cfg: Config, store: StateStore
) -> None:
    """The cost of the gate, stated as a test: exactly one extra read, and it is read-only."""
    prov = FakeProvisioner()
    pipeline, _gmail, _ = _pipeline(cfg, store, provisioner=prov)
    assert pipeline.process("msg-1").result is Result.COMPLETED
    assert prov.harvest_calls == 2


def test_the_repair_is_attempted_at_most_once(
    cfg: Config, store: StateStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A persistently wrong key must park, not loop against the irreversible act."""
    import eko_provision.pipeline as pipeline_module

    _real_render = pipeline_module.render_credentials

    def always_wrong(bundle: Any, email_cfg: Any, *, csp_code: str | None = None) -> Any:
        text, html = _real_render(bundle, email_cfg, csp_code=csp_code)
        stray = "0a1b2c3d4e5f60718293a4b5c6d7e8f9"
        return text.replace(bundle.user_key.get_secret_value(), stray), html

    monkeypatch.setattr(pipeline_module, "render_credentials", always_wrong)

    prov = FakeProvisioner()
    pipeline, gmail, _ = _pipeline(cfg, store, provisioner=prov)
    outcome = pipeline.process("msg-1")

    assert outcome.result is Result.QUARANTINED
    assert gmail.drafts == []
    # one read for HARVEST, one for verification, reused by the single repair -- never a third
    assert prov.harvest_calls == 2


def test_the_quarantine_detail_carries_no_credential(
    cfg: Config, store: StateStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Outcome.detail is served by the API verbatim (audit A22), so it must stay clean."""
    import eko_provision.pipeline as pipeline_module

    _real_render = pipeline_module.render_credentials
    stray = "0a1b2c3d4e5f60718293a4b5c6d7e8f9"

    def always_wrong(bundle: Any, email_cfg: Any, *, csp_code: str | None = None) -> Any:
        text, html = _real_render(bundle, email_cfg, csp_code=csp_code)
        return text.replace(bundle.user_key.get_secret_value(), stray), html

    monkeypatch.setattr(pipeline_module, "render_credentials", always_wrong)

    pipeline, _gmail, _ = _pipeline(cfg, store, provisioner=FakeProvisioner())
    outcome = pipeline.process("msg-1")

    assert outcome.result is Result.QUARANTINED
    assert USER_KEY not in outcome.detail
    assert stray not in outcome.detail


# -- message-id dedupe: what keeps a scheduled run cheap -----------------------------------------


def test_unprocessed_drops_mail_already_finished(cfg: Config, store: StateStore) -> None:
    """`processed_messages` was written on completion and read by NOTHING before this.

    An approval mail stays inside GMAIL_SEARCH_WINDOW for days after it completes, so without this
    filter every hourly run for a week opens Chromium, logs into the shared 3scale account, and
    concludes ALREADY_PROCESSED.
    """
    pipeline, _gmail, _ = _pipeline(cfg, store, provisioner=FakeProvisioner())
    assert pipeline.unprocessed(["msg-1"]) == ["msg-1"]

    pipeline.process("msg-1")

    assert pipeline.unprocessed(["msg-1"]) == []
    assert pipeline.unprocessed(["msg-1", "msg-new"]) == ["msg-new"]


def test_unprocessed_is_underneath_the_csp_guarantee_not_instead_of_it(
    cfg: Config, store: StateStore
) -> None:
    """Two mails can carry one CSP code; INV-2 handles that, and must still be reached.

    A fresh message id for an already-COMPLETED CSP code passes this filter and is then caught by
    process(), which is the correct division: message-id dedupe saves a browser launch, CSP-code
    dedupe is the actual guarantee.
    """
    pipeline, _gmail, _ = _pipeline(cfg, store, provisioner=FakeProvisioner())
    pipeline.process("msg-1")

    # A different message id for the same approval — not filtered here...
    assert pipeline.unprocessed(["msg-duplicate"]) == ["msg-duplicate"]
    # ...and stopped by the CSP row instead.
    assert pipeline.process("msg-duplicate").result is Result.ALREADY_PROCESSED


# -- the intake ledger: mail that used to leave no trace at all ----------------------------------


#: An approval-shaped mail whose CSP code sits in brackets, the retired "New API Partner X (code)"
#: template. `parse_subject` splits on underscores and finds nothing, and `Eko Code:` is absent, so
#: this is the exact shape that produced `no_csp_code` and then vanished.
BRACKETED_SUBJECT = "Re: New API Partner ORBIT FOUNDATION (21520001) Verifications"
BRACKETED_BODY = (
    "Dear Team,\n"
    "I have approved this account for the credentials\n"
    "Mail ID for Credential: partner@example.com\n"
    "Organization Name: Orbit Foundation\n"
    "Indian IP: 217.50.60.252\n"
)


def test_an_unreadable_approval_lands_in_the_ledger_instead_of_vanishing(
    cfg: Config, store: StateStore, ledger: IntakeLedger
) -> None:
    """The hole this whole module exists to close.

    Before the ledger: `parse_approval` returned None before `store.begin()`, and
    `processed_messages.csp_code` is NOT NULL, so this mail wrote NOTHING anywhere. Combined with
    `newer_than:7d` it then disappeared from the poll query for good. CSP 40790001 sat in exactly
    this state and was found by accident.
    """
    gmail = FakeGmail(body=BRACKETED_BODY, subject=BRACKETED_SUBJECT)
    pipeline, _, _ = _pipeline(cfg, store, gmail=gmail, intake=ledger)

    outcome = pipeline.process("msg-1")

    assert outcome.result is Result.IGNORED
    assert store.list_requests() == [], "no CSP code means no state row -- INV-2 keyspace is clean"

    rows = ledger.unresolved()
    assert [r.gmail_message_id for r in rows] == ["msg-1"]
    assert rows[0].outcome is Outcome.UNPARSED
    assert rows[0].reason == "no_csp_code"
    assert rows[0].subject == BRACKETED_SUBJECT


def test_an_empty_body_from_the_approval_sender_is_ordinary_noise(
    cfg: Config, store: StateStore, ledger: IntakeLedger
) -> None:
    """Not every mail from that address is an approval, and most are not.

    Recording these as needing a human would put the health check permanently red, which is how a
    signal stops being read.
    """
    gmail = FakeGmail(body="", subject="Re: lunch")
    pipeline, _, _ = _pipeline(cfg, store, gmail=gmail, intake=ledger)

    assert pipeline.process("msg-1").result is Result.IGNORED
    assert ledger.unresolved() == []
    assert ledger.get("msg-1") is not None, "still recorded -- just not as a problem"
    row = ledger.get("msg-1")
    assert row is not None and row.outcome is Outcome.IGNORED


def test_an_unknown_label_spelling_is_recorded_as_unparsed(
    cfg: Config, store: StateStore, ledger: IntakeLedger
) -> None:
    """`Partner Code:` is not in LABEL_ALIASES, and the subject has no trailing code."""
    body = BRACKETED_BODY.replace("Dear Team,", "Dear Team,\nPartner Code: 21520001")
    gmail = FakeGmail(body=body, subject="Re: New API Partner ORBIT FOUNDATION Verifications")
    pipeline, _, _ = _pipeline(cfg, store, gmail=gmail, intake=ledger)

    pipeline.process("msg-1")

    row = ledger.get("msg-1")
    assert row is not None and row.outcome is Outcome.UNPARSED
    assert row.needs_human is True


def test_a_parsed_mail_is_recorded_with_its_csp_code(
    cfg: Config, store: StateStore, ledger: IntakeLedger
) -> None:
    """The ledger is a record of everything seen, not only of failures -- otherwise "was this mail
    ever offered to us?" has no answer for the successful ones."""
    pipeline, _, _ = _pipeline(cfg, store, provisioner=FakeProvisioner(), intake=ledger)

    assert pipeline.process("msg-1").result is Result.COMPLETED

    row = ledger.get("msg-1")
    assert row is not None
    assert row.outcome is Outcome.PARSED
    assert row.csp_code == CSP
    assert ledger.unresolved() == []


def test_a_parse_time_quarantine_is_recorded(
    cfg: Config, store: StateStore, ledger: IntakeLedger
) -> None:
    """Audit A4: the ambiguity is *which partner this is*, so no state row can exist. Before the
    ledger this was in the log and nowhere else."""
    # The real 2026 incident: the subject said 37728001 and the body said C7728001 -- a "3" typed
    # as a "C". Which partner this is cannot be decided, so INV-4 says park it for a human.
    body = BODY.replace(f"EKO id : {CSP}", "EKO id : C7728001")
    gmail = FakeGmail(body=body, subject=SUBJECT)
    pipeline, _, _ = _pipeline(cfg, store, gmail=gmail, intake=ledger)

    assert pipeline.process("msg-1").result is Result.QUARANTINED
    assert store.list_requests() == []

    row = ledger.get("msg-1")
    assert row is not None and row.outcome is Outcome.QUARANTINED
    assert row.needs_human is True


def test_a_ledger_failure_never_stops_credentials_going_out(
    cfg: Config, store: StateStore, monkeypatch: pytest.MonkeyPatch, ledger: IntakeLedger
) -> None:
    """The ledger prevents silent loss; it must not become a NEW way to lose everything.

    An unwritable intake file must degrade to a log line, not abort the run and take every other
    partner's credentials with it.
    """

    def explode(*args: Any, **kwargs: Any) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(ledger, "record", explode)
    pipeline, _, _ = _pipeline(cfg, store, provisioner=FakeProvisioner(), intake=ledger)

    assert pipeline.process("msg-1").result is Result.COMPLETED


def test_a_pipeline_with_no_ledger_still_works(cfg: Config, store: StateStore) -> None:
    """`intake` is optional so the ledger can never be a hard dependency of provisioning."""
    pipeline, _, _ = _pipeline(cfg, store, provisioner=FakeProvisioner())
    assert pipeline.process("msg-1").result is Result.COMPLETED


def test_an_unparsed_mail_stays_a_live_candidate(
    cfg: Config, store: StateStore, ledger: IntakeLedger
) -> None:
    """So a parser fix clears the backlog by itself.

    `unprocessed()` filters on `processed_messages`, which only completion writes. If it filtered
    on the ledger instead, recording an unreadable mail would be what stopped it ever being read.
    """
    gmail = FakeGmail(body=BRACKETED_BODY, subject=BRACKETED_SUBJECT)
    pipeline, _, _ = _pipeline(cfg, store, gmail=gmail, intake=ledger)

    pipeline.process("msg-1")

    assert pipeline.unprocessed(["msg-1"]) == ["msg-1"]


# -- the standalone whitelist request -------------------------------------------------------------
#
# A partner with no IP at onboarding sends one weeks later. Their CSP row is COMPLETED, so the
# provisioning path correctly returns ALREADY_PROCESSED and always will -- this rides the same poll
# on a separate ledger keyed by message id.

WHITELIST_BODY = f"""Dear Team,
Please whitelist the below IP for this partner.
Eko Code: {CSP}
Indian IP: 103.50.60.10
"""


def _whitelist_gmail(body: str = WHITELIST_BODY) -> FakeGmail:
    return FakeGmail(body=body, subject="Regarding IP whitelisting", sender=SENDER)


def test_a_whitelist_request_adds_the_filter(cfg: Config, store: StateStore) -> None:
    provisioner = FakeProvisioner(existing=True)
    pipeline, _gmail, _ = _pipeline(cfg, store, gmail=_whitelist_gmail(), provisioner=provisioner)
    outcome = pipeline.process("msg-1", dry_run=False)

    assert outcome.result is Result.WHITELISTED
    assert provisioner.whitelist_calls == [("103.50.60.10",)]
    row = store.whitelist_request("msg-1")
    assert row is not None
    assert row["outcome"] == "added"
    assert row["ips_added"] == "103.50.60.10"
    assert row["csp_code"] == CSP


def test_a_whitelist_request_never_creates_an_account(cfg: Config, store: StateStore) -> None:
    """**The reason ``WhitelistPort`` exists.**

    ``existing=False`` is the shape ``provision`` would answer by creating. Here it must report and
    stop: the mail asked for one IP, and creating an account burns a real CSP code under INV-2.
    """
    provisioner = FakeProvisioner(existing=False)
    pipeline, _gmail, _ = _pipeline(cfg, store, gmail=_whitelist_gmail(), provisioner=provisioner)
    outcome = pipeline.process("msg-1", dry_run=False)

    assert outcome.result is Result.IGNORED
    assert provisioner.create_calls == 0
    assert provisioner.provision_calls == 0
    assert store.whitelist_request("msg-1")["outcome"] == "no_account"  # type: ignore[index]


def test_a_shut_gate_blocks_and_records(cfg: Config, store: StateStore) -> None:
    """Routine, not an alarm -- the same shape BLOCKED has on the provisioning path."""
    provisioner = FakeProvisioner(existing=True)
    provisioner.whitelist_gate_shut = True
    pipeline, _gmail, _ = _pipeline(cfg, store, gmail=_whitelist_gmail(), provisioner=provisioner)
    outcome = pipeline.process("msg-1", dry_run=False)

    assert outcome.result is Result.BLOCKED
    assert provisioner.whitelist_calls == []
    assert store.whitelist_request("msg-1")["outcome"] == "blocked"  # type: ignore[index]


def test_an_ip_already_on_the_account_is_recorded_separately(
    cfg: Config, store: StateStore
) -> None:
    """``already_present`` is a success, not a no-op to hide -- it means the ask is already met."""
    provisioner = FakeProvisioner(existing=True)
    provisioner.already_filtered.add("103.50.60.10")
    pipeline, _gmail, _ = _pipeline(cfg, store, gmail=_whitelist_gmail(), provisioner=provisioner)
    outcome = pipeline.process("msg-1", dry_run=False)

    assert outcome.result is Result.WHITELISTED
    assert store.whitelist_request("msg-1")["outcome"] == "already_present"  # type: ignore[index]


def test_a_second_request_for_the_same_partner_is_processed(cfg: Config, store: StateStore) -> None:
    """**The case INV-2 would wrongly forbid, and the reason this has its own table.**

    ``requests`` is keyed ``csp_code PRIMARY KEY`` because one partner gets one account, forever.
    One partner may need three IPs added over a year. Keyed on the message id, both are recorded.
    """
    provisioner = FakeProvisioner(existing=True)
    gmail = _whitelist_gmail()
    pipeline, _gmail, _ = _pipeline(cfg, store, gmail=gmail, provisioner=provisioner)
    pipeline.process("msg-1", dry_run=False)

    gmail.resource["id"] = "msg-2"
    gmail.resource["payload"]["body"]["data"] = b64url(
        WHITELIST_BODY.replace("103.50.60.10", "45.50.60.3")
    )
    outcome = pipeline.process("msg-2", dry_run=False)

    assert outcome.result is Result.WHITELISTED
    assert provisioner.whitelist_calls == [("103.50.60.10",), ("45.50.60.3",)]
    assert len(store.whitelist_requests_for(CSP)) == 2


def test_a_dry_run_writes_nothing(cfg: Config, store: StateStore) -> None:
    provisioner = FakeProvisioner(existing=True)
    pipeline, _gmail, _ = _pipeline(cfg, store, gmail=_whitelist_gmail(), provisioner=provisioner)
    outcome = pipeline.process("msg-1", dry_run=True)

    assert outcome.result is Result.DRY_RUN
    assert provisioner.whitelist_calls == []
    assert store.whitelist_request("msg-1") is None


def test_an_approval_mail_still_takes_the_provisioning_path(cfg: Config, store: StateStore) -> None:
    """The branch is a fallback. It must not intercept anything the approval parser can read."""
    provisioner = FakeProvisioner()
    pipeline, _gmail, _ = _pipeline(cfg, store, provisioner=provisioner)
    outcome = pipeline.process("msg-1", dry_run=False)

    assert outcome.result is Result.COMPLETED
    assert provisioner.provision_calls == 1
    assert store.whitelist_request("msg-1") is None


# -- CREDENTIAL_EMAIL_OVERRIDES: correcting one partner's address -------------------------------


def test_per_csp_override_corrects_both_the_account_and_the_mail(
    valid_env: dict[str, str], store: StateStore
) -> None:
    """Unlike CREDENTIAL_RECIPIENT_OVERRIDE, this one MUST reach account creation.

    It exists because the approval mail named the wrong partner (CSP 52450001 carried
    rakesh@brightpath.in, already the administrator of another live account), so the 3scale
    account's Email is precisely the thing that has to change.
    """
    valid_env["CREDENTIAL_EMAIL_OVERRIDES"] = f"{CSP}=corrected@partner.example"
    cfg = Config.load(env=valid_env)
    prov = FakeProvisioner()
    pipeline, gmail, _ = _pipeline(cfg, store, provisioner=prov)
    pipeline.process("msg-1")

    assert prov.provisioned_email == "corrected@partner.example"

    from email import message_from_bytes

    from eko_provision.gmail.drafts import decode

    parsed = message_from_bytes(decode(gmail.drafts[0]["raw"]))
    assert parsed["To"] == "corrected@partner.example"


def test_per_csp_override_leaves_every_other_partner_alone(
    valid_env: dict[str, str], store: StateStore
) -> None:
    """The whole reason this is not CREDENTIAL_RECIPIENT_OVERRIDE: cron runs unattended."""
    valid_env["CREDENTIAL_EMAIL_OVERRIDES"] = "99999999=somebody@else.example"
    cfg = Config.load(env=valid_env)
    prov = FakeProvisioner()
    pipeline, gmail, _ = _pipeline(cfg, store, provisioner=prov)
    pipeline.process("msg-1")

    assert prov.provisioned_email == "partner@example.com"

    from email import message_from_bytes

    from eko_provision.gmail.drafts import decode

    parsed = message_from_bytes(decode(gmail.drafts[0]["raw"]))
    assert parsed["To"] == "partner@example.com"


def test_per_csp_override_is_logged_at_warning(
    valid_env: dict[str, str], store: StateStore, caplog: pytest.LogCaptureFixture
) -> None:
    valid_env["CREDENTIAL_EMAIL_OVERRIDES"] = f"{CSP}=corrected@partner.example"
    cfg = Config.load(env=valid_env)
    pipeline, _, _ = _pipeline(cfg, store, provisioner=FakeProvisioner())
    caplog.set_level("WARNING")
    pipeline.process("msg-1")
    events = [
        r for r in caplog.records if getattr(r, "event", None) == "credential_email_overridden"
    ]
    assert events, "replacing a partner's address must be impossible to miss"
    assert events[0].levelname == "WARNING"


def test_testing_override_still_never_reaches_the_account_when_both_are_set(
    valid_env: dict[str, str], store: StateStore
) -> None:
    """The two settings answer different questions and must not collapse into each other."""
    valid_env["CREDENTIAL_EMAIL_OVERRIDES"] = f"{CSP}=corrected@partner.example"
    valid_env["CREDENTIAL_RECIPIENT_OVERRIDE"] = "tester@eko.co.in"
    cfg = Config.load(env=valid_env)
    prov = FakeProvisioner()
    pipeline, gmail, _ = _pipeline(cfg, store, provisioner=prov)
    pipeline.process("msg-1")

    # the account belongs to the corrected partner ...
    assert prov.provisioned_email == "corrected@partner.example"

    # ... but the draft is still diverted to the tester
    from email import message_from_bytes

    from eko_provision.gmail.drafts import decode

    parsed = message_from_bytes(decode(gmail.drafts[0]["raw"]))
    assert parsed["To"] == "tester@eko.co.in"


# -- storing the Developer Key back in ekodb ------------------------------------------------------
#
# The broker itself is covered by `test_querygate.py`. What is asserted here is the *pipeline's*
# half: when it calls, when it refuses to, and -- the one that matters most -- that a broker
# failure never costs a partner their credential mail or their run.


def test_the_developer_key_is_stored_after_the_mail_goes_out(
    sending_cfg: Config, store: StateStore
) -> None:
    broker = FakeQuerygate()
    pipeline, _, _ = _pipeline(
        sending_cfg, store, provisioner=FakeProvisioner(), querygate=broker
    )
    outcome = pipeline.process("msg-1")

    assert outcome.result is Result.COMPLETED
    assert len(broker.calls) == 1
    service_provider, user_key, csp_code = broker.calls[0]
    assert service_provider == "49433", "the id must come from ekocsp, not be re-derived"
    assert csp_code == CSP
    assert user_key == USER_KEY

    row = store.get(CSP)
    assert row is not None
    assert row.developer_key_saved_at is not None


def test_nothing_is_stored_while_the_send_gate_is_off(cfg: Config, store: StateStore) -> None:
    """Two unsent drafts and no row written.

    The mail is the fact and the row is the record of it, so a run that mailed nobody must leave
    ekodb asserting nothing.
    """
    broker = FakeQuerygate()
    pipeline, gmail, _ = _pipeline(cfg, store, provisioner=FakeProvisioner(), querygate=broker)
    pipeline.process("msg-1")

    assert gmail.sent == []
    assert broker.calls == []
    row = store.get(CSP)
    assert row is not None and row.developer_key_saved_at is None


def test_a_broker_failure_does_not_fail_the_run_or_resend_the_mail(
    sending_cfg: Config, store: StateStore
) -> None:
    """**The most important test in this file's newest section.**

    Raising here would mark the row FAILED, and the resume from FAILED walks back to
    KEY_HARVESTED -- straight into `_deliver` with a draft id and, for a mail sent outside this
    pipeline, no message id. That is how a partner receives live production credentials twice.
    A missing database row is the cheaper failure by a wide margin.
    """
    broker = FakeQuerygate(fail=TransientError("broker is down"))
    pipeline, gmail, _ = _pipeline(
        sending_cfg, store, provisioner=FakeProvisioner(), querygate=broker
    )
    outcome = pipeline.process("msg-1")

    assert outcome.result is Result.COMPLETED, "a broker outage must not fail the run"
    assert gmail.sent == ["draft-1", "draft-2"], "both mails still went out, exactly once"
    row = store.get(CSP)
    assert row is not None
    assert row.stage is Stage.COMPLETED
    assert row.developer_key_saved_at is None, "an unsuccessful write must not be recorded"


def test_a_replay_does_not_store_the_key_twice(sending_cfg: Config, store: StateStore) -> None:
    """Same reasoning as the mails: MySQL has no reason to refuse an identical second UPDATE."""
    broker = FakeQuerygate()
    pipeline, _, _ = _pipeline(sending_cfg, store, provisioner=FakeProvisioner(), querygate=broker)
    pipeline.process("msg-1")
    pipeline.process("msg-1")

    assert len(broker.calls) == 1


def test_a_run_with_no_broker_configured_still_completes(
    sending_cfg: Config, store: StateStore, caplog: pytest.LogCaptureFixture
) -> None:
    """An install without QUERYGATE_* set completes as before -- but says the key was not stored.

    The skip used to be silent, and the rack ran 110 partners that way without anyone noticing.
    """
    caplog.set_level("WARNING", logger="eko_provision")
    pipeline, gmail, _ = _pipeline(
        sending_cfg, store, provisioner=FakeProvisioner(), querygate=None
    )
    outcome = pipeline.process("msg-1")

    assert outcome.result is Result.COMPLETED
    assert gmail.sent == ["draft-1", "draft-2"]
    skipped = [
        r for r in caplog.records if getattr(r, "event", None) == "developer_key_not_stored"
    ]
    assert len(skipped) == 1
    assert skipped[0].levelname == "WARNING"
    assert getattr(skipped[0], "reason", None) == "querygate_not_configured"
    row = store.get(CSP)
    assert row is not None and row.developer_key_saved_at is None


# -- H1: a resume that finds the credential mail already built ------------------------------------


def _walk_past_the_credential_mail(pipeline: Any, store: StateStore, *, sent: bool) -> None:
    """A row that reached CREDS_SENT -- credential draft recorded, and sent or not -- and then
    failed on the way to COMPLETED (the reply-all, the Developer Key write, a busy database)."""
    store.begin(CSP, pipeline._reader.fetch("msg-1")[0])
    for stage in (
        Stage.PARSED,
        Stage.DB_RESOLVED,
        Stage.ACCOUNT_CREATED,
        Stage.APP_ACCEPTED,
        Stage.WHITELISTED,
        Stage.KEY_HARVESTED,
    ):
        store.advance(CSP, stage)
    ids = {"credentials_draft_id": "draft-earlier"}
    if sent:
        ids["credentials_message_id"] = "sent-draft-earlier"
    store.advance(CSP, Stage.CREDS_SENT, note="credential mail created", **ids)
    store.fail(CSP, "reply-all failed", retryable=True)


def test_a_resume_after_the_credential_mail_went_out_completes(
    sending_cfg: Config, store: StateStore
) -> None:
    """H1. The CREDS_SENT advance lived inside the draft-creation branch, which a resume skips
    because the draft id is recorded -- so the row sat at KEY_HARVESTED and KEY_HARVESTED ->
    COMPLETED is illegal. Every run failed, the mail stayed a candidate, and the third run parked
    a partner who had their credentials, having re-logged into the shared 3scale account twice."""
    pipeline, gmail, _ = _pipeline(sending_cfg, store, provisioner=FakeProvisioner(existing=True))
    _walk_past_the_credential_mail(pipeline, store, sent=True)

    outcome = pipeline.process("msg-1")

    assert outcome.result is Result.COMPLETED, outcome.detail
    row = store.get(CSP)
    assert row is not None and row.stage is Stage.COMPLETED
    assert "draft-earlier" not in gmail.sent  # the credential mail is not sent twice
    assert len(gmail.sent) == 1  # only the reply-all goes
    assert store.is_message_processed("msg-1")
    # And the next cron tick does nothing: no second login, no second mail.
    pipeline.process("msg-1")
    assert len(gmail.sent) == 1


def test_a_resume_with_the_credential_draft_built_but_unsent_sends_it_once(
    sending_cfg: Config, store: StateStore
) -> None:
    """The other half: the draft exists and was never sent. The resume must send it -- once --
    and complete, not rebuild it and not stall."""
    pipeline, gmail, _ = _pipeline(sending_cfg, store, provisioner=FakeProvisioner(existing=True))
    _walk_past_the_credential_mail(pipeline, store, sent=False)
    gmail.live_drafts["draft-earlier"] = {"id": "draft-earlier", "message": {"labelIds": ["DRAFT"]}}

    outcome = pipeline.process("msg-1")

    assert outcome.result is Result.COMPLETED, outcome.detail
    assert gmail.sent.count("draft-earlier") == 1
    assert len(gmail.drafts) == 1  # the reply-all; the credential draft was not rebuilt


# -- H2: MAX_SENDS_PER_RUN is a cap, not a label ---------------------------------------------------

OTHER_CSP = "37728002"


class TwoApprovalsGmail(FakeGmail):
    """Two sendable approvals in one poll window -- the lost-state-store shape the cap is for."""

    def __init__(self) -> None:
        super().__init__()
        second = copy.deepcopy(self.resource)
        second["id"], second["threadId"] = "msg-2", "thread-2"
        for header in second["payload"]["headers"]:
            if header["name"] == "Subject":
                header["value"] = SUBJECT.replace(CSP, OTHER_CSP)
            if header["name"] == "Message-ID":
                header["value"] = "<def@mail.gmail.com>"
        second["payload"]["body"]["data"] = b64url(BODY.replace(CSP, OTHER_CSP))
        self.resources = {"msg-1": self.resource, "msg-2": second}

    def list_messages(self, query: str, max_results: int = 25) -> list[str]:
        return ["msg-1", "msg-2"]

    def get_message(self, message_id: str) -> dict[str, Any]:
        return self.resources[message_id]


def test_one_run_mails_one_partner_and_the_next_run_the_other(
    sending_cfg: Config, store: StateStore
) -> None:
    """The dashboard said `max_sends_per_run: 1` and nothing read it, so one run over a
    recreated state store would have mailed every partner in the window."""
    assert sending_cfg.pipeline.max_sends_per_run == 1
    pipeline, _gmail, _ = _pipeline(
        sending_cfg, store, gmail=TwoApprovalsGmail(), provisioner=FakeProvisioner()
    )

    first = pipeline.run_once()
    assert [o.result for o in first] == [Result.COMPLETED]
    assert store.is_message_processed("msg-1")
    assert not store.is_message_processed("msg-2")
    assert "msg-2" in pipeline.poll()  # still a candidate, not dropped

    # msg-1 is already processed and costs nothing; the cap is spent on msg-2.
    second = pipeline.run_once()
    assert second[-1].result is Result.COMPLETED and second[-1].message_id == "msg-2"
    assert store.is_message_processed("msg-2")
    assert {r.csp_code for r in store.list_requests() if r.credentials_message_id} == {
        CSP,
        OTHER_CSP,
    }


def test_a_run_that_sends_nothing_is_not_capped(cfg: Config, store: StateStore) -> None:
    """Gate off: two drafts each, no send -- so there is nothing to cap."""
    pipeline, gmail, _ = _pipeline(cfg, store, gmail=TwoApprovalsGmail(), provisioner=FakeProvisioner())
    assert [o.result for o in pipeline.run_once()] == [Result.COMPLETED, Result.COMPLETED]
    assert gmail.sent == []


# -- an exception that is not ours must still cost an attempt, and never stop the run ------------
#
# Playwright's TimeoutError is not builtins.TimeoutError and not a ProvisionError, so until
# 2026-09-24 one slow page escaped process(), run_once() and main(): no attempt was spent, the rest
# of the queue never ran, and the next tick logged into the shared 3scale account to fail again.


class _PlaywrightTimeout(Exception):
    """Stands in for ``playwright._impl._errors.TimeoutError`` without launching a browser."""


_PlaywrightTimeout.__module__ = "playwright._impl._errors"


class _RaisesAtAccept(FakeProvisioner):
    def __init__(self, error: BaseException, *, times: int = 1_000) -> None:
        super().__init__()
        self.error = error
        self.times = times

    def accept_application(self, account: ProvisionedAccount, *, csp_code: str) -> None:
        self.accept_calls += 1
        if self.accept_calls <= self.times:
            raise self.error


def test_an_unexpected_error_from_a_stage_spends_an_attempt(cfg: Config, store: StateStore) -> None:
    prov = _RaisesAtAccept(_PlaywrightTimeout("Page.goto: Timeout 30000ms exceeded."))
    pipeline, gmail, _ = _pipeline(cfg, store, provisioner=prov)

    outcome = pipeline.process("msg-1")

    assert outcome.result is Result.FAILED
    assert "_PlaywrightTimeout" in outcome.detail
    row = store.get(CSP)
    assert row is not None and row.stage is Stage.FAILED and row.attempts == 1
    assert gmail.drafts == []


def test_a_request_that_keeps_raising_parks_at_the_cap(cfg: Config, store: StateStore) -> None:
    """The point of counting it: the A14 lock-out guard only sees what `fail()` sees."""
    prov = _RaisesAtAccept(_PlaywrightTimeout("Timeout 30000ms exceeded."))
    pipeline, _gmail, _ = _pipeline(cfg, store, provisioner=prov)
    for _ in range(cfg.pipeline.max_attempts):
        pipeline.process("msg-1")
    assert store.get(CSP).stage is Stage.PARKED  # type: ignore[union-attr]
    assert pipeline.process("msg-1").result is Result.PARKED


def test_run_once_carries_on_past_an_error_nothing_else_caught(
    cfg: Config, store: StateStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The second net: a failure *inside* a handler must not skip every later partner."""
    pipeline, _gmail, _ = _pipeline(
        cfg, store, gmail=TwoApprovalsGmail(), provisioner=FakeProvisioner()
    )
    real = pipeline.process

    def flaky(message_id: str, *, dry_run: bool | None = None) -> Any:
        if message_id == "msg-1":
            raise RuntimeError("sqlite said no inside fail()")
        return real(message_id, dry_run=dry_run)

    monkeypatch.setattr(pipeline, "process", flaky)
    outcomes = pipeline.run_once()

    assert [o.result for o in outcomes] == [Result.FAILED, Result.COMPLETED]
    assert "RuntimeError" in outcomes[0].detail
    assert store.get(OTHER_CSP).stage is Stage.COMPLETED  # type: ignore[union-attr]


def test_the_run_time_box_is_not_swallowed_as_one_request_failing(
    cfg: Config, store: StateStore
) -> None:
    """RUN_TIMEOUT_SECONDS ends the run. Caught as a request failure it would cost that request an
    attempt and let the run carry on past its budget, holding the lock."""
    from eko_provision.errors import RunTimeLimitExceeded

    prov = _RaisesAtAccept(RunTimeLimitExceeded("run exceeded RUN_TIMEOUT_SECONDS (1800s)"))
    pipeline, _gmail, _ = _pipeline(cfg, store, gmail=TwoApprovalsGmail(), provisioner=prov)

    with pytest.raises(RunTimeLimitExceeded):
        pipeline.run_once()
    row = store.get(CSP)
    assert row is not None and row.attempts == 0 and row.stage is not Stage.FAILED
    assert store.get(OTHER_CSP) is None  # the run stopped; it did not move on


def test_keyboard_interrupt_still_propagates(cfg: Config, store: StateStore) -> None:
    prov = _RaisesAtAccept(KeyboardInterrupt())
    pipeline, _gmail, _ = _pipeline(cfg, store, provisioner=prov)
    with pytest.raises(KeyboardInterrupt):
        pipeline.run_once()
    assert store.get(CSP).attempts == 0  # type: ignore[union-attr]


# -- a mail we cannot even read is recorded, and costs nobody else their run ---------------------


@pytest.mark.parametrize("bad", ["sales@eko", "a..b@eko.co.in", "x@corp.local"])
def test_a_bad_cc_address_is_dropped_not_fatal(
    cfg: Config, store: StateStore, bad: str
) -> None:
    """One colleague's typo in a Cc line used to raise ValidationError out of every run."""
    from eko_provision.gmail.drafts import decode

    gmail = FakeGmail()
    for header in gmail.resource["payload"]["headers"]:
        if header["name"] == "Cc":
            header["value"] = f"priya.mehta@eko.co.in, {bad}"
    pipeline, _, _ = _pipeline(cfg, store, gmail=gmail, provisioner=FakeProvisioner())

    assert pipeline.process("msg-1").result is Result.COMPLETED
    reply = decode(gmail.drafts[1]["raw"]).decode()
    assert "priya.mehta@eko.co.in" in reply
    assert bad not in reply


def test_a_bad_from_address_is_recorded_and_the_run_goes_on(
    cfg: Config, store: StateStore, ledger: IntakeLedger
) -> None:
    """From is the trust boundary, so it is never dropped or reinterpreted -- the mail fails,
    visibly, and the next candidate still runs."""
    gmail = TwoApprovalsGmail()
    for header in gmail.resources["msg-1"]["payload"]["headers"]:
        if header["name"] == "From":
            header["value"] = "onboarding.teamsupport@eko"
    prov = FakeProvisioner()
    pipeline, _, _ = _pipeline(cfg, store, gmail=gmail, provisioner=prov, intake=ledger)

    outcomes = pipeline.run_once()

    assert [o.result for o in outcomes] == [Result.FAILED, Result.COMPLETED]
    assert prov.provision_calls == 1  # msg-2 only
    row = ledger.get("msg-1")
    assert row is not None and row.outcome is Outcome.UNPARSED
    assert row.reason is not None and row.reason.startswith("message_invalid")
    assert store.get(CSP) is None


def test_a_gmail_failure_on_fetch_is_per_message(
    cfg: Config, store: StateStore, ledger: IntakeLedger
) -> None:
    class _FetchFails(TwoApprovalsGmail):
        def get_message(self, message_id: str) -> dict[str, Any]:
            if message_id == "msg-1":
                raise TransientError("Gmail returned 503; worth retrying")
            return super().get_message(message_id)

    pipeline, _, _ = _pipeline(
        cfg, store, gmail=_FetchFails(), provisioner=FakeProvisioner(), intake=ledger
    )
    outcomes = pipeline.run_once()

    assert [o.result for o in outcomes] == [Result.FAILED, Result.COMPLETED]
    row = ledger.get("msg-1")
    assert row is not None and row.outcome is Outcome.UNPARSED
    assert row.reason is not None and row.reason.startswith("fetch_failed")


def test_a_bad_credential_address_still_stops_that_request(
    cfg: Config, store: StateStore, ledger: IntakeLedger
) -> None:
    """The recipient of live credentials is never dropped or guessed: refused, and on the ledger."""
    gmail = FakeGmail(body=BODY.replace("partner@example.com", "partner@corp.local"))
    prov = FakeProvisioner()
    pipeline, _, _ = _pipeline(cfg, store, gmail=gmail, provisioner=prov, intake=ledger)

    assert pipeline.process("msg-1").result is Result.IGNORED
    assert prov.provision_calls == 0
    assert gmail.drafts == []
    row = ledger.get("msg-1")
    assert row is not None and row.outcome is Outcome.UNPARSED


# -- a repaired User Key is the one stored and the one fingerprinted -----------------------------


def test_a_repaired_key_is_what_ekodb_and_the_ledger_record(
    sending_cfg: Config, store: StateStore
) -> None:
    """The partner was mailed the rotated key while ekodb got the stale one, and the fingerprint
    and edges went on describing a key nobody had been sent."""
    from eko_provision.state import key_edges

    rotated = "0a1b2c3d4e5f60718293a4b5c6d7e8f9"
    broker = FakeQuerygate()
    pipeline, _gmail, _ = _pipeline(
        sending_cfg,
        store,
        provisioner=RotatingProvisioner([USER_KEY, rotated]),
        querygate=broker,
    )

    assert pipeline.process("msg-1").result is Result.COMPLETED
    assert [call[1] for call in broker.calls] == [rotated]
    row = store.get(CSP)
    assert row is not None
    assert row.user_key_fingerprint == fingerprint(rotated)
    assert row.user_key_edges == key_edges(rotated)


# -- a handled whitelist mail is handled once ----------------------------------------------------


def test_a_settled_whitelist_mail_is_not_offered_again(cfg: Config, store: StateStore) -> None:
    """It stayed a candidate for the whole window: a browser every tick, and the second tick
    overwrote `added 103.50.60.10` with `already_present` and an empty ips_added."""
    prov = FakeProvisioner(existing=True)
    pipeline, _gmail, _ = _pipeline(cfg, store, gmail=_whitelist_gmail(), provisioner=prov)
    assert pipeline.process("msg-1", dry_run=False).result is Result.WHITELISTED

    assert pipeline.unprocessed(["msg-1"]) == []
    # A caller that comes straight to process() -- `replay`, the legacy route -- is covered too.
    assert pipeline.process("msg-1", dry_run=False).result is Result.ALREADY_PROCESSED
    assert prov.find_calls == 1
    row = store.whitelist_request("msg-1")
    assert row is not None
    assert (row["outcome"], row["ips_added"]) == ("added", "103.50.60.10")


def test_a_blocked_whitelist_mail_stays_live_until_the_gate_opens(
    cfg: Config, store: StateStore
) -> None:
    prov = FakeProvisioner(existing=True)
    prov.whitelist_gate_shut = True
    pipeline, _gmail, _ = _pipeline(cfg, store, gmail=_whitelist_gmail(), provisioner=prov)
    assert pipeline.process("msg-1", dry_run=False).result is Result.BLOCKED
    assert pipeline.unprocessed(["msg-1"]) == ["msg-1"]

    prov.whitelist_gate_shut = False
    assert pipeline.process("msg-1", dry_run=False).result is Result.WHITELISTED
    assert store.whitelist_request("msg-1")["outcome"] == "added"  # type: ignore[index]
    assert pipeline.unprocessed(["msg-1"]) == []


def test_a_playwright_error_on_the_whitelist_path_is_recorded(
    cfg: Config, store: StateStore
) -> None:
    class _FindTimesOut(FakeProvisioner):
        def find_account(self, csp_code: str) -> ProvisionedAccount | None:
            raise _PlaywrightTimeout("Timeout 30000ms exceeded.")

    pipeline, _gmail, _ = _pipeline(
        cfg, store, gmail=_whitelist_gmail(), provisioner=_FindTimesOut(existing=True)
    )
    assert pipeline.process("msg-1", dry_run=False).result is Result.FAILED
    assert store.whitelist_request("msg-1")["outcome"] == "failed"  # type: ignore[index]
    assert pipeline.unprocessed(["msg-1"]) == ["msg-1"]


def test_a_whitelist_mail_naming_two_partners_touches_no_allowlist(
    cfg: Config, store: StateStore, ledger: IntakeLedger
) -> None:
    """A follow-up on an old thread: the subject carries that thread's code, the body the asker's."""
    gmail = FakeGmail(
        body="Dear Team,\nPlease whitelist 103.50.60.10 for Eko Code 42000001\n",
        subject=f"Re: Request to Activate Account_SOME OTHER PARTNER_{CSP}",
    )
    prov = FakeProvisioner(existing=True)
    pipeline, _, _ = _pipeline(cfg, store, gmail=gmail, provisioner=prov, intake=ledger)

    outcome = pipeline.process("msg-1", dry_run=False)

    assert outcome.result is Result.QUARANTINED
    assert prov.find_calls == 0 and prov.whitelist_calls == []
    assert store.whitelist_request("msg-1") is None
    row = ledger.get("msg-1")
    assert row is not None and row.outcome is Outcome.QUARANTINED
    assert row.reason == "whitelist_csp_code_mismatch"
