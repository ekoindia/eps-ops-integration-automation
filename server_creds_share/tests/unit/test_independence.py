"""This repo does not depend on the corpus repo.

The whole point of the 2026-08-17 split, asserted rather than reviewed. Before it, the two phases
shared one package, one config, one venv and one FastAPI app, and the rules keeping them apart were
prose in ``corpus/__init__.py`` plus a handful of AST guards over a subdirectory. Those rules held
because somebody kept checking. These fail the build.

**Nothing here is a permitted exception.** The coupling is one-way and it points the other way:
``server_issue_reply`` opens *this* repo's ``provisioning.sqlite3`` read-only, through a path in its
own configuration. This side neither knows nor cares -- and must not learn, because the day it does
is the day the hourly provisioning run can be stopped by a knowledge base nobody depends on.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

from eko_provision.config import Config

ROOT = Path(__file__).resolve().parent.parent.parent
SRC = ROOT / "src"
BIN = ROOT / "bin"
SCRIPTS = ROOT / "scripts"
TESTS = ROOT / "tests"


def _python_files() -> list[Path]:
    files = sorted(SRC.rglob("*.py")) + sorted(BIN.rglob("*.py")) + sorted(TESTS.rglob("*.py"))
    files += sorted(SCRIPTS.rglob("*.py"))
    files = [f for f in files if "__pycache__" not in f.parts]
    assert files, "found no source files to scan -- the guard would pass vacuously"
    return files


def test_no_module_imports_the_other_repo() -> None:
    """Not one import, at any depth, lazy or otherwise.

    The lazy ones are what this is really for. The single Phase 1 -> Phase 2 edge that existed
    before the split was exactly that: ``from ..corpus.ingest import HistoryExpired``, written
    inside ``GmailApi.list_history`` rather than at module scope, so nothing at import time
    revealed it and no test failed when the package went away. It surfaced as a ``ModuleNotFound``
    on a real call path.

    Checked on the AST rather than by grep because this file and several docstrings discuss the
    corpus at length, and a text scan would either fail on its own documentation or be watered
    down until it caught nothing -- the reasoning ``test_invariants`` gives for its own AST guards.
    """
    offences: list[str] = []
    for path in _python_files():
        rel = path.relative_to(ROOT).as_posix()
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name.split(".")[0] == "eko_corpus":
                        offences.append(f"{rel}:{node.lineno}: import {alias.name}")
            elif (
                isinstance(node, ast.ImportFrom)
                and (node.module or "").split(".")[0] == "eko_corpus"
            ):
                offences.append(f"{rel}:{node.lineno}: from {node.module} import ...")

    assert not offences, (
        "this repo must stand alone; it imports the corpus package:\n" + "\n".join(offences)
    )


def test_the_corpus_package_is_not_installed() -> None:
    """Belt to the import guard's braces.

    The scan above reads source. This reads the environment: if ``eko-corpus`` is pip-installed
    into this venv, an import added later would resolve and every test would still pass. The two
    packages must not be co-installable, which is also why the corpus's was renamed from
    ``eko_provision`` -- two distributions both providing that name would shadow each other
    silently, and the loser would be decided by installation order.
    """
    import importlib.util

    assert importlib.util.find_spec("eko_corpus") is None, (
        "eko_corpus is importable in this venv. Either it was pip-installed by accident, or a "
        "path entry points at the corpus checkout -- both make the import guard vacuous."
    )


def test_no_corpus_dependency_is_declared() -> None:
    """``requirements.txt`` carries nothing this repo cannot use.

    Every name below belongs to the corpus's text and retrieval pipeline, and none has a caller
    here. They are worth asserting rather than merely deleting: a merge from the other repo's
    manifest would put them back, and a scikit-learn build on the rack is how the two deployments
    start converging again -- on the box that sends live credentials hourly.

    ``paramiko``, ``pymysql``, ``jinja2`` and ``playwright`` are deliberately NOT on this list.
    They are this repo's own stack.
    """
    text = (ROOT / "requirements.txt").read_text(encoding="utf-8")
    declared = {
        line.split("=")[0].split(">")[0].split("<")[0].strip().lower()
        for line in text.splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    }
    forbidden = {
        "email-reply-parser",
        "beautifulsoup4",
        "html2text",
        "scikit-learn",
        "rapidfuzz",
        "pdfplumber",
        "pandas",
    }
    assert not (declared & forbidden), (
        f"corpus-only dependencies declared here: {sorted(declared & forbidden)}"
    )


def test_nothing_names_the_other_deployment() -> None:
    """Not even as a path, and unlike the corpus repo there is no documented exception.

    The integration is one-way: the corpus opens this repo's store read-only, via
    ``PHASE1_STATE_DB_PATH`` in *its* configuration. Nothing here reads anything of the corpus's,
    so a literal ``../server_issue_reply/...`` in a module would be a coupling with no purpose --
    and one that works on whichever machine happens to have both checkouts side by side.

    **Production code only.** ``tests/`` is excluded deliberately, so a test may name the path in
    a fixture without forcing this guard to be weakened until it stops catching anything.
    """
    literal = re.compile(r"server_issue_reply|eko_corpus")
    scanned = (
        sorted(SRC.rglob("*.py")) + sorted(BIN.rglob("*.py")) + sorted(SCRIPTS.rglob("*.py"))
    )
    scanned = [f for f in scanned if "__pycache__" not in f.parts]
    assert scanned, "found no production files to scan -- the guard would pass vacuously"

    offences: list[str] = []
    for path in scanned:
        rel = path.relative_to(ROOT).as_posix()
        for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            code = line.split("#", 1)[0]
            if literal.search(code):
                offences.append(f"{rel}:{lineno}: {line.strip()[:90]}")

    assert not offences, (
        "this repo names the other deployment; the integration runs the other way:\n"
        + "\n".join(offences)
    )


def test_no_corpus_route_survived_on_the_api(cfg: Config) -> None:
    """The corpus routes went to the other repo; the mount must not come back by accident.

    Asserted on the built app rather than on the source, because the failure this catches is a
    *route table* one: an ``include_router`` restored during a merge shows up here and nowhere in
    a grep for the word ``corpus``. It also pins the port question -- both services run FastAPI on
    the same rack, and two apps answering ``/api/v1/corpus/*`` would make which one you reached
    depend on which port you typed.
    """
    from eko_provision.api.factory import create_app

    app = create_app(cfg)
    paths = {getattr(route, "path", "") for route in app.routes}
    corpus_routes = sorted(p for p in paths if "corpus" in p)
    assert not corpus_routes, f"corpus routes are mounted on the provisioning API: {corpus_routes}"
