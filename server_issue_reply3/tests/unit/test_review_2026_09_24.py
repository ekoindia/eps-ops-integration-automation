"""Regressions for the twelve pipeline findings of the 2026-09-24 review.

One section per finding, named for it, because each is a path by which a
partner got nothing and no queue said so -- or, for the bulk audit, got a mail
no gate had actually approved. Every test here failed before its fix.
"""

from __future__ import annotations

import base64
import io
import json
import sqlite3
import sys
import urllib.error
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from app.config.settings import Settings
from app.domain.errors import ProviderError
from app.domain.models import Message, Thread
from app.emailing.base import AmbiguousSend
from app.emailing.filesystem import FilesystemProvider
from app.emailing.gmail import GmailProvider
from app.llm.base import NullLLMProvider
from app.ocr.base import NullOCRProvider, OcrResult
from app.pipeline import orchestrator as orchestrator_module
from app.pipeline.orchestrator import Orchestrator
from app.pipeline.question import Fact, QuestionKind, Resolution
from app.storage.state import (
    KIND_DOCUMENTATION_ANSWER,
    KIND_INFORMATION_REQUEST,
    SendState,
    StateStore,
)
from tests.unit.probe_support import STAGING_CREDS

ROOT = Path(__file__).resolve().parents[2]

PAN_TICKET = """From: partner@example.com
Message-ID: <ticket@partner.example.com>
Subject: PAN Advanced failing on UAT

curl --location --request GET 'https://staging.eko.in/ekoapi/v3/tools/kyc/pan-advanced' \\
--header 'developer_key: wrong-key' \\
--data '{"initiator_id":"9999999999","user_code":"12345678","pan":"ABCDE1234F","name":"R K"}'

We get 404 Not Found.
"""


@pytest.fixture
def settings() -> Settings:
    return Settings.from_mapping(
        {
            "STAGING_BASE_HOST": "staging.eko.in",
            **{f"STAGING_{k.upper()}": v for k, v in STAGING_CREDS.items()},
        }
    )


def _inbox(tmp_path: Path, **tickets: str) -> Path:
    inbox = tmp_path / "inbox"
    inbox.mkdir(exist_ok=True)
    for thread_id, text in tickets.items():
        (inbox / f"{thread_id}.txt").write_text(text, encoding="utf-8")
    return inbox


def _sent(tmp_path: Path) -> list[Path]:
    return sorted((tmp_path / "sent").glob("*.sent.txt"))


def _age_everything(store: StateStore, *, hours: int = 24) -> None:
    when = (datetime.now(UTC) - timedelta(hours=hours)).isoformat()
    with sqlite3.connect(store.path) as connection:
        connection.execute("UPDATE processed_thread SET processed_at = ?", (when,))
        connection.commit()


class Refusing(FilesystemProvider):
    """Gmail refusing `messages/send` a set number of times, then accepting."""

    def __init__(self, *args, refusals: int = 1, **kwargs):
        super().__init__(*args, **kwargs)
        self.refusals = refusals
        self.calls = 0

    def send_reply(self, *args, **kwargs):
        self.calls += 1
        if self.calls <= self.refusals:
            raise ProviderError("Gmail /messages/send was refused (HTTP 403)")
        return super().send_reply(*args, **kwargs)


def _runner(tmp_path, profile, registry, provider, state) -> Orchestrator:
    return Orchestrator(
        provider=provider,
        registry=registry,
        profile=profile,
        llm=NullLLMProvider(),
        send_replies=True,
        state=state,
    )


# -- 1. a confirmed send failure is retried, and visible until it resolves ----
def test_a_confirmed_send_failure_is_retried_by_the_next_run(tmp_path, profile, registry):
    inbox = _inbox(tmp_path, T1=PAN_TICKET)
    state = StateStore(tmp_path / "state.sqlite3")
    provider = Refusing(inbox, sent=tmp_path / "sent", refusals=1)

    first = _runner(tmp_path, profile, registry, provider, state).process("T1")
    assert first.outcome == "send_failed"
    backlog = state.sends_needing_a_human()
    assert [(r.thread_id, r.status, r.attempts) for r in backlog] == [
        ("T1", SendState.FAILED, 1)
    ], "a refused reply is a partner with nothing, until the retry lands"

    second = _runner(tmp_path, profile, registry, provider, state).process("T1")
    assert second.outcome == "sent"
    assert len(_sent(tmp_path)) == 1
    assert state.sends_needing_a_human() == []


