#!/usr/bin/env python3
"""Read-only preflight: prove the DB_LOOKUP path works before trusting a live run.

Run this after populating ``.env``, and again after every deploy to the rack -- the rack reaches
the bastion over a different network path than a laptop does, so "it worked locally" proves
nothing about it.

    python bin/preflight.py                    # transport + schema checks
    python bin/preflight.py --csp-code 37728001  # also resolve one real partner

What it does: authenticates both SSH hops, confirms the bastion permits TCP forwarding, opens
MySQL, verifies the four columns DB_LOOKUP depends on, and optionally runs the two real queries
through the real client.

What it never does: write anything, anywhere. Every statement is a SELECT or a SHOW. Credential
values are reported as shapes and lengths, never printed -- so the output of this script is safe
to paste into a ticket (INV-3).
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

_SRC = Path(__file__).resolve().parent.parent / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from eko_provision.config import Config  # noqa: E402
from eko_provision.crypto.authenticator import decode_authenticator  # noqa: E402
from eko_provision.db.mysql_client import MysqlClient  # noqa: E402
from eko_provision.db.transport import open_executor  # noqa: E402
from eko_provision.errors import ProvisionError  # noqa: E402
from eko_provision.models import DerivedIdentity  # noqa: E402

OK = "  OK  "
FAIL = " FAIL "
WARN = " WARN "

#: The columns DB_LOOKUP cannot work without, with the casing confirmed against the live schema.
REQUIRED_COLUMNS = {
    "ekocsp": ("CSPCode", "DisplayName", "service_provider", "CellNumber"),
    "serviceproviderauthenticator": ("service_provider", "password"),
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
    parser.add_argument(
        "--csp-code",
        help="also resolve this CSP code through the real client (still read-only)",
    )
    args = parser.parse_args()

    cfg = _load(args.env_file)
    if cfg is None:
        return 1
    print(f"transport: {cfg.mysql.transport}   database: {cfg.mysql.database}")
    jump = f"{cfg.ssh_jump.host}:{cfg.ssh_jump.port} -> " if cfg.ssh_jump is not None else ""
    print(f"path: {jump}{cfg.ssh_bastion.host}:{cfg.ssh_bastion.port} -> "
          f"{cfg.ssh_internal.host}:{cfg.ssh_internal.port} -> "
          f"{cfg.mysql.host}:{cfg.mysql.port}\n")

    try:
        cfg.require_db()
    except ProvisionError as e:
        print(f"[{FAIL}] configuration: {e}")
        return 1
    print(f"[{OK}] configuration complete for a DB run")

    failures = 0
    try:
        with open_executor(cfg) as executor:
            print(f"[{OK}] both SSH hops authenticated, forwarding permitted, MySQL connected")

            rows = executor.fetch_all("SELECT VERSION() AS v, DATABASE() AS d", ())
            print(f"         server={rows[0]['v']}  db={rows[0]['d']}\n")

            for table, wanted in REQUIRED_COLUMNS.items():
                present = {
                    r["Field"] for r in executor.fetch_all(f"SHOW COLUMNS FROM `{table}`", ())
                }
                missing = [c for c in wanted if c not in present]
                if missing:
                    lower = {c.lower() for c in present}
                    hints = [f"{c!r} (case differs)" for c in missing if c.lower() in lower]
                    print(f"[{FAIL}] {table}: missing {missing}" + (f"  {hints}" if hints else ""))
                    failures += 1
                else:
                    print(f"[{OK}] {table}: all {len(wanted)} required columns present")

            if args.csp_code:
                failures += _resolve(executor, cfg, args.csp_code)
    except ProvisionError as e:
        print(f"[{FAIL}] {e}")
        return 1

    print("\nRead-only: SELECT and SHOW only. Nothing was written on any host.")
    return 1 if failures else 0


def _resolve(executor: object, cfg: Config, csp_code: str) -> int:
    """Run the two real queries through the real client. Reports shapes, never values."""
    print(f"\n--- resolving CSP code {csp_code} through the real client ---")
    client = MysqlClient(executor, read_only=cfg.mysql.read_only)  # type: ignore[arg-type]
    try:
        record = client.fetch_csp_record(csp_code)
    except ProvisionError as e:
        print(f"[{FAIL}] query 1: {e}")
        return 1
    print(f"[{OK}] query 1: DisplayName {len(record.display_name)} chars, "
          f"service_provider={record.service_provider}, "
          f"CellNumber {'present' if record.cell.strip() else 'EMPTY'}")

    try:
        blob = client.fetch_authenticator(record.service_provider, csp_code=csp_code)
    except ProvisionError as e:
        print(f"[{FAIL}] query 2: {e}")
        return 1
    print(f"[{OK}] query 2: authenticator blob {len(blob)} bytes ({type(blob).__name__})")

    try:
        key = decode_authenticator(blob, csp_code=csp_code)
    except ProvisionError as e:
        print(f"[{FAIL}] decode: {e}")
        return 1
    print(f"[{OK}] decoded to a valid UUID (v{key.version}) -- value withheld")

    try:
        identity = DerivedIdentity.from_sources(
            record, key, partner_name=record.display_name, org_name=record.display_name
        )
    except ProvisionError as e:
        print(f"[{FAIL}] derivation: {e}")
        return 1
    print(f"[{OK}] derived username={identity.username!r}")
    print(f"         org_name={identity.org_name!r}")
    print(f"         initiator_id ends …{identity.initiator_id[-4:]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
