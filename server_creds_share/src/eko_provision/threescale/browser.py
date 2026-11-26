"""Browser lifecycle for the 3scale admin portal.

Two things here exist purely to serve INV-3, and they are the reason this is a module rather than
three lines of ``sync_playwright()``:

**Artifacts are scrubbed or deleted, never shipped as-is.**  A failure screenshot of the
"Add an account" form contains the generated password in a text input.  A Playwright trace
contains every DOM snapshot, every network response, and therefore the harvested User Key.  So a
trace is written to a temporary path, scrubbed if it is text, and **deleted outright if it is not
scrubbable** -- a zip trace cannot be redacted, and shipping an unredacted one is exactly the leak
we are avoiding.

**Password fields are masked before any screenshot.**  Playwright's ``mask`` option paints over
elements at capture time, so the value never reaches the PNG.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ..config import BrowserConfig
from ..logging_setup import get_logger
from ..redact import REDACTOR

if TYPE_CHECKING:  # pragma: no cover - typing only
    from playwright.sync_api import Browser, BrowserContext, Page

log = get_logger(__name__)

#: Selectors whose rendered value is a secret. Masked in every screenshot.
SECRET_SELECTORS = (
    "input[type=password]",
    "input[name*=password i]",
    "input[name*=secret i]",
    "[data-secret]",
    # The application page's User Key (`pages.application.USER_KEY`). It is a
    # `<span>`, so none of the input rules above reached it, and a screenshot is a
    # PNG that `REDACTOR.scrub_file` cannot read -- one failure screenshot of that
    # page would have kept a live Developer Key. `test_browser_masks` binds the two.
    "#cinstance-user-key",
)


@contextmanager
def browser_context(cfg: BrowserConfig) -> Iterator[BrowserContext]:
    """Open a Chromium context configured for this portal.  Closes everything on the way out."""
    from playwright.sync_api import sync_playwright

    with sync_playwright() as playwright:
        browser: Browser = playwright.chromium.launch(
            headless=not cfg.headed, slow_mo=cfg.slow_mo_ms
        )
        try:
            context = browser.new_context(
                viewport={"width": 1440, "height": 900},
                # A real locale/timezone avoids the portal rendering dates we then misparse.
                locale="en-IN",
                timezone_id="Asia/Kolkata",
            )
            context.set_default_timeout(cfg.timeout_ms)
            if cfg.trace_on_failure:
                context.tracing.start(screenshots=True, snapshots=True, sources=False)
            try:
                yield context
            finally:
                _finish_tracing(context, cfg, failed=False)
                context.close()
        finally:
            browser.close()


def save_failure_artifacts(page: Page, cfg: BrowserConfig, label: str) -> list[Path]:
    """Screenshot the current page with secrets masked.  Returns what was written.

    Called only on failure: a successful run leaves no artifact, so the steady state is that
    there is nothing on disk to leak.
    """
    if not cfg.trace_on_failure:
        return []
    cfg.artifact_dir.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []

    target = cfg.artifact_dir / f"{label}.png"
    try:
        page.screenshot(path=str(target), mask=[page.locator(s) for s in SECRET_SELECTORS])
        written.append(target)
    except Exception as e:  # a screenshot failure must never mask the real error
        log.warning("could not capture a screenshot", extra={"detail": type(e).__name__})

    html_target = cfg.artifact_dir / f"{label}.html"
    try:
        html_target.write_text(REDACTOR.scrub(page.content()), encoding="utf-8")
        written.append(html_target)
    except Exception as e:
        log.warning("could not capture page HTML", extra={"detail": type(e).__name__})

    return written


def _finish_tracing(context: BrowserContext, cfg: BrowserConfig, *, failed: bool) -> None:
    """Stop tracing, and keep the trace only if it can be scrubbed.

    Playwright writes traces as zips.  ``scrub_file`` returns -1 for anything that is not UTF-8
    text, and the contract there is explicit: the caller must DELETE rather than ship an
    unscrubbable artifact.  So on this path a trace is almost always discarded -- which is the
    correct trade, because the alternative is a file containing the User Key in plain text.
    """
    if not cfg.trace_on_failure:
        return
    cfg.artifact_dir.mkdir(parents=True, exist_ok=True)
    trace_path = cfg.artifact_dir / "trace.zip"
    try:
        context.tracing.stop(path=str(trace_path))
    except Exception:
        return
    if not failed:
        trace_path.unlink(missing_ok=True)
        return
    if REDACTOR.scrub_file(trace_path) == -1:
        trace_path.unlink(missing_ok=True)
        log.info(
            "discarded an unscrubbable Playwright trace rather than ship secrets in it",
            extra={"event": "artifact_discarded"},
        )


def describe(page: Any) -> str:
    """A short, log-safe description of where the browser is."""
    try:
        return REDACTOR.scrub(f"{page.url} — {page.title()}")
    except Exception:
        return "unknown page"
