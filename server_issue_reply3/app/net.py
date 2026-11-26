"""Shared HTTP details for the standard-library clients.

Everything outbound uses ``urllib``, which sends ``Python-urllib/<version>`` as
its User-Agent. Cloudflare in front of Groq rejects that outright with
``HTTP 403: error code 1010`` -- a bot block, not an auth failure, which is
easy to misread as a bad API key. Every request therefore identifies itself.
"""

from __future__ import annotations

USER_AGENT = "eps-issue-diagnosis/0.1 (+internal support automation)"


def headers(**extra: str) -> dict[str, str]:
    """Default headers for an outbound request, plus whatever the caller adds."""
    return {"User-Agent": USER_AGENT, **extra}
