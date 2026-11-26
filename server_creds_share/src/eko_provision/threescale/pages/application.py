"""The application page: state, Accept, Referrer Filters, and the User Key.

Selectors come from ``tests/fixtures/threescale_html/application_pending.html``, captured while the
application was genuinely Pending -- a state that exists only once, before the first Accept:

    #cinstance_state                                 the State group; its text is Pending / Live
    form[action$="/accept"] input|button[type=submit] the REAL Accept control
    span#cinstance-user-key                          the User Key
    form[action$="/referrer_filters"] #referrer_filter   the whitelist (decision D7)

**The Accept trap.**  The page contains *two* things reading "Accept".  One is
``<a onclick="toggle_accept_reject()" href="#">Accept</a>`` inside the reject box -- a decoy that
only toggles a panel.  The other is the ``input[type=submit]`` inside the form that posts to
``/accept``.  A first attempt at this used ``get_by_role("link", name="Accept")``, matched the
decoy, and reported success while the application stayed Pending.  Hence the form-scoped selector.

**The control's element changed under us on 2026-10-14.**  3scale's PatternFly restyle turned
``<input type="submit" name="commit">`` into ``<button name="button" type="submit">``, and the
selector, pinned to ``input[name='commit']``, matched nothing -- CSP 57890001 parked after three
"Accept form is not on the page" failures with the form sitting right there.  The selector now
takes either submit element, still scoped to the ``/accept`` form.  The scope matters more than
before: the hidden reject form gained a ``<button type="submit">`` of its own, so an unscoped
``button[type=submit]`` would reject the application.  Both shapes are fixtures.

**D7 resolved.**  The Indian IPs go into 3scale's *Referrer Filters*.  That form is
``data-remote="true"`` -- an AJAX post with no navigation -- so submitting it and waiting for a load
would hang.  ``add_referrer_filter`` waits for the value to appear in the list instead.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Final

from ...config import Config
from ...errors import ProvisionError, QuarantineError, TransientError
from ...logging_setup import get_logger
from ...models import Stage
from ...redact import REDACTOR

if TYPE_CHECKING:  # pragma: no cover - typing only
    from playwright.sync_api import Page

log = get_logger(__name__)

STATE_GROUP: Final = "#cinstance_state"
USER_KEY: Final = "#cinstance-user-key"
ACCEPT_FORM: Final = "form[action$='/accept']"
#: Either submit element 3scale has served, never outside the accept form (see the module doc).
ACCEPT_SUBMIT: Final = (
    f"{ACCEPT_FORM} input[type='submit'], {ACCEPT_FORM} button[type='submit']"
)
REFERRER_FORM: Final = "form[action$='/referrer_filters']"
REFERRER_INPUT: Final = "#referrer_filter"
REFERRER_CARD: Final = "#referrer_filters"

#: A 3scale User Key: 32 lowercase hex characters.
_USER_KEY_SHAPE: Final = re.compile(r"^[0-9a-f]{32}$")

PENDING: Final = "Pending"
LIVE: Final = "Live"


class ApplicationPage:
    """Drives ``/p/admin/applications/<id>``."""

    def __init__(self, page: Page, cfg: Config) -> None:
        self._page = page
        self._cfg = cfg
        self._admin_url = cfg.threescale.admin_url.rstrip("/")

    def open(self, application_path: str) -> None:
        url = (
            application_path
            if application_path.startswith("http")
            else f"{self._admin_url}{application_path}"
        )
        self._page.goto(url, wait_until="domcontentloaded")
        self._page.wait_for_load_state("networkidle")

    # -- state ---------------------------------------------------------------------------------

    def state(self) -> str:
        """The application's state as the page renders it."""
        group = self._page.locator(STATE_GROUP)
        if group.count() == 0:
            return ""
        text = (group.first.inner_text() or "").strip()
        # The group includes the "State" term label; keep only the value.
        return text.replace("State", "", 1).strip().split("\n")[0].strip()

    @staticmethod
    def _is(state: str, expected: str) -> bool:
        return expected.lower() in state.lower()

    def is_pending(self) -> bool:
        return self._is(self.state(), PENDING)

    def is_live(self) -> bool:
        return self._is(self.state(), LIVE)

    # -- accept --------------------------------------------------------------------------------

    def accept(self, *, csp_code: str) -> bool:
        """Accept a Pending application.  Returns ``False`` if it was already live (idempotent).

        Gated immediately before the click, like account creation -- this is a live state change.

        **The pending check comes FIRST, so an already-Live application never consults the gate.**
        That is correct -- there is nothing irreversible left to refuse -- but it is not what "both
        provisioning gates are off" sounds like it means.  Combined with ``ACCOUNT_REUSED`` having no
        gate of its own, a partner whose account already exists runs reuse -> skip-accept -> whitelist
        -> harvest -> *send* with both gates at 0.  That is the intended behaviour under the cron
        division of labour (cron sends; humans create and accept), and it is why a run for an existing
        partner is not contained by config.  It cost us eleven near-duplicate credential mails to
        learn, so the skip is logged at WARNING and says so explicitly.

        **Skipped only when the page positively says Live.**  Until 2026-09-24 the test was "not
        Pending", so every state that is neither -- a ``#cinstance_state`` that had not rendered yet
        (``""``), or ``Suspended`` -- read as already live, skipped Accept, and the run went on to
        mail production credentials for an application that could not serve a single call.  The
        three answers now are the three the page can give:

        - **Live** -- nothing to do; the skip above.
        - **empty** -- the state group is missing or blank, which on this portal means a slow render
          far more often than anything else.  ``TransientError``: an attempt is spent and the next
          tick reads the page again, bounded by ``MAX_ATTEMPTS``.
        - **anything else** (``Suspended``, a state we have never seen) -- a definite answer that
          is not Live, and Accept is not the control for it.  ``QuarantineError``: a human decides,
          because un-suspending a partner is not a call this service gets to make.
        """
        state = self.state()
        if self._is(state, LIVE):
            log.warning(
                "application is already live; skipping accept WITHOUT consulting "
                "ALLOW_APPLICATION_ACCEPT -- the run continues to whitelist, harvest and send",
                extra={
                    "event": "accept_skipped_gate_not_consulted",
                    "state": state,
                    "csp_code": csp_code,
                },
            )
            return False
        if not state:
            raise TransientError(
                "the application page shows no state -- #cinstance_state is missing or empty, "
                "most likely not rendered yet; refusing to treat that as Live",
                stage=Stage.ACCOUNT_CREATED.value,
                csp_code=csp_code,
            )
        if not self._is(state, PENDING):
            raise QuarantineError(
                f"the application is {state!r}, neither Pending nor Live -- Accept cannot take it "
                "live and credentials must not go out for it; resolve by hand",
                stage=Stage.ACCOUNT_CREATED.value,
                csp_code=csp_code,
            )

        self._cfg.require_application_accept()

        button = self._page.locator(ACCEPT_SUBMIT)
        if button.count() == 0:
            raise ProvisionError(
                "the application is Pending but the Accept form is not on the page -- note that "
                "the <a>Accept</a> in the reject box is a decoy that only toggles a panel",
                stage=Stage.ACCOUNT_CREATED.value,
                csp_code=csp_code,
            )

        log.info("accepting the application", extra={"event": "accept_click"})
        button.first.click()
        self._page.wait_for_load_state("domcontentloaded")
        self._page.wait_for_load_state("networkidle")

        if self.is_pending():
            raise ProvisionError(
                f"clicked Accept but the application is still {self.state()!r}",
                stage=Stage.ACCOUNT_CREATED.value,
                csp_code=csp_code,
            )
        after = self.state()
        if not self._is(after, LIVE):
            # The same rule as the skip above, applied to the answer: "no longer Pending" is not
            # "Live". Transient, because the likeliest cause is the page not having re-rendered, and
            # a retry is safe -- the next run reads Live and skips, or reads Pending and clicks.
            raise TransientError(
                f"clicked Accept but the application reads {after!r}, not Live",
                stage=Stage.ACCOUNT_CREATED.value,
                csp_code=csp_code,
            )
        log.info("application accepted", extra={"event": "accepted", "state": after})
        return True

    # -- referrer filters, i.e. the IP whitelist (D7) -------------------------------------------

    def referrer_filters(self) -> list[str]:
        """Whatever is currently whitelisted."""
        card = self._page.locator(REFERRER_CARD)
        if card.count() == 0:
            return []
        text = card.first.inner_text() or ""
        return re.findall(r"\b\d{1,3}(?:\.\d{1,3}){3}\b", text)

    def add_referrer_filter(self, value: str, *, csp_code: str) -> bool:
        """Add one IP.  Returns ``False`` if it was already present (idempotent).

        The form is ``data-remote="true"``, so this waits for the value to show up in the list
        rather than for a navigation that never happens.
        """
        if value in self.referrer_filters():
            log.info(
                "referrer filter already present",
                extra={"event": "whitelist_skipped", "value": value},
            )
            return False

        form = self._page.locator(REFERRER_FORM)
        if form.count() == 0:
            raise QuarantineError(
                "the application page has no Referrer Filters form, so the Indian IPs cannot be "
                "whitelisted -- resolve by hand",
                stage=Stage.APP_ACCEPTED.value,
                csp_code=csp_code,
            )

        self._page.fill(REFERRER_INPUT, value)
        form.locator("input[type=submit], button[type=submit]").first.click()
        try:
            self._page.wait_for_function(
                "([sel, v]) => (document.querySelector(sel)?.innerText || '').includes(v)",
                arg=[REFERRER_CARD, value],
                timeout=self._cfg.browser.timeout_ms,
            )
        except Exception as e:
            raise ProvisionError(
                f"submitted the referrer filter {value!r} but it did not appear in the list",
                stage=Stage.APP_ACCEPTED.value,
                csp_code=csp_code,
            ) from e
        log.info("referrer filter added", extra={"event": "whitelisted", "value": value})
        return True

    # -- the User Key --------------------------------------------------------------------------

    def user_key(self, *, csp_code: str) -> str:
        """Read the User Key -- the Developer Key in the outgoing email.

        Read-only, which is what lets a resume re-run this stage: the key is never persisted
        (INV-3), so re-reading it is the only way back after a crash.
        """
        element = self._page.locator(USER_KEY)
        if element.count() == 0:
            raise QuarantineError(
                "no User Key element on the application page, so there is no Developer Key to "
                "send",
                stage=Stage.WHITELISTED.value,
                csp_code=csp_code,
            )
        # The span carries the key as both text and title; prefer the text, fall back.
        value = (element.first.inner_text() or "").strip()
        if not _USER_KEY_SHAPE.match(value):
            value = (element.first.get_attribute("title") or "").strip()
        if not _USER_KEY_SHAPE.match(value):
            raise QuarantineError(
                "the User Key element does not contain a 32-character hex key; refusing to send a "
                f"credential we cannot vouch for (got {len(value)} characters)",
                stage=Stage.WHITELISTED.value,
                csp_code=csp_code,
            )
        # Register before it can reach a log line or a failure artifact.
        REDACTOR.register(value)
        log.info("user key harvested", extra={"event": "user_key_harvested"})
        return value

    # -- offline helpers, so the parsing rules are testable against fixtures --------------------

    @staticmethod
    def extract_state(html: str) -> str:
        """Pull the state value out of the PatternFly description list.

        The value is two levels deep -- ``<dd class="…__description"><div class="…__text">Pending``
        -- so the pattern must reach the inner ``__text">`` rather than stopping at the first ``>``,
        which captures the empty string sitting before the nested ``<div``.
        """
        match = re.search(
            r'id="cinstance_state".*?description-list__description.*?'
            r'description-list__text">([^<]*)',
            html,
            re.S,
        )
        return re.sub(r"\s+", " ", match.group(1)).strip() if match else ""

    @staticmethod
    def has_accept_form(html: str) -> bool:
        return bool(re.search(r'<form[^>]*action="[^"]*/accept"', html))

    @staticmethod
    def accept_submit_tags(html: str) -> list[str]:
        """The submit elements inside the ``/accept`` form -- what ``ACCEPT_SUBMIT`` should hit."""
        match = re.search(r'<form[^>]*action="[^"]*/accept".*?</form>', html, re.S)
        if not match:
            return []
        return re.findall(
            r'<(?:input|button)\b[^>]*type="submit"[^>]*>', match.group(0)
        )

    @staticmethod
    def has_referrer_form(html: str) -> bool:
        return bool(re.search(r'<form[^>]*action="[^"]*/referrer_filters"', html))
