"""The 3scale admin login page.

Selectors here are taken from the captured DOM in ``tests/fixtures/threescale_html/login.html``,
not guessed.  What that capture showed:

    <form action="/p/sessions" method="post" id="new_session" class="pf-c-form">
      <input id="session_username" name="username" type="email"    required>
      <input id="session_password" name="password" type="password" required>
      <button type="submit" class="pf-c-button pf-m-primary … pf-m-disabled" disabled>

Two consequences that a guessed implementation would have got wrong:

**The submit button starts disabled.**  It is PatternFly, enabled by JavaScript once both fields
validate.  Clicking before filling does nothing, so the order is fill-then-click and Playwright's
auto-waiting handles the enable.  This is also why we do not submit by pressing Enter as a
shortcut -- the form is ``novalidate`` and driven by JS.

**Success is asserted by leaving the page, not by finding a dashboard element.**  Where a
successful login lands is a tenant setting; that it is no longer ``/p/sessions/new`` is not.
"""

from __future__ import annotations

from contextlib import suppress
from typing import TYPE_CHECKING, Final

from ...errors import ProvisionError, TransientError
from ...logging_setup import get_logger
from ...redact import REDACTOR

if TYPE_CHECKING:  # pragma: no cover - typing only
    from playwright.sync_api import Page

log = get_logger(__name__)

USERNAME_SELECTOR: Final = "#session_username"
PASSWORD_SELECTOR: Final = "#session_password"
SUBMIT_SELECTOR: Final = "#new_session button[type=submit]"

#: The path that means "not logged in". Present in the URL before login and after a rejection.
LOGIN_PATH: Final = "/p/sessions/new"

#: PatternFly's inline alert. Carries "Incorrect email or password" on a rejection.
ALERT_SELECTOR: Final = ".pf-c-alert__title"


class LoginPage:
    """Drives ``/p/sessions/new``."""

    def __init__(self, page: Page, admin_url: str) -> None:
        self._page = page
        self._admin_url = admin_url.rstrip("/")

    @property
    def url(self) -> str:
        return f"{self._admin_url}{LOGIN_PATH}"

    def open(self) -> None:
        self._page.goto(self.url, wait_until="domcontentloaded")

    def log_in(self, username: str, password: str) -> None:
        """Authenticate, or raise with a message that says which failure this was.

        Distinguishing "wrong password" from "2FA appeared" from "the page never loaded" matters
        because only the last is worth retrying -- and a retry loop against a login form is how
        an account gets locked.
        """
        self.open()
        self._page.fill(USERNAME_SELECTOR, username)
        self._page.fill(PASSWORD_SELECTOR, password)
        # Auto-waiting covers the JS that enables the button once both fields validate.
        self._page.click(SUBMIT_SELECTOR)

        try:
            # Success is defined as leaving the login path, whatever we land on.
            self._page.wait_for_url(lambda url: LOGIN_PATH not in url, timeout=30_000)
        except Exception as e:
            raise self._diagnose() from e

        log.info(
            "authenticated to the 3scale admin portal",
            extra={"event": "threescale_login", "landed": REDACTOR.scrub(self._page.url)},
        )

    def _diagnose(self) -> ProvisionError:
        """Turn "still on the login page" into a specific, actionable error."""
        # Both reads are best-effort: we are already in a failure path, and a DOM read that
        # itself fails must not replace the diagnosis with a less useful error.
        message = ""
        with suppress(Exception):
            alert = self._page.locator(ALERT_SELECTOR)
            if alert.count() and alert.first.is_visible():
                message = alert.first.inner_text().strip()

        page_text = ""
        with suppress(Exception):
            page_text = (self._page.inner_text("body") or "").lower()

        if any(
            marker in page_text
            for marker in ("two-factor", "2fa", "authenticator app", "verification code", "one-time")
        ):
            return ProvisionError(
                "the 3scale login presented a two-factor / verification step, which this "
                "automation cannot complete. A human must log in and the session must be "
                "supplied another way."
            )
        if message:
            return ProvisionError(
                f"3scale rejected the login: {REDACTOR.scrub(message)} -- check "
                "THREESCALE_USERNAME and THREESCALE_PASSWORD"
            )
        return TransientError(
            "the 3scale login did not complete and the page showed no error; treating as "
            "transient"
        )

    def is_logged_out(self) -> bool:
        return LOGIN_PATH in self._page.url
