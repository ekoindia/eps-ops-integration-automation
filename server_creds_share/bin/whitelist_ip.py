#!/usr/bin/env python
"""Whitelist an IP from a standalone request mail.  Dry run by default.

    .venv/bin/python bin/whitelist_ip.py --message 19f8de14404065f6            # dry run
    .venv/bin/python bin/whitelist_ip.py --message 19f8de14404065f6 --write    # add the filter
    .venv/bin/python bin/whitelist_ip.py --csp-code 41930001                   # what is on it now

**The case this is for.**  A partner had no IP ready at onboarding, so their approval mail carried
no ``Indian IP`` line and the account went live with no Referrer Filters.  Weeks later they send one
in, titled something like *"Regarding IP whitelisting"*.  ``cli run`` handles these automatically on
the poll; this is the same path driven one message at a time, so the first live one can be watched.

**It cannot create an account.**  It reaches 3scale through ``WhitelistPort``, which declares
``find_account`` and ``whitelist_on_request`` and nothing else -- so creating one is not refused
here, it is unsayable.  A request naming a CSP code with no account prints that and stops.

``--write`` additionally needs ``ALLOW_IP_WHITELIST=1``.  A Referrer Filter is an access control:
the IP that goes in can call the API, so the switch is off by default and the safe value is the one
you get by doing nothing.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from eko_provision.config import Config
from eko_provision.errors import ConfigError, ProvisionError
from eko_provision.gmail.api import GmailApi
from eko_provision.gmail.auth import build_service
from eko_provision.gmail.parser import parse_whitelist_request
from eko_provision.gmail.reader import GmailReader
from eko_provision.state import StateStore
from eko_provision.threescale.provision import open_provisioner

RULE = "─" * 78


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--message", help="the Gmail message id of the request mail")
    source.add_argument("--csp-code", help="just show what is whitelisted on this account")
    parser.add_argument("--write", action="store_true", help="add the filters; default is dry run")
    args = parser.parse_args()

    cfg = Config.load()

    if args.csp_code:
        return _show(cfg, args.csp_code)

    cfg.require_gmail()
    api = GmailApi(build_service(cfg.gmail))
    message, html = GmailReader(api).fetch(args.message)

    reasons: list[str] = []
    request = parse_whitelist_request(
        message,
        expected_sender=cfg.gmail.approval_sender,
        body_html=html,
        reasons=reasons,
    )
    if request is None:
        print(f"NOT A WHITELIST REQUEST — {reasons[0] if reasons else 'unknown'}")
        print(f"\nsubject   {message.subject}")
        print(f"from      {message.from_addr}")
        print("\nThat is an answer, not a failure. This path only acts on mail from")
        print(f"{cfg.gmail.approval_sender} that says 'whitelist', names a CSP code, and carries")
        print("an IP — and never on a mail carrying a credential address, which is an approval.")
        return 3

    ips = tuple(str(ip) for ip in request.ips)
    print(RULE)
    print(f"csp code  {request.csp_code}")
    print(f"subject   {message.subject}")
    print(f"ips       {', '.join(ips)}")
    print(RULE)

    with open_provisioner(cfg) as provisioner:
        account = provisioner.find_account(request.csp_code)
        if account is None:
            print("NO ACCOUNT — 3scale has no account under this CSP code.")
            print("\nNothing was created, and nothing will be: either the code in the mail is")
            print("wrong or this partner was never onboarded. A human has to decide which.")
            return 3

        current = provisioner.current_filters(account)
        print(f"account   {account.account_id}   application {account.application_id}")
        print(f"already   {', '.join(current) or '(none)'}")
        new = [ip for ip in ips if ip not in current]
        print(f"would add {', '.join(new) or '(nothing — all already present)'}")

        if not args.write:
            print("\ndry run. re-run with --write to add them.")
            return 0
        try:
            added = provisioner.whitelist_on_request(account, ips, csp_code=request.csp_code)
        except ConfigError as e:
            print(f"\nBLOCKED — {e}")
            return 4
        except ProvisionError as e:
            print(f"\nFAILED — {e}")
            return 1

    StateStore(cfg.pipeline.state_db_path).record_whitelist_request(
        gmail_message_id=message.message_id,
        csp_code=request.csp_code,
        ips_requested=ips,
        ips_added=added,
        outcome="added" if added else "already_present",
        application_id=account.application_id,
    )
    print(f"\nadded {', '.join(added) or '(nothing new; all were already present)'}")
    return 0


def _show(cfg: Config, csp_code: str) -> int:
    """Read-only: what is on this account's Referrer Filters right now."""
    with open_provisioner(cfg) as provisioner:
        account = provisioner.find_account(csp_code)
        if account is None:
            print(f"no 3scale account found under {csp_code}")
            return 3
        print(f"account   {account.account_id}   application {account.application_id}")
        print(f"filters   {', '.join(provisioner.current_filters(account)) or '(none)'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
