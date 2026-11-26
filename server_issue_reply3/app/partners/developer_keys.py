"""The Developer Key's visible ends, fetched from 3scale and then remembered.

3scale is the only place a production Developer Key exists. It is not in
``ekodb_icici`` and the provisioning ledger deliberately stores only a hash of
it, so a partner who writes in with ``443a5**************8622`` cannot be
answered from anything this project holds. Reading the portal is the only way to
answer them.

**Reading the portal is expensive, so this is a cache with a fetcher behind it,
not a fetcher with a cache in front.** A harvest is a headless Chromium login, a
listing search and a page load -- tens of seconds -- against a shared production
admin account. A pipeline run that did that per ticket would outlive its cron
slot on a busy morning. So:

* a hit in the local cache costs nothing and is the normal case;
* a miss is fetched at most :attr:`budget` times per run;
* a fetch that fails is remembered as failed for the rest of the run, so twenty
  tickets on a morning when the portal is down cost one timeout, not twenty.

**The fetch is a subprocess into ``server_creds_share``, not a browser here.**
That project owns the 3scale Page Objects and the captured DOM fixtures they
were written from. Reimplementing the login, the listing search and the
application page here would be a second set of selectors to fix every time the
portal moves -- against a portal whose selectors that repo records as the most
expensive thing it learned. The subprocess boundary also means this project
needs no Playwright, and that a crash in the browser costs one lookup rather
than the run.

**Only edges cross the boundary.** The tool prints ``443a5…8622`` on stdout and
nothing else. The key itself never enters this process, so there is no path by
which it could reach a draft, a log line, or a model prompt.

**Absent is always an acceptable answer.** No cache entry, no budget left, the
tool missing, the portal down, the provisioning cron holding the lock -- every
one of them yields ``""``, which the rules already express as "the developer key
was masked, so we could not check it". None of them may become a verdict.
"""

from __future__ import annotations

import json
import logging
import subprocess
from pathlib import Path

logger = logging.getLogger(__name__)

#: Exit code the tool uses for "the provisioning pipeline holds the 3scale lock".
#: Not a failure and not worth a warning -- it means the other side is working,
#: which is exactly the arrangement we want.
_PIPELINE_BUSY = 3


class EdgeCache:
    """A JSON file of ``{csp_code: "443a5…8622"}``.

    Under ``data/``, which is gitignored. It holds no credential -- nine
    characters of a thirty-two character key, the same hint a production reply
    is already allowed to print -- but it is partner data and does not belong in
    a commit.

    Written atomically. A run interrupted mid-write must not leave a truncated
    file that the next run refuses to parse, because the failure mode of that is
    silent: an unreadable cache reads as an empty one and every partner quietly
    stops being verifiable.
    """

    def __init__(self, path: Path | str) -> None:
        self.path = Path(path)
        self._entries: dict[str, str] | None = None

    def _load(self) -> dict[str, str]:
        if self._entries is not None:
            return self._entries
        entries: dict[str, str] = {}
        if self.path.exists():
            try:
                raw = json.loads(self.path.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    entries = {str(k): str(v) for k, v in raw.items() if v}
            except (OSError, ValueError) as exc:
                logger.warning("developer key cache at %s is unreadable: %s", self.path, exc)
        self._entries = entries
        return entries

    def get(self, csp_code: str) -> str:
        return self._load().get(csp_code.strip(), "")

    def put(self, csp_code: str, edges: str) -> None:
        if not edges:
            return
        entries = self._load()
        entries[csp_code.strip()] = edges
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            temporary = self.path.with_suffix(".tmp")
            temporary.write_text(
                json.dumps(entries, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
            )
            temporary.replace(self.path)
        except OSError as exc:
            # In-memory state is still correct for this run, so the lookup that
            # just succeeded is not lost -- only its persistence.
            logger.warning("could not write the developer key cache: %s", exc)


class ThreescaleEdges:
    """Cache-first lookup of a partner's Developer Key edges."""

    def __init__(
        self,
        cache: EdgeCache,
        *,
        tool: Path | str | None = None,
        budget: int = 2,
        timeout_seconds: int = 180,
    ) -> None:
        self.cache = cache
        #: ``server_creds_share/bin/developer_key_edges.py``, or ``None`` to look
        #: up from the cache alone -- which is what the rack should run until a
        #: browser there has been proven.
        self.tool = Path(tool) if tool else None
        #: Harvests per run. Two, not twenty: a login is tens of seconds, and a
        #: cron slot is finite. The cache absorbs the steady state.
        self.budget = budget
        self.timeout_seconds = timeout_seconds
        self._spent = 0
        self._failed = False

    @property
    def can_fetch(self) -> bool:
        return self.tool is not None and self.tool.exists()

    def edges_for(self, csp_code: str) -> str:
        code = csp_code.strip()
        if not code:
            return ""
        cached = self.cache.get(code)
        if cached:
            return cached
        fetched = self._fetch(code)
        if fetched:
            self.cache.put(code, fetched)
        return fetched

    # -- internals ---------------------------------------------------------
    def _fetch(self, csp_code: str) -> str:
        if not self.can_fetch or self._failed or self._spent >= self.budget:
            return ""
        assert self.tool is not None  # can_fetch guaranteed it
        self._spent += 1

        project = self.tool.resolve().parent.parent
        interpreter = project / ".venv" / "bin" / "python"
        if not interpreter.exists():
            logger.warning("no interpreter at %s; cannot read developer keys", interpreter)
            self._failed = True
            return ""

        try:
            completed = subprocess.run(
                [str(interpreter), str(self.tool), "--csp-code", csp_code, "--record"],
                cwd=project,
                capture_output=True,
                text=True,
                timeout=self.timeout_seconds,
                check=False,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            logger.warning("developer key lookup for %s failed to start: %s", csp_code, exc)
            self._failed = True
            return ""

        if completed.returncode == _PIPELINE_BUSY:
            # The provisioning cron is mid-run. Not an error, and deliberately
            # not remembered as a failure: a later ticket in the same run may
            # land after it finishes.
            logger.info("3scale is busy with the provisioning run; skipping %s", csp_code)
            self._spent -= 1
            return ""
        if completed.returncode != 0:
            logger.warning(
                "developer key lookup for %s exited %d: %s",
                csp_code,
                completed.returncode,
                (completed.stderr or "").strip()[:200],
            )
            return ""

        edges = (completed.stdout or "").strip().splitlines()
        return edges[-1].strip() if edges else ""
