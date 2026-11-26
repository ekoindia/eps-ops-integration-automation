"""API testing through the whole pipeline: mailbox in, reply out, calls counted.

Offline: a filesystem inbox, the deterministic drafter, and `FakeTransport`
standing in for EPS. The send gate, outbound validation and claim-before-send
are the real ones and are not touched by this feature -- these tests show a
probe riding through them, never around them.
"""

from __future__ import annotations

from app.config.settings import Settings
from app.drafting.templates import NOT_EXECUTED_NOTE
from app.emailing.filesystem import FilesystemProvider
from app.execution.policy import ExecutionPolicy
from app.llm.base import NullLLMProvider
from app.pipeline.orchestrator import Orchestrator
from app.storage.state import StateStore
from tests.unit.probe_support import (
    IFSC,
    REGISTRY,
    STAGING_CREDS,
    FakeTransport,
    policy,
    staging_profile,
)

IFSC_THREAD = f"""From: partner@example.com
Message-ID: <ifsc-1@partner.example.com>
Subject: IFSC lookup not working on UAT

Hi Team,

curl --location --request GET 'https://staging.eko.in:25004/ekoapi/v3/tools/reference/banks/ifsc/SBIN0000001?initiator_id=9999999999' \\
--header 'developer_key: {STAGING_CREDS["developer_key"]}' \\
--header 'secret-key: {STAGING_CREDS["secret_key"]}' \\
--header 'secret-key-timestamp: {STAGING_CREDS["secret_key_timestamp"]}' \\
--header 'content-type: application/json'

It is not returning the branch. Please check.
"""

PAN_THREAD = f"""From: partner@example.com
Message-ID: <pan-1@partner.example.com>
Subject: PAN advanced failing on UAT

Hi Team,

curl --location --request POST 'https://staging.eko.in:25004/ekoapi/v3/tools/kyc/pan-advanced' \\
--header 'developer_key: {STAGING_CREDS["developer_key"]}' \\
--header 'secret-key: {STAGING_CREDS["secret_key"]}' \\
--header 'secret-key-timestamp: {STAGING_CREDS["secret_key_timestamp"]}' \\
--header 'content-type: application/json' \\
--data '{{"initiator_id":"9999999999","pan_number":"ABCDE1234F","purpose":1,"purpose_desc":"x"}}'

We get an error.
"""


def _orchestrator(tmp_path, thread_text, *, transport, pol, armed=True, **kwargs):
    inbox = tmp_path / "inbox"
    inbox.mkdir(exist_ok=True)
    (inbox / "T1.txt").write_text(thread_text, encoding="utf-8")
    return Orchestrator(
        **{
            "provider": FilesystemProvider(inbox, sent=tmp_path / "sent"),
            "registry": REGISTRY,
            "profile": staging_profile(),
            "llm": NullLLMProvider(),
            "send_replies": True,
            "state": StateStore(tmp_path / "state.sqlite3"),
            "execute_free_apis": armed,
            "execution_policy": pol,
            "probe_transport": transport,
            **kwargs,
        }
    )


def _sent(tmp_path) -> str:
    return (tmp_path / "sent" / "T1.sent.txt").read_text(encoding="utf-8")


def test_a_free_lookup_is_called_once_and_its_response_is_in_the_reply(tmp_path):
    transport = FakeTransport()
    outcome = _orchestrator(
        tmp_path, IFSC_THREAD, transport=transport, pol=policy(tmp_path, IFSC)
    ).process("T1")
    assert len(transport.calls) == 1
    assert outcome.diagnosis.probe.shows_response
    body = _sent(tmp_path)
    # The partner's request needed no correction, so the command we ran is
    # printed with its own lead-in rather than under "Corrected request:".
    assert "We sent the request below to the staging API on" in body
    assert "It returned the following response:" in body
    assert '"response_type_id": 414' in body
    assert "Corrected request:" not in body


def test_a_charged_endpoint_is_answered_without_a_single_call(tmp_path):
    transport = FakeTransport()
    outcome = _orchestrator(
        tmp_path, PAN_THREAD, transport=transport, pol=policy(tmp_path)
    ).process("T1")
    assert transport.calls == []
    assert outcome.diagnosis.probe.decision == "BILLING_CHARGED"
    if outcome.sent:
        assert NOT_EXECUTED_NOTE in _sent(tmp_path)
        assert "We sent the request" not in _sent(tmp_path)


