"""Offline tests for LoginPage, run against the captured DOM.

The point of capturing fixtures (spec §7) is that the 3scale layer can be developed and
regression-tested without touching the live portal.  These tests assert that the selectors
LoginPage uses actually resolve against the real page, using stdlib HTML parsing -- no browser,
no network.
"""

from __future__ import annotations

import re
from html.parser import HTMLParser
from pathlib import Path

import pytest

from eko_provision.threescale.pages.login import (
    ALERT_SELECTOR,
    LOGIN_PATH,
    PASSWORD_SELECTOR,
    SUBMIT_SELECTOR,
    USERNAME_SELECTOR,
    LoginPage,
)

FIXTURE = Path(__file__).parent.parent / "fixtures" / "threescale_html" / "login.html"


@pytest.fixture(scope="module")
def html() -> str:
    if not FIXTURE.exists():
        pytest.skip("login.html fixture not captured yet — run bin/capture_dom.py")
    return FIXTURE.read_text(encoding="utf-8")


class _Elements(HTMLParser):
    """Collect (tag, attrs) for every element, so selectors can be checked by id/name/type."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.found: list[tuple[str, dict[str, str]]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.found.append((tag, {k: (v or "") for k, v in attrs}))


def _parse(html: str) -> list[tuple[str, dict[str, str]]]:
    parser = _Elements()
    parser.feed(html)
    parser.close()
    return parser.found


def _by_id(html: str, element_id: str) -> dict[str, str] | None:
    for _tag, attrs in _parse(html):
        if attrs.get("id") == element_id:
            return attrs
    return None


# -- the selectors LoginPage relies on actually exist -------------------------------------------


def test_username_field_exists_with_the_expected_type(html: str) -> None:
    attrs = _by_id(html, USERNAME_SELECTOR.lstrip("#"))
    assert attrs is not None
    assert attrs["name"] == "username"
    assert attrs["type"] == "email"


def test_password_field_exists(html: str) -> None:
    attrs = _by_id(html, PASSWORD_SELECTOR.lstrip("#"))
    assert attrs is not None
    assert attrs["name"] == "password"
    assert attrs["type"] == "password"


def test_form_id_matches_the_submit_selector(html: str) -> None:
    assert 'id="new_session"' in html
    assert SUBMIT_SELECTOR.startswith("#new_session ")


def test_form_posts_to_the_sessions_endpoint(html: str) -> None:
    assert re.search(r'<form[^>]*action="/p/sessions"[^>]*method="post"', html)


def test_submit_button_starts_disabled(html: str) -> None:
    """PatternFly enables it by JS once both fields validate -- so the order must be
    fill-then-click, and clicking first would silently do nothing."""
    button = next(
        (attrs for tag, attrs in _parse(html) if tag == "button" and attrs.get("type") == "submit"),
        None,
    )
    assert button is not None
    assert "disabled" in button


def test_alert_container_exists_for_error_diagnosis(html: str) -> None:
    assert ALERT_SELECTOR.lstrip(".") in html


def test_redactor_did_not_corrupt_the_fixture(html: str) -> None:
    """Regression guard: the `-p` flag pattern once rewrote `pf-m-primary` in captured DOM. A
    corrupted fixture would mean Page Objects built against text the portal never served."""
    assert "***REDACTED***" not in html
    assert "pf-m-primary" in html


# -- behaviour that needs no browser ------------------------------------------------------------


class FakePage:
    """Just enough Page to exercise URL handling."""

    def __init__(self, url: str) -> None:
        self.url = url


def test_url_is_built_from_the_admin_url() -> None:
    page = LoginPage(FakePage(""), "https://example-admin.3scale.net")  # type: ignore[arg-type]
    assert page.url == f"https://example-admin.3scale.net{LOGIN_PATH}"


def test_trailing_slash_on_admin_url_does_not_double() -> None:
    page = LoginPage(FakePage(""), "https://example-admin.3scale.net/")  # type: ignore[arg-type]
    assert "//p/sessions" not in page.url


def test_is_logged_out_detects_the_login_path() -> None:
    on_login = LoginPage(FakePage("https://x/p/sessions/new"), "https://x")  # type: ignore[arg-type]
    on_dash = LoginPage(FakePage("https://x/p/admin/dashboard"), "https://x")  # type: ignore[arg-type]
    assert on_login.is_logged_out() is True
    assert on_dash.is_logged_out() is False
