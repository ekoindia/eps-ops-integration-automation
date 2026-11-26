"""The production-401 Developer Key sync (owner, 2026-10-07).

On a production 401 with one identified partner, `server_creds_share`'s tool
brings ekodb's `developer_key` in line with 3scale; when it changed the key, the
partner is told "fixed on our side, please retry" and staff are told what
changed. These pin when it runs, what it may write, the reply, and the notice.
"""

from __future__ import annotations

import json
import os
import sys
from dataclasses import replace
from pathlib import Path

import pytest

from app.config.settings import ConfigurationError, _sync_mode
from app.diagnosis.engine import diagnose
from app.domain.models import Message, NormalizedResponse, Thread
from app.drafting.key_fixed import build_key_fixed_reply
from app.drafting.outbound import validate
from app.emailing.base import SendStatus, SentMessage
from app.llm.base import NullLLMProvider
from app.partners.developer_key_sync import DeveloperKeySync, KeySync, parse_output
from app.partners.models import PartnerResolution, ResolutionOutcome
from app.pipeline import escalation
from app.pipeline.orchestrator import Orchestrator
from app.pipeline.recipient import RecipientDecision, RecipientOutcome
from app.pipeline.sendgate import SendDecision, should_send_key_fixed
from app.storage.state import StateStore
from tests.conftest import PROD_CSP, make_prod_context, make_prod_request
from tests.unit.probe_support import staging_profile

EDGE_OLD = "11111…2222"
EDGE_NEW = "abcde…9999"


# -- the tool's output -------------------------------------------------------
def test_the_last_json_line_is_the_answer():
    out = "noise\n" + json.dumps({"result": "UPDATED", "before": EDGE_OLD, "after": EDGE_NEW})
    synced = parse_output(out)
    assert synced.changed and synced.before == EDGE_OLD and synced.after == EDGE_NEW


@pytest.mark.parametrize("out", ["", "not json", json.dumps({"result": "DELETED"}), "[1]"])
def test_anything_else_is_a_failure_never_a_change(out):
    synced = parse_output(out)
    assert synced.result == "FAILED" and not synced.changed


def _tool(tmp_path: Path, payload: dict) -> Path:
    """A stand-in for `server_creds_share/bin/sync_developer_key.py` and its venv."""
    project = tmp_path / "creds"
    (project / "bin").mkdir(parents=True)
    (project / ".venv" / "bin").mkdir(parents=True)
    os.symlink(sys.executable, project / ".venv" / "bin" / "python")
    tool = project / "bin" / "sync_developer_key.py"
    tool.write_text(
        "import json, sys\n"
        f"payload = {payload!r}\n"
        "payload['detail'] = ' '.join(sys.argv[1:])\n"
        "print(json.dumps(payload))\n"
    )
    return tool


def test_the_client_passes_write_only_when_asked(tmp_path):
    tool = _tool(tmp_path, {"result": "WOULD_UPDATE"})
    client = DeveloperKeySync(tool, budget=5)
    dry = client.sync("49790001", service_provider="123", reason="r", write=False)
    real = client.sync("49790001", service_provider="123", reason="r", write=True)
    assert "--write" not in dry.detail and "--write" in real.detail
    assert "--expect-service-provider 123" in dry.detail


def test_the_client_spends_a_budget_and_a_busy_run_costs_nothing(tmp_path):
    busy = DeveloperKeySync(_tool(tmp_path / "a", {"result": "BUSY"}), budget=1)
    assert busy.sync("1", service_provider="", reason="", write=False).result == "BUSY"
    assert busy.sync("1", service_provider="", reason="", write=False).result == "BUSY"
    assert busy._spent == 0
    client = DeveloperKeySync(_tool(tmp_path / "b", {"result": "UNCHANGED"}), budget=1)
    assert client.sync("1", service_provider="", reason="", write=False).result == "UNCHANGED"
    spent = client.sync("1", service_provider="", reason="", write=False)
    assert spent.result == "BUSY" and "budget" in spent.detail


def test_no_tool_is_not_configured(tmp_path):
    client = DeveloperKeySync(tmp_path / "missing.py")
    assert client.sync("1", service_provider="", reason="", write=True).result == "NOT_CONFIGURED"


@pytest.mark.parametrize(("raw", "mode"), [(None, "off"), ("", "off"), ("0", "off"),
                                          ("check", "check"), ("WRITE", "write")])
def test_the_switch_reads_three_values(raw, mode):
    assert _sync_mode(raw) == mode


def test_a_typo_in_the_switch_is_an_error_not_off():
    with pytest.raises(ConfigurationError):
        _sync_mode("wirte")


