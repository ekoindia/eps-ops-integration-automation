"""The 3scale accounts listing -- and the INV-2 duplicate gate.

Selectors come from ``tests/fixtures/threescale_html/accounts_list.html``.  What that capture
established:

    input[placeholder="Search an account"]      the search box
    /buyers/accounts?search[query]=<term>       server-side filtering, confirmed working
    table thead th                              Group/Org. | Admin | Signup Date | Plan | Apps | State
    a[href="/buyers/accounts/new"]              "Add an account"

**The search being server-side is what makes INV-2 affordable.**  The tenant holds ~1,910 accounts
across paginated tables; scraping them all to check for a duplicate would be slow and fragile, and
a missed page would read as "no account exists" -- the one wrong answer that leads to a duplicate.
One filtered URL cannot mis-page.

This is also the *authoritative* duplicate check, not the SQLite state store.  A lost or reset state
file must not permit a second account, so the portal is asked every run.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Final
from urllib.parse import quote

from ...errors import ProvisionError
from ...logging_setup import get_logger

if TYPE_CHECKING:  # pragma: no cover - typing only
    from playwright.sync_api import Page

log = get_logger(__name__)

SEARCH_INPUT: Final = "input[placeholder='Search an account']"
ADD_ACCOUNT_LINK: Final = "a[href='/buyers/accounts/new']"
ROW_SELECTOR: Final = "table tbody tr"

#: Rendered when a filter matches nothing. The empty state is itself a <tr>, so a naive row count
#: reports 1 for "no results" -- which would read as "an account exists" and suppress creation.
EMPTY_STATE_MARKER: Final = "No accounts found"

#: An account's own page, as opposed to a sub-resource of it.
ACCOUNT_ROOT: Final = re.compile(r"^/buyers/accounts/\d+$")


class AccountsListPage:
    """Drives ``/buyers/accounts``."""

    def __init__(self, page: Page, admin_url: str) -> None:
        self._page = page
        self._admin_url = admin_url.rstrip("/")

    @property
    def url(self) -> str:
        return f"{self._admin_url}/buyers/accounts"

    @property
    def new_account_url(self) -> str:
        return f"{self._admin_url}/buyers/accounts/new"

    def open(self) -> None:
        self._page.goto(self.url, wait_until="domcontentloaded")

    def search_url(self, term: str) -> str:
        """Server-side filter URL.  ``term`` is percent-encoded, so an org name with spaces works."""
        return f"{self.url}?search%5Bquery%5D={quote(term)}"

    def search(self, term: str) -> list[str]:
        """Return the account URLs matching ``term``, or ``[]``.

        Navigating the filter URL rather than typing into the box: the box is JS-driven and a
        keystroke race would silently return unfiltered results, which is the failure mode that
        produces a duplicate.
        """
        self._page.goto(self.search_url(term), wait_until="domcontentloaded")
        self._page.wait_for_load_state("networkidle")

        # Verified HERE, on the loaded listing -- not before navigating. An earlier version checked
        # from whatever page happened to be open (the dashboard, straight after login), found no
        # search box, and refused to provision at all.
        if not self.has_search_box():
            raise ProvisionError(
                "the accounts listing rendered without its search box, so this filter cannot be "
                f"trusted; refusing to treat {term!r} as 'no account exists'"
            )

        if self.is_empty(self._page.content()):
            log.info(
                "account search found nothing",
                extra={"event": "listing_search", "term": term, "found": 0},
            )
            return []

        # Each row carries TWO such links -- /buyers/accounts/<id> and /<id>/applications -- so
        # matching the prefix reported "2 found" for a single account. Only roots count.
        hrefs: list[str] = []
        links = self._page.locator(f"{ROW_SELECTOR} a[href^='/buyers/accounts/']")
        for index in range(links.count()):
            href = links.nth(index).get_attribute("href")
            if href and ACCOUNT_ROOT.match(href) and href not in hrefs:
                hrefs.append(href)
        log.info(
            "account search returned rows",
            extra={"event": "listing_search", "term": term, "found": len(hrefs)},
        )
        return hrefs

    def find_existing(self, *terms: str) -> str | None:
        """Search each term in turn and return the first account URL found.

        Several terms because the account could have been created by hand under any of them -- the
        CSP code, the organisation name, or the derived username.  Checking all three is what makes
        "no duplicate" a claim rather than a hope.
        """
        for term in terms:
            if not term or not term.strip():
                continue
            matches = self.search(term.strip())
            if matches:
                return matches[0]
        return None

    @staticmethod
    def is_empty(html: str) -> bool:
        """``True`` when the listing rendered its no-results state.

        Separate and static so it can be tested against the captured fixture without a browser.
        """
        return EMPTY_STATE_MARKER in html

    def has_search_box(self) -> bool:
        """Guard against a portal redesign silently disabling the duplicate check."""
        return self._page.locator(SEARCH_INPUT).count() > 0
