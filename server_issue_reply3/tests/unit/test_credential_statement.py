"""The partner telling us we never issued them production credentials.

A real thread, on 2026-09-22: a partner wrote *"The EPS Console currently
displays only UAT credentials"* and asked us to issue production ones. The
diagnosis fired four credential findings -- all correct -- and the reply passed
every send gate. It would have told a partner their developer key, initiator
id, secret key and timestamp were wrong, when the values it asked for did not
exist yet because we had not provisioned them.
"""

from __future__ import annotations

import pytest

from app.evidence.credential_statement import corroborated, read

NOT_ISSUED = [
    "The EPS Console currently displays only UAT credentials.",
    "We have not received the Production API credentials email yet.",
    "Kindly process issuance of fresh production credentials to our email.",
    "Our production API credentials are still pending.",
    "We haven't been issued production credentials for this account.",
    "Please share new production credentials for our account.",
]

#: A partner who *holds* production keys and got the same 403. This is a real
#: partner-side fault and the credential rules answer it correctly -- so a
#: match here would silence the diagnosis this project exists to produce.
ORDINARY = [
    "Our secret-key is being rejected with 403 on every call.",
    "We use the production developer key you sent us and it still fails.",
    "Please check the credentials on our account, the signature fails.",
    "403 Forbidden. Kindly use your production key.",
    "We received the credentials and configured them as advised.",
    # 2026-09-24 review: bare `issue`/`share` matched ordinary complaints, and a
    # match withholds the reply entirely.
    "We are facing an issue with production credentials, the signature fails.",
    "Please share the production credential format for the secret-key header.",
    "We send the production credentials in the header as documented.",
]


@pytest.mark.parametrize("text", NOT_ISSUED)
def test_a_statement_of_absence_is_recognised(text: str):
    statement = read(text)
    assert statement.not_issued, text
    assert statement.excerpt, "the operator log needs the sentence that carried it"


@pytest.mark.parametrize("text", ORDINARY)
def test_an_ordinary_credential_fault_is_not(text: str):
    """The expensive direction.

    Reading these as "we never issued them keys" would withhold the reply on
    every genuine wrong-credential ticket, which is the largest answerable
    class in the mailbox.
    """
    assert not read(text).not_issued, text


def test_the_platform_message_alone_does_not_decide_it():
    """`403 Kindly use your production key` is not evidence about provisioning.

    A partner who holds production keys and pasted a UAT one by mistake sees
    the identical error. Only the partner's own statement of absence moves who
    the fix belongs to -- the platform message is corroboration for a person
    reading the log, and is deliberately not a gate.
    """
    only_platform = "We get 403 Forbidden: Kindly use your production key."
    assert corroborated(only_platform)
    assert not read(only_platform).not_issued


def test_the_excerpt_carries_no_credential():
    """Every pattern matches a statement of absence, never a value."""
    text = (
        "Our developer_key is becbbce45f79c6f5109f848acd540567 and we have not "
        "received the production credentials yet."
    )
    statement = read(text)
    assert statement.not_issued
    assert "becbbce45f79c6f5109f848acd540567" not in statement.excerpt


def test_empty_text_says_nothing():
    assert not read("")
    assert not read("   ")
    assert not corroborated("")
