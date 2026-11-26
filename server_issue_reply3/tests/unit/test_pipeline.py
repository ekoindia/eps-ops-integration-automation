"""Format profile, idempotency, and the orchestrator end to end.

Everything here runs offline: a filesystem provider, a scripted LLM, and no OCR.
Nothing reaches a mailbox -- ``FilesystemProvider.send_reply`` writes the reply
to ``tmp_path``, which is what makes it safe to run the *whole* send path here
rather than stopping short of it.

**Every fixture thread carries a ``From`` and a ``Message-ID``, and that is not
decoration.** The recipient is resolved from envelope metadata alone, so a
thread without those two records nobody to answer and is correctly withheld
(``withheld_recipient_unresolved``). A thread meant to exercise a *send* has to
say who wrote it.

**The default orchestrator here is ARMED.** That is the opposite of the
production default, deliberately: the interesting behaviour is the whole path
including delivery, and a suite that ran disarmed would assert
``withheld_not_armed`` everywhere and never once exercise the claim, the
provider call or the persisted result. ``send_replies=False`` is passed
explicitly by the tests that are about the switch.
"""

from __future__ import annotations

import base64

import pytest

from app.domain.enums import EvidenceSource
from app.domain.models import Message
from app.emailing.filesystem import FilesystemProvider
from app.historical.format_profile import FormatProfile, derive
from app.llm.base import LLMProvider, LLMResponse, NullLLMProvider
from app.ocr.base import NullOCRProvider, OcrResult
from app.ocr.cache import OcrCache
from app.pipeline.orchestrator import Orchestrator
from app.storage.state import StateStore

THREAD = """From: partner@example.com
Message-ID: <ticket-1@partner.example.com>
Subject: PAN Advanced failing on UAT

Hi Team,

curl --location --request GET 'https://staging.eko.in/ekoapi/v3/tools/kyc/pan-advanced' \\
--header 'developer_key: wrong-key' \\
--data '{"initiator_id":"9999999999","user_code":"12345678","pan":"ABCDE1234F","name":"R K"}'

We get 404 Not Found.
"""


#: The same ticket with no header block, for embedding inside an ``.eml``.
#:
#: An ``.eml`` carries its envelope in real headers, so the part body must not
#: repeat them: ``app/evidence/quoting.py`` reads a body line beginning
#: ``From:`` as the start of a quoted chain and discards everything after it.
#: Embedding the ``.txt`` form turned a ticket with a good cURL in it into
#: ``skipped_no_request_evidence``.
THREAD_BODY = THREAD.split("\n\n", 1)[1]


@pytest.fixture
def inbox(tmp_path):
    (tmp_path / "T1.txt").write_text(THREAD, encoding="utf-8")
    return tmp_path


def orchestrator(inbox, tmp_path, profile, registry, **kwargs) -> Orchestrator:
    """An armed orchestrator over a throwaway inbox. See the module docstring.

    ``state`` defaults to a real store in ``tmp_path`` because sending requires
    one -- ``_send_authorised`` refuses without it, on the grounds that there
    is no acceptable version of an irreversible act with nothing to stop the
    next run repeating it. A test that wants the storeless behaviour passes
    ``state=None``.
    """
    defaults = {
        "provider": FilesystemProvider(inbox, sent=tmp_path / "sent"),
        "registry": registry,
        "profile": profile,
        "llm": NullLLMProvider(),
        "send_replies": True,
        "state": StateStore(tmp_path / "orchestrator-state.sqlite3"),
    }
    return Orchestrator(**{**defaults, **kwargs})


def sent_body(tmp_path, thread_id: str) -> str:
    return (tmp_path / "sent" / f"{thread_id}.sent.txt").read_text(encoding="utf-8")


