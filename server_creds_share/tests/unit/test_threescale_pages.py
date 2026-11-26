"""Offline tests for the listing and add-account Page Objects, against captured DOM.

Every selector asserted here was read off a real page (spec §7). The point is that a portal
redesign breaks these tests rather than breaking a live run.
"""

from __future__ import annotations

import re
from html.parser import HTMLParser
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest

from eko_provision.config import Config
from eko_provision.threescale.pages.accounts_list import (
    ADD_ACCOUNT_LINK,
    EMPTY_STATE_MARKER,
    SEARCH_INPUT,
    AccountsListPage,
)
from eko_provision.threescale.pages.new_account import (
    EMAIL,
    ORG_NAME,
    PASSWORD,
    SUBMIT,
    USERNAME,
    NewAccountPage,
)

FIXTURES = Path(__file__).parent.parent / "fixtures" / "threescale_html"


class _Elements(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.found: list[tuple[str, dict[str, str]]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.found.append((tag, {k: (v or "") for k, v in attrs}))


def _parse(html: str) -> list[tuple[str, dict[str, str]]]:
    p = _Elements()
    p.feed(html)
    p.close()
    return p.found


def _by_id(html: str, element_id: str) -> dict[str, str] | None:
    for _tag, attrs in _parse(html):
        if attrs.get("id") == element_id:
            return attrs
    return None


def _fixture(name: str) -> str:
    path = FIXTURES / name
    if not path.exists():
        pytest.skip(f"{name} not captured yet — run bin/capture_dom.py")
    return path.read_text(encoding="utf-8")


# -- accounts listing ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def listing() -> str:
    return _fixture("accounts_list.html")


def test_search_box_exists(listing: str) -> None:
    """The whole INV-2 gate depends on this input existing."""
    placeholder = SEARCH_INPUT.split("'")[1]
    assert placeholder == "Search an account"
    assert placeholder in listing


def test_add_account_link_exists(listing: str) -> None:
    href = ADD_ACCOUNT_LINK.split("'")[1]
    assert href == "/buyers/accounts/new"
    assert href in listing


def test_expected_table_columns(listing: str) -> None:
    """A renamed column would mean the row parser is reading the wrong cell."""
    for header in ("Group/Org.", "Admin", "Signup Date", "Plan", "Apps", "State"):
        assert header in listing


def test_search_url_encodes_the_term(cfg: Config) -> None:
    page = AccountsListPage(None, cfg.threescale.admin_url)  # type: ignore[arg-type]
    assert page.search_url("24450001").endswith("search%5Bquery%5D=24450001")
    # An org name has spaces; unencoded they would truncate the query.
    assert "%20" in page.search_url("NORTHWIND PRIVATE LIMITED") or "+" in page.search_url(
        "NORTHWIND PRIVATE LIMITED"
    )


def test_urls_are_built_without_doubling(cfg: Config) -> None:
    page = AccountsListPage(None, "https://x.3scale.net/")  # type: ignore[arg-type]
    assert page.url == "https://x.3scale.net/buyers/accounts"
    assert page.new_account_url == "https://x.3scale.net/buyers/accounts/new"


def test_empty_state_is_detected() -> None:
    """The no-results state is itself a <tr>, so a naive row count reports 1 for zero matches --
    which would read as 'an account exists' and wrongly suppress creation."""
    assert AccountsListPage.is_empty(f"<tr><td>{EMPTY_STATE_MARKER}</td></tr>") is True
    assert AccountsListPage.is_empty("<tr><td>NORTHWIND PRIVATE LIMITED</td></tr>") is False


def test_empty_state_marker_matches_the_real_portal_text() -> None:
    assert EMPTY_STATE_MARKER == "No accounts found"


# -- add-account form ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def form() -> str:
    return _fixture("new_account.html")


@pytest.mark.parametrize(
    ("selector", "expected_name"),
    [
        (USERNAME, "account[user][username]"),
        (EMAIL, "account[user][email]"),
        (PASSWORD, "account[user][password]"),
        (ORG_NAME, "account[org_name]"),
    ],
)
def test_every_form_field_exists(form: str, selector: str, expected_name: str) -> None:
    attrs = _by_id(form, selector.lstrip("#"))
    assert attrs is not None, f"{selector} not in the captured form"
    assert attrs["name"] == expected_name


def test_form_posts_to_the_accounts_collection(form: str) -> None:
    assert re.search(r'<form[^>]*id="new_account"', form)
    assert re.search(r'<form[^>]*action="/buyers/accounts"[^>]*method="post"', form)


def test_submit_button_is_not_disabled(form: str) -> None:
    """Unlike the login form, this one posts on a click even when empty -- which is why create()
    fills first and asserts every field is populated before clicking."""
    button = next(
        (a for t, a in _parse(form) if t == "button" and a.get("type") == "submit"), None
    )
    assert button is not None
    assert "disabled" not in button


def test_three_fields_are_required(form: str) -> None:
    for selector in (USERNAME, EMAIL, ORG_NAME):
        attrs = _by_id(form, selector.lstrip("#"))
        assert attrs is not None
        assert "required" in attrs


def test_submit_selector_is_scoped_to_the_form() -> None:
    """The page has other buttons; an unscoped selector could click the wrong one."""
    assert SUBMIT.startswith("form#new_account ")


def test_fixture_carries_no_redaction_in_selector_attributes(form: str, listing: str) -> None:
    for html in (form, listing):
        for value in re.findall(r'\b(?:class|id|name|type)="([^"]*)"', html):
            assert "***REDACTED***" not in value


# -- the creation gate --------------------------------------------------------------------------


def test_create_is_blocked_when_the_gate_is_off(cfg: Config) -> None:
    """require_account_creation() is called before the click, so the gate cannot be bypassed by
    reaching this method some other way."""
    from uuid import UUID

    from eko_provision.errors import ConfigError
    from eko_provision.models import CspRecord, DerivedIdentity

    identity = DerivedIdentity.from_sources(
        CspRecord(display_name="NORTHWIND PRIVATE LIMITED", service_provider="51251", cell="9990000080"),
        UUID("11111111-2222-3333-4444-555555555555"),
        partner_name="NORTHWIND PRIVATE LIMITED",
        org_name="NORTHWIND PRIVATE LIMITED",
    )
    page = NewAccountPage(None, cfg)  # type: ignore[arg-type]
    with pytest.raises(ConfigError, match="ALLOW_ACCOUNT_CREATION"):
        page.create(identity, "someone@example.com", csp_code="24450001")


def test_gate_is_checked_before_any_page_interaction(cfg: Config) -> None:
    """page is None here: if the gate were checked after navigating, this would raise
    AttributeError instead of ConfigError."""
    from uuid import UUID

    from eko_provision.errors import ConfigError
    from eko_provision.models import CspRecord, DerivedIdentity

    identity = DerivedIdentity.from_sources(
        CspRecord(display_name="A B", service_provider="1", cell="9990000080"),
        UUID("11111111-2222-3333-4444-555555555555"),
        partner_name="A B",
        org_name="A B",
    )
    with pytest.raises(ConfigError):
        NewAccountPage(None, cfg).create(identity, "a@b.com", csp_code="24450001")  # type: ignore[arg-type]


# -- account page: reaching the application -----------------------------------------------------


@pytest.fixture(scope="module")
def account_html() -> str:
    return _fixture("account.html")


def test_application_is_found_by_href_relationship(account_html: str) -> None:
    """By href, not by the name "<DisplayName>'s App". The live page does follow that convention,
    but matching on a 3scale-generated string couples us to apostrophes and renames."""
    from eko_provision.threescale.pages.account import AccountPage

    paths = AccountPage.extract_application_paths(account_html)
    assert paths == ["/p/admin/applications/1409627345186"]


def test_new_and_edit_links_are_not_mistaken_for_applications() -> None:
    from eko_provision.threescale.pages.account import AccountPage

    html = (
        '<a href="/p/admin/applications/new">New Application</a>'
        '<a href="/p/admin/applications/123">Real App</a>'
        '<a href="/p/admin/applications/123/edit">Edit</a>'
    )
    assert AccountPage.extract_application_paths(html) == ["/p/admin/applications/123"]


# -- application page ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def application_html() -> str:
    return _fixture("application_pending.html")


def test_state_is_read_as_pending(application_html: str) -> None:
    from eko_provision.threescale.pages.application import ApplicationPage

    assert ApplicationPage.extract_state(application_html) == "Pending"


def test_the_real_accept_form_is_present(application_html: str) -> None:
    from eko_provision.threescale.pages.application import ApplicationPage

    assert ApplicationPage.has_accept_form(application_html)


def test_accept_selector_is_scoped_to_the_accept_form() -> None:
    """The page has TWO things reading 'Accept'. The <a onclick=toggle_accept_reject() href="#">
    one only toggles a panel -- an earlier attempt clicked it and reported success while the
    application stayed Pending."""
    from eko_provision.threescale.pages.application import ACCEPT_SUBMIT

    for alternative in ACCEPT_SUBMIT.split(","):
        assert alternative.strip().startswith("form[action$='/accept'] ")


@pytest.fixture(scope="module")
def application_button_html() -> str:
    return _fixture("application_pending_button.html")


@pytest.mark.parametrize(
    ("fixture", "element"),
    [("application_pending.html", "<input"), ("application_pending_button.html", "<button")],
)
def test_the_accept_form_holds_exactly_one_submit_in_both_shapes(
    fixture: str, element: str
) -> None:
    """3scale served ``<input name="commit">`` until 2026-10-14 and ``<button>`` from then on.
    Pinned to the input, CSP 57890001 parked with the Accept form right there on the page."""
    from eko_provision.threescale.pages.application import ACCEPT_SUBMIT, ApplicationPage

    tags = ApplicationPage.accept_submit_tags(_fixture(fixture))
    assert len(tags) == 1
    assert tags[0].startswith(element)
    assert f"{element[1:]}[type='submit']" in ACCEPT_SUBMIT


def test_the_reject_form_has_a_submit_button_of_its_own(application_button_html: str) -> None:
    """Why the form scope is load-bearing in the new markup: an unscoped
    ``button[type=submit]`` finds Accept first today, and Reject the day the order changes."""
    reject = re.search(r'<form[^>]*action="[^"]*/reject".*?</form>', application_button_html, re.S)
    assert reject is not None
    assert re.search(r'<button[^>]*type="submit"[^>]*>Reject</button>', reject.group(0))
    assert re.search(r'<a[^>]*toggle_accept_reject\(\)[^>]*>Accept</a>', reject.group(0))


def test_the_decoy_accept_link_exists_in_the_real_dom(application_html: str) -> None:
    """Proves the trap is real, so nobody 'simplifies' the selector later."""
    assert "toggle_accept_reject()" in application_html
    assert re.search(r'<a[^>]*toggle_accept_reject\(\)[^>]*>Accept</a>', application_html)


def test_referrer_filter_form_is_the_whitelist(application_html: str) -> None:
    """Decision D7: the Indian IPs go into 3scale's Referrer Filters."""
    from eko_provision.threescale.pages.application import ApplicationPage

    assert ApplicationPage.has_referrer_form(application_html)
    assert 'id="referrer_filter"' in application_html
    assert 'id="referrer_filters"' in application_html


def test_referrer_form_is_ajax_not_a_navigation(application_html: str) -> None:
    """data-remote="true" means no page load follows the submit -- waiting for one would hang."""
    assert re.search(
        r'<form[^>]*action="[^"]*/referrer_filters"[^>]*data-remote="true"', application_html
    )


def test_user_key_element_exists(application_html: str) -> None:
    assert 'id="cinstance-user-key"' in application_html


def test_the_fixture_does_not_carry_the_live_user_key(application_html: str) -> None:
    """The redactor caught the 32-hex before this file was written, which is why it is safe to
    commit a fixture captured from a real partner's application."""
    assert not re.search(r">\s*[0-9a-f]{32}\s*<", application_html)
    assert "***REDACTED***" in application_html


# -- the reuse path runs past the closed accept gate --------------------------------------------


class _StateOnlyPage:
    """Just enough Page for ``state()``: one locator returning a State group with fixed text."""

    def __init__(self, state_text: str) -> None:
        self._state_text = state_text

    def locator(self, selector: str) -> _FakeLocator:
        return _FakeLocator(self._state_text)


class _FakeLocator:
    def __init__(self, text: str) -> None:
        self._text = text
        self.first = self

    def count(self) -> int:
        return 1 if self._text else 0

    def inner_text(self) -> str:
        return f"State\n{self._text}"

    def click(self) -> None:  # pragma: no cover - reaching this is the bug under test
        raise AssertionError("clicked Accept on an application that was already Live")


def test_an_already_live_application_skips_accept_without_consulting_the_gate(
    cfg: Config,
) -> None:
    """Pins the behaviour that made finding §0 possible, so the next reader is not surprised.

    ``is_pending()`` is checked BEFORE ``require_application_accept()``, so an already-Live
    application returns False having never consulted the gate. That is correct — there is nothing
    irreversible left to refuse — but it means "both provisioning gates are off" does NOT imply
    "this run cannot proceed". Combined with ``ACCOUNT_REUSED`` having no gate, an existing partner
    runs reuse → skip-accept → whitelist → harvest → send with both gates at 0.
    """
    from eko_provision.threescale.pages.application import ApplicationPage

    assert cfg.threescale.allow_application_accept is False
    page = ApplicationPage(_StateOnlyPage("Live"), cfg)  # type: ignore[arg-type]

    # No ConfigError: the gate is never reached. _FakeLocator.click would fail loudly if it were.
    assert page.accept(csp_code="24450001") is False


def test_a_pending_application_does_consult_the_gate(cfg: Config) -> None:
    """The other half: when there IS something irreversible to do, the gate refuses."""
    from eko_provision.errors import ConfigError
    from eko_provision.threescale.pages.application import ApplicationPage

    assert cfg.threescale.allow_application_accept is False
    page = ApplicationPage(_StateOnlyPage("Pending"), cfg)  # type: ignore[arg-type]

    with pytest.raises(ConfigError, match="ALLOW_APPLICATION_ACCEPT"):
        page.accept(csp_code="24450001")


@pytest.mark.parametrize("state_text", ["", "Suspended", "Something 3scale adds next year"])
def test_only_a_positive_live_skips_accept(cfg: Config, state_text: str) -> None:
    """"Not Pending" used to mean "already Live", so a state group that had not rendered, or a
    Suspended application, skipped Accept and the run mailed credentials for it."""
    from eko_provision.errors import ProvisionError
    from eko_provision.threescale.pages.application import ApplicationPage

    page = ApplicationPage(_StateOnlyPage(state_text), cfg)  # type: ignore[arg-type]
    with pytest.raises(ProvisionError):
        page.accept(csp_code="24450001")


def test_an_unrendered_state_is_transient(cfg: Config) -> None:
    """Most likely a slow render: an attempt is spent and the next tick reads the page again."""
    from eko_provision.errors import TransientError
    from eko_provision.threescale.pages.application import ApplicationPage

    page = ApplicationPage(_StateOnlyPage(""), cfg)  # type: ignore[arg-type]
    with pytest.raises(TransientError) as caught:
        page.accept(csp_code="24450001")
    assert caught.value.retryable is True


def test_a_suspended_application_quarantines(cfg: Config) -> None:
    """A definite non-Live answer Accept cannot fix. Un-suspending a partner is a human's call."""
    from eko_provision.errors import QuarantineError
    from eko_provision.threescale.pages.application import ApplicationPage

    page = ApplicationPage(_StateOnlyPage("Suspended"), cfg)  # type: ignore[arg-type]
    with pytest.raises(QuarantineError, match="Suspended"):
        page.accept(csp_code="24450001")


class _AcceptsInto:
    """A Pending application whose state after the Accept click is ``after``."""

    def __init__(self, after: str) -> None:
        self.state = "Pending"
        self.after = after

    def locator(self, selector: str) -> Any:
        page = self

        class _Loc:
            first = None

            def __init__(self) -> None:
                self.first = self

            def count(self) -> int:
                return 1

            def inner_text(self) -> str:
                return f"State\n{page.state}"

            def click(self) -> None:
                page.state = page.after

        return _Loc()

    def wait_for_load_state(self, state: str) -> None:
        return None


@pytest.mark.parametrize(("after", "live"), [("Live", True), ("", False), ("Suspended", False)])
def test_accept_confirms_the_application_went_live(
    valid_env: dict[str, str], after: str, live: bool
) -> None:
    """"No longer Pending" is not "Live" either -- the same rule, applied to the click's answer."""
    from eko_provision.errors import TransientError
    from eko_provision.threescale.pages.application import ApplicationPage

    cfg = Config.load(env={**valid_env, "ALLOW_APPLICATION_ACCEPT": "1"})
    page = ApplicationPage(_AcceptsInto(after), cfg)  # type: ignore[arg-type]
    if live:
        assert page.accept(csp_code="24450001") is True
    else:
        with pytest.raises(TransientError, match="not Live"):
            page.accept(csp_code="24450001")


def test_the_account_form_receives_the_bracketed_org_name(cfg: Config) -> None:
    """The form field gets "NAME (CSPCODE)"; the duplicate-search term stays the plain name.

    Keeping them different is deliberate: searching for the bracketed string would miss an account
    someone created by hand under the plain name, which is exactly the miss that produces a
    duplicate (INV-2).
    """
    from eko_provision.models import DerivedIdentity
    from eko_provision.threescale.pages.new_account import ORG_NAME, NewAccountPage

    filled: dict[str, str] = {}

    class _RecordingPage:
        def fill(self, selector: str, value: str) -> None:
            filled[selector] = value

    identity = DerivedIdentity(
        username="QUILLON.SERVICES",
        org_name="QUILLON SERVICES PRIVATE LIMITED",
        initiator_id="9990001111",
        authenticator_key=UUID("11111111-2222-3333-4444-555555555555"),
    )
    page = NewAccountPage(_RecordingPage(), cfg)  # type: ignore[arg-type]
    page.fill(identity, "partner@example.com", "pw", csp_code="41750001")

    assert filled[ORG_NAME] == "QUILLON SERVICES PRIVATE LIMITED (41750001)"
    # The model's value is untouched, because it is also a search term.
    assert identity.org_name == "QUILLON SERVICES PRIVATE LIMITED"


# -- Playwright's exceptions are translated at the provisioner boundary ---------------------------


class _PlaywrightTimeout(Exception):
    """Stands in for ``playwright._impl._errors.TimeoutError``, which is not builtins.TimeoutError."""


_PlaywrightTimeout.__module__ = "playwright._impl._errors"


def _provisioner(cfg: Config, raising: BaseException) -> Any:
    from eko_provision.threescale.provision import ThreescaleProvisioner

    provisioner = ThreescaleProvisioner(object(), cfg)  # type: ignore[arg-type]

    def _boom() -> None:
        raise raising

    provisioner._ensure_session = _boom  # type: ignore[method-assign]
    return provisioner


def test_a_playwright_error_from_a_browser_step_becomes_transient(cfg: Config) -> None:
    """Escaping untranslated, it skipped every handler in ``pipeline.process``: no attempt spent,
    the rest of the queue abandoned, and a fresh 3scale login every tick forever."""
    from eko_provision.errors import TransientError
    from eko_provision.models import ProvisionedAccount

    account = ProvisionedAccount(
        account_id="1", application_id="2", created=False, password_fingerprint=""
    )
    provisioner = _provisioner(
        cfg, _PlaywrightTimeout("Page.goto: Timeout 30000ms exceeded.\nCall log:\n  - navigating")
    )
    with pytest.raises(TransientError) as caught:
        provisioner.harvest_user_key(account, csp_code="24450001")
    assert caught.value.retryable is True
    assert caught.value.csp_code == "24450001"
    assert "Timeout 30000ms" in str(caught.value)
    assert "Call log" not in str(caught.value)  # first line only
    assert isinstance(caught.value.__cause__, _PlaywrightTimeout)


def test_our_own_errors_and_foreign_ones_pass_through_untouched(cfg: Config) -> None:
    """A page's QuarantineError must stay a quarantine, and only Playwright's errors are translated
    -- anything else is a bug, and the pipeline's last-resort handler is where that is counted."""
    from eko_provision.errors import QuarantineError

    with pytest.raises(QuarantineError):
        _provisioner(cfg, QuarantineError("no User Key element")).find_account("24450001")
    with pytest.raises(KeyError):
        _provisioner(cfg, KeyError("x")).find_account("24450001")


def test_every_browser_step_on_the_provisioner_is_translated() -> None:
    """A method added later without the decorator would reopen the escape; this names them all."""
    from eko_provision.threescale import provision

    public = {
        name
        for name, member in vars(provision.ThreescaleProvisioner).items()
        if callable(member) and not name.startswith("_")
    }
    wrapped = {
        name
        for name in public
        if getattr(getattr(provision.ThreescaleProvisioner, name), "__wrapped__", None)
    }
    assert public == wrapped, f"not translated: {sorted(public - wrapped)}"
