"""Whether asking a thread for its request and response is about what they wrote.

`app/drafting/information.py`'s safety argument is that an ask states no
findings, which makes it hard to be **wrong**. It says nothing about being
**relevant**, and measured over the live mailbox five of the seven threads that
would have been asked carried no API call at all.
"""

from __future__ import annotations

import pytest

from app.pipeline.ask_relevance import assess

#: Real ticket shapes that must NOT be asked for a request and a response.
#: Each is a thread from the live mailbox, reduced to the sentence that carries
#: its shape.
NOT_WORTH_ASKING = [
    pytest.param(
        "Please provide the Eko AEPS Production RSA Public Key (PEM certificate) "
        "for encrypting Aadhaar numbers under our developer credentials.",
        id="asks us to provide something — nothing is failing",
    ),
    pytest.param(
        "We are facing an issue while registering one of our Nexone retailers. "
        "The retailer is unable to complete the Eko registration because the "
        "retailer has only a single name. Kindly provide backend approval.",
        id="backend approval — reports a problem, names no API call",
    ),
    pytest.param(
        "The bank account currently registered with the retailer is blocked by the "
        "bank. Kindly update it from your backend. Eko User Code: 38520085",
        id="bank account change — an ops request",
    ),
    pytest.param(
        "We are trying to open and esign the agreement document but it keeps "
        "showing Transaction Failed, Karza Esign Session Failed.",
        id="e-sign failure — our own portal, not an API call",
    ),
    pytest.param(
        "Please share the invoices for June, July and August against the amount "
        "utilised. User Code: 22130001",
        id="billing chase-up",
    ),
]

#: Ticket shapes that SHOULD be asked. The last is the suite's own long-standing
#: fixture, which names no host and no path and is still a real integration
#: ticket -- it is why the API signal cannot be hosts alone.
WORTH_ASKING = [
    pytest.param(
        "Calling https://api.eko.in:25002/ekoicici/v3/customer/payment/bbps fails "
        "with status 208 every time.",
        id="named host and a reported code",
    ),
    pytest.param(
        "The PPI DigiKhata Generate Sender OTP API returns response_type_id: 2137, "
        "message: Suspicious Response Recieved.",
        id="named API and a reported code",
    ),
    pytest.param(
        "Our integration using the developer_key you issued has not been working "
        "since yesterday. Please check on priority.",
        id="the suite's own fixture — no host, no path, still an integration ticket",
    ),
    pytest.param(
        "Our cURL to the PAN endpoint returns 401 Unauthorized.",
        id="a curl and an HTTP status",
    ),
]


@pytest.mark.parametrize("text", NOT_WORTH_ASKING)
def test_a_thread_with_no_api_call_is_not_asked_for_one(text: str):
    """"Please send us your request and response" reads as not having read it."""
    verdict = assess(text)
    assert not verdict
    assert verdict.reason, "a decline must be legible in the operator log"


@pytest.mark.parametrize("text", WORTH_ASKING)
def test_an_integration_ticket_is_still_asked(text: str):
    """The expensive direction.

    Holding one of these back costs the partner the silence this whole feature
    was built to end.
    """
    assert assess(text), text


def test_both_signals_are_required():
    """Either alone is not enough, and each half has a real counter-example."""
    # Our own credential mails quote the production base URL.
    assert not assess("Your production base URL is https://api.eko.in/ekoicici/v3")
    # An ops request routinely says something failed.
    assert not assess("The registration failed for our retailer, please approve.")
    # Together, they are an integration ticket.
    assert assess("https://api.eko.in/ekoicici/v3 returns invalid_params on every call")


def test_a_resolved_endpoint_counts_as_the_api_signal():
    """A caller that already identified an endpoint need not re-derive it."""
    text = "This call keeps failing, please advise."
    assert not assess(text)
    assert assess(text, endpoint_resolved=True)


def test_empty_text_is_never_asked():
    assert not assess("")
    assert not assess("   \n ")
    assert assess("").reason