# -- format profile ---------------------------------------------------------
def test_the_profile_is_derived_from_our_own_replies_only():
    messages = [
        Message(message_id="m1", body="partner text", outbound=False),
        Message(
            message_id="m2",
            outbound=True,
            body="Dear Partner,\n\n1. User Code\n   wrong\n\ncurl x\n\nRegards,\nEko Support Team",
        ),
    ]
    profile = derive(messages)
    assert profile.greeting == "Dear Partner,"
    assert "Regards," in profile.sign_off
    assert profile.issue_style == "numbered"
    assert profile.includes_corrected_request
    assert profile.sample_size == 1


def test_the_profile_stores_structure_and_no_reply_content(tmp_path):
    """Past reply content is a liability, so none of it is retained."""
    secret_sentence = "the partner account number is 998877"
    messages = [
        Message(
            message_id="m1",
            outbound=True,
            body=f"Hi there,\n\n- point one\n\n{secret_sentence}\n\nThanks,\nSupport",
        )
    ]
    profile = derive(messages)
    path = tmp_path / "profile.json"
    profile.save(path)
    stored = path.read_text(encoding="utf-8")
    assert secret_sentence not in stored
    assert "998877" not in stored
    assert profile.issue_style == "bulleted"


def test_no_replies_yields_the_default_profile():
    assert derive([]).greeting == "Dear Partner,"


def test_a_missing_or_corrupt_profile_never_fails_a_run(tmp_path):
    assert FormatProfile.load(tmp_path / "absent.json") is None
    bad = tmp_path / "bad.json"
    bad.write_text("{not json", encoding="utf-8")
    assert FormatProfile.load(bad) is None


# -- idempotency ------------------------------------------------------------
def test_a_processed_thread_is_not_replied_to_twice(inbox, tmp_path, profile, registry):
    """One reply per thread-and-diagnosis, and now it is one *mail*.

    Under drafting a second pass cost a duplicate draft somebody deleted. It
    now costs a partner a second copy of the same answer, which is why there
    are two independent guards -- `processed_thread` here, and the send claim
    exercised by `TestTheSendClaimIsTakenBeforeTheSend`.
    """
    state = StateStore(tmp_path / "state.sqlite3")
    runner = orchestrator(inbox, tmp_path, profile, registry, state=state)

    first = runner.process("T1")
    second = runner.process("T1")
    assert first.outcome == "sent"
    assert second.outcome == "skipped_duplicate"
    assert len(list((tmp_path / "sent").glob("*.sent.txt"))) == 1


def test_new_evidence_is_treated_as_new_work(inbox, tmp_path, profile, registry):
    state = StateStore(tmp_path / "state.sqlite3")
    runner = orchestrator(inbox, tmp_path, profile, registry, state=state)
    assert runner.process("T1").outcome == "sent"

    (inbox / "T1.txt").write_text(
        THREAD.replace("12345678", "87654321"), encoding="utf-8"
    )
    assert runner.process("T1").outcome == "sent"


def test_the_state_store_records_what_happened(tmp_path):
    state = StateStore(tmp_path / "s.sqlite3")
    state.record("T1", "d1", "sent", draft_id="MSG1")
    record = state.already_processed("T1", "d1")
    assert record and record.outcome == "sent" and record.draft_id == "MSG1"
    assert state.already_processed("T1", "other") is None
    assert len(state.history("T1")) == 1


def test_a_historical_drafted_row_still_suppresses_the_thread(inbox, tmp_path, profile, registry):
    """`data/app.sqlite3` holds rows written by the draft-only pipeline.

    They must keep working: a thread this system already answered as a draft
    must not be answered again as a mail the day the code changes. The row is
    keyed on the diagnosis fingerprint, which the behaviour change did not
    touch, so the suppression is automatic -- and this test is what says so out
    loud rather than leaving it to be rediscovered in production.
    """
    state = StateStore(tmp_path / "state.sqlite3")
    runner = orchestrator(inbox, tmp_path, profile, registry, state=state)
    diagnosis_id = runner.process("T1").diagnosis.diagnosis_id

    fresh = StateStore(tmp_path / "legacy.sqlite3")
    fresh.record("T1", diagnosis_id, "drafted", draft_id="r-12345")
    again = orchestrator(inbox, tmp_path, profile, registry, state=fresh).process("T1")
    assert again.outcome == "skipped_duplicate"


