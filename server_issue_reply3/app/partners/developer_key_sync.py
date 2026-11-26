"""Bring a partner's ekodb Developer Key in line with 3scale, after a production 401.

Owner, 2026-10-07: when a production call answers 401 and the partner is known,
check ``serviceproviderauthenticator.developer_key`` against the key 3scale
holds -- save it when the column is empty, replace it when it differs -- and
then tell the partner to retry.

**This project still writes nothing to that database.** The work is
``server_creds_share/bin/sync_developer_key.py``, run as a subprocess the way
:mod:`app.partners.developer_keys` runs the edge reader. That project owns the
3scale Page Objects, the QueryGate client and its policy (``UPDATE`` only, one
column, one row), and the owner's rule that ekodb is written only through that
broker. :mod:`app.partners.mysql` stays read-only, structurally.

**Only edges cross the boundary.** The tool prints one JSON line --
``{"result": "UPDATED", "before": "443a5…8622", "after": "9f0c1…77ab"}`` -- and
never a key, so no key can reach a reply, a log line or a prompt from here.

**Every failure is an answer, never an exception.** No tool, no budget, a busy
3scale session, a crash, unreadable output: each comes back as a `KeySync`
whose `changed` is false, and the thread keeps the outcome it had before this
existed (`refused_our_end`, and a staff notice).
"""

from __future__ import annotations

import json
import logging
import subprocess
from dataclasses import dataclass
from pathlib import Path

logger = logging.getLogger(__name__)

#: What the tool can say. `SAVED`/`UPDATED` changed ekodb; the rest did not.
CHANGED_RESULTS = frozenset({"SAVED", "UPDATED"})
KNOWN_RESULTS = frozenset(
    {
        "SAVED",
        "UPDATED",
        "UNCHANGED",
        "WOULD_SAVE",
        "WOULD_UPDATE",
        "REFUSED",
        "FAILED",
        "BUSY",
        "NOT_CONFIGURED",
    }
)


@dataclass(frozen=True, slots=True)
class KeySync:
    """One run of the tool, with no key in it."""

    result: str
    before: str = ""
    after: str = ""
    detail: str = ""

    @property
    def changed(self) -> bool:
        return self.result in CHANGED_RESULTS

    def summary(self) -> str:
        """One line for the run log and the staff notice."""
        edges = ""
        if self.before or self.after:
            edges = f" ({self.before or 'empty'} -> {self.after or '?'})"
        detail = f": {self.detail}" if self.detail else ""
        return f"developer key {self.result}{edges}{detail}"


class DeveloperKeySync:
    """Runs the tool, at most `budget` times per pipeline run."""

    def __init__(
        self,
        tool: Path | str | None,
        *,
        budget: int = 2,
        timeout_seconds: int = 240,
    ) -> None:
        self.tool = Path(tool) if tool else None
        self.budget = budget
        self.timeout_seconds = timeout_seconds
        self._spent = 0

    def reset(self) -> None:
        self._spent = 0

    def sync(
        self, csp_code: str, *, service_provider: str, reason: str, write: bool
    ) -> KeySync:
        """Run the tool once. ``write=False`` is its dry run (`check` mode)."""
        code = csp_code.strip()
        if not code:
            return KeySync("REFUSED", detail="no CSP code")
        if self.tool is None or not self.tool.exists():
            return KeySync("NOT_CONFIGURED", detail="DEVELOPER_KEY_SYNC_TOOL is not set or missing")
        if self._spent >= self.budget:
            return KeySync("BUSY", detail="the per-run budget is spent; a later run will try")
        project = self.tool.resolve().parent.parent
        interpreter = project / ".venv" / "bin" / "python"
        if not interpreter.exists():
            return KeySync("NOT_CONFIGURED", detail=f"no interpreter at {interpreter}")

        self._spent += 1
        argv = [str(interpreter), str(self.tool), "--csp-code", code, "--reason", reason]
        if service_provider.strip():
            argv += ["--expect-service-provider", service_provider.strip()]
        if write:
            argv.append("--write")
        try:
            completed = subprocess.run(
                argv,
                cwd=project,
                capture_output=True,
                text=True,
                timeout=self.timeout_seconds,
                check=False,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            logger.warning("developer key sync for %s did not run: %s", code, exc)
            return KeySync("FAILED", detail=f"the tool did not run ({type(exc).__name__})")
        parsed = parse_output(completed.stdout)
        if parsed.result == "BUSY":
            # The provisioning cron holds 3scale. Not spent: a later thread in
            # this run may find it free.
            self._spent -= 1
        if parsed.result == "FAILED" and not parsed.detail:
            parsed = KeySync(
                "FAILED",
                detail=f"exit {completed.returncode}: {(completed.stderr or '').strip()[:200]}",
            )
        return parsed


def parse_output(stdout: str | None) -> KeySync:
    """The tool's last JSON line, or FAILED. Unknown results are FAILED too."""
    for line in reversed((stdout or "").strip().splitlines()):
        try:
            data = json.loads(line)
        except ValueError:
            continue
        if not isinstance(data, dict):
            continue
        result = str(data.get("result") or "")
        if result not in KNOWN_RESULTS:
            return KeySync("FAILED", detail=f"unknown result {result!r}")
        return KeySync(
            result,
            before=str(data.get("before") or ""),
            after=str(data.get("after") or ""),
            detail=str(data.get("detail") or "")[:300],
        )
    return KeySync("FAILED")
