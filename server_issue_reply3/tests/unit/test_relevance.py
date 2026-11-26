"""The relevance gate.

Regression cover for a real first-live-run failure: the pipeline answered a
placeholder reply to a Cerebras marketing newsletter, because `is:unread`
matched it and nothing downstream asked whether it was a support ticket.
"""

from __future__ import annotations

from app.domain.models import Message, NormalizedRequest, NormalizedResponse, Thread
from app.evidence.normalizer import normalize_messages
from app.pipeline.relevance import assess

NEWSLETTER = Thread(
    thread_id="n1",
    subject="Introducing CS-4, GPT-5.6 Ultrafast, SUPERNOVA, and more!",
    messages=(
        Message(
            message_id="m1",
            sender="Cerebras Systems <info@cerebras.net>",
            body=(
                "Our new inference API is 20x faster. Read the benchmarks and start "
                "building with our developer platform today. Unsubscribe here."
            ),
        ),
    ),
)


def thread_of(body: str, subject: str = "help") -> Thread:
    return Thread(
        thread_id="t", subject=subject, messages=(Message(message_id="m1", body=body),)
    )


def verdict(thread: Thread):
    request, response = normalize_messages(list(thread.messages))
    return assess(thread, request, response), request, response


# -- the failure this exists for --------------------------------------------
def test_a_marketing_newsletter_is_not_actionable():
    result, _, _ = verdict(NEWSLETTER)
    assert not result.actionable
    assert "does not look like an integration ticket" in result.reason


def test_generic_api_words_do_not_make_a_thread_actionable():
    """The newsletter that caused this was itself about an API."""
    for text in (
        "our API is faster than ever",
        "the integration guide is attached",
        "developer platform announcement",
        "endpoint latency benchmarks",
    ):
        result, _, _ = verdict(thread_of(text))
        assert not result.actionable, text


# -- real tickets stay actionable -------------------------------------------
def test_a_thread_with_a_curl_is_actionable():
    result, _, _ = verdict(
        thread_of("curl 'https://staging.eko.in:25004/ekoapi/v3/tools/kyc/pan-advanced'")
    )
    assert result.actionable


def test_a_thread_naming_a_credential_field_is_actionable():
    result, _, _ = verdict(thread_of("we are getting an error, our developer_key is set"))
    assert result.actionable


def test_a_vague_ticket_that_names_our_domain_is_actionable():
    """"It's broken, please help" still deserves a reply asking for details."""
    result, _, _ = verdict(
        thread_of("Nothing works since morning, please help urgently.",
                  subject="Issue with eko.in UAT")
    )
    assert result.actionable


def test_a_reported_status_code_alone_is_actionable():
    request = NormalizedRequest.build()
    response = NormalizedResponse.build(http_status=403)
    assert assess(thread_of("we get an error"), request, response).actionable


def test_our_own_replies_do_not_make_a_thread_actionable():
    """Our signature mentions the markers; that must not qualify a newsletter."""
    thread = Thread(
        thread_id="t",
        subject="Newsletter",
        messages=(
            Message(message_id="m1", body="buy our product"),
            Message(
                message_id="m2",
                outbound=True,
                body="Please use the staging user_code 20810200 at staging.eko.in",
            ),
        ),
    )
    result, _, _ = verdict(thread)
    assert not result.actionable


def test_attachment_text_counts_as_a_marker():
    from app.domain.enums import EvidenceSource
    from app.domain.models import Attachment

    thread = Thread(
        thread_id="t",
        subject="screenshot attached",
        messages=(
            Message(
                message_id="m1",
                body="see attached",
                attachments=(
                    Attachment(
                        attachment_id="a1",
                        filename="s.png",
                        text="developer_key: abc",
                        source=EvidenceSource.ATTACHMENT_OCR,
                    ),
                ),
            ),
        ),
    )
    result, _, _ = verdict(thread)
    assert result.actionable


# -- through the pipeline ---------------------------------------------------
def test_the_orchestrator_skips_a_newsletter_without_drafting(tmp_path, profile, registry):
    from app.emailing.filesystem import FilesystemProvider
    from app.pipeline.orchestrator import Orchestrator

    inbox = tmp_path / "in"
    inbox.mkdir()
    (inbox / "N1.txt").write_text(
        "Subject: Introducing CS-4 and more!\n\n"
        "Our new inference API is 20x faster. Start building today.\n",
        encoding="utf-8",
    )
    runner = Orchestrator(
        provider=FilesystemProvider(inbox, sent=tmp_path / "sent"),
        registry=registry,
        profile=profile,
    )
    outcome = runner.process("N1")
    assert outcome.outcome == "skipped_not_actionable"
    assert outcome.diagnosis is None
    assert not (tmp_path / "sent").exists()


