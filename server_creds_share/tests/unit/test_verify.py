"""Pre-send verification: the rendered mail must match its authoritative sources.

Every case here is a way a partner could receive a credential that is not theirs, or one that does
not work. All of them are offline -- verification reads strings.
"""

from __future__ import annotations

from uuid import UUID

import pytest

from eko_provision.compose import render_credentials
from eko_provision.config import Config, EmailContentConfig
from eko_provision.errors import QuarantineError
from eko_provision.models import CredentialBundle, DerivedIdentity
from eko_provision.verify import (
    REPAIRABLE_FIELDS,
    assert_ready_to_send,
    verify_rendered_credentials,
)

USER_KEY = "9f8e7d6c5b4a39281706f5e4d3c2b1a0"
OTHER_KEY = "0a1b2c3d4e5f60718293a4b5c6d7e8f9"
INITIATOR = "9990001111"
AUTH_KEY = "11111111-2222-3333-4444-555555555555"
CSP = "41570001"
RECIPIENT = "partner@example.com"


@pytest.fixture
def bundle() -> CredentialBundle:
    return CredentialBundle(
        user_key=USER_KEY,  # type: ignore[arg-type]
        initiator_id=INITIATOR,
        authenticator_key=AUTH_KEY,  # type: ignore[arg-type]
    )


@pytest.fixture
def identity() -> DerivedIdentity:
    return DerivedIdentity(
        username="ACME.CORP",
        org_name="Acme Corp",
        initiator_id=INITIATOR,
        authenticator_key=UUID(AUTH_KEY),
    )


@pytest.fixture
def email_cfg(cfg: Config) -> EmailContentConfig:
    return cfg.email


def _check(
    bundle: CredentialBundle,
    identity: DerivedIdentity,
    text: str,
    html: str,
    *,
    recipient: str = RECIPIENT,
    expected_recipient: str = RECIPIENT,
    csp_code: str = CSP,
):  # type: ignore[no-untyped-def]
    return verify_rendered_credentials(
        bundle,
        identity,
        text,
        html,
        csp_code=csp_code,
        recipient=recipient,
        expected_recipient=expected_recipient,
    )


def _check_with_authority(
    bundle: CredentialBundle,
    identity: DerivedIdentity,
    text: str,
    html: str,
    *,
    authority: str,
):  # type: ignore[no-untyped-def]
    return verify_rendered_credentials(
        bundle,
        identity,
        text,
        html,
        csp_code=CSP,
        recipient=RECIPIENT,
        expected_recipient=RECIPIENT,
        authoritative_user_key=authority,
    )


# -- the happy path -----------------------------------------------------------------------------


def test_a_correctly_rendered_mail_verifies(
    bundle: CredentialBundle, identity: DerivedIdentity, email_cfg: EmailContentConfig
) -> None:
    text, html = render_credentials(bundle, email_cfg, csp_code=CSP)
    result = _check(bundle, identity, text, html)
    assert result.ok
    assert result.problems == ()
    assert not result.repairable  # nothing to repair when nothing is wrong


def test_assert_ready_to_send_is_silent_on_a_good_mail(
    bundle: CredentialBundle, identity: DerivedIdentity, email_cfg: EmailContentConfig
) -> None:
    text, html = render_credentials(bundle, email_cfg, csp_code=CSP)
    assert_ready_to_send(
        bundle,
        identity,
        text,
        html,
        csp_code=CSP,
        recipient=RECIPIENT,
        expected_recipient=RECIPIENT,
    )


# -- a value in the mail is not the value in the bundle ------------------------------------------


def test_a_tampered_user_key_in_the_text_part_is_caught(
    bundle: CredentialBundle, identity: DerivedIdentity, email_cfg: EmailContentConfig
) -> None:
    """The single worst case: the partner receives a key that is not theirs."""
    text, html = render_credentials(bundle, email_cfg, csp_code=CSP)
    text = text.replace(f"Developer Key: {USER_KEY}", f"Developer Key: {OTHER_KEY}")
    result = _check(bundle, identity, text, html)
    assert not result.ok
    assert result.fields == {"user_key"}


def test_a_tampered_user_key_in_the_html_part_is_caught(
    bundle: CredentialBundle, identity: DerivedIdentity, email_cfg: EmailContentConfig
) -> None:
    """Both parts are sent together, so an HTML-only divergence still reaches a reader."""
    text, html = render_credentials(bundle, email_cfg, csp_code=CSP)
    html = html.replace(USER_KEY, OTHER_KEY)
    result = _check(bundle, identity, text, html)
    assert not result.ok
    assert "html" in result.summary()