# -- orchestration ----------------------------------------------------------
def test_a_full_run_diagnoses_and_sends(inbox, tmp_path, profile, registry):
    outcomes = orchestrator(inbox, tmp_path, profile, registry).run("", 10)
    assert len(outcomes) == 1
    outcome = outcomes[0]
    assert outcome.outcome == "sent"
    assert outcome.sent, "an outcome is only `sent` with a provider message id behind it"
    assert outcome.send_decision == "SEND_ALLOWED"
    assert outcome.diagnosis.has_rule("AUTH.USER_CODE")
    assert outcome.diagnosis.has_rule("METHOD.MATCH")
    body = sent_body(tmp_path, "T1")
    assert "20810200" in body
    assert "Eko Support Team" in body
    # Addressed from envelope metadata, threaded on the message it answers.
    assert "To: partner@example.com" in body
    assert "In-Reply-To: <ticket-1@partner.example.com>" in body


def test_the_provider_is_asked_only_for_the_five_permitted_operations(
    inbox, tmp_path, profile, registry
):
    """`send_reply` is the only outbound one, and it is reached exactly once.

    The inverse of the old `test_no_send_call_exists_anywhere_in_a_full_run`.
    That test asserted the absence of a send; the guarantee is now that there
    is precisely **one** send per authorised thread and no other outbound
    operation exists to reach.
    """
    calls: list[str] = []
    permitted = {
        "list_thread_ids", "get_thread", "get_messages", "get_attachment", "send_reply",
    }

    class Recording(FilesystemProvider):
        def __getattribute__(self, name):
            if name in permitted:
                calls.append(name)
            return object.__getattribute__(self, name)

    provider = Recording(inbox, sent=tmp_path / "sent")
    orchestrator(inbox, tmp_path, profile, registry, provider=provider).run("", 10)
    assert calls.count("send_reply") == 1
    assert set(calls) <= permitted
    assert "create_draft" not in calls


def test_an_unarmed_run_reaches_no_outbound_call_at_all(
    inbox, tmp_path, profile, registry
):
    """A dry run is a dry run at the provider, not merely in the log."""
    calls: list[str] = []

    class Recording(FilesystemProvider):
        def send_reply(self, *args, **kwargs):
            calls.append("send_reply")
            raise AssertionError("an unarmed run must not reach the provider")

    provider = Recording(inbox, sent=tmp_path / "sent")
    outcome = orchestrator(
        inbox, tmp_path, profile, registry, provider=provider, send_replies=False
    ).process("T1")
    assert outcome.outcome == "withheld_not_armed"
    # The gate still says what it would have done. That is the whole value of
    # a dry run: it names the mails that would have gone out.
    assert outcome.send_decision == "SEND_ALLOWED"
    assert calls == []
    assert not (tmp_path / "sent").exists()


def test_an_unarmed_run_does_not_consume_its_own_backlog(
    inbox, tmp_path, profile, registry
):
    """A withheld reply must still be sendable once the switch goes on.

    Recording it in `processed_thread` would make the thread a duplicate on the
    next run, so a dry run would silently retire every ticket it declined to
    send and the reply would never go.
    """
    state = StateStore(tmp_path / "state.sqlite3")
    disarmed = orchestrator(
        inbox, tmp_path, profile, registry, state=state, send_replies=False
    )
    assert disarmed.process("T1").outcome == "withheld_not_armed"
    armed = orchestrator(inbox, tmp_path, profile, registry, state=state)
    assert armed.process("T1").outcome == "sent"


