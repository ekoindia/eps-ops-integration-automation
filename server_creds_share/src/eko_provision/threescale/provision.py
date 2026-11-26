"""PROVISION / WHITELIST / HARVEST: the ``ProvisioningPort`` implementation.

Assembles the five Page Objects into the four operations the pipeline needs.  All the DOM knowledge
lives in the pages; this file is about *order* and *idempotency*.

The load-bearing decision is where the duplicate check lives.  ``provision()`` searches the
accounts listing **every time**, even when the state store already says ``ACCOUNT_CREATED``:

* the state store is a local SQLite file.  Lose it, reset it, or run from a second machine and its
  UNIQUE constraint protects nothing.
* the portal is the system of record.  If an account exists there, a second one must not be made,
  whatever our own bookkeeping believes.

So SQLite is the fast path and the listing is the authority (INV-2).  Three terms are searched --
CSP code, organisation name, derived username -- because an account created by hand could be
findable under any of them.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from functools import wraps
from typing import TYPE_CHECKING, Final, ParamSpec, TypeVar

from ..config import Config
from ..errors import ProvisionError, QuarantineError, TransientError
from ..logging_setup import get_logger
from ..models import DerivedIdentity, ProvisionedAccount
from ..redact import REDACTOR
from .browser import browser_context
from .pages.account import AccountPage
from .pages.accounts_list import AccountsListPage
from .pages.application import ApplicationPage
from .pages.login import LoginPage
from .pages.new_account import NewAccountPage

if TYPE_CHECKING:  # pragma: no cover - typing only
    from playwright.sync_api import Page

log = get_logger(__name__)

#: An account created by reuse has no password of ours to fingerprint.
NO_PASSWORD_FINGERPRINT: Final = ""

_P = ParamSpec("_P")
_R = TypeVar("_R")


def _is_playwright_error(error: BaseException) -> bool:
    """True for anything Playwright raises -- ``Error``, its ``TimeoutError``, ``TargetClosedError``.

    Read off the class's module rather than an ``isinstance`` against ``playwright.sync_api.Error``,
    so this module still imports without Playwright installed -- the same reason every Playwright
    import in the package is lazy or ``TYPE_CHECKING``-only -- and so a test can model one without
    launching a browser.
    """
    return any(cls.__module__.startswith("playwright") for cls in type(error).__mro__)


def playwright_errors_are_transient(func: Callable[_P, _R]) -> Callable[_P, _R]:
    """Translate a Playwright exception escaping a browser step into ``TransientError``.

    **Why at this boundary.**  ``pipeline.process`` decides what a failure costs by this project's
    error taxonomy, and Playwright's exceptions are not in it -- ``playwright``'s ``TimeoutError`` is
    not even ``builtins.TimeoutError``.  So a portal that rendered slowly raised straight through
    ``process()``, ``run_once()`` and ``main()``: no attempt was spent, the rest of the queue never
    ran, and the next tick opened Chromium and logged into the *shared* 3scale account to fail the
    same way -- forever, since the attempt cap only counts what ``fail()`` sees.

    **Transient, because that is what they almost always are** -- a timeout, a detached frame, a
    navigation that raced -- and because retrying one is bounded by ``MAX_ATTEMPTS`` like any other
    transient.  That is safe on the create path too: INV-2 rests on the listing search, which
    ``provision()`` runs again on every attempt, so an account the timed-out submit did create is
    found and reused rather than made twice.

    Our own ``ProvisionError`` subclasses pass through untouched -- a ``QuarantineError`` from a page
    must stay a quarantine.  The message keeps only the exception's first line, scrubbed: Playwright
    appends a call log naming selectors and, for ``fill``, potentially the value being typed.
    """

    @wraps(func)
    def wrapper(*args: _P.args, **kwargs: _P.kwargs) -> _R:
        try:
            return func(*args, **kwargs)
        except ProvisionError:
            raise
        except Exception as e:
            if not _is_playwright_error(e):
                raise
            first_line = (str(e).strip().splitlines() or [""])[0][:300]
            csp = kwargs.get("csp_code")
            raise TransientError(
                f"browser step {func.__name__} failed: {type(e).__name__}: "
                f"{REDACTOR.scrub(first_line)}",
                stage=None,
                csp_code=csp if isinstance(csp, str) else None,
            ) from e

    return wrapper


class ThreescaleProvisioner:
    """Implements ``ProvisioningPort`` against a logged-in page."""

    def __init__(self, page: Page, cfg: Config) -> None:
        self._page = page
        self._cfg = cfg
        base = cfg.threescale.admin_url
        self._login = LoginPage(page, base)
        self._listing = AccountsListPage(page, base)
        self._new_account = NewAccountPage(page, cfg)
        self._account = AccountPage(page, base)
        self._application = ApplicationPage(page, cfg)

    # -- session -------------------------------------------------------------------------------

    @playwright_errors_are_transient
    def log_in(self) -> None:
        assert self._cfg.threescale.username is not None
        assert self._cfg.threescale.password is not None
        self._login.log_in(
            self._cfg.threescale.username, self._cfg.threescale.password.get_secret_value()
        )

    def _ensure_session(self) -> None:
        """Re-authenticate if the portal has dropped us back to the login page."""
        if self._login.is_logged_out():
            log.info("session expired; re-authenticating", extra={"event": "relogin"})
            self.log_in()

    # -- ProvisioningPort ----------------------------------------------------------------------

    @playwright_errors_are_transient
    def provision(
        self, identity: DerivedIdentity, credential_email: str, *, csp_code: str
    ) -> ProvisionedAccount:
        """Find or create the account.  Never creates a second one (INV-2)."""
        self._ensure_session()

        # The "is search actually working?" guard lives in AccountsListPage.search(), which runs
        # it against the loaded listing. Checking from here would test whatever page is open --
        # the dashboard, straight after login -- and wrongly conclude search is broken.
        existing = self._listing.find_existing(csp_code, identity.org_name, identity.username)
        if existing is not None:
            log.info(
                "reusing an existing account",
                extra={"event": "account_reused", "account_path": existing},
            )
            return self._describe(existing, created=False, csp_code=csp_code)

        log.info("no existing account; creating", extra={"event": "account_absent"})
        account_url, fingerprint = self._new_account.create(
            identity, credential_email, csp_code=csp_code
        )
        return self._describe(
            account_url, created=True, csp_code=csp_code, password_fingerprint=fingerprint
        )

    @playwright_errors_are_transient
    def accept_application(self, account: ProvisionedAccount, *, csp_code: str) -> None:
        self._ensure_session()
        self._application.open(self._application_path(account))
        self._application.accept(csp_code=csp_code)

    @playwright_errors_are_transient
    def whitelist_ips(
        self, account: ProvisionedAccount, ips: tuple[str, ...], *, csp_code: str
    ) -> None:
        """Add each IP to the application's Referrer Filters (decision D7).

        An empty tuple is a no-op rather than an error: real approval mail does not always carry an
        ``Indian IP`` line, and a partner with no IPs to whitelist is not a broken request.
        """
        if not ips:
            log.info("no IPs in the approval mail; nothing to whitelist",
                     extra={"event": "whitelist_empty"})
            return
        self._ensure_session()
        self._application.open(self._application_path(account))
        added = 0
        for ip in ips:
            if self._application.add_referrer_filter(ip, csp_code=csp_code):
                added += 1
        log.info(
            "whitelist complete",
            extra={"event": "whitelisted_all", "requested": len(ips), "added": added},
        )

    @playwright_errors_are_transient
    def harvest_user_key(self, account: ProvisionedAccount, *, csp_code: str) -> str:
        """Read-only, which is what makes a resume of this stage safe to repeat."""
        self._ensure_session()
        self._application.open(self._application_path(account))
        return self._application.user_key(csp_code=csp_code)

    # -- WhitelistPort: the standalone request path ----------------------------------------------

    @playwright_errors_are_transient
    def find_account(self, csp_code: str) -> ProvisionedAccount | None:
        """The existing account for a CSP code, or ``None``.  **Never creates one.**

        The whole difference from :meth:`provision` is the missing ``else`` branch, and that is the
        point: a whitelist request that names a partner with no 3scale account must report that,
        not conjure one. Creating an account burns a real CSP code under INV-2, and the mail never
        asked for an account.

        **Searched on the CSP code alone**, where ``provision`` searches three terms. Those three
        exist to make "no duplicate exists" a strong claim before *writing a new account*; the cost
        of a miss there is a duplicate, so breadth is right. Here a miss costs a line in a report
        for a human, while a loose match means writing to the allowlist of *somebody else's*
        account — so the narrow, exact term is right instead. The asymmetry is deliberate.
        """
        self._ensure_session()
        existing = self._listing.find_existing(csp_code)
        if existing is None:
            log.info(
                "no 3scale account for this CSP code; nothing to whitelist against",
                extra={"event": "whitelist_no_account", "csp_code": csp_code},
            )
            return None
        return self._describe(existing, created=False, csp_code=csp_code)

    @playwright_errors_are_transient
    def find_sole_account(self, csp_code: str) -> tuple[ProvisionedAccount | None, int]:
        """The one account the CSP code finds, and how many it found.  **Never creates one.**

        Stricter than :meth:`find_account`, which takes the first hit.  This one is for
        ``bin/sync_developer_key.py``, which may *overwrite* a live Developer Key with what it
        reads here -- so two accounts answering one code (a code typed on two organisations, or a
        partner with a duplicate signup) is a refusal, not a choice.  Returns ``(None, n)`` for
        anything but exactly one.
        """
        self._ensure_session()
        found = self._listing.search(csp_code.strip())
        if len(found) != 1:
            return None, len(found)
        return self._describe(found[0], created=False, csp_code=csp_code), 1

    @playwright_errors_are_transient
    def current_filters(self, account: ProvisionedAccount) -> list[str]:
        """What the application's Referrer Filters hold right now.  Read-only.

        **Deliberately not on** ``WhitelistPort``. That protocol is the vocabulary of what this
        path may do *unattended*, and every method on it is one the cron performs without anybody
        watching. This is a diagnostic for the human reading a dry run, so it lives on the concrete
        provisioner where only ``bin/whitelist_ip.py`` reaches it.
        """
        self._ensure_session()
        self._application.open(self._application_path(account))
        return self._application.referrer_filters()

    @playwright_errors_are_transient
    def whitelist_on_request(
        self, account: ProvisionedAccount, ips: tuple[str, ...], *, csp_code: str
    ) -> tuple[str, ...]:
        """Add IPs from a standalone request mail.  Returns the ones that were actually new.

        Separate from :meth:`whitelist_ips` because of the gate, not because the DOM work differs
        -- both end in ``add_referrer_filter``. Merging them would put ``require_ip_whitelist`` in
        front of the provisioning path too, which would stop the rack cron the next time a partner
        onboards with an IP in their approval mail.
        """
        if not ips:
            return ()
        self._cfg.require_ip_whitelist()
        self._ensure_session()
        self._application.open(self._application_path(account))
        added = tuple(
            ip for ip in ips if self._application.add_referrer_filter(ip, csp_code=csp_code)
        )
        log.info(
            "whitelist request complete",
            extra={
                "event": "whitelist_request_done",
                "requested": len(ips),
                "added": len(added),
                "csp_code": csp_code,
            },
        )
        return added

    # -- internals -----------------------------------------------------------------------------

    def _describe(
        self,
        account_ref: str,
        *,
        created: bool,
        csp_code: str,
        password_fingerprint: str = NO_PASSWORD_FINGERPRINT,
    ) -> ProvisionedAccount:
        """Open the account and pair it with its sole application."""
        self._account.open(account_ref)
        application_path = self._account.sole_application_path(csp_code=csp_code)
        return ProvisionedAccount(
            account_id=_last_segment(account_ref),
            application_id=_last_segment(application_path),
            created=created,
            password_fingerprint=password_fingerprint,
        )

    def _application_path(self, account: ProvisionedAccount) -> str:
        if not account.application_id:
            raise QuarantineError(
                "no application id on the provisioned account", csp_code=None
            )
        return f"/p/admin/applications/{account.application_id}"


@contextmanager
def open_provisioner(cfg: Config) -> Iterator[ThreescaleProvisioner]:
    """Open a browser, log in, and yield a provisioner.  Closes everything on the way out.

    Logging in here rather than lazily per call means one authentication for the whole poll cycle,
    and it fails fast: a wrong 3scale password surfaces before any partner is half-processed.
    """
    cfg.require_threescale()
    with browser_context(cfg.browser) as context:
        page = context.new_page()
        provisioner = ThreescaleProvisioner(page, cfg)
        provisioner.log_in()
        yield provisioner


def _last_segment(path: str) -> str:
    return path.rstrip("/").rsplit("/", 1)[-1]
