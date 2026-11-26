#!/usr/bin/env python3
"""Send one throwaway mail through the real send path, to prove it works before a partner sees it.

    python scripts/send_test_mail.py --to ops.engineer@eko.co.in           # plan only
    python scripts/send_test_mail.py --to ops.engineer@eko.co.in --send    # actually send
    python scripts/send_test_mail.py --check-sender      # read-only: is the credential mailbox ready?

**What this covers that the test suite cannot.**  All 564 tests mock at ``GmailPort``, so nothing in
the suite proves the token can send, that ``drafts.send`` promotes the draft we just built, or that
the 🔗 🔑 🧪 📧 in the credential template survive a real MIME round trip through Google.  Those are
exactly the things that fail the first time a real send is attempted -- and the first real send is
otherwise a partner's credential mail.

It goes through ``DraftBuilder``, not a hand-rolled request, so it exercises the same create → record
→ send path the pipeline uses, including the ``ALLOW_EMAIL_SEND`` gate.

**Internal addresses only.**  A test mail is by definition not reviewed, and the whole point is to
keep an untested send path away from partners, so ``--to`` must be an ``eko.co.in`` address.  There
is no override flag: needing one means this is not the right tool.

The test mail goes out exactly as a credential mail does: created and sent in the
``CREDENTIALS_SENDER`` mailbox (``do.not.reply@eko.co.in``) with that mailbox's own token, and
refused before anything is built if the token belongs to some other account.  ``--check-sender``
asks only that -- which account the token opens, and whether it was granted ``gmail.send`` -- and
stops.  It creates and sends nothing.

Touches no state row, no 3scale, and no approval mail.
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

#: The only domain a test mail may be addressed to.
INTERNAL_DOMAIN = "eko.co.in"

SUBJECT = "[TEST] Eko provisioning send path"

#: Deliberately carries the same emoji as credentials.txt.j2. They are the part most likely to
#: break in transit: MIMEText defaults to us-ascii, and a partner receiving "ð" is a support ticket.
BODY = """This is a test of the direct-send path. It carries no credentials.

Emoji from the credential template, to prove the UTF-8 charset survives Google:

    🔗 Base URL
    🔑 Credentials
    🧪 Testing & Support
    📧 Support

If this arrived intact, and no draft was left behind in the mailbox, the send path works.
"""


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--to", help=f"an @{INTERNAL_DOMAIN} address")
    parser.add_argument("--env-file", default=".env")
    parser.add_argument(
        "--send", action="store_true", help="actually send (default: show the plan only)"
    )
    parser.add_argument(
        "--check-sender",
        action="store_true",
        help="read-only: check CREDENTIALS_SENDER is a verified Send-mail-as alias, then stop",
    )
    args = parser.parse_args()

    if args.check_sender:
        return _check_sender(args.env_file)
    if not args.to:
        parser.error("--to is required unless --check-sender is given")

    recipient = args.to.strip()
    if not recipient.endswith(f"@{INTERNAL_DOMAIN}"):
        print(f"refusing to send: --to must be an @{INTERNAL_DOMAIN} address, got {recipient!r}")
        return 1

    try:
        cfg = Config.load(env_file=args.env_file)
        cfg.require_gmail()
    except ProvisionError as e:
        print(f"cannot start: {e}")
        return 1

    print(f"to                  {recipient}")
    print(f"subject             {SUBJECT}")
    print(
        f"ALLOW_EMAIL_SEND    {'1 (will send)' if cfg.email.allow_email_send else '0 (will NOT send)'}"
    )
    print(f"from                {cfg.email.credentials_sender}")
    print(f"token               {cfg.gmail.token_path}")

    if not args.send:
        print("\nPlan only. Nothing was created or sent. Re-run with --send to go ahead.")
        return 0

    try:
        # The gate is checked inside send_created_draft, one line before the port call. Checking it
        # here too would be theatre; letting it raise there is the guarantee.
        cfg.require_email_send()
    except ProvisionError as e:
        print(f"\n{e}")
        return 1

    from eko_provision.gmail.api import GmailApi
    from eko_provision.gmail.auth import build_service
    from eko_provision.gmail.drafts import DraftBuilder

    # for_sending=True: refuses an under-scoped token here, before anything is built.
    try:
        port = GmailApi(build_service(cfg.credentials_gmail(), for_sending=True))
    except ProvisionError as e:
        print(f"\n{e}")
        return 1

    self_address = port.get_profile_address()
    print(f"\nmailbox             {self_address}")

    builder = DraftBuilder(port, self_address, cfg)
    try:
        # Refuses -- before anything is built -- when CREDENTIALS_SENDER is not a verified alias.
        draft_id = builder.create_credentials_draft(recipient, SUBJECT, BODY, f"<pre>{BODY}</pre>")
    except ProvisionError as e:
        print(f"\n{e}")
        return 1
    print(f"created draft       {draft_id}  (From {cfg.email.credentials_sender})")

    message_id = builder.send_created_draft(draft_id, kind="test")
    print(f"sent message        {message_id}")
    print("\nCheck the mailbox: the mail should be in Sent, and Drafts should be EMPTY --")
    print("drafts.send consumes the draft, which is what 'no longer saving to draft' means here.")
    return 0


def _check_sender(env_file: str) -> int:
    """Is the credential mailbox's token present, for the right account, and able to send?

    Creates and sends nothing: one token refresh and one ``getProfile``.
    """
    try:
        cfg = Config.load(env_file=env_file)
        cfg.require_gmail()
    except ProvisionError as e:
        print(f"cannot start: {e}")
        return 1

    from eko_provision.gmail.api import GmailApi
    from eko_provision.gmail.auth import SEND_SCOPE, build_service, granted_scopes
    from eko_provision.gmail.drafts import require_credentials_mailbox

    sender = str(cfg.email.credentials_sender)
    print(f"CREDENTIALS_SENDER  {sender}")
    print(f"separate mailbox    {'yes' if cfg.separate_credentials_mailbox else 'no (GMAIL_ACCOUNT)'}")
    try:
        gmail_cfg = cfg.credentials_gmail()
        print(f"token               {gmail_cfg.token_path}")
        port = GmailApi(build_service(gmail_cfg))
        mailbox = port.get_profile_address()
        print(f"token opens         {mailbox}")
        require_credentials_mailbox(mailbox, sender)
        can_send = SEND_SCOPE in granted_scopes(gmail_cfg.token_path.expanduser())
    except ProvisionError as e:
        print(f"\nNOT READY: {e}")
        return 1
    print(f"gmail.send granted  {'yes' if can_send else 'NO'}")
    if not can_send:
        print("\nNOT READY: re-mint with bin/build_gmail_token.py --credentials-sender and Allow.")
        return 1
    print("\nREADY: the credential mail will be created and sent from this mailbox.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
