"""Route modules. Each owns one resource; ``app.py`` decides what is mounted where."""

from __future__ import annotations

from . import health, intake, legacy, meta, requests, runs, whitelist

__all__ = [
    "health",
    "intake",
    "legacy",
    "meta",
    "requests",
    "runs",
    "whitelist",
]