# -- the reply and its gate --------------------------------------------------
def _recipient(resolved: bool = True) -> RecipientDecision:
    return RecipientDecision(
        RecipientOutcome.RESOLVED if resolved else RecipientOutcome.NO_INBOUND_SENDER,
        address="dev@partner.example.com" if resolved else "",
        in_reply_to="<p-1@partner.example.com>",
        thread_id="T1",
        source_message_id="m1",
    )


def test_the_reply_says_fixed_and_retry_and_carries_the_curl():
    draft = build_key_fixed_reply("PAN 401", curl="curl -X POST https://x", endpoint_name="PAN")
    assert draft.subject == "Re: PAN 401"
    assert "fixed it from our backend" in draft.body
    assert "Please retry" in draft.body
    assert "curl -X POST https://x" in draft.body
    assert "developer" not in draft.body.lower(), "the partner is not told what changed"


def test_the_reply_links_the_endpoint_doc_page():
    url = "https://eps.eko.in/docs/bbps-get-categories"
    draft = build_key_fixed_reply("x", endpoint_name="Get BBPS Categories", docs_url=url)
    assert f"documented here: {url}" in draft.body
    assert "documented here" not in build_key_fixed_reply("x").body


def _gate(*, changed: bool, recipient=None, prior=()):
    draft = build_key_fixed_reply("PAN 401")
    return should_send_key_fixed(
        key_changed=changed,
        key_change_detail="developer key UPDATED",
        draft=draft,
        recipient=recipient or _recipient(),
        validation=validate(draft.body, never_disclose=()),
        prior_replies=prior,
    )


def test_the_gate_allows_only_a_recorded_change():
    assert _gate(changed=True).allowed
    assert _gate(changed=False).decision is SendDecision.SEND_BLOCKED_NOTHING_TO_CORRECT


def test_the_gate_keeps_the_last_checks():
    assert not _gate(changed=True, recipient=_recipient(False)).allowed
    body = build_key_fixed_reply("PAN 401").body
    assert _gate(changed=True, prior=(body,)).decision is SendDecision.SEND_BLOCKED_REPEAT_REPLY


# -- the orchestrator ------------------------------------------------------
class Mailbox:
    name = "fake"

    def __init__(self) -> None:
        self.sent: list[dict] = []

    def send_reply(self, thread_id, subject, body, *, to, in_reply_to, cc=()):
        self.sent.append({"thread": thread_id, "subject": subject, "body": body, "to": to})
        return SentMessage(SendStatus.SENT, message_id=f"sent-{thread_id}", thread_id=thread_id)


class FakeSync:
    """Records each call; answers with a fixed result."""

    def __init__(self, result: str = "UPDATED") -> None:
        self.result = result
        self.calls: list[dict] = []

    def reset(self) -> None:
        pass

    def sync(self, csp_code, *, service_provider, reason, write):
        self.calls.append({"csp": csp_code, "provider": service_provider, "write": write})
        before = EDGE_OLD if self.result in ("UPDATED", "WOULD_UPDATE", "UNCHANGED") else ""
        return KeySync(self.result, before=before, after=EDGE_NEW)


def _thread() -> Thread:
    return Thread(
        "T1",
        subject="PAN advanced 401",
        messages=(
            Message(
                "p1",
                rfc822_id="<p1@partner.example.com>",
                sender="Dev <dev@partner.example.com>",
                timestamp="2026-10-07T06:00:00+00:00",
                body="We get 401 on production.",
            ),
        ),
    )


def _setup(tmp_path, *, result="UPDATED", armed=True, write=True, status=401, partner=None):
    from tests.conftest import make_prod_profile

    context = make_prod_context(
        _registry(),
        make_prod_profile(),
        partner or _partner(),
        request=make_prod_request(),
        response=NormalizedResponse.build(http_status=status, body={"message": "Unauthorized"}),
    )
    sync = FakeSync(result)
    mailbox = Mailbox()
    store = StateStore(tmp_path / "state.sqlite3")
    orchestrator = Orchestrator(
        provider=mailbox,
        registry=_registry(),
        profile=staging_profile(),
        llm=NullLLMProvider(),
        send_replies=armed,
        state=store,
        developer_key_sync=sync,
        developer_key_sync_write=write,
    )
    return orchestrator, context, sync, mailbox, store


_REGISTRY = None


def _registry():
    global _REGISTRY
    if _REGISTRY is None:
        from app.apidocs.registry import EndpointRegistry

        _REGISTRY = EndpointRegistry.load("knowledge/eps_bundle.json")
    return _REGISTRY