def test_a_reply_refused_twice_stops_and_stays_on_the_backlog(tmp_path, profile, registry):
    inbox = _inbox(tmp_path, T1=PAN_TICKET)
    state = StateStore(tmp_path / "state.sqlite3")
    provider = Refusing(inbox, sent=tmp_path / "sent", refusals=99)

    outcomes = [
        _runner(tmp_path, profile, registry, provider, state).process("T1").outcome
        for _ in range(3)
    ]
    assert outcomes == ["send_failed", "send_failed", "skipped_duplicate"]
    assert provider.calls == 2, "claim_send's budget, and not one attempt more"
    assert [(r.status, r.attempts) for r in state.sends_needing_a_human()] == [
        (SendState.FAILED, 2)
    ]


def test_an_ambiguous_send_is_still_never_retried(tmp_path, profile, registry):
    class Timing(FilesystemProvider):
        calls = 0

        def send_reply(self, *args, **kwargs):
            Timing.calls += 1
            raise AmbiguousSend("Gmail did not answer")

    inbox = _inbox(tmp_path, T1=PAN_TICKET)
    state = StateStore(tmp_path / "state.sqlite3")
    provider = Timing(inbox, sent=tmp_path / "sent")
    first = _runner(tmp_path, profile, registry, provider, state).process("T1")
    second = _runner(tmp_path, profile, registry, provider, state).process("T1")
    assert (first.outcome, second.outcome) == ("send_result_unknown", "skipped_duplicate")
    assert Timing.calls == 1


# -- 2. every call in a bulk audit passes the gate ---------------------------
def test_a_production_call_among_staging_calls_is_not_sent(tmp_path, registry, settings):
    """The fused context was staging, so no production check ever ran."""
    staging = "https://staging.eko.in:25004/ekoapi/v3"
    production = "https://api.eko.in:25002/ekoicici/v3"
    paths = [(e.method, e.path) for e in registry.endpoints() if "{" not in e.path][:3]

    def call(heading, base, method, path):
        return (
            f"{heading}\n\ncurl --location --request {method} '{base}{path}' "
            "--header 'developer_key: wrong-key'\n\n"
            'Response:\n{"status": 461, "message": "Failed"}\n\n'
        )

    body = "Hi,\n\n" + "".join(
        call(f"{n}) call", production if n == 1 else staging, method, path)
        for n, (method, path) in enumerate(paths, 1)
    )
    inbox = _inbox(tmp_path, T1=f"From: partner@example.com\nMessage-ID: <a@p>\n\n{body}")
    state = StateStore(tmp_path / "state.sqlite3")
    outcome = Orchestrator(
        provider=FilesystemProvider(inbox, sent=tmp_path / "sent"),
        registry=registry,
        profile=settings.staging_profile(),
        llm=NullLLMProvider(),
        send_replies=True,
        state=state,
        settings=settings,
    ).process("T1")

    # The production call is still never sent. Since 2026-10-06 an unknown
    # partner blocks only a correction of their own credential, so a call with
    # nothing proven to correct is held by that gate instead.
    assert outcome.send_decision in (
        "SEND_BLOCKED_PARTNER_UNRESOLVED",
        "SEND_BLOCKED_NOTHING_TO_CORRECT",
    )
    assert outcome.send_reason.startswith("call 1 (")
    assert [r.outcome for r in state.history("T1")] in (
        ["withheld_partner_unresolved"],
        ["withheld_nothing_to_correct"],
    )
    assert _sent(tmp_path) == []


# -- 3. the cron path isolates each thread and always writes its log ---------
def _load_run_pipeline():
    sys.path.insert(0, str(ROOT / "scripts"))
    import run_pipeline

    return run_pipeline


def test_the_cron_path_costs_one_ticket_per_failure(tmp_path, profile, registry):
    from app.observability.runlog import RunLog

    run_pipeline = _load_run_pipeline()
    inbox = _inbox(tmp_path, A=PAN_TICKET, B=PAN_TICKET, C=PAN_TICKET)

    class Boom(FilesystemProvider):
        def get_thread(self, thread_id):
            if thread_id == "B":
                raise ValueError("a shape nothing anticipated")
            return super().get_thread(thread_id)

    orchestrator = Orchestrator(
        provider=Boom(inbox, sent=tmp_path / "sent"), registry=registry, profile=profile
    )
    log = RunLog.open(tmp_path / "runs.log")
    outcomes = run_pipeline._timed_run(orchestrator, "", 10, log)
    assert [o.outcome for o in outcomes][1] == "failed"
    assert len(outcomes) == 3


