from __future__ import annotations

from pathlib import Path

import pytest

from eko_provision.compose import render_credentials, render_reply
from eko_provision.config import Config, EmailContentConfig
from eko_provision.errors import QuarantineError
from eko_provision.models import CredentialBundle

GOLDEN = Path(__file__).parent.parent / "fixtures" / "golden" / "credentials.txt"
GOLDEN_HTML = Path(__file__).parent.parent / "fixtures" / "golden" / "credentials.html"

USER_KEY = "9f8e7d6c5b4a39281706f5e4d3c2b1a0"
INITIATOR = "9990001111"
AUTH_KEY = "11111111-2222-3333-4444-555555555555"
#: The credential mail now names the cspid the partner should test with, so every render
#: needs one. Blank is its own test below.
CSP = "41570001"


@pytest.fixture
def bundle() -> CredentialBundle:
    return CredentialBundle(
        user_key=USER_KEY,  # type: ignore[arg-type]
        initiator_id=INITIATOR,
        authenticator_key=AUTH_KEY,  # type: ignore[arg-type]
    )


@pytest.fixture
def email_cfg(cfg: Config) -> EmailContentConfig:
    return cfg.email


# -- the golden file ----------------------------------------------------------------------------


def test_text_body_matches_the_golden_file(
    bundle: CredentialBundle, email_cfg: EmailContentConfig
) -> None:
    """Any wording change must be a deliberate, visible diff to the golden file."""
    text, _ = render_credentials(bundle, email_cfg, csp_code=CSP)
    assert text == GOLDEN.read_text(encoding="utf-8")


def test_html_body_matches_the_golden_file(
    bundle: CredentialBundle, email_cfg: EmailContentConfig
) -> None:
    _, html = render_credentials(bundle, email_cfg, csp_code=CSP)
    assert html == GOLDEN_HTML.read_text(encoding="utf-8")


def test_layout_matches_the_sent_mail_paragraph_spacing(
    bundle: CredentialBundle, email_cfg: EmailContentConfig
) -> None:
    """Three label/value pairs are deliberately NOT blank-separated -- they are one visual unit in
    the sent mail. The credential lines, by contrast, are."""
    text, _ = render_credentials(bundle, email_cfg, csp_code=CSP)
    assert "Production Base URL:\nhttps://" in text
    assert "Note:\nUse the Authenticator Key" in text
    assert "Please refer to the authentication guide here:\nhttp" in text
    assert "Kindly send your Postman response details to:\n📧 " in text
    assert f"Developer Key: {USER_KEY}\n\nInitiator ID: {INITIATOR}\n" in text


def test_no_body_starts_with_a_blank_line(
    bundle: CredentialBundle, email_cfg: EmailContentConfig
) -> None:
    """Regression: the Jinja comment block emitted its trailing newline, so every rendered email
    opened with an empty line. The golden files could not catch it -- they were generated FROM the
    buggy output, so they only ever caught changes, never pre-existing wrongness."""
    text, html = render_credentials(bundle, email_cfg, csp_code=CSP)
    assert text.startswith("Dear Partner,")
    assert html.startswith("<div")
    assert render_reply().startswith("Hi Team,")


def test_credential_labels_use_a_single_space(
    bundle: CredentialBundle, email_cfg: EmailContentConfig
) -> None:
    """The sent mail's padding is inconsistent (Developer Key padded, Initiator ID not), which
    is hand-typing rather than intentional alignment -- so we normalise."""
    text, _ = render_credentials(bundle, email_cfg, csp_code=CSP)
    for label in ("Developer Key:", "Initiator ID:", "Authenticator Key:"):
        assert f"{label}  " not in text


def test_example_url_uses_the_initiator_id(
    bundle: CredentialBundle, email_cfg: EmailContentConfig
) -> None:
    """The spec is explicit: mobile_number: in the example URL is the Initiator ID, not a
    hardcoded sample."""
    text, html = render_credentials(bundle, email_cfg, csp_code=CSP)
    expected = f"mobile_number:{INITIATOR}/balance"
    assert expected in text
    assert expected in html


def test_all_three_credentials_appear_in_both_parts(
    bundle: CredentialBundle, email_cfg: EmailContentConfig
) -> None:
    """A partner reading one part and a colleague reading the other must not see different
    credentials."""
    text, html = render_credentials(bundle, email_cfg, csp_code=CSP)
    for value in (USER_KEY, INITIATOR, AUTH_KEY):
        assert value in text
        assert value in html


