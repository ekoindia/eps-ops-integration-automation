"""`SEND_DOC_ANSWERS` is the third arming switch, and the easiest to misread.

The call site is ``send_replies and send_doc_answers`` -- the outer switch holds
every send shut, including this one. So the only honest thing to report is the
**conjunction**: a box with ``SEND_DOC_ANSWERS=1`` and ``SEND_REPLIES=0`` answers
nobody, and an operator told "armed" about it would be told something false about
whether partners are being written to.

That state is not hypothetical. It is what the development `.env` was in on
2026-09-22, which is how the gap was found: `--health` said sending was not armed
and said nothing at all about answers, so there was no way to tell from the
outside whether the third path was live.

`app/pipeline/orchestrator.py` is the authority for the conjunction. If the call
site ever stops reading both flags, `test_the_call_site_still_reads_both` fails
before any of the reporting tests do -- the reporting is only correct for as long
as the thing it reports stays true.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

from app.config.settings import Settings
from app.observability import health
from tests.unit.test_api import ROOT, env_mapping

ARMING = [
    pytest.param("1", "1", True, id="both-on"),
    pytest.param("1", "0", False, id="replies-on-answers-off"),
    pytest.param("0", "1", False, id="answers-on-replies-off"),
    pytest.param("0", "0", False, id="both-off"),
]


def _answers_check(settings: Settings) -> health.Check:
    found = [c for c in health.run(settings) if c.name == "documentation answers"]
    assert len(found) == 1, "the check must be reported exactly once"
    return found[0]


@pytest.mark.parametrize(("replies", "answers", "armed"), ARMING)
def test_health_reports_the_conjunction(tmp_path, replies, answers, armed):
    settings = Settings.from_mapping(
        env_mapping(tmp_path, SEND_REPLIES=replies, SEND_DOC_ANSWERS=answers)
    )
    detail = _answers_check(settings).detail
    assert detail.startswith("ARMED") is armed, detail


def test_the_outer_switch_is_named_when_it_is_what_holds_it_shut(tmp_path):
    """Not armed has two causes and they need different actions."""
    settings = Settings.from_mapping(
        env_mapping(tmp_path, SEND_REPLIES="0", SEND_DOC_ANSWERS="1")
    )
    assert "SEND_REPLIES=0" in _answers_check(settings).detail

    settings = Settings.from_mapping(
        env_mapping(tmp_path, SEND_REPLIES="1", SEND_DOC_ANSWERS="0")
    )
    assert "SEND_DOC_ANSWERS=0" in _answers_check(settings).detail


@pytest.mark.parametrize(("replies", "answers", "armed"), ARMING)
def test_the_api_reports_the_same_conjunction(tmp_path, replies, answers, armed):
    """A dashboard and a command line must not disagree about whether this box
    answers questions."""
    from fastapi.testclient import TestClient

    from app.api.factory import create_app

    settings = Settings.from_mapping(
        env_mapping(tmp_path, SEND_REPLIES=replies, SEND_DOC_ANSWERS=answers)
    )
    client = TestClient(create_app(settings, cwd=ROOT))
    assert client.get("/health").json()["doc_answers_armed"] is armed
    assert client.get("/api/v1/config").json()["doc_answers_armed"] is armed


#: The two secondary send paths and the flag each needs beside SEND_REPLIES.
#: The ask path was covered only behaviourally, though its conjunction appears
#: twice in the orchestrator exactly as this one does -- which is the shape that
#: let a text-presence test pass on weakened code here.
GUARDED = [
    pytest.param("_answer_documented_question", "send_doc_answers", id="answers"),
    pytest.param("_ask_for_information", "send_information_requests", id="asks"),
]


def _function(name: str) -> ast.FunctionDef:
    source = (Path("app") / "pipeline" / "orchestrator.py").read_text(encoding="utf-8")
    found = next(
        (
            node
            for node in ast.walk(ast.parse(source))
            if isinstance(node, ast.FunctionDef) and node.name == name
        ),
        None,
    )
    assert found is not None, f"{name} no longer exists"
    return found


@pytest.mark.parametrize(("function", "own_flag"), GUARDED)
def test_both_switches_still_guard_the_send(function, own_flag):
    """The conjunction reported above is only correct while the orchestrator
    actually requires both **to reach the send**.

    Asserted as a *guard*, not as a presence: the first cut of this test merely
    looked for `send_replies and send_doc_answers` anywhere in the module, and
    the orchestrator contains it twice -- once as the gate and once as an
    `armed=` audit field. Weakening the gate to a single flag left the audit
    line satisfying the test, so it passed on code that had lost the property it
    exists to protect. It now requires an `if` carrying both flags, lexically
    before the `send_reply` call, inside the function itself.
    """
    body = _function(function)
    sends = [
        node.lineno
        for node in ast.walk(body)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "send_reply"
    ]
    assert len(sends) == 1, f"expected exactly one send_reply here, found {len(sends)}"

    guards = [
        node.lineno
        for node in ast.walk(body)
        if isinstance(node, ast.If)
        and {
            ast.unparse(name).removeprefix("self.")
            for name in ast.walk(node.test)
            if isinstance(name, ast.Attribute)
        }
        >= {"send_replies", own_flag}
        and node.lineno < sends[0]
    ]
    assert guards, (
        f"no `if` testing BOTH send_replies and {own_flag} stands before the "
        f"send_reply call in {function} — the path is no longer gated on both "
        "switches, and `--health` and /health now report a conjunction the code "
        "does not enforce"
    )


@pytest.mark.parametrize(("function", "own_flag"), GUARDED)
def test_the_last_check_before_the_send_knows_what_may_never_be_said(function, own_flag):
    """Every `validate_outbound` on a secondary path passes a real `never_disclose`.

    The documentation-answer path called it with none at all, and the ask path
    passed an empty tuple whenever it had no diagnosis context -- so the two
    paths' last check was weaker than the diagnosis path's. An empty literal
    is refused here as well as an absent keyword.
    """
    calls = [
        node
        for node in ast.walk(_function(function))
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "validate_outbound"
    ]
    assert calls, f"{function} no longer validates its outbound text"
    for call in calls:
        passed = {kw.arg: kw.value for kw in call.keywords}
        assert "never_disclose" in passed, f"{function}: validate_outbound without never_disclose"
        assert "()" not in ast.unparse(passed["never_disclose"]), (
            f"{function}: never_disclose can still be an empty tuple"
        )


# -- the sibling path -------------------------------------------------------
# `SEND_INFORMATION_REQUESTS` had exactly the same gap and is fixed with it:
# reported nowhere, so an operator could not tell from outside whether the ask
# path was live either. Parametrised over both so a third secondary path cannot
# be added later and reported for only one of them.

SECONDARY = [
    pytest.param("SEND_INFORMATION_REQUESTS", "information requests", id="asks"),
    pytest.param("SEND_DOC_ANSWERS", "documentation answers", id="answers"),
    # The staff-notice path (2026-10-01): to our own people, not a partner, and
    # held to the same conjunction so an unarmed box tells nobody anything.
    pytest.param("SEND_ESCALATIONS", "staff notices", id="notices"),
]


@pytest.mark.parametrize(("replies", "own", "armed"), ARMING)
def test_the_api_reports_the_staff_notice_conjunction(tmp_path, replies, own, armed):
    from fastapi.testclient import TestClient

    from app.api.factory import create_app

    settings = Settings.from_mapping(
        env_mapping(tmp_path, SEND_REPLIES=replies, SEND_ESCALATIONS=own)
    )
    client = TestClient(create_app(settings, cwd=ROOT))
    assert client.get("/health").json()["escalations_armed"] is armed
    assert client.get("/api/v1/config").json()["escalations_armed"] is armed


@pytest.mark.parametrize(("variable", "check_name"), SECONDARY)
@pytest.mark.parametrize(("replies", "own", "armed"), ARMING)
def test_every_secondary_path_reports_its_conjunction(
    tmp_path, variable, check_name, replies, own, armed
):
    settings = Settings.from_mapping(
        env_mapping(tmp_path, **{"SEND_REPLIES": replies, variable: own})
    )
    found = [c for c in health.run(settings) if c.name == check_name]
    assert len(found) == 1, f"{check_name} must be reported exactly once"
    assert found[0].detail.startswith("ARMED") is armed, found[0].detail
    if not armed:
        # Two causes, two different actions.
        expected = "SEND_REPLIES=0" if own == "1" else f"{variable}=0"
        assert expected in found[0].detail


def test_health_names_every_send_path():
    """Four paths call `send_reply` (the holding reply since 2026-10-07);
    `--health` answers "can this thing mail somebody?" and for a while answered
    it for only the first."""
    import ast
    from pathlib import Path as _Path

    tree = ast.parse(
        (_Path("app") / "pipeline" / "orchestrator.py").read_text(encoding="utf-8")
    )
    senders = {
        node.name
        for node in ast.walk(tree)
        if isinstance(node, ast.FunctionDef)
        and any(
            isinstance(inner, ast.Call)
            and isinstance(inner.func, ast.Attribute)
            and inner.func.attr == "send_reply"
            for inner in ast.walk(node)
        )
    }
    assert senders == {
        "_send_authorised",
        "_ask_for_information",
        "_answer_documented_question",
        "_send_holding_reply",
    }, (
        f"the set of send paths changed to {sorted(senders)} — `--health` reports one "
        "line per path and now covers the wrong set"
    )
    health_source = (_Path("app") / "observability" / "health.py").read_text(encoding="utf-8")
    assert '"holding replies"' in health_source and "SEND_HOLDING_REPLIES" in health_source