def test_disarmed_the_reply_is_byte_identical_to_a_build_without_the_feature(tmp_path):
    disarmed_dir = tmp_path / "disarmed"
    plain_dir = tmp_path / "plain"
    disarmed_dir.mkdir()
    plain_dir.mkdir()
    transport = FakeTransport()
    disarmed = _orchestrator(disarmed_dir, IFSC_THREAD, transport=transport,
                             pol=policy(tmp_path, IFSC), armed=False).process("T1")
    # No probe fields at all: the orchestrator as every other test builds it.
    inbox = plain_dir / "inbox"
    inbox.mkdir()
    (inbox / "T1.txt").write_text(IFSC_THREAD, encoding="utf-8")
    plain = Orchestrator(
        provider=FilesystemProvider(inbox, sent=plain_dir / "sent"),
        registry=REGISTRY,
        profile=staging_profile(),
        llm=NullLLMProvider(),
        send_replies=True,
        state=StateStore(plain_dir / "state.sqlite3"),
    ).process("T1")
    assert transport.calls == []
    # The drafted reply and the decision, not the sent file: this request has
    # nothing wrong in it, so since 2026-09-24 neither build sends it
    # (`withheld_nothing_to_correct`) -- which is itself part of "identical".
    assert disarmed.outcome == plain.outcome
    assert disarmed.draft.body == plain.draft.body
    assert disarmed.diagnosis.diagnosis_id == plain.diagnosis.diagnosis_id


def test_reprocessing_the_thread_does_not_call_again(tmp_path):
    transport = FakeTransport()
    pol = policy(tmp_path, IFSC)
    orchestrator = _orchestrator(tmp_path, IFSC_THREAD, transport=transport, pol=pol,
                                 send_replies=False)
    first = orchestrator.process("T1")
    second = orchestrator.process("T1")
    assert len(transport.calls) == 1
    assert second.diagnosis.probe.decision == "REUSED"
    assert first.diagnosis.diagnosis_id == second.diagnosis.diagnosis_id
    assert second.outcome == first.outcome


def test_a_probe_that_raises_costs_the_probe_not_the_ticket(tmp_path):
    class Exploding(FakeTransport):
        def send(self, request, *, retry_safe):
            raise RuntimeError("boom")

    outcome = _orchestrator(
        tmp_path, IFSC_THREAD, transport=Exploding(), pol=policy(tmp_path, IFSC)
    ).process("T1")
    assert outcome.outcome != "failed"
    assert any("could not be made" in note for note in outcome.degradations)


def test_the_send_gate_still_decides_the_send(tmp_path):
    """A tested reply is authorised by `should_send` like any other."""
    outcome = _orchestrator(
        tmp_path, IFSC_THREAD, transport=FakeTransport(), pol=policy(tmp_path, IFSC),
        send_replies=False,
    ).process("T1")
    assert outcome.outcome == "withheld_not_armed"
    assert outcome.send_decision == "SEND_ALLOWED"


# -- the switches -------------------------------------------------------------------
def _settings(**env) -> Settings:
    base = {f"STAGING_{k.upper()}": v for k, v in STAGING_CREDS.items()}
    return Settings.from_mapping({"STAGING_BASE_HOST": "staging.eko.in", **base, **env})


def test_api_testing_is_off_unless_configured():
    settings = _settings()
    assert settings.execute_free_apis is False
    assert settings.execute_free_apis_production is False


def test_no_probe_disarms_and_nothing_arms(tmp_path):
    from app.pipeline import factory

    armed = _settings(EXECUTE_FREE_APIS="1", EXECUTE_FREE_APIS_PRODUCTION="1",
                      DB_PATH=str(tmp_path / "s.sqlite3"))
    built = factory.build(armed, inbox=tmp_path, use_llm=False, probe=False)
    assert built.execute_free_apis is False and built.execute_free_apis_production is False
    default = factory.build(_settings(DB_PATH=str(tmp_path / "d.sqlite3")),
                            inbox=tmp_path, use_llm=False)
    assert default.execute_free_apis is False
    assert isinstance(default.execution_policy, ExecutionPolicy)


def test_the_transport_is_pinned_to_the_two_configured_bases(tmp_path):
    from app.pipeline import factory

    transport = factory.probe_transport(_settings())
    assert transport._allowed == frozenset({("staging.eko.in", 25004), ("api.eko.in", 25002)})