def test_a_real_ticket_still_gets_answered(tmp_path, profile, registry):
    from app.emailing.filesystem import FilesystemProvider
    from app.pipeline.orchestrator import Orchestrator
    from app.storage.state import StateStore

    inbox = tmp_path / "in2"
    inbox.mkdir()
    (inbox / "T1.txt").write_text(
        "From: partner@example.com\nMessage-ID: <real@partner>\n"
        "Subject: PAN failing\n\n"
        "curl -X GET 'https://staging.eko.in/ekoapi/v3/tools/kyc/pan-advanced' "
        "--data '{\"user_code\":\"12345678\"}'\n",
        encoding="utf-8",
    )
    runner = Orchestrator(
        provider=FilesystemProvider(inbox, sent=tmp_path / "sent"),
        registry=registry,
        profile=profile,
        send_replies=True,
        state=StateStore(tmp_path / "state.sqlite3"),
    )
    assert runner.process("T1").outcome == "sent"


def test_the_skip_is_reported_not_silent(tmp_path, profile, registry):
    """A silently ignored thread is indistinguishable from a broken pipeline."""
    from app.emailing.filesystem import FilesystemProvider
    from app.pipeline.orchestrator import Orchestrator

    inbox = tmp_path / "in3"
    inbox.mkdir()
    (inbox / "N2.txt").write_text("Subject: sale\n\nbuy now\n", encoding="utf-8")
    outcome = Orchestrator(
        provider=FilesystemProvider(inbox, sent=tmp_path / "sent"),
        registry=registry,
        profile=profile,
    ).process("N2")
    assert outcome.detail


def test_a_response_only_ticket_is_actionable():
    """`_request_evidence` looks only at the request and the HTTP status, so a
    ticket that pastes **only** the API's response was left to the marker
    clause -- and the marker list had no Eko *response* field names in it.

    That shape is the most valuable there is: `invalid_params` is the platform
    naming its own broken field. `response_status_id`, `response_type_id` and
    `invalid_params` appear in no newsletter, which is what keeps the guard the
    GPU-inference mail prompted intact.
    """
    from app.domain.models import Message, Thread
    from app.evidence.normalizer import normalize_messages

    body = (
        "Hi team, this is all we get back:\n\n"
        '{"response_status_id": 1, "status": 461, '
        '"invalid_params": {"state_id": "Please provide a valid id"}, '
        '"message": "Failed!Please try after some time"}\n'
    )
    messages = [Message(message_id="m1", body=body)]
    request, response = normalize_messages(messages)
    verdict = assess(Thread(thread_id="t", messages=tuple(messages), subject="Activation failing"), request, response)
    assert verdict.actionable


def test_a_newsletter_is_still_not_actionable():
    from app.domain.models import Message, Thread
    from app.evidence.normalizer import normalize_messages

    body = (
        "Introducing our new inference API! Sign up today for faster tokens.\n"
        "Read the docs at https://example.com/docs and get started in minutes.\n"
    )
    messages = [Message(message_id="m1", body=body)]
    request, response = normalize_messages(messages)
    verdict = assess(
        Thread(thread_id="t", messages=tuple(messages), subject="Faster inference"),
        request,
        response,
    )
    assert not verdict.actionable


# -- M10: our own address, and quoted text, are not markers -------------------
#
# The marker clause searched raw bodies, and `eko.in` is our mail domain -- so a
# quoted chain or a forwarded header block carrying `eps.support@eko.in` made
# any thread actionable, and burned OCR budget on mail with nothing to answer.


def test_a_quoted_chain_carrying_our_address_is_not_a_marker():
    body = (
        "Please update the bank account on file for our retailer.\n"
        "\n"
        "On Mon, 1 Sep 2026 at 10:00, EPS Support <eps.support@eko.in> wrote:\n"
        "> Thank you for writing in.\n"
    )
    result, _, _ = verdict(thread_of(body, subject="bank change"))
    assert not result.actionable, result.reason


def test_our_address_in_the_partners_own_text_is_not_a_marker():
    result, _, _ = verdict(
        thread_of("Forwarding to eps.support@eko.in as asked. Please update the GST number.")
    )
    assert not result.actionable, result.reason


def test_our_api_host_in_the_partners_own_text_still_is():
    result, _, _ = verdict(thread_of("Calls to staging.eko.in time out since this morning."))
    assert result.actionable


def test_a_stale_refusal_on_a_newsletter_is_closed_as_out_of_scope(tmp_path, profile, registry):
    """Older code refused marketing mail; today's gate knows better, and says so."""
    from app.emailing.filesystem import FilesystemProvider
    from app.pipeline.orchestrator import Orchestrator
    from app.storage.state import StateStore

    inbox = tmp_path / "in5"
    inbox.mkdir()
    (inbox / "N5.txt").write_text("Subject: sale\n\nbuy now\n", encoding="utf-8")
    state = StateStore(tmp_path / "state.sqlite3")
    state.record("N5", "d-old", "refused_environment_unknown")

    outcome = Orchestrator(
        provider=FilesystemProvider(inbox, sent=tmp_path / "sent"),
        registry=registry,
        profile=profile,
        state=state,
    ).process("N5")

    assert outcome.outcome == "skipped_not_actionable"
    assert state.history("N5")[-1].outcome == "closed_out_of_scope"