def test_the_two_parts_disagreeing_is_caught_whichever_one_is_wrong(
    bundle: CredentialBundle, identity: DerivedIdentity, email_cfg: EmailContentConfig
) -> None:
    text, html = render_credentials(bundle, email_cfg, csp_code=CSP)
    result = _check(bundle, identity, text, html.replace(INITIATOR, "8880002222"))
    assert not result.ok
    assert "initiator_id" in result.fields


def test_a_missing_label_is_caught_rather_than_read_as_a_match(
    bundle: CredentialBundle, identity: DerivedIdentity, email_cfg: EmailContentConfig
) -> None:
    """A template that drops a field must fail, not silently pass with nothing to compare."""
    text, html = render_credentials(bundle, email_cfg, csp_code=CSP)
    text = text.replace(f"Developer Key: {USER_KEY}", "")
    result = _check(bundle, identity, text, html)
    assert not result.ok
    assert "missing from the text part" in result.summary()


def test_swapped_labels_are_caught(
    bundle: CredentialBundle, identity: DerivedIdentity, email_cfg: EmailContentConfig
) -> None:
    """A template edit that crosses two values produces a mail that reads plausibly."""
    text, html = render_credentials(bundle, email_cfg, csp_code=CSP)
    text = text.replace(f"Developer Key: {USER_KEY}", "Developer Key: PLACEHOLDER")
    text = text.replace(f"Authenticator Key: {AUTH_KEY}", f"Authenticator Key: {USER_KEY}")
    text = text.replace("Developer Key: PLACEHOLDER", f"Developer Key: {AUTH_KEY}")
    result = _check(bundle, identity, text, html)
    assert not result.ok
    assert {"user_key", "authenticator_key"} <= result.fields


# -- the bundle disagrees with the authoritative source ------------------------------------------


def test_an_initiator_id_that_is_not_the_dbs_is_caught(
    identity: DerivedIdentity, email_cfg: EmailContentConfig
) -> None:
    """D9: the Initiator ID is the DB's CellNumber and nothing else may supply it."""
    wrong = CredentialBundle(
        user_key=USER_KEY,  # type: ignore[arg-type]
        initiator_id="8880002222",
        authenticator_key=AUTH_KEY,  # type: ignore[arg-type]
    )
    text, html = render_credentials(wrong, email_cfg, csp_code=CSP)
    result = _check(wrong, identity, text, html)
    assert not result.ok
    assert result.fields == {"initiator_id"}
    assert not result.repairable  # a re-harvest cannot fix a DB-sourced value


def test_an_authenticator_key_that_is_not_the_dbs_is_caught(
    identity: DerivedIdentity, email_cfg: EmailContentConfig
) -> None:
    wrong = CredentialBundle(
        user_key=USER_KEY,  # type: ignore[arg-type]
        initiator_id=INITIATOR,
        authenticator_key="99999999-8888-7777-6666-555555555555",  # type: ignore[arg-type]
    )
    text, html = render_credentials(wrong, email_cfg, csp_code=CSP)
    result = _check(wrong, identity, text, html)
    assert not result.ok
    assert result.fields == {"authenticator_key"}
    assert not result.repairable


# -- addressing and the cspid --------------------------------------------------------------------


def test_a_recipient_that_is_not_the_configured_one_is_caught(
    bundle: CredentialBundle, identity: DerivedIdentity, email_cfg: EmailContentConfig
) -> None:
    """Mis-addressing sends working credentials to the wrong partner."""
    text, html = render_credentials(bundle, email_cfg, csp_code=CSP)
    result = _check(bundle, identity, text, html, recipient="someone.else@example.com")
    assert not result.ok
    assert result.fields == {"recipient"}
    assert not result.repairable


def test_a_foreign_cspid_in_the_body_is_caught(
    bundle: CredentialBundle, identity: DerivedIdentity, email_cfg: EmailContentConfig
) -> None:
    text, html = render_credentials(bundle, email_cfg, csp_code=CSP)
    result = _check(bundle, identity, text, html, csp_code="99999999")
    assert not result.ok
    assert "cspid" in result.summary()


# -- cross-partner leakage -----------------------------------------------------------------------


def test_a_second_32_hex_value_in_the_body_is_caught(
    bundle: CredentialBundle, identity: DerivedIdentity, email_cfg: EmailContentConfig
) -> None:
    """A stray key of the right shape is how one partner receives another's credential."""
    text, html = render_credentials(bundle, email_cfg, csp_code=CSP)
    text += f"\nPrevious key for reference: {OTHER_KEY}\n"
    result = _check(bundle, identity, text, html)
    assert not result.ok
    assert "unexpected 32-hex" in result.summary()
    assert result.fields == {"user_key"}


