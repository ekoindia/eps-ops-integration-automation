"""Run Claude, with the eps MCP, to compose an answer (added 2026-10-06).

The owner's instruction was that the bot answer the way Claude answers in chat:
read the partner's mail and look things up in the eps MCP. This module is the
one place that starts that process, and everything that makes it safe to start
is an argument on the command line, so a test can assert it on the argv:

* **subscription only.** `ANTHROPIC_API_KEY` and `ANTHROPIC_AUTH_TOKEN` are
  removed from the child's environment -- an interactive shell on the Mac
  exports one, and a hand-run would otherwise bill the API. `--bare` is never
  passed, because it forces API-key auth;
* **Sonnet, medium effort** (owner rule), from configuration;
* **no built-in tools** (`--tools ""`): no Bash, no file reads, no web. The
  rack's `.env` holds the Gmail token and the partner database password, and a
  model that can read a file can read those;
* **one MCP server, six read tools.** `--strict-mcp-config` ignores every other
  MCP configuration, and `--allowedTools` names `search`, `list_apis`,
  `get_api`, `get_topic`, `get_faqs` and `get_recipe` only. `get_signing_snippet`
  and `debug_auth` are left out on purpose: partners are never shown the HMAC
  formula (owner rule), and a model holding the snippet is one paraphrase away
  from quoting it;
* **no settings, no session, no project.** `--setting-sources ""` loads no user
  or project settings, `--no-session-persistence` writes no transcript, and the
  working directory is an empty temporary one, so no `CLAUDE.md` is read;
* **structured output.** `--json-schema` makes the CLI validate the answer's
  shape, and `structured_output` is read rather than prose.

It returns what came back and decides nothing. Whether anything is sent is the
send gate's question, answered from deterministic checks (`app/drafting/grounding.py`).
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
import tempfile
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

logger = logging.getLogger(__name__)

#: The only MCP tools the composer may call. The server is named ``eps`` in the
#: MCP config, so Claude Code exposes them as ``mcp__eps__<tool>``.
MCP_SERVER = "eps"
READ_TOOLS = ("search", "list_apis", "get_api", "get_topic", "get_faqs", "get_recipe")
ALLOWED_TOOLS = tuple(f"mcp__{MCP_SERVER}__{tool}" for tool in READ_TOOLS)

#: Never handed to the child, whatever the parent's environment holds.
_STRIPPED_ENV = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN")


@dataclass(frozen=True, slots=True)
class ComposeResult:
    #: The parsed structured output, or empty on failure.
    output: dict[str, Any] = field(default_factory=dict)
    failed_reason: str = ""
    #: Which model actually answered, from the CLI's own usage report.
    models: tuple[str, ...] = ()
    turns: int = 0
    #: Tool calls the CLI refused. Any at all is worth a look in the log.
    denials: int = 0

    @property
    def ok(self) -> bool:
        return not self.failed_reason and bool(self.output)


Runner = Callable[..., Any]


@dataclass(frozen=True)
class ComposeRunner:
    command: str
    mcp_config: str
    model: str = "sonnet"
    effort: str = "medium"
    config_dir: str = ""
    timeout: int = 240
    #: Injectable so the suite never starts a real CLI.
    runner: Runner = subprocess.run

    def argv(self, schema: dict[str, Any]) -> list[str]:
        """The full command line. Public so a test can assert every flag."""
        return [
            self.command,
            "-p",
            "--model", self.model,
            "--effort", self.effort,
            "--output-format", "json",
            "--json-schema", json.dumps(schema, separators=(",", ":")),
            "--tools", "",
            "--mcp-config", self.mcp_config,
            "--strict-mcp-config",
            "--allowedTools", ",".join(ALLOWED_TOOLS),
            "--setting-sources", "",
            "--no-session-persistence",
        ]

    def environment(self) -> dict[str, str]:
        env = {k: v for k, v in os.environ.items() if k not in _STRIPPED_ENV}
        if self.config_dir:
            env["CLAUDE_CONFIG_DIR"] = self.config_dir
        return env

    def mcp_version(self) -> str:
        """The docs version the eps MCP will serve: its ``data/eps.json`` hash.

        The package ships the same bundle JSON we pin, and `meta.bundleVersion`
        is a content hash (``cffd6236``), so equality means the MCP and our
        quote check read the same text. `compose` refuses on a mismatch (owner
        decision 2026-10-11: answers only from the MCP).
        """
        return mcp_bundle_version(self.mcp_config)

    def available(self) -> str:
        """Why composing cannot run here, or ``""`` when it can."""
        if self.runner is subprocess.run and shutil.which(self.command) is None:
            return f"{self.command} not found"
        if not self.mcp_config or not os.path.isfile(self.mcp_config):
            return f"MCP config {self.mcp_config or '(unset)'} not found"
        return ""

    def run(self, prompt: str, schema: dict[str, Any]) -> ComposeResult:
        missing = self.available()
        if missing:
            return ComposeResult(failed_reason=missing)
        with tempfile.TemporaryDirectory(prefix="r3compose-") as cwd:
            try:
                completed = self.runner(
                    self.argv(schema),
                    input=prompt,
                    capture_output=True,
                    text=True,
                    timeout=self.timeout,
                    check=False,
                    cwd=cwd,
                    env=self.environment(),
                )
            except subprocess.TimeoutExpired:
                return ComposeResult(failed_reason=f"timed out after {self.timeout}s")
            except (OSError, ValueError) as exc:
                return ComposeResult(failed_reason=f"{type(exc).__name__}: {exc}")
        return _parse(completed.returncode, completed.stdout or "", completed.stderr or "")


def mcp_bundle_version(mcp_config: str) -> str:
    """`meta.bundleVersion` of the bundle inside the eps MCP package, or ``""``."""
    try:
        with open(mcp_config, encoding="utf-8") as handle:
            config = json.load(handle)
        server = config["mcpServers"][MCP_SERVER]
        entry = next(a for a in server.get("args", ()) if str(a).endswith(".js"))
        data = os.path.join(os.path.dirname(os.path.dirname(entry)), "data", "eps.json")
        with open(data, encoding="utf-8") as handle:
            return str(json.load(handle).get("meta", {}).get("bundleVersion", ""))
    except (OSError, ValueError, KeyError, StopIteration, TypeError):
        return ""


def _parse(returncode: int, stdout: str, stderr: str) -> ComposeResult:
    try:
        data = json.loads(stdout)
    except json.JSONDecodeError:
        detail = (stderr or stdout).strip()[:200]
        return ComposeResult(failed_reason=f"exit {returncode}: unreadable output: {detail}")
    models = tuple((data.get("modelUsage") or {}).keys())
    turns = int(data.get("num_turns") or 0)
    denials = len(data.get("permission_denials") or ())
    if data.get("is_error") or returncode != 0:
        return ComposeResult(
            failed_reason=f"exit {returncode}: {str(data.get('result') or '')[:200]}",
            models=models,
            turns=turns,
            denials=denials,
        )
    output = data.get("structured_output")
    if not isinstance(output, dict):
        return ComposeResult(
            failed_reason="no structured output", models=models, turns=turns, denials=denials
        )
    return ComposeResult(output=output, models=models, turns=turns, denials=denials)
