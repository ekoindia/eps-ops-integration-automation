#!/usr/bin/env python3
"""One-time Gmail OAuth consent -> a refresh token at GMAIL_TOKEN_PATH.

Run this ONCE, interactively, on a machine with a browser.  A production run never triggers this
flow: it only refreshes the token this script produces, so a cron job can never hang on a consent
screen it has no way to display.

    python bin/build_gmail_token.py              # opens a browser
    python bin/build_gmail_token.py --console    # headless box: paste the code back instead
    python bin/build_gmail_token.py --credentials-sender   # the credential mail's own mailbox

``--credentials-sender`` mints the token for ``CREDENTIALS_SENDER`` (``do.not.reply@eko.co.in``)
into ``CREDENTIALS_GMAIL_TOKEN_PATH``, with ``CREDENTIALS_GMAIL_CLIENT_ID``/``_SECRET`` when set.
Sign in AS that address. The token is saved only after Gmail confirms, with ``getProfile``, that
it belongs to that address -- a browser already signed in as eps.support picks eps.support by
default, and a token for the wrong mailbox would send partners' credentials from it.

The rack has no browser, so the normal path is: mint here on your Mac, then SFTP the token file up
alongside the deploy.

Scopes requested are gmail.readonly, gmail.compose and gmail.send.  ``gmail.send`` was added when
the owner reversed INV-1 on 2026-08-05: the pipeline now sends the two mails rather than leaving
them as drafts.  Every earlier revision of this file refused to save a token carrying send
capability; that refusal is gone, and what stands in its place is ``ALLOW_EMAIL_SEND``, checked one
line before the send call.

**A token minted before that change cannot send, and cannot learn to.**  A refresh token is
permanently bound to the scopes it was minted with, so adding the scope in code grants nothing to an
existing token -- it keeps failing with 403 until this script is re-run and Allow is clicked again.
That is why this script exists as a manual step and why nothing automates it: Google's consent
screen cannot be scripted.

``gmail.modify`` is still refused below.  Nothing in this pipeline modifies or deletes mail, and a
credential pipeline that could destroy the approval mail it works from is a worse trade than any
convenience it would buy.

If Google answers `access_denied`, the usual cause is that the OAuth consent screen for that Cloud
project is in Testing mode and the account is not listed as a test user. If it answers
`invalid_scope`, the three scopes above are not enabled on that project.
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
from eko_provision.gmail.auth import SCOPES, client_config  # noqa: E402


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
    parser.add_argument(
        "--console",
        action="store_true",
        help="no local browser: print a URL to open elsewhere and paste the code back",
    )
    parser.add_argument(
        "--force", action="store_true", help="overwrite an existing token without asking"
    )
    parser.add_argument(
        "--credentials-sender",
        action="store_true",
        help="mint the token for CREDENTIALS_SENDER's own mailbox, not GMAIL_ACCOUNT's",
    )
    args = parser.parse_args()

    cfg = _load(args.env_file)
    if cfg is None:
        return 1
    try:
        cfg.require_gmail()
        if args.credentials_sender and not cfg.separate_credentials_mailbox:
            print(
                "cannot start: CREDENTIALS_SENDER is GMAIL_ACCOUNT, so there is no separate "
                "mailbox to mint a token for -- set CREDENTIALS_SENDER first"
            )
            return 1
        gmail_cfg = cfg.credentials_gmail() if args.credentials_sender else cfg.gmail
        config = client_config(gmail_cfg)
    except ProvisionError as e:
        print(f"cannot start: {e}")
        return 1

    token_path = gmail_cfg.token_path.expanduser()
    if token_path.exists() and not args.force:
        print(f"A token already exists at {token_path}.")
        print("Overwrite it? Only do this if the current one is revoked or wrongly scoped. [y/N] ", end="")
        if input().strip().lower() != "y":
            print("left the existing token alone")
            return 0

    print(f"account to authorise: {gmail_cfg.account}   <- sign in as THIS address")
    print("scopes requested:")
    for scope in SCOPES:
        print(f"    {scope}")
    print(
        "\n    gmail.send is requested: this pipeline sends the credential mail directly.\n"
        "    Sending is still gated on ALLOW_EMAIL_SEND, which defaults to 0.\n"
    )

    from google_auth_oauthlib.flow import InstalledAppFlow

    flow = InstalledAppFlow.from_client_config(config, scopes=list(SCOPES))

    if args.console:
        flow.redirect_uri = "urn:ietf:wg:oauth:2.0:oob"
        auth_url, _state = flow.authorization_url(prompt="consent", access_type="offline")
        print("Open this URL in any browser, authorise, then paste the code below:\n")
        print(f"    {auth_url}\n")
        code = input("code: ").strip()
        flow.fetch_token(code=code)
        credentials = flow.credentials
    else:
        # access_type=offline + prompt=consent is what actually returns a refresh token; without
        # them Google may hand back an access token only, and the next run would fail at refresh.
        credentials = flow.run_local_server(
            port=0, prompt="consent", access_type="offline", open_browser=True
        )

    if not credentials.refresh_token:
        print(
            "\nGoogle returned no refresh token. Revoke this app's access at "
            "https://myaccount.google.com/permissions and run again — Google only issues a "
            "refresh token on first consent."
        )
        return 1

    granted = set(getattr(credentials, "scopes", None) or ())
    unexpected = {s for s in granted if "gmail.modify" in s}
    if unexpected:
        print(f"\nRefusing to save: Google granted {sorted(unexpected)}. This pipeline never "
              "modifies or deletes mail and must not hold the capability.")
        return 1
    if not any("gmail.send" in s for s in granted):
        # Not fatal: a draft-only deployment is still a supported configuration. But it is the
        # single most likely reason a later run fails at the send call, so say it now.
        print(
            "\nNote: Google did NOT grant gmail.send. The token is fine for draft-only runs, but "
            "a run with ALLOW_EMAIL_SEND=1 will refuse to start."
        )

    signed_in = _signed_in_address(credentials)
    if signed_in.lower() != str(gmail_cfg.account).lower():
        print(
            f"\nRefusing to save: this token belongs to {signed_in or 'an unknown account'}, not "
            f"{gmail_cfg.account}. Run again and pick {gmail_cfg.account} on Google's account "
            "screen (a private browser window avoids the wrong default)."
        )
        return 1

    token_path.parent.mkdir(parents=True, exist_ok=True)
    token_path.write_text(credentials.to_json(), encoding="utf-8")
    token_path.chmod(0o600)

    print(f"\ntoken written to {token_path} (mode 0600), for {signed_in}")
    print(f"granted scopes: {sorted(granted)}")
    print("\nThis file is a bearer credential and is gitignored. To deploy to the rack, copy it")
    print("across by SFTP rather than re-running consent there.")
    return 0


def _signed_in_address(credentials: object) -> str:
    """Which mailbox the fresh token opens -- asked of Gmail, never assumed from config."""
    from googleapiclient.discovery import build

    try:
        service = build("gmail", "v1", credentials=credentials, cache_discovery=False)
        profile = service.users().getProfile(userId="me").execute()
    except Exception as e:  # a failed check must refuse to save, never crash past it
        print(f"\ncould not confirm which account this token belongs to ({type(e).__name__})")
        return ""
    return str(profile.get("emailAddress") or "")


if __name__ == "__main__":
    raise SystemExit(main())