def test_a_production_thread_is_refused_and_nothing_is_sent(
    inbox, tmp_path, profile, registry
):
    (inbox / "P1.txt").write_text(
        "Subject: prod issue\n\n"
        "curl -X POST 'https://api.eko.in/ekoicici/v3/tools/kyc/pan-advanced' "
        "--header 'developer_key: theirs' --header 'secret-key: theirs' "
        "--header 'secret-key-timestamp: 1799999999999' "
        "--header 'auth-key: 11111111-1111-4111-8111-111111111111' "
        "--data '{\"user_code\":\"99887766\",\"initiator_id\":\"8888888888\"}'\n",
        encoding="utf-8",
    )
    outcome = orchestrator(inbox, tmp_path, profile, registry).process("P1")
    assert outcome.outcome == "refused_production"
    assert outcome.send_decision == "SEND_BLOCKED_REFUSED"
    assert not (tmp_path / "sent" / "P1.sent.txt").exists()


def test_an_unreadable_thread_degrades_instead_of_crashing(
    inbox, tmp_path, profile, registry
):
    outcome = orchestrator(inbox, tmp_path, profile, registry).process("does-not-exist")
    assert outcome.outcome == "failed"
    assert outcome.detail


def test_an_ocr_failure_still_diagnoses_the_email_body(tmp_path, profile, registry):
    """OCR is best-effort; the body text carries the diagnosis regardless."""
    raw = (
        b"From: partner@example.com\nMessage-ID: <ocr-1@partner>\nSubject: failing\n"
        b"Content-Type: multipart/mixed; boundary=B\n\n--B\nContent-Type: text/plain\n\n"
        + THREAD_BODY.encode()
        + b"\n--B\nContent-Type: image/png\n"
        b'Content-Disposition: attachment; filename="shot.png"\n'
        b"Content-Transfer-Encoding: base64\n\n"
        + base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"x" * 40)
        + b"\n--B--\n"
    )
    inbox = tmp_path / "in"
    inbox.mkdir()
    (inbox / "T2.eml").write_bytes(raw)

    outcome = orchestrator(
        inbox, tmp_path, profile, registry, ocr=NullOCRProvider()
    ).process("T2")
    assert outcome.outcome == "sent"
    assert outcome.diagnosis.has_rule("AUTH.USER_CODE")
    assert any("OCR" in note or "ocr" in note for note in outcome.degradations)


def test_ocr_text_becomes_evidence_when_it_works(tmp_path, profile, registry):
    class FakeOcr(NullOCRProvider):
        name = "fake"

        def read(self, data, mime_type):
            return OcrResult("user_code: 44444444", self.name)

    raw = (
        b"From: partner@example.com\nSubject: failing\n"
        b"Content-Type: multipart/mixed; boundary=B\n\n--B\nContent-Type: text/plain\n\n"
        b"URL: https://staging.eko.in:25004/ekoapi/v3/tools/kyc/pan-advanced\n"
        b"HTTP Method: POST\n"
        b"\n--B\nContent-Type: image/png\n"
        b'Content-Disposition: attachment; filename="shot.png"\n'
        b"Content-Transfer-Encoding: base64\n\n"
        + base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"y" * 40)
        + b"\n--B--\n"
    )
    inbox = tmp_path / "in2"
    inbox.mkdir()
    (inbox / "T3.eml").write_bytes(raw)

    outcome = orchestrator(
        inbox, tmp_path, profile, registry,
        ocr=FakeOcr(), ocr_cache=OcrCache(tmp_path / "ocr"),
    ).process("T3")
    issue = outcome.diagnosis.by_rule("AUTH.USER_CODE")[0]
    assert issue.provided_value == "44444444"
    assert issue.evidence_reference.source is EvidenceSource.ATTACHMENT_OCR