def test_emoji_and_utf8_survive(bundle: CredentialBundle, email_cfg: EmailContentConfig) -> None:
    text, html = render_credentials(bundle, email_cfg, csp_code=CSP)
    for emoji in ("🔗", "🔑", "🧪", "📧"):
        assert emoji in text
    for emoji in ("🔗", "🔑", "🧪", "📧"):
        assert emoji in html


def test_urls_come_from_config(bundle: CredentialBundle, email_cfg: EmailContentConfig) -> None:
    text, _ = render_credentials(bundle, email_cfg, csp_code=CSP)
    assert email_cfg.production_base_url in text
    assert email_cfg.auth_guide_url in text
    assert email_cfg.postman_support_email in text


def test_trailing_slash_on_base_url_does_not_double(
    bundle: CredentialBundle, valid_env: dict[str, str]
) -> None:
    valid_env["PRODUCTION_BASE_URL"] = "https://api.eko.in:25002/ekoicici/"
    text, _ = render_credentials(bundle, Config.load(env=valid_env).email, csp_code=CSP)
    assert "ekoicici//v1" not in text
    assert "ekoicici/v1/customers" in text


def test_no_template_delimiters_survive(
    bundle: CredentialBundle, email_cfg: EmailContentConfig
) -> None:
    text, html = render_credentials(bundle, email_cfg, csp_code=CSP)
    for body in (text, html):
        assert "{{" not in body
        assert "{%" not in body


# -- pre-flight: the last line of defence before a draft exists ---------------------------------


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("user_key", "NjkxYWMyYjEtMzlmZi1iM2MwLTUxNjYtOGY1MjIzMmYxYjhh"),
        ("authenticator_key", "691ac2b1-39ff-b3c0-5166-8f52232f1b8a"),
        ("initiator_id", "6000005341"),
    ],
)
def test_spec_sample_values_are_refused_at_the_model(field: str, value: str) -> None:
    """CredentialBundle refuses these, so compose can never even be reached with one."""
    payload = {"user_key": USER_KEY, "initiator_id": INITIATOR, "authenticator_key": AUTH_KEY}
    payload[field] = value
    with pytest.raises(QuarantineError, match="sample value"):
        CredentialBundle(**payload)  # type: ignore[arg-type]


def test_blank_url_is_refused(bundle: CredentialBundle, valid_env: dict[str, str]) -> None:
    valid_env["DEVELOPER_PORTAL_URL"] = "not-a-url"
    with pytest.raises(QuarantineError, match="developer_portal_url"):
        render_credentials(bundle, Config.load(env=valid_env).email, csp_code=CSP)


@pytest.mark.parametrize("missing", [None, "", "   "])
def test_blank_csp_code_is_refused(
    bundle: CredentialBundle, email_cfg: EmailContentConfig, missing: str | None
) -> None:
    """The mail now tells the partner which cspid to test with, so a blank one is not renderable.

    Without this the body would go out reading ``test it for the cspid:`` with nothing after it --
    exactly the plausible-looking output INV-4 exists to stop. ``StrictUndefined`` cannot catch it:
    ``None`` is defined, and Jinja would happily render the literal string "None".
    """
    with pytest.raises(QuarantineError, match="csp_code is empty"):
        render_credentials(bundle, email_cfg, csp_code=missing)


def test_the_cspid_reaches_both_bodies(
    bundle: CredentialBundle, email_cfg: EmailContentConfig
) -> None:
    """A partner reading the HTML part and a colleague reading the text part must see the same id."""
    text, html = render_credentials(bundle, email_cfg, csp_code="C7728001")
    assert "test it for the cspid: C7728001." in text
    assert "C7728001" in html


def test_csp_code_is_carried_onto_the_error(
    bundle: CredentialBundle, valid_env: dict[str, str]
) -> None:
    valid_env["AUTH_GUIDE_URL"] = "nope"
    with pytest.raises(QuarantineError) as excinfo:
        render_credentials(bundle, Config.load(env=valid_env).email, csp_code="C7728001")
    assert excinfo.value.csp_code == "C7728001"


# -- reply-all body -----------------------------------------------------------------------------


def test_reply_body_is_the_specified_wording() -> None:
    assert render_reply() == "Hi Team,\nCredentials have been shared.\n"


def test_reply_body_appends_the_quote() -> None:
    body = render_reply("> On Mon, someone wrote:\n> original text")
    assert body.startswith("Hi Team,\nCredentials have been shared.")
    assert "> original text" in body