def test_the_run_log_is_written_even_when_the_run_dies(tmp_path, monkeypatch):
    run_pipeline = _load_run_pipeline()
    configured = Settings.from_mapping(
        {
            "STAGING_BASE_HOST": "staging.eko.in",
            **{f"STAGING_{k.upper()}": v for k, v in STAGING_CREDS.items()},
            "DB_PATH": str(tmp_path / "state" / "state.sqlite3"),
        }
    )

    class Orch:
        class partners:
            @staticmethod
            def close():
                return None

    def dies(orchestrator, query, limit, run_log):
        raise RuntimeError("something nobody anticipated")

    monkeypatch.setattr(run_pipeline.Settings, "load", staticmethod(lambda _env: configured))
    monkeypatch.setattr(run_pipeline, "configure", lambda *a, **k: None)
    monkeypatch.setattr(run_pipeline.factory, "build", lambda *a, **k: Orch())
    monkeypatch.setattr(run_pipeline, "_timed_run", dies)
    log_path = tmp_path / "runs.log"
    monkeypatch.setattr(sys, "argv", ["run_pipeline.py", "--run-log", str(log_path)])

    with pytest.raises(RuntimeError):
        run_pipeline.main()
    text = log_path.read_text(encoding="utf-8")
    assert "ABORTED" in text and "unexpected RuntimeError" in text


# -- 4 and 9. only a person's sent reply closes a thread ---------------------
class Scripted(FilesystemProvider):
    """A thread with extra messages appended, as Gmail would list them."""

    extra: tuple[Message, ...] = ()

    def get_thread(self, thread_id):
        thread = super().get_thread(thread_id)
        return replace(thread, messages=thread.messages + self.extra)


def _withheld_thread(tmp_path, profile, registry):
    inbox = _inbox(tmp_path, T1=PAN_TICKET)
    state = StateStore(tmp_path / "state.sqlite3")
    state.record("T1", "d-old", "withheld_ambiguous_diagnosis")
    _age_everything(state)
    provider = Scripted(inbox, sent=tmp_path / "sent")
    return state, provider, Orchestrator(
        provider=provider, registry=registry, profile=profile, state=state
    )


def _ours(message_id: str, **kwargs) -> Message:
    return Message(
        message_id=message_id,
        body="Hi, looking into it",
        sender="eps.support@eko.co.in",
        outbound=True,
        recipients=("partner@example.com",),
        **kwargs,
    )


def test_an_unsent_draft_does_not_close_a_waiting_thread(tmp_path, profile, registry):
    state, provider, orchestrator = _withheld_thread(tmp_path, profile, registry)
    provider.extra = (_ours("draft-1", is_draft=True),)
    assert orchestrator.process("T1").outcome == "skipped_already_answered"
    assert [r.outcome for r in state.history("T1")] == ["withheld_ambiguous_diagnosis"]
    assert [r.thread_id for r in state.withholds_needing_a_human()] == ["T1"]


def test_our_own_ask_does_not_close_a_waiting_thread(tmp_path, profile, registry):
    state, provider, orchestrator = _withheld_thread(tmp_path, profile, registry)
    assert state.claim_information_request("T1", trigger_code="x").granted
    state.record_information_sent("T1", "gmail-ask-1")
    provider.extra = (_ours("gmail-ask-1"),)
    assert orchestrator.process("T1").outcome == "skipped_already_answered"
    assert [r.outcome for r in state.history("T1")] == ["withheld_ambiguous_diagnosis"]


def test_a_person_s_sent_reply_still_closes_it(tmp_path, profile, registry):
    state, provider, orchestrator = _withheld_thread(tmp_path, profile, registry)
    provider.extra = (_ours("gmail-by-priya"),)
    orchestrator.process("T1")
    assert state.history("T1")[-1].outcome == "closed_answered_by_person"
    assert state.closed_thread_counts() == {"closed_answered_by_person": 1}


