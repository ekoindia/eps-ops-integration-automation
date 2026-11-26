"""Claude Code CLI provider.

Runs on a Claude subscription via the local CLI in headless mode -- no API key,
no per-token billing. If the CLI is missing, not logged in, or slow, the call
degrades to a returned failure and the deterministic draft is used unchanged.
"""

from __future__ import annotations

import logging
import os
import shutil
import subprocess
import tempfile

from app.llm.base import LLMProvider, LLMRequest, LLMResponse
from app.llm.prompts.rewrite import build

logger = logging.getLogger(__name__)

#: Subscription only: never handed to the child, whatever the parent holds.
_STRIPPED_ENV = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN")


class ClaudeCodeProvider(LLMProvider):
    name = "claude_code"

    def __init__(
        self,
        *,
        model: str = "sonnet",
        effort: str = "medium",
        timeout: int = 120,
        max_retries: int = 2,
        command: str = "claude",
        config_dir: str = "",
        runner=None,
    ) -> None:
        self.model = model
        self.effort = effort
        self.timeout = timeout
        self.max_retries = max_retries
        #: A full path on the rack: the CLI is installed off PATH there.
        self.command = command
        #: Where the subscription login lives (CLAUDE_CONFIG_DIR). Empty means
        #: the CLI's default, which on the rack is not the logged-in seat.
        self.config_dir = config_dir
        #: Injectable so the provider is testable without the CLI installed.
        self._runner = runner or subprocess.run

    def environment(self) -> dict[str, str]:
        env = {k: v for k, v in os.environ.items() if k not in _STRIPPED_ENV}
        if self.config_dir:
            env["CLAUDE_CONFIG_DIR"] = self.config_dir
        return env

    def complete(self, request: LLMRequest) -> LLMResponse:
        if self._runner is subprocess.run and shutil.which(self.command) is None:
            return LLMResponse(
                "", self.name, failed_reason=f"{self.command} CLI not found"
            )

        prompt = build(
            request.diagnosis, request.draft, request.endpoint, request.format_profile
        )
        # A rewrite needs no tools, no settings and no session file -- and it
        # runs in an empty directory, so it can never read the bot's .env.
        argv = [
            self.command,
            "-p", prompt,
            "--model", self.model,
            "--effort", self.effort,
            "--tools", "",
            "--setting-sources", "",
            "--no-session-persistence",
        ]
        last_error = "unknown error"

        for attempt in range(self.max_retries + 1):
            try:
                with tempfile.TemporaryDirectory(prefix="r3rewrite-") as cwd:
                    completed = self._runner(
                        argv,
                        capture_output=True,
                        text=True,
                        timeout=self.timeout,
                        check=False,
                        cwd=cwd,
                        env=self.environment(),
                    )
            except subprocess.TimeoutExpired:
                last_error = f"{self.command} timed out after {self.timeout}s"
            except (OSError, ValueError) as exc:
                last_error = f"{type(exc).__name__}: {exc}"
                break
            else:
                if completed.returncode == 0 and completed.stdout.strip():
                    return LLMResponse(text=completed.stdout.strip(), provider=self.name)
                last_error = (
                    f"exit {completed.returncode}: "
                    f"{(completed.stderr or completed.stdout or '').strip()[:200]}"
                )
            if attempt < self.max_retries:
                logger.info("retrying %s (%s)", self.command, last_error)

        logger.warning("claude CLI failed, using the deterministic draft: %s", last_error)
        return LLMResponse("", self.name, failed_reason=last_error)
