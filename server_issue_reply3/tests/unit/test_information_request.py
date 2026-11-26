"""The ask: what we send when we could not work out the answer.

Three groups, and the order is the order of the risk:

1. **Policy** -- which blocked sends earn an ask at all. The omissions are the
   point, so they are asserted one by one rather than as a set difference.
2. **Content** -- that the body states nothing. This is the entire reason a
   message may go out on a thread the send gate refused, so it is checked
   against the real diagnosis vocabulary rather than by eyeballing a template.
3. **Delivery** -- one ask per thread for the life of the thread, both gates
   required, and the diagnosis ledger left exactly as it was.
"""

from __future__ import annotations

import pytest

from app.domain.models import NormalizedResponse
from app.drafting.information import (
    Trigger,
    build_information_request,
    trigger_for,
)
from app.emailing.filesystem import FilesystemProvider
from app.llm.base import NullLLMProvider
from app.pipeline.orchestrator import Orchestrator
from app.storage.state import SendState, StateStore
from tests.conftest import make_context, make_request

# -- 1. policy --------------------------------------------------------------
#: Decisions that mean "we could not establish enough", and so earn an ask.
EARNS_AN_ASK = (
    ("SEND_BLOCKED_PARTNER_UNRESOLVED", "", Trigger.PARTNER_UNIDENTIFIED),
    ("SEND_BLOCKED_MULTIPLE_PARTNERS", "", Trigger.PARTNER_UNIDENTIFIED),
    ("SEND_BLOCKED_UNKNOWN_ENV", "", Trigger.ENVIRONMENT_UNKNOWN),
    ("SEND_BLOCKED_REFUSED", "environment_unknown", Trigger.ENVIRONMENT_UNKNOWN),
    ("SEND_BLOCKED_REFUSED", "unexplained_response", Trigger.NO_EXPLANATION),
    # Moved out of `EARNS_NOTHING` on 2026-09-18. It sat there because the
    # useful ask names the two disagreeing values and naming them is stating a
    # finding -- true, and not a reason for silence: this ask names nothing and
    # requests one call in isolation instead. `test_an_ask_states_no_finding`
    # and `test_an_ask_names_no_endpoint_host_port_or_credential` hold it to
    # that, and caught a "wrong" in the first draft of the wording.
    ("SEND_BLOCKED_AMBIGUOUS_DIAGNOSIS", "", Trigger.MULTIPLE_CANDIDATE_VALUES),
)

#: Decisions that must never produce one, each with the reason it is excluded.
#: A future maintainer moving one of these into the map above is changing the
#: safety argument, and this list is where the argument is written down.
EARNS_NOTHING = (
    ("SEND_ALLOWED", "", "nothing was blocked"),
    ("SEND_BLOCKED_REFUSED", "our_end", "we do not write when the problem is ours"),
    ("SEND_BLOCKED_REFUSED", "foreign_credential", "whose account is not established"),
    ("SEND_BLOCKED_REFUSED", "production", "out of scope, not undiagnosed"),
    ("SEND_BLOCKED_REFUSED", "secret_containment", "a containment failure"),
    ("SEND_BLOCKED_REFUSED", "multiple_calls", "a bulk audit, not a missing detail"),
    ("SEND_BLOCKED_SECRET_CONTAINMENT", "", "a containment failure"),
    ("SEND_BLOCKED_FACT_GUARD", "", "a safety verdict on the body"),
    ("SEND_BLOCKED_REPLY_VALIDATION", "", "a safety verdict on the body"),
    ("SEND_BLOCKED_CREDENTIAL_LOOKUP_UNAVAILABLE", "", "our outage, nothing to ask for"),
    ("SEND_BLOCKED_RECIPIENT_UNRESOLVED", "", "no address to ask at"),
    ("SEND_BLOCKED_AMBIGUOUS_RECIPIENT", "", "no address to ask at"),
    ("SEND_BLOCKED_AMBIGUOUS_THREAD", "", "no established thread to ask on"),
    ("SEND_BLOCKED_INTERNAL_ERROR", "", "the inputs are known to be incomplete"),
    # The four added 2026-09-24. Each withholds a reply that would have been
    # wrong or empty; an ask on top would be one more message saying nothing.
    ("SEND_BLOCKED_ENDPOINT_UNPLACED", "", "a person must place the call first"),
    ("SEND_BLOCKED_NOTHING_TO_CORRECT", "", "the ask would repeat what the reply lacked"),
    ("SEND_BLOCKED_REPEAT_REPLY", "", "the partner already has this"),
    ("SEND_BLOCKED_NO_NEW_EVIDENCE", "", "the partner asked us something; a person answers"),
    # 2026-10-06: the composer's own block. Never handed to `trigger_for` -- a
    # composed answer that fails its checks falls back to the original
    # refusal, whose ask (if any) still follows.
    ("SEND_BLOCKED_COMPOSED_UNGROUNDED", "", "the original refusal decides the ask"),
    ("SEND_BLOCKED_COMPOSED_OFF_TOPIC", "", "the original refusal decides the ask"),
)