def _partner() -> PartnerResolution:
    from app.partners.models import PartnerIdentity

    return PartnerResolution(
        ResolutionOutcome.PARTNER_IDENTIFIED,
        identity=PartnerIdentity(PROD_CSP, "EXAMPLE SERVICES", "123456"),
    )


def test_a_production_401_runs_the_tool_with_write_on_an_armed_run(tmp_path):
    orchestrator, context, sync, _mail, store = _setup(tmp_path)
    synced = orchestrator._sync_developer_key("T1", _thread(), context)
    assert synced is not None and synced.changed
    assert sync.calls == [{"csp": PROD_CSP, "provider": "123456", "write": True}]
    assert store.key_change_for("T1", "p1")["result"] == "UPDATED"


@pytest.mark.parametrize(
    ("armed", "write"), [(False, True), (True, False)], ids=["unarmed", "check-mode"]
)
def test_without_arming_or_write_mode_it_is_a_dry_run(tmp_path, armed, write):
    orchestrator, context, sync, _mail, _store = _setup(tmp_path, armed=armed, write=write)
    orchestrator._sync_developer_key("T1", _thread(), context)
    assert sync.calls[0]["write"] is False


def test_it_is_not_run_for_anything_but_a_production_401_with_one_partner(tmp_path):
    orchestrator, context, sync, _mail, _store = _setup(tmp_path, status=403)
    assert orchestrator._sync_developer_key("T1", _thread(), context) is None
    unresolved = PartnerResolution(ResolutionOutcome.MULTIPLE_PARTNERS_MATCHED)
    orchestrator, context, sync2, _mail, _store = _setup(tmp_path / "b", partner=unresolved)
    assert orchestrator._sync_developer_key("T1", _thread(), context) is None
    assert sync.calls == [] and sync2.calls == []


def test_off_means_nothing_runs(tmp_path):
    orchestrator, context, _sync, _mail, _store = _setup(tmp_path)
    orchestrator = replace(orchestrator, developer_key_sync=None)
    assert orchestrator._sync_developer_key("T1", _thread(), context) is None


def test_a_partner_is_checked_once_a_day(tmp_path):
    orchestrator, context, sync, _mail, _store = _setup(tmp_path, result="UNCHANGED")
    orchestrator._sync_developer_key("T1", _thread(), context)
    other = replace(_thread(), thread_id="T2")
    again = orchestrator._sync_developer_key("T2", other, context)
    assert len(sync.calls) == 1
    assert again is not None and again.result == "UNCHANGED" and "already checked" in again.detail


def test_a_change_recorded_for_this_message_is_reused_not_redone(tmp_path):
    """So a retry reply that failed to send goes on the next run."""
    orchestrator, context, sync, _mail, _store = _setup(tmp_path)
    orchestrator._sync_developer_key("T1", _thread(), context)
    again = orchestrator._sync_developer_key("T1", _thread(), context)
    assert len(sync.calls) == 1 and again is not None and again.changed


def test_a_change_sends_the_retry_reply_and_marks_the_outcome(tmp_path):
    orchestrator, context, _sync, mailbox, _store = _setup(tmp_path)
    synced = orchestrator._sync_developer_key("T1", _thread(), context)
    outcome = orchestrator._deliver_key_fixed(
        "T1", _thread(), context, diagnose(context), synced, []
    )
    assert outcome.outcome == "sent"
    assert outcome.detail.startswith(escalation.KEY_FIXED_MARK)
    assert len(mailbox.sent) == 1
    assert "fixed it from our backend" in mailbox.sent[0]["body"]
    assert mailbox.sent[0]["to"] == "dev@partner.example.com"


def test_the_retry_reply_goes_once(tmp_path):
    orchestrator, context, _sync, mailbox, _store = _setup(tmp_path)
    synced = orchestrator._sync_developer_key("T1", _thread(), context)
    result = diagnose(context)
    orchestrator._deliver_key_fixed("T1", _thread(), context, result, synced, [])
    second = orchestrator._deliver_key_fixed("T1", _thread(), context, result, synced, [])
    assert len(mailbox.sent) == 1 and second.outcome == "withheld_already_sent"


def test_staff_are_told_about_a_change():
    notice = escalation.notice_for(
        "sent",
        _thread(),
        detail=f"{escalation.KEY_FIXED_MARK} developer key UPDATED ({EDGE_OLD} -> {EDGE_NEW})",
    )
    assert notice is not None and notice.issue is escalation.Issue.KEY_CHANGED
    assert "Key fixed" in notice.subject
    assert EDGE_OLD in notice.body and EDGE_NEW in notice.body
    assert escalation.notice_for("sent", _thread(), detail="") is None
