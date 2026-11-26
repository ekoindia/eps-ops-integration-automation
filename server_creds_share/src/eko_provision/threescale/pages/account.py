"""An account's page -- the bridge from account to application.

Selectors come from ``tests/fixtures/threescale_html/account.html``:

    a[href^="/p/admin/applications/"]      →  "NORTHWIND PRIVATE LIMITED's App"
    "1 Application"                            the count, rendered as text

The application is located **by relationship** -- the only link on the account's page pointing at
``/p/admin/applications/`` -- rather than by matching the name ``<DisplayName>'s App``.  The spec
describes that naming convention and the live page does follow it, but matching on it would couple
us to a string 3scale generates: an org name containing an apostrophe, or a partner who renames
their app, and the lookup silently finds nothing.  The href relationship cannot drift that way.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

from ...errors import QuarantineError
from ...logging_setup import get_logger
from ...models import Stage

if TYPE_CHECKING:  # pragma: no cover - typing only
    from playwright.sync_api import Page

log = get_logger(__name__)

APPLICATION_LINK: Final = "a[href^='/p/admin/applications/']"


class AccountPage:
    """Drives ``/buyers/accounts/<id>``."""

    def __init__(self, page: Page, admin_url: str) -> None:
        self._page = page
        self._admin_url = admin_url.rstrip("/")

    def open(self, account_path: str) -> None:
        """``account_path`` is what the listing search or a create redirect handed us."""
        url = account_path if account_path.startswith("http") else f"{self._admin_url}{account_path}"
        self._page.goto(url, wait_until="domcontentloaded")
        self._page.wait_for_load_state("networkidle")

    def application_paths(self) -> list[str]:
        """Every application path linked from this account, de-duplicated, in DOM order."""
        found: list[str] = []
        links = self._page.locator(APPLICATION_LINK)
        for index in range(links.count()):
            href = links.nth(index).get_attribute("href")
            # /new and /edit are controls, not applications.
            if href and href not in found and not href.rstrip("/").endswith(("new", "edit")):
                found.append(href)
        return found

    def sole_application_path(self, *, csp_code: str) -> str:
        """The account's one application.

        Zero or several is INV-4 territory: a partner with two applications means two User Keys,
        and choosing between them would be a guess about which credential to send.
        """
        paths = self.application_paths()
        if not paths:
            raise QuarantineError(
                "the account has no application, so there is no User Key to harvest -- 3scale "
                "normally creates one with the account, so this needs a human",
                stage=Stage.ACCOUNT_CREATED.value,
                csp_code=csp_code,
            )
        if len(paths) > 1:
            raise QuarantineError(
                f"the account has {len(paths)} applications; refusing to choose which User Key to "
                f"send ({paths})",
                stage=Stage.ACCOUNT_CREATED.value,
                csp_code=csp_code,
            )
        log.info("located the application", extra={"event": "application_found", "path": paths[0]})
        return paths[0]

    @staticmethod
    def extract_application_paths(html: str) -> list[str]:
        """Same rule, applied to saved HTML.  Lets the relationship logic be tested offline."""
        import re

        found: list[str] = []
        for match in re.finditer(r'href="(/p/admin/applications/[^"]*)"', html):
            href = match.group(1)
            if href not in found and not href.rstrip("/").endswith(("new", "edit")):
                found.append(href)
        return found
