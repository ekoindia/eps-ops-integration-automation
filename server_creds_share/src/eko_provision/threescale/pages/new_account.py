"""The "Add an account" form -- the one irreversible action in the pipeline.

Selectors come from ``tests/fixtures/threescale_html/new_account.html``, captured empty and
unsubmitted:

    form#new_account  action=/buyers/accounts  method=post
      #account_user_username   name="account[user][username]"   required
      #account_user_email      name="account[user][email]"      required
      #account_user_password   name="account[user][password]"
      #account_org_name        name="account[org_name]"          required
      button[type=submit] -> "Create"

Note the contrast with the login form: this submit button is **not** disabled on load, so a click
before the fields are filled would post an empty form.  ``create()`` therefore fills first and
asserts every field is populated before clicking.

``create()`` refuses to run unless ``ALLOW_ACCOUNT_CREATION`` is set, and it checks that gate
immediately before the click rather than at startup -- so no code path can drift into a real
account by accident.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Final
from urllib.parse import urlsplit

from ...config import Config
from ...crypto.passwords import generate_password
from ...errors import ProvisionError, QuarantineError
from ...logging_setup import get_logger
from ...models import DerivedIdentity, Stage, account_org_name
from ...redact import REDACTOR
from ...state import fingerprint
from .accounts_list import ACCOUNT_ROOT

if TYPE_CHECKING:  # pragma: no cover - typing only
    from playwright.sync_api import Page

log = get_logger(__name__)

FORM: Final = "form#new_account"
USERNAME: Final = "#account_user_username"
EMAIL: Final = "#account_user_email"
PASSWORD: Final = "#account_user_password"
ORG_NAME: Final = "#account_org_name"
SUBMIT: Final = "form#new_account button[type=submit]"

#: PatternFly renders per-field validation here after a rejected submit.
FIELD_ERROR: Final = ".inline-errors, .pf-c-form__helper-text.pf-m-error, .inline-hints .error"


class NewAccountPage:
    """Drives ``/buyers/accounts/new``."""

    def __init__(self, page: Page, cfg: Config) -> None:
        self._page = page
        self._cfg = cfg
        self._admin_url = cfg.threescale.admin_url.rstrip("/")

    @property
    def url(self) -> str:
        return f"{self._admin_url}/buyers/accounts/new"

    def open(self) -> None:
        self._page.goto(self.url, wait_until="domcontentloaded")
        self._page.wait_for_selector(FORM)

    def fill(
        self, identity: DerivedIdentity, email: str, password: str, *, csp_code: str
    ) -> None:
        """Populate every field.  Does NOT submit -- filling is reversible, submitting is not.

        The org name goes in as ``NAME (CSPCODE)`` -- see ``account_org_name``. The plain name is
        what the mail carries and what the duplicate search uses; the bracketed form is what the
        portal should hold, matching how accounts created by hand are named.
        """
        self._page.fill(USERNAME, identity.username)
        self._page.fill(EMAIL, email)
        self._page.fill(PASSWORD, password)
        self._page.fill(ORG_NAME, account_org_name(identity.org_name, csp_code))

    def filled_values(self) -> dict[str, str]:
        """Read the fields back.  The password is reported as its length, never its value."""
        return {
            "username": self._page.input_value(USERNAME),
            "email": self._page.input_value(EMAIL),
            "org_name": self._page.input_value(ORG_NAME),
            "password_length": str(len(self._page.input_value(PASSWORD))),
        }

    def create(
        self, identity: DerivedIdentity, email: str, *, csp_code: str
    ) -> tuple[str, str]:
        """Fill and submit.  Returns ``(account_url, password_fingerprint)``.

        The generated password is used once here and then discarded -- it is not in the credential
        email, the partner never receives it, and nothing reads it back.  Only a fingerprint
        survives, so the account cannot be re-entered from anything this pipeline stores.
        """
        # Checked immediately before the click, not at startup, so no path reaches it by accident.
        self._cfg.require_account_creation()

        password = generate_password(self._cfg.threescale.account_password_length)
        # Register before typing: a Playwright timeout message can quote the value it was filling.
        REDACTOR.register(password)

        self.open()
        self.fill(identity, email, password, csp_code=csp_code)

        values = self.filled_values()
        missing = [k for k, v in values.items() if not v or v == "0"]
        if missing:
            raise ProvisionError(
                f"refusing to submit the account form with empty fields: {missing}",
                stage=Stage.DB_RESOLVED.value,
                csp_code=csp_code,
            )

        log.info(
            "submitting the account form",
            extra={
                "event": "account_create_submit",
                "username": values["username"],
                "org_name": values["org_name"],
                "email": values["email"],
                "password_length": values["password_length"],
            },
        )

        self._page.click(SUBMIT)
        self._page.wait_for_load_state("domcontentloaded")

        if "/buyers/accounts/new" in self._page.url:
            raise self._diagnose(csp_code)

        account_url = self._page.url
        # A rejected submit does not always re-render the form. 3scale bounced CSP 52450001 back to
        # the LISTING (/buyers/accounts) because the email already belonged to another account, and
        # the check above -- which only looks for the form path -- read that as success. The run
        # then reported "account created" for an account that does not exist, and quarantined one
        # step later with "the account has no application", pointing at the wrong thing entirely.
        # Two runs created nothing while claiming otherwise. Success is landing on an account page.
        if not ACCOUNT_ROOT.match(urlsplit(account_url).path):
            raise self._landed_off_account(csp_code, account_url)

        log.info(
            "account created",
            extra={"event": "account_created", "account_url": REDACTOR.scrub(account_url)},
        )
        return account_url, fingerprint(password)

    def _diagnose(self, csp_code: str) -> ProvisionError:
        """Still on the form means the post was rejected.  Report why, from the page's own text."""
        messages: list[str] = []
        errors = self._page.locator(FIELD_ERROR)
        for index in range(errors.count()):
            text = (errors.nth(index).inner_text() or "").strip()
            if text:
                messages.append(text)
        detail = "; ".join(messages)[:400] or "the form re-rendered with no visible error"

        # "has already been taken" is INV-2 territory: something already owns this username, and
        # picking a different one would attach the partner to the wrong account.
        if "already been taken" in detail.lower() or "already exists" in detail.lower():
            return QuarantineError(
                f"3scale rejected the account because a field is already taken ({detail}). An "
                "account may already exist for this partner under a name the listing search did "
                "not match -- resolve by hand rather than picking a different username.",
                stage=Stage.DB_RESOLVED.value,
                csp_code=csp_code,
            )
        return ProvisionError(
            f"3scale rejected the account form: {detail}",
            stage=Stage.DB_RESOLVED.value,
            csp_code=csp_code,
        )

    def _landed_off_account(self, csp_code: str, landed: str) -> ProvisionError:
        """Submitted, but did not land on an account page -- so nothing was created.

        Deliberately a ``ProvisionError`` and not a ``QuarantineError``: unlike an "already taken"
        username, this does not mean an account may secretly exist, so the request stays
        retryable once the cause is fixed.
        """
        return ProvisionError(
            f"3scale did not create the account: after submitting the form it landed on "
            f"{REDACTOR.scrub(landed)}, which is not an account page. The form was rejected "
            "without re-rendering. The usual cause is the administrator email already belonging "
            "to another account -- 3scale requires it to be unique across the tenant. Check the "
            "address in the approval mail against the accounts listing before retrying.",
            stage=Stage.DB_RESOLVED.value,
            csp_code=csp_code,
        )