def test_closed_counts_agree_with_the_thread_totals(tmp_path):
    """A closed thread we had asked is counted as asked, in both places."""
    store = StateStore(tmp_path / "state.sqlite3")
    store.record("t1", "d1", "withheld_ambiguous_diagnosis")
    store.claim_information_request("t1", trigger_code="x")
    store.record_information_sent("t1", "m1")
    _age_everything(store, hours=48)
    assert store.close_if_waiting("t1", "closed_answered_by_person", "x")
    assert store.thread_totals().closed == 0
    assert store.closed_thread_counts() == {}


# -- 5. an ask older than the latest decision does not hide the thread --------
def _stamp(store: StateStore, table: str, column: str, hours: int, where: str = "") -> None:
    when = (datetime.now(UTC) - timedelta(hours=hours)).isoformat()
    with sqlite3.connect(store.path) as connection:
        connection.execute(f"UPDATE {table} SET {column} = ? {where}", (when,))
        connection.commit()


def test_a_partner_withheld_again_after_answering_our_ask_is_waiting(tmp_path):
    store = StateStore(tmp_path / "state.sqlite3")
    store.record("t1", "d1", "withheld_partner_unresolved")
    store.claim_information_request("t1", trigger_code="partner_unresolved")
    store.record_information_sent("t1", "m-ask")
    store.record("t1", "d2", "withheld_credential_lookup_unavailable")
    _stamp(store, "processed_thread", "processed_at", 72, "WHERE diagnosis_id = 'd1'")
    _stamp(store, "information_request", "updated_at", 48)
    _stamp(store, "processed_thread", "processed_at", 24, "WHERE diagnosis_id = 'd2'")
    waiting = store.withholds_needing_a_human()
    assert [(r.thread_id, r.outcome) for r in waiting] == [
        ("t1", "withheld_credential_lookup_unavailable")
    ]


def test_an_ask_after_the_withhold_still_clears_it(tmp_path):
    store = StateStore(tmp_path / "state.sqlite3")
    store.record("t1", "d1", "withheld_partner_unresolved")
    _age_everything(store, hours=24)
    store.claim_information_request("t1", trigger_code="partner_unresolved")
    store.record_information_sent("t1", "m-ask")
    assert store.withholds_needing_a_human() == []


# -- 6. the not-issued refusal keeps its first decision time ------------------
def test_credentials_not_issued_is_not_re_recorded_every_run(tmp_path, registry, settings):
    ticket = (
        "From: partner@example.com\nMessage-ID: <a@p>\nSubject: 403\n\n"
        "We haven't been issued production credentials for this account.\n\n"
        "curl --location --request POST "
        "'https://api.eko.in:25002/ekoicici/v3/tools/kyc/pan-advanced' "
        "--header 'developer_key: some-key' --data '{\"pan_number\":\"ABCDE1234F\"}'\n\n"
        "403 Forbidden. Kindly use your production key.\n"
    )
    state = StateStore(tmp_path / "state.sqlite3")

    def run():
        return Orchestrator(
            provider=FilesystemProvider(_inbox(tmp_path, T1=ticket), sent=tmp_path / "sent"),
            registry=registry,
            profile=settings.staging_profile(),
            send_replies=True,
            state=state,
            settings=settings,
        ).process("T1")

    assert run().outcome == "refused_credentials_not_issued"
    _age_everything(state, hours=24)
    first = state.history("T1")[0].processed_at
    assert run().outcome == "skipped_duplicate"
    assert state.history("T1")[0].processed_at == first
    assert [r.thread_id for r in state.withholds_needing_a_human()] == ["T1"]


# -- 7. a thread is never closed while an attachment went unread --------------
def test_an_ocr_outage_does_not_close_a_screenshot_ticket(tmp_path, profile, registry):
    class Ocr(NullOCRProvider):
        name = "fake"
        up = True

        def read(self, data, mime):
            if not Ocr.up:
                return OcrResult("", self.name, failed_reason="HTTP 404 model retired")
            return OcrResult(
                'developer_key: abc123\n{"status": 463, "response_status_id": 1, '
                '"message": "User not found"}',
                self.name,
            )

    png = b"\x89PNG\r\n\x1a\n" + b"y" * 40
    raw = (
        b"From: partner@example.com\nMessage-ID: <p1@x>\nSubject: please help\n"
        b"Content-Type: multipart/mixed; boundary=B\n\n--B\nContent-Type: text/plain\n\n"
        b"please see the attached screenshot\n\n--B\nContent-Type: image/png\n"
        b'Content-Disposition: attachment; filename="shot.png"\n'
        b"Content-Transfer-Encoding: base64\n\n" + base64.b64encode(png) + b"\n--B--\n"
    )
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    (inbox / "T.eml").write_bytes(raw)
    state = StateStore(tmp_path / "state.sqlite3")

    def run():
        return Orchestrator(
            provider=FilesystemProvider(inbox, sent=tmp_path / "sent"),
            registry=registry,
            profile=profile,
            state=state,
            ocr=Ocr(),
            send_replies=True,
        ).process("T")

    run()
    _age_everything(state)
    assert state.withholds_needing_a_human(), "precondition: the ticket is waiting"
    Ocr.up = False
    try:
        assert run().outcome == "skipped_not_actionable"
    finally:
        Ocr.up = True
    assert not any(r.outcome.startswith("closed_") for r in state.history("T"))
    assert state.withholds_needing_a_human()


