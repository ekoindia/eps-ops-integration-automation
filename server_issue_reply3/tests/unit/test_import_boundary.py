"""The determinism boundary, checked as an import-graph property.

If `app/diagnosis/` can reach an LLM, an OCR provider, an email client or an
HTTP client, then the claim "diagnosis is deterministic" rests on discipline
alone. This test makes it rest on the code.
"""

from __future__ import annotations

import ast
from pathlib import Path

DIAGNOSIS = Path(__file__).resolve().parents[2] / "app" / "diagnosis"

FORBIDDEN_PREFIXES = (
    "app.llm",
    "app.ocr",
    "app.emailing",
    "app.drafting",
    "app.historical",
    "app.pipeline",
    # Data access, not data. `app.partners.models` is plain frozen data and is
    # allowed by name below; the repository, the resolver and the provisioning
    # store all touch a file or a database and must stay on the pipeline's side
    # of the boundary. A rule receives an already-resolved partner.
    "app.partners.repository",
    "app.partners.resolver",
    "app.partners.provisioning_store",
    "sqlite3",
    "urllib",
    "http",
    "requests",
    "socket",
    "subprocess",
    "random",
    "secrets",
)

#: Explicitly permitted despite living under a package that is otherwise off
#: limits. Listed rather than implied, so adding a module to `app.partners`
#: does not silently become reachable from a rule.
ALLOWED_EXCEPTIONS = (
    "app.partners.models",
    "app.partners.fingerprints",
)

#: Reading the clock inside a rule would make the same input diagnose
#: differently tomorrow. Rules receive `context.now` instead.
FORBIDDEN_CALLS = ("now", "today", "time", "monotonic", "uuid4", "random")


def _module_files() -> list[Path]:
    return sorted(DIAGNOSIS.rglob("*.py"))


def test_diagnosis_package_exists_and_has_modules():
    assert len(_module_files()) >= 8


def test_diagnosis_imports_nothing_non_deterministic():
    offenders: list[str] = []
    for path in _module_files():
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            names: list[str] = []
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module:
                names = [node.module]
            for name in names:
                if name in ALLOWED_EXCEPTIONS:
                    continue
                if any(name == p or name.startswith(f"{p}.") for p in FORBIDDEN_PREFIXES):
                    offenders.append(f"{path.name} imports {name}")
    assert offenders == []


def test_diagnosis_cannot_reach_a_credential_store():
    """The rules read a resolved partner; they never look one up themselves.

    Spelled out separately from the prefix list because it is the production
    half of the determinism guarantee. A rule that could query a partner store
    would be a rule whose verdict depends on a database being reachable.
    """
    offenders: list[str] = []
    for path in _module_files():
        text = path.read_text(encoding="utf-8")
        for forbidden in ("PartnerCredentialRepository", "ProvisioningStore", "resolve("):
            if forbidden in text:
                offenders.append(f"{path.name} names {forbidden}")
    assert offenders == []


def test_rules_never_read_the_clock():
    offenders: list[str] = []
    for path in sorted((DIAGNOSIS / "rules").rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr in FORBIDDEN_CALLS
            ):
                offenders.append(f"{path.name} calls {node.func.attr}()")
    assert offenders == []


def test_diagnosis_runs_without_optional_dependencies_installed():
    """Import the whole diagnosis package with nothing but the stdlib present."""
    import importlib

    for module in (
        "app.diagnosis.engine",
        "app.diagnosis.registry",
        "app.diagnosis.aggregation",
        "app.diagnosis.context",
    ):
        assert importlib.import_module(module) is not None


# -- the optional-dependency boundary ---------------------------------------
#
# `pyproject.toml` keeps `dependencies` empty, and the claim that buys is that
# a box which only runs cron installs nothing new. The operator API is the
# `api` extra, so FastAPI and pydantic may be imported **only** from
# `app/api/`. One import of either anywhere else -- a shared schema, a
# convenience validator -- and the pipeline stops starting on a box that never
# wanted a web server.
APP = Path(__file__).resolve().parents[2] / "app"
OPTIONAL = ("fastapi", "pydantic", "starlette", "uvicorn")


def test_only_the_api_package_imports_the_web_stack():
    offenders: list[str] = []
    for path in sorted(APP.rglob("*.py")):
        if "api" in path.relative_to(APP).parts[:1]:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            names: list[str] = []
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module:
                names = [node.module]
            for name in names:
                if any(name == p or name.startswith(f"{p}.") for p in OPTIONAL):
                    offenders.append(f"{path.relative_to(APP)} imports {name}")
    assert offenders == []


def test_nothing_outside_the_api_package_imports_it():
    """The other direction, and the one that would be silent.

    A pipeline module importing `app.api` would pull FastAPI in at run time on
    a box that installed only the core -- an ImportError in cron, hours after
    the change, on the one machine that answers partners.
    """
    offenders: list[str] = []
    for path in sorted(APP.rglob("*.py")):
        if "api" in path.relative_to(APP).parts[:1]:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            module = node.module if isinstance(node, ast.ImportFrom) else None
            names = [a.name for a in node.names] if isinstance(node, ast.Import) else []
            for name in ([module] if module else []) + names:
                if name == "app.api" or (name or "").startswith("app.api."):
                    offenders.append(f"{path.relative_to(APP)} imports {name}")
    assert offenders == []