# -- INV-3: the problem strings are logged, so they must carry no secret -------------------------


def test_no_problem_string_ever_contains_a_credential(
    bundle: CredentialBundle, identity: DerivedIdentity, email_cfg: EmailContentConfig
) -> None:
    """``summary()`` reaches logs, Outcome.detail and the API. Fingerprints only."""
    text, html = render_credentials(bundle, email_cfg, csp_code=CSP)
    text = text.replace(USER_KEY, OTHER_KEY)
    result = _check(bundle, identity, text, html, recipient="wrong@example.com")
    summary = result.summary()
    assert not result.ok
    for secret in (USER_KEY, OTHER_KEY, AUTH_KEY):
        assert secret not in summary


def test_the_quarantine_message_carries_no_credential(
    bundle: CredentialBundle, identity: DerivedIdentity, email_cfg: EmailContentConfig
) -> None:
    text, html = render_credentials(bundle, email_cfg, csp_code=CSP)
    text = text.replace(USER_KEY, OTHER_KEY)
    with pytest.raises(QuarantineError) as excinfo:
        assert_ready_to_send(
            bundle,
            identity,
            text,
            html,
            csp_code=CSP,
            recipient=RECIPIENT,
            expected_recipient=RECIPIENT,
        )
    message = str(excinfo.value)
    assert USER_KEY not in message
    assert OTHER_KEY not in message
    assert excinfo.value.retryable is False  # INV-4: an ambiguity is never retried


# -- the repair boundary -------------------------------------------------------------------------


def test_only_the_user_key_is_ever_repairable() -> None:
    """The repair contract, asserted directly.

    Widening this set would let the pipeline "fix" a DB-sourced credential by re-reading 3scale,
    which cannot possibly correct it and would send a wrong value with more confidence.
    """
    assert frozenset({"user_key"}) == REPAIRABLE_FIELDS


def test_a_stale_user_key_alone_is_marked_repairable(
    bundle: CredentialBundle, identity: DerivedIdentity, email_cfg: EmailContentConfig
) -> None:
    """The rotation case: only the key is wrong, so one re-read is worth attempting."""
    stale = CredentialBundle(
        user_key=OTHER_KEY,  # type: ignore[arg-type]
        initiator_id=INITIATOR,
        authenticator_key=AUTH_KEY,  # type: ignore[arg-type]
    )
    text, html = render_credentials(bundle, email_cfg, csp_code=CSP)
    result = _check(stale, identity, text, html)
    assert not result.ok
    assert result.fields == {"user_key"}
    assert result.repairable


def test_a_mixed_failure_is_not_repairable(
    identity: DerivedIdentity, email_cfg: EmailContentConfig
) -> None:
    """One unrepairable field poisons the whole attempt -- park it, do not half-fix it."""
    wrong = CredentialBundle(
        user_key=OTHER_KEY,  # type: ignore[arg-type]
        initiator_id="8880002222",
        authenticator_key=AUTH_KEY,  # type: ignore[arg-type]
    )
    text, html = render_credentials(wrong, email_cfg, csp_code=CSP)
    text = text.replace(OTHER_KEY, USER_KEY)
    result = _check(wrong, identity, text, html)
    assert not result.ok
    assert not result.repairable


# -- the authoritative User Key ------------------------------------------------------------------


def test_a_key_that_disagrees_with_3scale_is_caught(
    bundle: CredentialBundle, identity: DerivedIdentity, email_cfg: EmailContentConfig
) -> None:
    """The rotation case at unit level: the mail is self-consistent and still wrong."""
    text, html = render_credentials(bundle, email_cfg, csp_code=CSP)
    result = _check_with_authority(bundle, identity, text, html, authority=OTHER_KEY)
    assert not result.ok
    assert result.fields == {"user_key"}
    assert result.repairable  # a re-read is exactly what fixes this
    assert "current 3scale value" in result.summary()


def test_a_key_that_agrees_with_3scale_verifies(
    bundle: CredentialBundle, identity: DerivedIdentity, email_cfg: EmailContentConfig
) -> None:
    text, html = render_credentials(bundle, email_cfg, csp_code=CSP)
    assert _check_with_authority(bundle, identity, text, html, authority=USER_KEY).ok


def test_the_3scale_comparison_leaks_no_key(
    bundle: CredentialBundle, identity: DerivedIdentity, email_cfg: EmailContentConfig
) -> None:
    text, html = render_credentials(bundle, email_cfg, csp_code=CSP)
    summary = _check_with_authority(bundle, identity, text, html, authority=OTHER_KEY).summary()
    assert USER_KEY not in summary
    assert OTHER_KEY not in summary
