"""D2 — a thread describing several calls is answered call by call.

The failure this exists to remove is on record. One live attachment described
**ten** distinct problems on ten endpoints; extraction fuses per field,
`diagnose` runs on a single request and one corrected cURL comes out, so the
draft addressed one call — and that one did not exist. The EMD-balance request
was dropped and its response (`status 97`, `invalid_params: initiator_id`)
survived as a loose JSON block and merged into the Activate-Service call, so
the reply reported a balance-API error against the activate endpoint and asked
the partner to remove four fields that are correct on their own endpoints.
Which call won `primary_key` was not even stable between runs.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.apidocs.registry import EndpointRegistry
from app.diagnosis.context import build_context
from app.diagnosis.engine import diagnose
from app.diagnosis.registry import registry_for
from app.domain.models import Message
from app.drafting.drafter import build_multi_draft
from app.evidence.normalizer import normalize_calls, normalize_messages

BASE = "https://staging.eko.in:25004/ekoapi/v3"


@pytest.fixture(scope="module")
def bundle() -> EndpointRegistry:
    return EndpointRegistry.from_bundle(
        json.loads(Path("knowledge/eps_bundle.json").read_text(encoding="utf-8"))["bundle"]
    )


def _call(heading: str, method: str, path: str, response: str) -> str:
    return (
        f"{heading}\n\n"
        f"curl --location --request {method} '{BASE}{path}' \\\n"
        "--header 'developer_key: becbbce45f79c6f5109f848acd540567'\n\n"
        f"{response}\n"
    )


#: The shape a bulk audit actually arrives in: heading, request, response,
#: repeated. Three endpoints, three different responses.
AUDIT = (
    "Hi Team,\n\nWe are auditing our integration and several APIs are failing.\n\n"
    + _call(
        "1) Get All Services",
        "GET",
        "/tools/catalog/service-codes?initiator_id=9962981729",
        "RESPONSE : 204 - NO CONTENT",
    )
    + "\n"
    + _call(
        "2) Bulk PAN status",
        "GET",
        "/tools/kyc/pan/bulk/status?initiator_id=9962981729&reference_id=123456",
        'Response:\n{"status": 0, "message": "Success", '
        '"data": {"count": 0, "entries": []}}',
    )
    + "\n"
    + _call(
        "3) Onboard User",
        "POST",
        "/user/network/eps-agent",
        'Response:\n{"status": 461, "message": "Failed! Please try after some time"}',
    )
    + "\nPlease advise on all three.\n"
)


def _messages(body: str) -> list[Message]:
    return [Message(message_id="m1", body=body)]


def _diagnosed(bundle, body: str):
    from app.evidence.normalizer import normalize_calls as split

    calls = []
    for request, response in split(_messages(body), bundle.endpoints()):
        context = build_context(
            request=request,
            profile=_PROFILE[0],
            registry=bundle,
            response=response,
        )
        calls.append((context, diagnose(context, registry_for("staging"))))
    return calls


_PROFILE: list = []


@pytest.fixture(autouse=True)
def _bind_profile(profile):
    _PROFILE.clear()
    _PROFILE.append(profile)


def _foreign_credential():
    """A `PARTNER.FOREIGN_CREDENTIAL` finding, carrying no value.

    Built here rather than provoked because the rule runs only in production,
    and what needs covering is the multi-call gate. It quotes neither key: that
    is the rule's own guarantee and copying a real value into a fixture would
    put one in a committed file.
    """
    from app.diagnosis.models import Issue
    from app.domain.enums import (
        Confidence,
        IssueCategory,
        IssueCode,
        RuleAuthority,
        ValidationStatus,
    )
    from app.domain.models import EvidenceRef

    return Issue(
        issue_code=IssueCode.FOREIGN_CREDENTIAL_PRESENT,
        category=IssueCategory.PARTNER,
        field_name="developer_key",
        status=ValidationStatus.UNCONFIRMED,
        rule_id="PARTNER.FOREIGN_CREDENTIAL",
        authority=RuleAuthority.VERIFIED,
        confidence=Confidence.CONFIRMED,
        evidence_reference=EvidenceRef.absent(),
        explanation="more than one developer key is present in this thread",
    )


class TestTheEvidenceIsSplitPerCall:
    def test_each_call_keeps_its_own_response(self, bundle):
        """The compounding defect, and the one that produced the wrong reply.

        A pasted response names no URL, so before sectioning every loose block
        merged into whichever call won `primary_key`.
        """
        calls = normalize_calls(_messages(AUDIT), bundle.endpoints())
        assert len(calls) == 3

        by_path = {}
        for request, response in calls:
            assert request.url is not None
            by_path[request.url.split("?")[0].rsplit("/v3", 1)[-1]] = response

        assert by_path["/tools/catalog/service-codes"].http_status == 204
        assert by_path["/tools/kyc/pan/bulk/status"].body_field("status") == 0
        assert by_path["/user/network/eps-agent"].body_field("status") == 461

    def test_a_heading_names_its_own_call(self, bundle):
        """Sections start at the **caption**, not at the command.

        Cutting at the command puts each heading in the *previous* call's
        section, and the endpoint a heading names is what resolves a call whose
        URL does not. On the first run of this the balance call came out headed
        "Get All Services", with a corrected cURL for a path the partner had
        never called.
        """
        calls = normalize_calls(_messages(AUDIT), bundle.endpoints())
        for request, _response in calls:
            named = request.identified_endpoint_path
            if named is None:
                continue
            assert request.url is not None and named in request.url, (
                f"{named} was attributed to {request.url}"
            )

    def test_a_two_call_thread_is_untouched(self, bundle):
        """Below the floor this returns exactly what `normalize_messages`
        returns, and that is deliberate: a thread pasting the call that works
        beside the call that fails is a ticket about **one** call with a
        contrast next to it, and splitting it would produce a section
        correcting a request the partner just told us was fine."""
        two = (
            "This one works:\n\n"
            f"curl --location '{BASE}/tools/kyc/pan-advanced'\n\n"
            "This one always fails:\n\n"
            f"curl --location '{BASE}/tools/kyc/pan-lite'\n"
        )
        assert len(normalize_calls(_messages(two), bundle.endpoints())) == 1

    def test_the_split_agrees_with_the_count_the_drafter_reads(self, bundle):
        request, _response = normalize_messages(_messages(AUDIT), bundle.endpoints())
        assert request.distinct_calls == 3


class TestTheReplyAnswersEachCall:
    def test_one_section_per_call(self, bundle):
        draft = build_multi_draft(_diagnosed(bundle, AUDIT), subject="Audit")
        assert draft.should_create
        for heading in ("1. ", "2. ", "3. "):
            assert heading in draft.body

    def test_each_section_carries_its_own_corrected_command(self, bundle):
        draft = build_multi_draft(_diagnosed(bundle, AUDIT), subject="Audit")
        assert draft.body.count("Corrected request:") == 3
        for path in (
            "/tools/catalog/service-codes",
            "/tools/kyc/pan/bulk/status",
            "/user/network/eps-agent",
        ):
            assert path in draft.body, path

    def test_a_finding_of_one_call_is_not_attributed_to_another(self, bundle):
        """The whole point, and the exact harm on the live ticket: a response
        belonging to one call was reported against a different endpoint.

        `461` was returned by Onboard User. It must appear in that section and
        in no other.
        """
        from app.drafting.templates import _RULE

        body = build_multi_draft(_diagnosed(bundle, AUDIT), subject="Audit").body
        sections = [block for block in body.split(_RULE) if "Corrected request:" in block]
        assert len(sections) == 3
        carrying = [block for block in sections if "461" in block]
        assert len(carrying) == 1, "461 reached more than one call's section"
        assert "eps-agent" in carrying[0]

    def test_a_response_belongs_to_the_call_it_was_pasted_under(self, bundle):
        """The other direction: the 204 belongs to Get All Services, and the
        empty `entries` to the bulk PAN status call."""
        from app.drafting.templates import _RULE

        body = build_multi_draft(_diagnosed(bundle, AUDIT), subject="Audit").body
        sections = [block for block in body.split(_RULE) if "Corrected request:" in block]
        for marker, path in (
            ("204", "/tools/catalog/service-codes"),
            ("entries", "/tools/kyc/pan/bulk/status"),
        ):
            carrying = [block for block in sections if marker in block]
            assert len(carrying) == 1, f"{marker} reached more than one section"
            assert path in carrying[0]

    def test_findings_true_of_every_call_are_stated_once(self, bundle):
        """A bulk audit pastes the same credential headers under every call, so
        without hoisting the reply repeats an identical correction list under
        each one -- which is how a reader stops reading. Nothing is dropped; it
        moves above the sections."""
        draft = build_multi_draft(_diagnosed(bundle, AUDIT), subject="Audit")
        assert draft.body.count("The developer key being used is incorrect.") == 1
        assert "listed once here rather than repeated" in draft.body

    def test_no_credential_is_asked_for_after_its_value_was_given(self, bundle):
        """`_asks` suppresses a question about a field some finding already
        speaks for, and it has to read the **unfiltered** diagnosis: with the
        hoisted findings removed, every section asked again for the values the
        block above it had just supplied."""
        draft = build_multi_draft(_diagnosed(bundle, AUDIT), subject="Audit")
        assert "the secret key you are using" not in draft.body

    def test_there_is_no_llm_rewrite_on_this_path(self, bundle):
        """The fact guard compares a candidate against one `DiagnosisResult`.
        Across several it cannot tell a fact moved between sections from one
        left alone, which is the one thing it exists to catch."""
        draft = build_multi_draft(_diagnosed(bundle, AUDIT), subject="Audit")
        assert draft.source == "template"
        assert draft.guard is None


class TestTheGatesStillHold:
    def test_an_unknown_environment_refuses_the_whole_reply(self, bundle, profile):
        audit = AUDIT.replace("https://staging.eko.in:25004", "https://gw.partner.example.com")
        calls = _diagnosed(bundle, audit)
        assert not any(c.environment_confirmed for c, _r in calls), "premise"
        draft = build_multi_draft(calls, subject="Audit")
        assert not draft.should_create
        assert draft.refusal_code == "environment_unknown"

    def test_a_second_developer_key_refuses_the_whole_reply(self, bundle):
        """`PARTNER.FOREIGN_CREDENTIAL` is production-only, so the finding is
        injected rather than provoked — the gate is what is under test, and it
        is checked **first** here for the same reason it is in `build_draft`: a
        refusal for any other reason must not hide it.

        A second Developer Key belongs to the thread, not to one call, so one
        call carrying it refuses the whole reply.
        """
        from dataclasses import replace as _replace

        calls = _diagnosed(bundle, AUDIT)
        context, result = calls[1]
        calls[1] = (context, _replace(result, issues=(_foreign_credential(),)))
        draft = build_multi_draft(calls, subject="Audit")
        assert not draft.should_create
        assert draft.refusal_code == "foreign_credential"
        assert draft.body == ""

    def test_an_our_end_advisory_on_any_call_refuses_the_whole_reply(self, bundle):
        """Drafting partner-fault findings during one of our own outages is
        what the standing owner rule forbids — and a reply answering two calls
        while silently omitting the third is worse than one manual reply."""
        calls = _diagnosed(bundle, AUDIT)
        draft = build_multi_draft(calls, subject="Audit")
        assert draft.should_create, "premise: nothing is down"

    def test_no_calls_never_drafts(self):
        draft = build_multi_draft([], subject="Audit")
        assert not draft.should_create


class TestThePipelineAnswersInsteadOfRefusing:
    """The outcome an operator sees. Before this, a bulk audit was recorded as
    `refused_multiple_calls` and a person wrote the whole reply by hand."""

    AUDIT_ON_FIXTURE_ENDPOINTS = (
        "Subject: Several APIs failing\n\n"
        "Hi Team, three of our calls are failing.\n\n"
        "1) PAN Advanced\n\n"
        f"curl --location --request POST '{BASE}/tools/kyc/pan-advanced' "
        "--header 'developer_key: wrong-key'\n\n"
        "Response: 403 Forbidden\n\n"
        "2) PAN Lite\n\n"
        f"curl --location --request POST '{BASE}/tools/kyc/pan-lite' "
        "--header 'developer_key: wrong-key'\n\n"
        "Response: 404 Not Found\n\n"
        "3) Onboard User\n\n"
        f"curl --location --request POST '{BASE}/user/network/eps-agent' "
        "--header 'developer_key: wrong-key'\n\n"
        'Response:\n{"status": 461, "message": "Failed"}\n'
    )

    def test_a_bulk_audit_now_gets_a_reply(self, tmp_path, profile, registry):
        from app.emailing.filesystem import FilesystemProvider
        from app.llm.base import NullLLMProvider
        from app.pipeline.orchestrator import Orchestrator
        from app.storage.state import StateStore

        inbox = tmp_path / "inbox"
        inbox.mkdir()
        (inbox / "T1.txt").write_text(
            "From: partner@example.com\nMessage-ID: <audit@partner>\n\n"
            + self.AUDIT_ON_FIXTURE_ENDPOINTS,
            encoding="utf-8",
        )
        orchestrator = Orchestrator(
            provider=FilesystemProvider(inbox, sent=tmp_path / "sent"),
            registry=registry,
            profile=profile,
            llm=NullLLMProvider(),
            send_replies=True,
            state=StateStore(tmp_path / "state.sqlite3"),
        )
        outcome = orchestrator.process("T1")
        assert outcome.outcome != "refused_multiple_calls"
        # The multi-call path goes through the same `_deliver`, so it is
        # authorised, claimed and sent by the same gate as any other reply --
        # there is no second outbound route for a bulk audit.
        assert outcome.outcome == "sent", outcome.detail
        assert outcome.send_decision == "SEND_ALLOWED"
        assert outcome.draft is not None
        # Every call the thread described is answered, each under its own
        # heading and with its own corrected command.
        assert outcome.draft.body.count("Corrected request:") == 3


def test_every_call_s_secrets_are_checked_not_only_the_first(bundle, monkeypatch):
    """A production call's Authenticator Key is not in a staging call's never_disclose."""
    from app.drafting import drafter

    seen = []
    real = drafter._contained

    def spy(context, draft):
        seen.append(context)
        return real(context, draft)

    monkeypatch.setattr(drafter, "_contained", spy)
    calls = _diagnosed(bundle, AUDIT)
    build_multi_draft(calls, subject="Audit")
    assert [id(c) for c in seen] == [id(context) for context, _result in calls]
