"""The shape that keeps our own API calls confined, read off the source.

The send path's boundary test, for the execution path:

* **one call site** for `ProbeTransport.send` in the whole of `app/`, in
  `runner.run_probe`, and it sits behind a guard that returns unless
  ``decision.allowed``;
* **one module** that opens a network connection, `transport.py`;
* `app/execution` imports no model, no drafter, no mailbox and no pipeline --
  whether to call the API is never a model's call;
* `app/diagnosis` never imports `app/execution`: it reads plain evidence.
"""

from __future__ import annotations

import ast
from pathlib import Path

APP = Path("app")
RUNNER = APP / "execution" / "runner.py"


def _tree(path: Path) -> ast.Module:
    return ast.parse(path.read_text(encoding="utf-8"))


def _send_calls(tree: ast.AST) -> list[ast.Call]:
    return [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "send"
        and "transport" in ast.unparse(node.func.value)
    ]


def test_the_transport_is_called_from_exactly_one_place():
    sites = []
    for path in APP.rglob("*.py"):
        if path == APP / "execution" / "transport.py":
            continue  # the definition, and its own retry of itself
        for call in _send_calls(_tree(path)):
            sites.append((str(path), call.lineno))
    assert [s[0] for s in sites] == [str(RUNNER)], sites


def test_the_one_call_is_behind_a_guard_on_the_decision():
    tree = _tree(RUNNER)
    function = next(
        n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "run_probe"
    )
    statements = function.body
    call_index = next(
        i for i, stmt in enumerate(statements) if _send_calls(stmt)
    )
    guards = [
        stmt
        for stmt in statements[:call_index]
        if isinstance(stmt, ast.If)
        and "decision.allowed" in ast.unparse(stmt.test)
        and isinstance(stmt.body[-1], ast.Return)
    ]
    assert guards, "transport.send must follow an `if not decision.allowed: return` guard"
    # And the nearest one negates the decision -- it returns when NOT allowed.
    assert ast.unparse(guards[-1].test).startswith("not decision.allowed")


def test_only_the_transport_opens_a_connection():
    for path in (APP / "execution").rglob("*.py"):
        source = path.read_text(encoding="utf-8")
        opens = "urlopen" in source or "build_opener" in source or "import socket" in source
        assert opens is (path.name == "transport.py"), path


def _imports(path: Path) -> set[str]:
    found: set[str] = set()
    for node in ast.walk(_tree(path)):
        if isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            found.add(node.module)
    return found


def test_execution_imports_no_model_no_drafter_no_mailbox_no_pipeline():
    forbidden = ("app.llm", "app.drafting", "app.emailing", "app.pipeline", "app.ocr", "app.api")
    for path in (APP / "execution").rglob("*.py"):
        for module in _imports(path):
            assert not any(
                module == package or module.startswith(package + ".") for package in forbidden
            ), (path, module)


def test_diagnosis_never_imports_execution():
    for path in (APP / "diagnosis").rglob("*.py"):
        for module in _imports(path):
            assert not module.startswith("app.execution"), (path, module)


def test_nothing_reachable_over_http_imports_execution():
    """Except the policy *loader*, which the dashboard reads the counts from."""
    for path in (APP / "api").rglob("*.py"):
        for module in _imports(path):
            assert not module.startswith("app.execution") or module == "app.execution.policy", (
                path, module
            )


def test_the_dashboard_dry_run_cannot_call_the_api():
    source = (APP / "api" / "runner.py").read_text(encoding="utf-8")
    assert '"--no-probe"' in source