@pytest.mark.parametrize("decision,code,expected", EARNS_AN_ASK)
def test_a_thread_we_could_not_establish_earns_an_ask(decision, code, expected):
    assert trigger_for(decision, code) is expected


@pytest.mark.parametrize("decision,code,why", EARNS_NOTHING)
def test_these_never_earn_an_ask(decision, code, why):
    assert trigger_for(decision, code) is None, why


def test_every_send_decision_is_accounted_for():
    """No decision may be neither listed as earning an ask nor as earning none.

    Without this a new `SEND_BLOCKED_*` member silently defaults to "no ask",
    which is the safe direction but an undocumented one -- and the next person
    cannot tell a deliberate omission from an oversight.
    """
    from app.pipeline.sendgate import SendDecision

    covered = {decision for decision, _, _ in EARNS_AN_ASK}
    covered |= {decision for decision, _, _ in EARNS_NOTHING}
    assert {str(member) for member in SendDecision} <= covered


# -- 2. content -------------------------------------------------------------
#: Words a diagnosis uses and an ask must not. If one of these appears, the
#: body has started making claims about the partner's request, and the reason
#: this message may be sent at all has stopped being true.
FORBIDDEN = (
    "incorrect",
    "invalid",
    "wrong",
    "not present in the request",
    "expected:",
    "please use",
    "corrected request",
    "please apply the changes",
    "we checked",
)


@pytest.mark.parametrize("trigger", list(Trigger))
def test_an_ask_states_no_finding(trigger):
    body = build_information_request(trigger=trigger, subject="Issue").body.lower()
    for word in FORBIDDEN:
        assert word not in body, f"{trigger} states {word!r}"


def test_the_ambiguity_ask_cannot_decline_itself():
    """Its keys are the ones `_already_supplied` can never subtract.

    A thread reaches this trigger *because* it carries several requests and
    responses, so an ask built from `request_body`/`response` would find
    everything already supplied, decline, and restore the silence this exists
    to end. Asserted with the fullest context the subtraction can see.
    """
    from app.drafting.information import _WANTED

    wanted = set(_WANTED[Trigger.MULTIPLE_CANDIDATE_VALUES])
    every_key_a_thread_could_answer = {
        "url", "method", "request_body", "response", "environment",
        "csp_code", "initiator_id",
    }
    assert wanted - every_key_a_thread_could_answer == wanted
    assert build_information_request(
        trigger=Trigger.MULTIPLE_CANDIDATE_VALUES, subject="Issue"
    ).applies


@pytest.mark.parametrize("trigger", list(Trigger))
def test_an_ask_names_no_endpoint_host_port_or_credential(trigger):
    body = build_information_request(trigger=trigger, subject="Issue").body.lower()
    for token in ("eko.in", "25002", "25004", "/ekoapi", "/ekoicici", "developer_key:"):
        assert token not in body, f"{trigger} names {token!r}"


@pytest.mark.parametrize("trigger", list(Trigger))
def test_an_ask_warns_against_mailing_credentials(trigger):
    """It is the one message that invites the partner to send us things."""
    body = build_information_request(trigger=trigger, subject="Issue").body
    assert "do not send your developer_key" in body
    assert "secure channel" in body


