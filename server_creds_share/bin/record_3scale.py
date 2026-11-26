#!/usr/bin/env python3
"""Launch ``playwright codegen`` against the 3scale admin portal so a human can walk the flow once
while Playwright writes down the selectors it would use.

This is the companion to ``capture_dom.py``: that one saves what each page *looks like*, this one
records how to *reach and click* things.  Between them, the Page Objects can be written from
evidence instead of guesswork (spec §7).

    python bin/record_3scale.py                  # record, print the script to stdout
    python bin/record_3scale.py --output rec.py  # and save it

Codegen opens two windows: the browser, and an inspector showing generated code that grows as you
click.  Walk the real flow:

    1. log in
    2. Accounts -> the listing
    3. use the listing's SEARCH box to find one account by name or code   <- important for INV-2
    4. open that account
    5. open its application
    6. hover the Accept button (do NOT click it) and the User Key element
    7. find wherever the Indian IP whitelist field lives
    8. open "Add an account" and click into each field (do NOT submit)

Then paste the generated script back to me.

**Codegen records keystrokes.**  If you type the password with codegen running, it appears in the
generated script in plain text.  By default this script therefore logs in FIRST with recording
off, saves the session, and starts codegen already authenticated -- so the password is never
typed while anything is watching.
"""

from __future__ import annotations

import argparse
import subprocess
import sys
import tempfile
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
_SRC = _ROOT / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from eko_provision.config import Config  # noqa: E402
from eko_provision.errors import ProvisionError  # noqa: E402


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
    parser.add_argument("--output", help="also write the generated script here")
    parser.add_argument(
        "--login-in-recorder",
        action="store_true",
        help="do NOT pre-authenticate; type the password yourself with recording on "
        "(your password will appear in the generated script)",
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

    login_url = f"{cfg.threescale.admin_url}/p/sessions/new"
    accounts_url = f"{cfg.threescale.admin_url}/buyers/accounts"

    command = [str(_ROOT / ".venv" / "bin" / "playwright"), "codegen"]
    storage_state: Path | None = None

    if args.login_in_recorder:
        print("Recording the login too — your password WILL appear in the generated script.")
        command.append(login_url)
    else:
        storage_state = _pre_authenticate(cfg, login_url)
        if storage_state is None:
            print("\nPre-authentication failed. Falling back to recording the login.")
            print("Your password will appear in the generated script — redact it before sharing.")
            command.append(login_url)
        else:
            command += ["--load-storage", str(storage_state), accounts_url]

    if args.output:
        command += ["--output", args.output]

    print("\nLaunching codegen. Walk the flow described in this script's docstring.")
    print("Close the browser window when you are done.\n")
    result = subprocess.run(command, check=False)

    if storage_state is not None:
        # The session cookie is a bearer credential; it must not linger on disk.
        storage_state.unlink(missing_ok=True)
        print(f"\ndeleted the saved session state at {storage_state}")

    if args.output:
        print(f"generated script written to {args.output}")
    return result.returncode


def _pre_authenticate(cfg: Config, login_url: str) -> Path | None:
    """Log in with recording off and save the session, so the password is never recorded."""
    from playwright.sync_api import sync_playwright

    assert cfg.threescale.password is not None
    print("Pre-authenticating with recording OFF so the password is never captured…")

    candidates = (
        ("input[name='username']", "input[name='password']"),
        ("#username", "#password"),
        ("input[type=email]", "input[type=password]"),
        ("input[name='session[username]']", "input[name='session[password]']"),
    )

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=False)
        context = browser.new_context(viewport={"width": 1440, "height": 900})
        page = context.new_page()
        try:
            page.goto(login_url, wait_until="domcontentloaded")
            for user_sel, pass_sel in candidates:
                try:
                    if page.locator(user_sel).count() == 0:
                        continue
                    page.fill(user_sel, cfg.threescale.username or "")
                    page.fill(pass_sel, cfg.threescale.password.get_secret_value())
                    page.keyboard.press("Enter")
                    page.wait_for_load_state("domcontentloaded")
                    break
                except Exception:
                    continue
            else:
                print("  could not find the login fields — log in manually in the open window.")

            if "sessions/new" in page.url:
                print("  still on the login page. Log in manually, then press Enter here: ", end="")
                input()

            if "sessions/new" in page.url:
                return None

            state_path = Path(tempfile.mkdtemp(prefix="eko3scale-")) / "state.json"
            context.storage_state(path=str(state_path))
            print(f"  authenticated. session saved to {state_path}")
            return state_path
        finally:
            context.close()
            browser.close()


if __name__ == "__main__":
    raise SystemExit(main())
