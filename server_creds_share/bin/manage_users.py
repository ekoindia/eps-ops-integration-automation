#!/usr/bin/env python3
"""Add, list and remove the operator accounts the dashboard logs in with.

    bin/manage_users.py list
    bin/manage_users.py add priya.mehta@eko.co.in       # prompts twice, echoes nothing
    bin/manage_users.py passwd priya.mehta@eko.co.in
    bin/manage_users.py remove priya.mehta@eko.co.in

**A password is never an argument.** It would land in shell history, in the process table
where every other user on a shared box can read it, and in any log that records the
command. It is prompted for, or read from stdin when stdin is not a terminal -- which is
how a seeding script supplies one without a human present:

    printf '%s' "$PASSWORD" | bin/manage_users.py add someone@eko.co.in --stdin

**This is the only thing that creates the accounts database.** No request does; a login
against a box with no accounts is a 401, which is the honest answer.

The file it writes is ``AUTH_DB_PATH`` from ``.env``, so this and the API always agree
about where accounts live without either hardcoding a path.
"""

from __future__ import annotations

import argparse
import getpass
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
_SRC = _ROOT / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from eko_provision.config import Config  # noqa: E402
from eko_provision.users import UserExists, UserStore  # noqa: E402


def _read_password(use_stdin: bool, *, confirm: bool) -> str:
    if use_stdin or not sys.stdin.isatty():
        password = sys.stdin.read().strip("\n")
        if not password:
            raise SystemExit("no password on stdin")
        return password
    password = getpass.getpass("password: ")
    if not password:
        raise SystemExit("empty password")
    if confirm and password != getpass.getpass("again: "):
        raise SystemExit("the two passwords differ")
    return password


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--db",
        type=Path,
        default=None,
        help="accounts database; defaults to AUTH_DB_PATH from .env",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("list", help="every account, with when it last signed in")
    for name, help_text in (("add", "create an account"), ("passwd", "change a password")):
        one = sub.add_parser(name, help=help_text)
        one.add_argument("email")
        one.add_argument(
            "--stdin", action="store_true", help="read the password from stdin, not a prompt"
        )
    remove = sub.add_parser("remove", help="delete an account")
    remove.add_argument("email")

    args = parser.parse_args(argv)

    path = args.db if args.db is not None else Config.load().api.auth_db_path
    store = UserStore(path)

    if args.command == "list":
        users = store.all()
        if not users:
            print(f"no accounts in {path} -- nobody can sign in to the dashboard")
            return 0
        print(f"{len(users)} account(s) in {path}")
        for user in users:
            last = user.last_login_at or "never"
            print(f"  {user.email:<40} created {user.created_at}  last login {last}")
        return 0

    if args.command == "add":
        password = _read_password(args.stdin, confirm=True)
        try:
            created = store.create(args.email, password)
        except UserExists:
            print(f"{args.email} already has an account; use `passwd` to change it", file=sys.stderr)
            return 1
        except ValueError as exc:
            print(str(exc), file=sys.stderr)
            return 1
        print(f"created {created.email} in {path}")
        return 0

    if args.command == "passwd":
        password = _read_password(args.stdin, confirm=True)
        if not store.set_password(args.email, password):
            print(f"no account for {args.email}", file=sys.stderr)
            return 1
        print(f"password changed for {args.email}")
        return 0

    if not store.delete(args.email):
        print(f"no account for {args.email}", file=sys.stderr)
        return 1
    print(f"removed {args.email}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