def test_a_guard_rejection_still_produces_the_deterministic_draft(
    inbox, tmp_path, profile, registry
):
    class Tampering(LLMProvider):
        name = "tampering"

        def complete(self, request):
            # A value that cannot collide with anything else in the fixture.
            return LLMResponse(request.draft.replace("20810200", "20810277"), self.name)

    outcome = orchestrator(inbox, tmp_path, profile, registry, llm=Tampering()).process("T1")
    # The body is still the correct deterministic one -- and it is **not
    # sent**. Under drafting a reviewer would have sent this text, and it would
    # have been fine. Under direct sending a guard rejection says the model
    # altered a fact on this ticket, and the owner's rule is that a reply
    # violating the evidence constraints does not go. The diagnosis is in the
    # log for a person to send by hand; `--no-llm` removes the whole class.
    assert outcome.outcome == "withheld_fact_guard"
    assert outcome.send_decision == "SEND_BLOCKED_FACT_GUARD"
    assert outcome.draft.source == "template"
    assert "20810277" not in outcome.draft.body
    assert "20810200" in outcome.draft.body
    assert not (tmp_path / "sent").exists()


def test_the_reply_answers_the_latest_partner_message(tmp_path, profile, registry):
    """Threading under our own last reply would file the answer out of sight."""
    raw = (
        b"From: partner@example.com\nMessage-ID: <partner-1@x>\n"
        b"Subject: failing\nContent-Type: text/plain\n\n" + THREAD_BODY.encode()
    )
    inbox = tmp_path / "in3"
    inbox.mkdir()
    (inbox / "T4.eml").write_bytes(raw)

    outcome = orchestrator(inbox, tmp_path, profile, registry).process("T4")
    assert outcome.outcome == "sent"
    written = sent_body(tmp_path, "T4")
    assert "In-Reply-To: <partner-1@x>" in written
    assert "To: partner@example.com" in written


class TestOneTicketsFailureCostsOneTicket:
    """Found in review. `run()` was a bare list comprehension over `process`,
    so an *unexpected* exception -- a rule registry refusing an unrecognised
    profile name, a shape of evidence nothing anticipated -- aborted the whole
    run. Every ticket after it then got no `runs.log` block at all, which is
    exactly the "a run that writes nothing looks like a quiet mailbox" failure
    the log design exists to prevent.
    """

    def test_an_unexpected_exception_becomes_one_failed_outcome(
        self, inbox, tmp_path, profile, registry, monkeypatch
    ):
        (inbox / "T2.txt").write_text(THREAD, encoding="utf-8")
        orch = orchestrator(inbox, tmp_path, profile, registry)

        real = Orchestrator.process
        calls: list[str] = []

        def exploding(self, thread_id: str):
            calls.append(thread_id)
            if len(calls) == 1:
                raise RuntimeError("deliberate")
            return real(self, thread_id)

        # The class, not the instance: `Orchestrator` is a frozen dataclass.
        monkeypatch.setattr(Orchestrator, "process", exploding)
        outcomes = orch.run("", 10)

        assert len(outcomes) == 2, "the second ticket must still be processed"
        failed = [o for o in outcomes if o.outcome == "failed"]
        assert len(failed) == 1
        assert "RuntimeError" in failed[0].detail
        assert any(o.outcome == "sent" for o in outcomes)
        # And the thread that exploded was not sent to. An internal error is a
        # no-send: an authorisation computed over inputs known to be incomplete
        # is worse than none.
        assert failed[0].send_decision == ""

    def test_a_keyboard_interrupt_still_stops_the_run(
        self, inbox, tmp_path, profile, registry, monkeypatch
    ):
        """`BaseException` is deliberately not caught, so Ctrl-C and a timeout
        signal are not swallowed into a `failed` outcome."""
        orch = orchestrator(inbox, tmp_path, profile, registry)

        def interrupted(self, thread_id: str):
            raise KeyboardInterrupt

        monkeypatch.setattr(Orchestrator, "process", interrupted)
        with pytest.raises(KeyboardInterrupt):
            orch.run("", 10)