def test_an_ask_replies_on_the_subject_it_was_given():
    assert build_information_request(
        trigger=Trigger.NO_REQUEST_EVIDENCE, subject="Broken"
    ).subject == "Re: Broken"
    assert build_information_request(
        trigger=Trigger.NO_REQUEST_EVIDENCE, subject="Re: Broken"
    ).subject == "Re: Broken"


def test_an_ask_does_not_request_what_the_thread_already_carries(registry, profile):
    """Asking for a URL the partner already pasted teaches them to stop reading.

    The staging context here is fully populated -- URL, method, body, a
    response and a confirmed environment -- so an environment ask has nothing
    left to request and declines rather than sending a mail with an empty list
    in it.

    The response is part of "fully populated" because the environment ask now
    covers the whole shape of an undiagnosable thread rather than only the two
    things the send gate named. Without one here the ask would legitimately
    still have something to request, and the decline this asserts is the
    behaviour for a thread that is genuinely complete.
    """
    context = make_context(
        registry,
        profile,
        response=NormalizedResponse.build(http_status=200, body={"status": 0}),
    )
    request = build_information_request(
        trigger=Trigger.ENVIRONMENT_UNKNOWN, subject="Issue", context=context
    )
    assert not request.applies
    assert "already carries" in request.declined


def test_an_ask_requests_the_url_when_the_thread_has_none(registry, profile):
    context = make_context(registry, profile, request=make_request(url=None))
    request = build_information_request(
        trigger=Trigger.ENVIRONMENT_UNKNOWN, subject="Issue", context=context
    )
    assert request.applies
    assert "url" in request.ask_keys


def test_the_no_evidence_ask_requests_everything(registry, profile):
    request = build_information_request(
        trigger=Trigger.NO_REQUEST_EVIDENCE, subject="Issue"
    )
    assert request.ask_keys == (
        "environment", "url", "method", "request_body", "response",
    )


def test_asks_are_numbered_in_a_stable_order():
    first = build_information_request(trigger=Trigger.NO_REQUEST_EVIDENCE, subject="X")
    second = build_information_request(trigger=Trigger.NO_REQUEST_EVIDENCE, subject="X")
    assert first.body == second.body
    assert "1. Whether this call is against production or UAT" in first.body


# -- 3. delivery ------------------------------------------------------------
#: A ticket with a pasted response and no URL anywhere: nothing establishes
#: which environment it is against, so the reply is blocked as
#: `refused_environment_unknown` -- the single largest blocked outcome in the
#: production log, and the one this feature exists for.
NO_ENVIRONMENT = """From: partner@example.com
Message-ID: <ask-1@partner.example.com>
Subject: PAN verification failing

Hi Team,

Our PAN verification calls are failing. This is what comes back:

{"status": 1, "message": "Bad request: required parameter missing",
 "response_status_id": -1, "response_type_id": 1388, "data": {}}

Please check and advise.
"""

#: A thread about our API with nothing in it to diagnose at all.
NOTHING_TO_DIAGNOSE = """From: partner@example.com
Message-ID: <ask-2@partner.example.com>
Subject: Eko API not working

Hi Team,

Our integration using the developer_key you issued has not been working since
yesterday. Please check on priority.
"""


@pytest.fixture
def ask_inbox(tmp_path):
    (tmp_path / "A2.txt").write_text(NOTHING_TO_DIAGNOSE, encoding="utf-8")
    return tmp_path


def ask_orchestrator(inbox, tmp_path, profile, registry, **kwargs) -> Orchestrator:
    defaults = {
        "provider": FilesystemProvider(inbox, sent=tmp_path / "sent"),
        "registry": registry,
        "profile": profile,
        "llm": NullLLMProvider(),
        "send_replies": True,
        "send_information_requests": True,
        "state": StateStore(tmp_path / "ask-state.sqlite3"),
    }
    return Orchestrator(**{**defaults, **kwargs})


def test_a_thread_with_nothing_to_diagnose_is_asked_rather_than_dropped(
    ask_inbox, tmp_path, profile, registry
):
    outcomes = ask_orchestrator(ask_inbox, tmp_path, profile, registry).run("", 10)
    assert [o.outcome for o in outcomes] == ["information_requested"]
    body = (tmp_path / "sent" / f"{outcomes[0].thread_id}.sent.txt").read_text(
        encoding="utf-8"
    )
    assert "please send us the following" in body.lower()
    assert "Regards,\nEko Support Team" in body


