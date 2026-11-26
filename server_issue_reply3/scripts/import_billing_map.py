#!/usr/bin/env python3
"""Merge the EPS billing map into `config/execution_policy.json`.

Proposes by default and writes only with ``--write``, like every script here
that changes a reviewed file.

**What it owns and what it does not.** It sets ``billing``, ``billing_why``,
``name`` and ``section`` from the map -- the billing classification is the
map's to decide. It never touches ``side_effect``, ``environments``,
``retry_safe``, ``reviewed`` or ``why``: those are a person's review of what a
call *does*, and a billing export has no opinion on it. An endpoint new to the
policy arrives as ``side_effect: UNKNOWN, reviewed: false`` -- inert until a
person looks at it.

**A billing change un-reviews the entry.** If an endpoint moves between FREE
and CHARGED, ``reviewed`` is reset to false, because the review it carried was
of a different fact.

    python scripts/import_billing_map.py ~/Downloads/EPS_API_Billing_Map.html
    python scripts/import_billing_map.py ~/Downloads/EPS_API_Billing_Map.html --write
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.execution.policy import DEFAULT_PATH, load

_DATA = re.compile(r"const DATA = (\[.*?\]);\s*</script>", re.DOTALL)


def read_map(html: str) -> dict[str, dict[str, str]]:
    """``{"METHOD /path": {billing, billing_why, name, section}}`` from the export."""
    match = _DATA.search(html)
    if match is None:
        raise SystemExit("no `const DATA = [...]` block in that file -- is it the billing map?")
    rows: dict[str, dict[str, str]] = {}
    for group in json.loads(match.group(1)):
        for item in group["items"]:
            key = f"{item['m'].upper()} {item['p']}"
            if key in rows:
                raise SystemExit(f"the billing map lists {key} twice")
            if item["c"] not in {"FREE", "CHARGED"}:
                raise SystemExit(f"{key}: unrecognised billing class {item['c']!r}")
            rows[key] = {
                "billing": item["c"],
                "billing_why": item.get("why", ""),
                "name": item.get("n", ""),
                "section": item.get("sec", ""),
            }
    return rows


def merge(existing: dict, rows: dict[str, dict[str, str]]) -> tuple[dict, list[str]]:
    entries = dict(existing.get("entries", {}))
    changes: list[str] = []
    for key, billed in sorted(rows.items()):
        current = dict(entries.get(key, {}))
        if not current:
            current = {"side_effect": "UNKNOWN", "environments": [], "reviewed": False}
            changes.append(f"new      {key}  ({billed['billing']})")
        elif current.get("billing") != billed["billing"]:
            current["reviewed"] = False
            changes.append(
                f"billing  {key}  {current.get('billing')} -> {billed['billing']} "
                "(review reset)"
            )
        current.update(billed)
        entries[key] = current
    for key in sorted(set(entries) - set(rows)):
        changes.append(f"absent   {key}  (in the policy, not in the map -- left as is)")
    merged = {**existing, "entries": dict(sorted(entries.items()))}
    return merged, changes


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("billing_map", type=Path)
    parser.add_argument("--policy", type=Path, default=DEFAULT_PATH)
    parser.add_argument("--write", action="store_true")
    args = parser.parse_args()

    rows = read_map(args.billing_map.read_text(encoding="utf-8"))
    existing = (
        json.loads(args.policy.read_text(encoding="utf-8")) if args.policy.exists() else {}
    )
    merged, changes = merge(existing, rows)
    free = sum(1 for r in rows.values() if r["billing"] == "FREE")
    print(f"billing map: {len(rows)} endpoints, {free} FREE, {len(rows) - free} CHARGED")
    for line in changes or ["no changes"]:
        print(f"  {line}")
    if not args.write:
        print("\n(proposal only -- pass --write to save)")
        return 0
    # Validated before it replaces anything: a file the pipeline would reject
    # must never be the one left on disk.
    staged = args.policy.with_suffix(".json.new")
    staged.write_text(json.dumps(merged, indent=2, ensure_ascii=False) + "\n", "utf-8")
    try:
        load(staged)
    except Exception:
        staged.unlink()
        raise
    staged.replace(args.policy)
    print(f"\nwrote {args.policy}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
