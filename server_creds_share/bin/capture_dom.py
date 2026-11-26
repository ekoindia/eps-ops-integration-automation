#!/usr/bin/env python3
"""Walk the 3scale flow once, capturing the DOM of each page as an offline test fixture.

Run this ONCE, headed, with a human driving.  It logs in with the ``.env`` credentials, then waits
at each step while you navigate; pressing Enter saves the current page's HTML and a screenshot
into ``tests/fixtures/threescale_html/``.  The Page Objects are then built and tested against
those files, so the 3scale layer is developed and regression-tested without touching the live
portal again.

    python bin/capture_dom.py                    # all steps
    python bin/capture_dom.py --steps login accounts_list

**This script never creates an account and never clicks Accept.**  It navigates and captures.  The
one form it opens -- "Add an account" -- is captured empty and left unsubmitted, which is what we
need in order to learn the field names.

Captured HTML is scrubbed through the redactor before it is written, and screenshots mask password
fields (INV-3).  Even so, treat the fixtures as sensitive until you have read them: a real
accounts listing contains real partner names.

    STEPS
      login           the sessions/new form, before authenticating
      dashboard       whatever lands after login (to find the Accounts entry point)
      accounts_list   /buyers/accounts -- the listing, and its search/filter controls
      new_account     /buyers/accounts/new -- the empty Add an account form
      account         one existing account's page (navigate to any account)
      application     that account's application page -- ideally one in Pending state
      app_live        an application already Live, so the User Key element is visible
      whitelist       wherever the Indian IP whitelist field lives (D7 -- still unknown)
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
_SRC = _ROOT / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from eko_provision.config import Config  # noqa: E402
from eko_provision.errors import ProvisionError  # noqa: E402
from eko_provision.redact import REDACTOR  # noqa: E402
from eko_provision.threescale.browser import SECRET_SELECTORS  # noqa: E402

FIXTURES = _ROOT / "tests" / "fixtures" / "threescale_html"

#: description, plus a substring the URL must contain before the page may be saved.
#:
#: The URL check is not fussiness. Without it the script saves whatever is on screen when Enter is
#: pressed, so skipping a step and then pressing Enter on the next one silently overwrites a good
#: fixture with the wrong page -- which happened, and broke three tests whose selectors were then
#: being checked against markup the listing never served.
STEPS: dict[str, tuple[str, str]] = {
    "login": ("the /p/sessions/new form, BEFORE authenticating", "/p/sessions/new"),
    "dashboard": ("whatever lands after login", "/p/admin/dashboard"),
    "accounts_list": ("the accounts listing, plus its search controls", "/buyers/accounts"),
    "new_account": ("the EMPTY 'Add an account' form (do not submit it)", "/buyers/accounts/new"),
    "account": ("one existing account's page", "/buyers/accounts/"),
    "application": ("an application page, ideally Pending", "/applications/"),
    "app_live": ("an application already Live, so the User Key shows", "/applications/"),
    "whitelist": ("wherever the Indian IP whitelist field lives", ""),
}


def _load(env_file: str) -> Config | None:
    """Load config, reporting a bad or incomplete .env as one line rather than a traceback.

    A missing variable is the most likely first-run failure, so it must read as an instruction.
    """
    try:
        return Config.load(env_file=env_file)
    except ProvisionError as e:
        print(f"cannot start: {e}")
        return None


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--env-file", default=".env")
    parser.add_argument("--steps", nargs="*", choices=list(STEPS), default=list(STEPS))
    parser.add_argument(
        "--no-login", action="store_true", help="skip the automatic login (drive it yourself)"
    )
    args = parser.parse_args()

    cfg = _load(args.env_file)
    if cfg is None:
        return 1
    try:
        cfg.require_threescale()
    except ProvisionError as e:
        print(f"cannot start: {e}")
        return 1

    FIXTURES.mkdir(parents=True, exist_ok=True)
    login_url = f"{cfg.threescale.admin_url}/p/sessions/new"

    from playwright.sync_api import sync_playwright

    print("Opening a HEADED browser. Nothing is submitted or created by this script.\n")

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=False)
        context = browser.new_context(viewport={"width": 1440, "height": 900})
        context.set_default_timeout(cfg.browser.timeout_ms)
        page = context.new_page()

        try:
            page.goto(login_url, wait_until="domcontentloaded")

            if "login" in args.steps:
                _capture(page, "login", *STEPS["login"], prompt=False)

            if not args.no_login:
                print("Logging in with THREESCALE_USERNAME / THREESCALE_PASSWORD…")
                if not _try_login(page, cfg):
                    print(
                        "\nAutomatic login did not complete — the form fields were not where I "
                        "expected.\nLog in manually in the open window, then press Enter here."
                    )
                    input()

            for step in args.steps:
                if step == "login":
                    continue
                _capture(page, step, *STEPS[step], prompt=True)

        finally:
            _summarise()
            context.close()
            browser.close()
    return 0


def _try_login(page: object, cfg: Config) -> bool:
    """Best-effort login.  Returns False rather than raising, so the human can take over.

    Selectors are guesses -- that is the whole point of this script.  Whatever actually works
    here becomes ``LoginPage``.
    """
    assert cfg.threescale.password is not None
    candidates = (
        ("input[name='username']", "input[name='password']"),
        ("#username", "#password"),
        ("input[type=email]", "input[type=password]"),
        ("input[name='session[username]']", "input[name='session[password]']"),
    )
    for user_sel, pass_sel in candidates:
        try:
            if page.locator(user_sel).count() == 0:  # type: ignore[attr-defined]
                continue
            page.fill(user_sel, cfg.threescale.username or "")  # type: ignore[attr-defined]
            page.fill(pass_sel, cfg.threescale.password.get_secret_value())  # type: ignore[attr-defined]
            page.keyboard.press("Enter")  # type: ignore[attr-defined]
            page.wait_for_load_state("domcontentloaded")  # type: ignore[attr-defined]
            print(f"  submitted using {user_sel!r} / {pass_sel!r}")
            return True
        except Exception:
            continue
    return False


def _capture(
    page: object, name: str, description: str, expected_url: str, *, prompt: bool
) -> None:
    if prompt:
        print(f"\n--- {name} ---\n    Navigate to: {description}")
        if expected_url:
            print(f"    URL must contain: {expected_url}")
        print("    Press Enter to capture, or 's' then Enter to skip: ", end="", flush=True)
        if input().strip().lower() == "s":
            print(f"    skipped {name}")
            return

    url = page.url  # type: ignore[attr-defined]
    if expected_url and expected_url not in url:
        print(f"    REFUSED — you are on {url}")
        print(f"    which does not contain {expected_url!r}. Navigate there, then re-run this step.")
        print(f"    {name}.html left untouched.")
        return

    html_path = FIXTURES / f"{name}.html"
    png_path = FIXTURES / f"{name}.png"

    try:
        html = page.content()  # type: ignore[attr-defined]
        html_path.write_text(REDACTOR.scrub(html), encoding="utf-8")
        page.screenshot(  # type: ignore[attr-defined]
            path=str(png_path),
            full_page=True,
            mask=[page.locator(s) for s in SECRET_SELECTORS],  # type: ignore[attr-defined]
        )
        url = page.url  # type: ignore[attr-defined]
        (FIXTURES / f"{name}.url.txt").write_text(f"{url}\n", encoding="utf-8")
        print(f"    saved {html_path.name} ({len(html):,} bytes), {png_path.name}")
        print(f"    url: {url}")
    except Exception as e:
        print(f"    capture failed: {type(e).__name__}: {e}")


def _summarise() -> None:
    files = sorted(FIXTURES.glob("*.html"))
    print(f"\n{len(files)} page(s) captured in {FIXTURES.relative_to(_ROOT)}:")
    for f in files:
        print(f"    {f.name:24s} {f.stat().st_size:>9,} bytes")
    print(
        "\nHTML was scrubbed through the redactor and password fields were masked in the "
        "screenshots.\nStill worth reading before committing: a real listing contains real "
        "partner names."
    )


if __name__ == "__main__":
    raise SystemExit(main())