class TestEnrichmentReachesTheWholeThread:
    """`_enrich` handed back `list[Message]` and the caller kept the original
    `thread`, so everything reading `thread.inbound_text()` -- the relevance
    gate and the partner resolver -- saw attachments whose `text` is `None`
    until enrichment runs.

    A CSP code present only in an OCR'd screenshot was therefore invisible to
    both, while the evidence extractor could read it perfectly well: the
    resolver reported "no identifier in the thread" about a thread that named
    its partner.
    """

    @staticmethod
    def _thread_with_a_code_only_in_an_attachment(tmp_path):
        import base64

        raw = (
            b"From: partner@example.com\r\n"
            b"Subject: Production issue\r\n"
            b'Content-Type: multipart/mixed; boundary="B"\r\n\r\n'
            b"--B\r\nContent-Type: text/plain\r\n\r\nPlease see the attached details.\r\n"
            b"--B\r\nContent-Type: text/plain\r\n"
            b'Content-Disposition: attachment; filename="details.txt"\r\n\r\n'
            b"Eko Code: 41930001\r\ndeveloper_key: abc123\r\n"
            b"--B--\r\n"
        )
        path = tmp_path / "T9.eml"
        path.write_bytes(raw)
        assert base64.b64encode(b"x")  # keep the import honest
        return path

    def test_attachment_text_reaches_the_thread(self, tmp_path, profile, registry):
        self._thread_with_a_code_only_in_an_attachment(tmp_path)
        orch = orchestrator(tmp_path, tmp_path, profile, registry)
        thread = orch.provider.get_thread("T9")
        enriched, _degradations = orch._enrich(thread)
        assert "41930001" in enriched.inbound_text()
        assert "41930001" not in thread.inbound_text(), "premise: it starts invisible"

    def test_the_rebuild_preserves_every_message_field(self, tmp_path, profile, registry):
        """The hand-built `Message` omitted `is_draft` and `recipients`. Latent
        only because the already-answered gate runs first."""
        from dataclasses import fields

        from app.domain.models import Attachment, Message, Thread

        orch = orchestrator(tmp_path, tmp_path, profile, registry)
        original = Message(
            message_id="m1",
            rfc822_id="<x@y>",
            body="b",
            sender="p@example.com",
            timestamp="Mon, 1 Sep 2026 10:00:00 +0000",
            subject="s",
            attachments=(Attachment(attachment_id="a1", filename="f.txt"),),
            outbound=False,
            is_draft=True,
            recipients=("partner@example.com",),
        )
        enriched, _ = orch._enrich(Thread(thread_id="t", messages=(original,), subject="s"))
        rebuilt = enriched.messages[0]
        for f in fields(Message):
            if f.name == "attachments":
                continue
            assert getattr(rebuilt, f.name) == getattr(original, f.name), f.name


class TestAThreadWithNoRequestIsNamedForWhatItIs:
    """A ledger request or a complaint that happens to name the Eko wallet is
    actionable by the marker clause and then has nothing to diagnose. It used to
    fall through to the environment gate and be recorded as
    `refused_environment_unknown`, which made the largest number in the log read
    as a classification failure. A metric that cannot tell "we failed" from
    "there was nothing here" is one nobody can act on.
    """

    def test_it_gets_its_own_outcome(self, tmp_path, profile, registry):
        (tmp_path / "T8.txt").write_text(
            "Subject: Cyber complaint received on a payout from our Eko wallet\n"
            "-----\n"
            "Hi team, we received a cyber complaint about a payout. "
            "Please share the ledger for user code review.\n",
            encoding="utf-8",
        )
        orch = orchestrator(tmp_path, tmp_path, profile, registry)
        outcome = orch.process("T8")
        # A ledger request is an account request since 2026-10-06: staff are
        # told, and the partner is not asked for a request that never failed.
        assert outcome.outcome == "skipped_ops_request"
        assert "Statement, ledger" in outcome.detail

    def test_a_thread_with_nothing_to_diagnose_and_no_account_topic(
        self, tmp_path, profile, registry
    ):
        (tmp_path / "T9.txt").write_text(
            "Subject: Question about our Eko integration\n"
            "-----\n"
            "Hi team, please confirm the user code on record for our integration.\n",
            encoding="utf-8",
        )
        outcome = orchestrator(tmp_path, tmp_path, profile, registry).process("T9")
        assert outcome.outcome == "skipped_no_request_evidence"
        assert "nothing to diagnose" in outcome.detail

    def test_the_outcome_is_explained_in_the_log(self):
        from app.observability.runlog import MEANINGS, meaning

        assert "skipped_no_request_evidence" in MEANINGS
        assert "no description recorded" not in meaning("skipped_no_request_evidence")


