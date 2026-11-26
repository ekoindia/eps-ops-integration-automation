"""Every outbound request identifies itself.

Cloudflare in front of Groq rejects the default `Python-urllib/<version>`
User-Agent with `HTTP 403: error code 1010`. That reads like an auth failure and
sent me looking at the API key; it is a bot block. OCR failed on every
attachment of a live run because of it.
"""

from __future__ import annotations

import ast
from pathlib import Path

from app.net import USER_AGENT, headers

ROOT = Path(__file__).resolve().parents[2]


def test_the_user_agent_is_specific_and_not_the_urllib_default():
    assert "eps-issue-diagnosis" in USER_AGENT
    assert "Python-urllib" not in USER_AGENT


def test_headers_merge_without_dropping_the_user_agent():
    built = headers(Authorization="Bearer x")
    assert built["User-Agent"] == USER_AGENT
    assert built["Authorization"] == "Bearer x"


def test_every_urllib_request_sets_headers():
    """A Request built without headers gets the urllib default and can be blocked."""
    offenders: list[str] = []
    for path in sorted((ROOT / "app").rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            target = ast.unparse(node.func)
            if not target.endswith("urllib.request.Request"):
                continue
            if not any(kw.arg == "headers" for kw in node.keywords):
                offenders.append(f"{path.relative_to(ROOT)}:{node.lineno}")
    assert offenders == [], f"urllib Request without headers at {offenders}"


def test_urlopen_is_never_called_on_a_bare_url_string():
    """urlopen(str) cannot carry headers at all."""
    offenders: list[str] = []
    for path in sorted((ROOT / "app").rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            if not ast.unparse(node.func).endswith("urlopen"):
                continue
            if node.args and isinstance(node.args[0], ast.Constant):
                offenders.append(f"{path.relative_to(ROOT)}:{node.lineno}")
    assert offenders == []