def test_both_gates_are_required_before_anything_is_sent(
    ask_inbox, tmp_path, profile, registry
):
    """`SEND_REPLIES=1` alone does not start mailing undiagnosable threads."""
    outcomes = ask_orchestrator(
        ask_inbox, tmp_path, profile, registry, send_information_requests=False
    ).run("", 10)
    assert [o.outcome for o in outcomes] == ["information_request_not_armed"]
    assert not (tmp_path / "sent").exists()


def test_the_ask_is_not_claimed_when_it_was_not_sent(
    ask_inbox, tmp_path, profile, registry
):
    """A dry run must not consume the one ask the thread gets.

    The same trap `withheld_not_armed` records for the diagnosis path: a
    disarmed run that wrote the row would leave the partner permanently
    unasked once the switch went on.
    """
    state = StateStore(tmp_path / "ask-state.sqlite3")
    outcomes = ask_orchestrator(
        ask_inbox, tmp_path, profile, registry, state=state, send_replies=False
    ).run("", 10)
    assert state.information_request(outcomes[0].thread_id) is None


def test_a_thread_is_asked_once_and_never_again(
    ask_inbox, tmp_path, profile, registry
):
    state = StateStore(tmp_path / "ask-state.sqlite3")
    first = ask_orchestrator(ask_inbox, tmp_path, profile, registry, state=state).run("", 10)
    assert first[0].outcome == "information_requested"

    second = ask_orchestrator(ask_inbox, tmp_path, profile, registry, state=state).run("", 10)
    assert second[0].outcome == "skipped_information_already_requested"

    record = state.information_request(first[0].thread_id)
    assert record is not None
    assert record.status is SendState.SENT
    assert record.trigger_code == str(Trigger.NO_REQUEST_EVIDENCE)


def test_the_ask_records_what_it_asked_for(ask_inbox, tmp_path, profile, registry):
    state = StateStore(tmp_path / "ask-state.sqlite3")
    outcomes = ask_orchestrator(
        ask_inbox, tmp_path, profile, registry, state=state
    ).run("", 10)
    record = state.information_request(outcomes[0].thread_id)
    assert record.asks.split(",") == [
        "environment", "url", "method", "request_body", "response",
    ]


def test_a_blocked_reply_is_asked_and_the_ledger_still_says_why(
    tmp_path, profile, registry
):
    """The diagnosis ledger keeps recording the block, unchanged.

    The ask is an addition to that path, not a replacement. If the blocked
    outcome stopped being written, duplicate suppression would stop working and
    every run would re-diagnose the thread from scratch -- so both must be
    true at once: the partner was asked, *and* `refused_environment_unknown`
    is still the recorded reason the reply did not go.
    """
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    (inbox / "A1.txt").write_text(NO_ENVIRONMENT, encoding="utf-8")
    state = StateStore(tmp_path / "ask-state.sqlite3")
    outcomes = ask_orchestrator(inbox, tmp_path, profile, registry, state=state).run("", 10)

    outcome = outcomes[0]
    assert outcome.outcome == "information_requested"
    assert "reply blocked: refused_environment_unknown" in outcome.detail
    recorded = [record.outcome for record in state.history(outcome.thread_id)]
    assert recorded == ["refused_environment_unknown"]


def test_an_ask_that_reaches_the_partner_carries_no_rule_id(
    ask_inbox, tmp_path, profile, registry
):
    """The outbound sweep runs on the ask too, and this is the case it exists for."""
    outcomes = ask_orchestrator(ask_inbox, tmp_path, profile, registry).run("", 10)
    body = (tmp_path / "sent" / f"{outcomes[0].thread_id}.sent.txt").read_text(
        encoding="utf-8"
    )
    for token in ("AUTH.", "URL.", "PAYLOAD.", "METHOD.", "RESPONSE.", "PARTNER."):
        assert token not in body