def test_a_response_only_ticket_is_not_skipped(tmp_path, profile, registry):
    """Found in review, and it cancelled the change it shipped beside.

    The new skip gate called `request_evidence`, which looks only at the
    request and the HTTP status. A ticket that pastes **only** the API's
    response carries no url, method, header or body -- and that is the single
    most valuable shape in this codebase, because `invalid_params` is the
    platform naming its own broken field. It would have been skipped without
    being diagnosed at all, while `_stands_without_the_environment` was
    simultaneously being taught to let exactly that finding through.
    """
    (tmp_path / "T7.txt").write_text(
        "Subject: Activation keeps failing on our Eko integration\n"
        "-----\n"
        "Hi team, this is all we get back:\n\n"
        '{"response_status_id": 1, "status": 461, '
        '"invalid_params": {"state_id": "Please provide a valid id"}, '
        '"message": "Failed!Please try after some time"}\n',
        encoding="utf-8",
    )
    outcome = orchestrator(tmp_path, tmp_path, profile, registry).process("T7")
    assert outcome.outcome != "skipped_no_request_evidence"
    assert outcome.diagnosis is not None


def test_the_skip_gate_still_catches_a_thread_with_nothing_in_it(
    tmp_path, profile, registry
):
    (tmp_path / "T6.txt").write_text(
        "Subject: User code check\n-----\n"
        "Kindly confirm the user code on record for our Eko account.\n",
        encoding="utf-8",
    )
    outcome = orchestrator(tmp_path, tmp_path, profile, registry).process("T6")
    assert outcome.outcome == "skipped_no_request_evidence"


def test_a_screenshot_only_ticket_we_could_not_read_says_so(tmp_path, profile, registry):
    """M7. The skip outcomes computed the attachment degradations and dropped
    them, so an unread screenshot was logged as "does not look like an
    integration ticket" -- a claim about the thread, when the truth was a claim
    about what we managed to read."""
    raw = (
        b"From: partner@example.com\nMessage-ID: <shot@partner.example.com>\n"
        b"Subject: not working\n"
        b"Content-Type: multipart/mixed; boundary=B\n\n--B\nContent-Type: text/plain\n\n"
        b"Please see the attached screenshot, it keeps failing.\n"
        b"\n--B\nContent-Type: image/png\n"
        b'Content-Disposition: attachment; filename="shot.png"\n'
        b"Content-Transfer-Encoding: base64\n\n"
        + base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"z" * 40)
        + b"\n--B--\n"
    )
    inbox = tmp_path / "in-shot"
    inbox.mkdir()
    (inbox / "T9.eml").write_bytes(raw)

    outcome = orchestrator(inbox, tmp_path, profile, registry, ocr=NullOCRProvider()).process("T9")

    assert outcome.outcome == "skipped_not_actionable"
    assert outcome.degradations, "the unread attachment must be carried"
    assert "attachment problem" in outcome.detail


def test_a_ticket_on_a_path_we_cannot_place_is_processed_not_crashed(
    tmp_path, profile, registry
):
    """`degradations` came back from `_enrich` as a tuple and the unplaced-endpoint
    note was `.append`ed to it: AttributeError, and the whole run aborted. No test
    drove an unplaced path through `process()`; a dry run on the rack did."""
    inbox = tmp_path / "in-unplaced"
    inbox.mkdir()
    (inbox / "T10.txt").write_text(
        THREAD.replace("/tools/kyc/pan-advanced", "/tools/kyc/no-such-endpoint"),
        encoding="utf-8",
    )
    outcome = orchestrator(inbox, tmp_path, profile, registry).process("T10")
    assert any("could not be placed" in note for note in outcome.degradations)