def test_a_logo_is_not_a_read_failure():
    from app.pipeline.orchestrator import _read_failed, _ReadFailure

    assert not _read_failed(["image is 100x40, too small to be a screenshot"])
    assert _read_failed(["x", _ReadFailure("shot.png: OCR failed (HTTP 404)")])


# -- 8. --health survives a bundle that will not load ------------------------
def test_health_reports_a_missing_bundle_instead_of_crashing(tmp_path):
    from app.observability import health

    configured = Settings.from_mapping(
        {
            "STAGING_BASE_HOST": "staging.eko.in",
            **{f"STAGING_{k.upper()}": v for k, v in STAGING_CREDS.items()},
            "EPS_BUNDLE_PATH": str(tmp_path / "missing.json"),
            "DB_PATH": str(tmp_path / "state.sqlite3"),
        }
    )
    checks = {check.name: check for check in health.run(configured)}
    assert not checks["documentation snapshot"].ok
    assert not checks["retired path aliases"].ok


# -- 10. the Gmail access token expires --------------------------------------
class _Response(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def _gmail(script, clock=lambda: 0.0) -> tuple[GmailProvider, list[str]]:
    """`script` maps a request to a payload or an HTTP status to raise."""
    calls: list[str] = []
    tokens = iter(f"tok{n}" for n in range(1, 100))

    def opener(request, timeout=None):
        url = request.full_url
        calls.append(url)
        if "oauth2" in url:
            return _Response(json.dumps({"access_token": next(tokens), "expires_in": 3600}).encode())
        answer = script(url, request.get_header("Authorization"))
        if isinstance(answer, int):
            raise urllib.error.HTTPError(url, answer, "err", {}, io.BytesIO(b"{}"))
        return _Response(json.dumps(answer).encode())

    provider = GmailProvider(
        client_id="i", client_secret="s", refresh_token="r", opener=opener, clock=clock
    )
    return provider, calls


def test_the_access_token_is_refreshed_before_it_expires():
    now = [0.0]
    provider, calls = _gmail(lambda url, auth: {"threads": []}, clock=lambda: now[0])
    provider.list_thread_ids("q", 1)
    provider.list_thread_ids("q", 1)
    now[0] = 3600 - 30  # inside the one-minute margin
    provider.list_thread_ids("q", 1)
    assert sum("oauth2" in url for url in calls) == 2


def test_a_401_on_a_read_refreshes_once():
    def script(url, auth):
        return 401 if auth == "Bearer tok1" else {"threads": [{"id": "T1"}]}

    provider, calls = _gmail(script)
    assert provider.list_thread_ids("q", 1) == ["T1"]
    assert sum("oauth2" in url for url in calls) == 2


def test_a_401_on_a_send_is_retried_once_with_a_fresh_token():
    """A 401 is the bearer refused before processing, so nothing was accepted."""

    def script(url, auth):
        if auth == "Bearer tok1":
            return 401
        return {"id": "M1", "threadId": "T1"}

    provider, calls = _gmail(script)
    sent = provider.send_reply("T1", "Re: x", "b", to="p@example.com", in_reply_to="<a@b>")
    assert sent.message_id == "M1"
    assert sum("/messages/send" in url for url in calls) == 2


@pytest.mark.parametrize("status", [401, 403])
def test_a_send_refused_again_is_a_failure_and_is_not_ground_at(status):
    provider, calls = _gmail(lambda url, auth: status)
    with pytest.raises(ProviderError, match="gmail_authorize"):
        provider.send_reply("T1", "Re: x", "b", to="p@example.com", in_reply_to="<a@b>")
    assert sum("/messages/send" in url for url in calls) == (2 if status == 401 else 1)


# -- 11. asks and documentation answers reach the send backlog ----------------
def test_stuck_asks_and_answers_are_on_the_send_backlog(tmp_path):
    store = StateStore(tmp_path / "state.sqlite3")
    store.claim_information_request("ask-ambiguous", trigger_code="x")
    store.record_information_ambiguous("ask-ambiguous", "Gmail did not answer")
    store.claim_information_request("ask-sent", trigger_code="x")
    store.record_information_sent("ask-sent", "m1")
    store.claim_documentation_answer("answer-stuck", fingerprint="f1")
    store.claim_documentation_answer("answer-sent", fingerprint="f2")
    store.record_answer_sent("answer-sent", "f2", "m2")

    backlog = {(r.thread_id, r.kind, r.status) for r in store.sends_needing_a_human()}
    assert backlog == {
        ("ask-ambiguous", KIND_INFORMATION_REQUEST, SendState.AMBIGUOUS),
        ("answer-stuck", KIND_DOCUMENTATION_ANSWER, SendState.IN_PROGRESS),
    }


def test_a_retryable_failure_superseded_by_a_sent_reply_leaves_the_backlog(tmp_path):
    """The partner wrote again, so the retry went out under a new key."""
    store = StateStore(tmp_path / "state.sqlite3")
    assert store.claim_send("old", thread_id="t1", diagnosis_id="d1").granted
    store.record_send_failed("old", "HTTP 403")
    assert [r.idempotency_key for r in store.sends_needing_a_human()] == ["old"]
    assert store.claim_send("new", thread_id="t1", diagnosis_id="d1").granted
    store.record_sent("new", "m1")
    assert store.sends_needing_a_human() == []


# -- 12. the doc-answer cURL follows the thread's environment -----------------
@pytest.mark.parametrize(
    ("said", "host", "label"),
    [
        ("We are live on production. ", "api.eko.in", "production"),
        ("", "staging.eko.in", "staging (UAT example)"),
    ],
)
def test_the_reference_curl_is_built_for_the_stated_environment(
    tmp_path, registry, settings, monkeypatch, said, host, label
):
    spec = next(e for e in registry.endpoints() if e.path.endswith("pan-advanced"))
    monkeypatch.setattr(
        orchestrator_module.question,
        "resolve",
        lambda text, reg, profile=None: Resolution(
            facts=(Fact(kind=QuestionKind.ENDPOINT_CONTRACT, subject="PAN", statement="x."),),
            endpoint=spec,
            endpoint_basis="test",
        ),
    )
    seen: list[str] = []
    real = orchestrator_module.event

    def spy(logger, name, /, **fields):
        if name == "thread.documentation_answer":
            seen.append(fields["reference_environment"])
        real(logger, name, **fields)

    monkeypatch.setattr(orchestrator_module, "event", spy)
    inbox = _inbox(
        tmp_path,
        T1=(
            "From: partner@example.com\nMessage-ID: <q@p>\nSubject: a question\n\n"
            f"Hi, {said}We read the docs at eps.eko. What should we send?\n"
        ),
    )
    outcome = Orchestrator(
        provider=FilesystemProvider(inbox, sent=tmp_path / "sent"),
        registry=registry,
        profile=settings.staging_profile(),
        send_replies=True,
        send_doc_answers=True,
        state=StateStore(tmp_path / "state.sqlite3"),
        settings=settings,
    ).process("T1")

    assert outcome.outcome == "answered_from_docs"
    curl_lines = [
        line for line in _sent(tmp_path)[0].read_text().splitlines() if "curl" in line
    ]
    assert host in curl_lines[0]
    assert seen == [label]


def test_a_thread_with_no_messages_is_never_closed_as_answered():
    """`replied_by` is empty on every path but a sent reply to the partner."""
    from app.pipeline.answered import check

    partner = Message(message_id="p", body="help", sender="partner@example.com")
    assert check(Thread(thread_id="t", messages=(partner,), subject="s")).replied_by == ()
    draft = _ours("d", is_draft=True)
    assert check(Thread(thread_id="t", messages=(partner, draft), subject="s")).replied_by == ()
    assert check(Thread(thread_id="t", messages=(partner, _ours("m")), subject="s")).replied_by == ("m",)