# -- an expired certificate we were told about and cannot place -------------
#: Web Horizon, thread `1a12f6ad995c466b` (owner, 2026-10-14), reduced: the
#: partner names the API, an initiator id and the client's TLS error, and never
#: says which environment or address. Each host carries its own certificate --
#: UAT's :25004 one lapsed on 2026-08-11, production's was renewed 2026-10-12 --
#: so nothing can be checked until they say. It used to be `refused_our_end`
#: with only a holding reply, and nobody asked.
CERT_NO_ENVIRONMENT = """From: partner@example.com
Message-ID: <ask-cert@partner.example.com>
Subject: EKO GET BALANCE API - Certificate Expired Error

Hi EKO Team,

We are facing an issue with the EKO GET BALANCE API. The API request is
failing with the following error:

Error: certificate has expired
Initiator ID: 9000070009

{
  "msg": "EKO GET BALANCE API - Error",
  "error": {"message": "certificate has expired", "name": "Error"}
}

Could you please confirm whether the SSL certificate has expired on your server?
"""

#: The same report with the address in it: the environment is established, so
#: the fault is ours to look at and the standing rule holds -- no ask.
CERT_ON_A_KNOWN_HOST = """From: partner@example.com
Message-ID: <ask-cert-host@partner.example.com>
Subject: Get Wallet Balance - Certificate Expired Error

Hi EKO Team,

curl --location 'https://staging.eko.in:25004/ekoapi/v3/user/account/balance?initiator_id=9962981729&customer_id_type=mobile_number&customer_id=9962981729' \\
--header 'developer_key: becbbce45f79c6f5109f848acd540567' \\
--header 'content-type: application/json'

fails with: certificate has expired
"""


def _run_one(text, tmp_path, profile, registry, **kwargs):
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    (inbox / "C1.txt").write_text(text, encoding="utf-8")
    state = StateStore(tmp_path / "ask-state.sqlite3")
    outcomes = ask_orchestrator(
        inbox, tmp_path, profile, registry, state=state, **kwargs
    ).run("", 10)
    return outcomes[0], state


def test_a_certificate_report_with_no_environment_is_asked_where_and_when(
    tmp_path, profile, registry
):
    outcome, state = _run_one(CERT_NO_ENVIRONMENT, tmp_path, profile, registry)

    assert outcome.outcome == "information_requested"
    assert "reply blocked: refused_our_end" in outcome.detail
    # The ledger still says it was ours, so duplicate suppression is unchanged.
    assert [r.outcome for r in state.history(outcome.thread_id)] == ["refused_our_end"]
    record = state.information_request(outcome.thread_id)
    assert record.trigger_code == str(Trigger.UNCONFIRMED_SERVER_FAULT)
    assert record.asks.split(",") == ["environment", "url", "occurred_at"]

    body = (tmp_path / "sent" / f"{outcome.thread_id}.sent.txt").read_text(
        encoding="utf-8"
    )
    assert "certificate error" in body
    # Confirms nothing: not that it expired, not that it is ours, not a fix.
    for claim in ("has expired", "renewed", "fixed", "resolved"):
        assert claim not in body.lower()


def test_a_certificate_report_on_a_known_host_stays_ours(tmp_path, profile, registry):
    outcome, state = _run_one(CERT_ON_A_KNOWN_HOST, tmp_path, profile, registry)

    assert outcome.outcome == "refused_our_end"
    assert state.information_request(outcome.thread_id) is None
    assert not (tmp_path / "sent").exists()


def test_the_certificate_ask_needs_its_own_switch(tmp_path, profile, registry):
    outcome, state = _run_one(
        CERT_NO_ENVIRONMENT, tmp_path, profile, registry, send_information_requests=False
    )
    assert outcome.outcome == "information_request_not_armed"
    assert state.information_request(outcome.thread_id) is None


def test_only_the_certificate_claim_is_unconfirmed():
    """Every other our-end signal is read from a pasted response: evidence."""
    from app.pipeline import our_end

    claim = our_end.CERT_EXPIRED_CLAIM
    assert our_end.unconfirmed_partner_claim(claim, environment_confirmed=False)
    assert not our_end.unconfirmed_partner_claim(claim, environment_confirmed=True)
    assert not our_end.unconfirmed_partner_claim(
        "the API answered HTTP 502, a failure on our side", environment_confirmed=False
    )
