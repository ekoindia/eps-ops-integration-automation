"""The load-bearing guarantee, inverted: exactly **one** way to send email.

This file replaces ``test_no_send.py``, which asserted the opposite. That test
held up the draft-only architecture -- no send endpoint, no ``smtplib``, no
function named like a send, and a pipeline that terminated at
``create_draft``. The owner reversed the architecture on 2026-09-09, so the
guarantee cannot be absence any more.

What replaces it is **confinement**, and it is a stronger claim than "there is
no send" ever was, because it is checkable against the thing that actually
matters: not *can this code send?* but *can this code send without being
authorised?*

Five properties, each one a build failure if it stops holding:

1. the outbound HTTP call exists in exactly one file, ``app/emailing/gmail.py``;
2. ``provider.send_reply`` is called from exactly one function in the whole
   tree, and it is in the orchestrator;
3. that function is only reached from a caller that has already consulted
   ``should_send`` -- checked on the AST, because a comment claiming "gated" is
   worth nothing;
4. no legacy ``create_draft`` path survives anywhere, in code or interface;
5. the recipient module reads no message content -- it cannot, because it never
   names ``body``, ``attachments`` or ``text``; and the send is addressed
   *from that module*, ``cc`` included, so the reply-all copies cannot be
   assembled anywhere that is allowed to read a message.

The prose exclusion from the old file is kept and is still needed: this
codebase discusses sending constantly in docstrings and comments, and a scanner
that read those would fail on its own explanation. Only executable code and
string literals are scanned.
"""

from __future__ import annotations

import ast
import re
import tokenize
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CODE_DIRS = ("app", "scripts")

#: The one file allowed to contain a send request builder.
SEND_ADAPTER = "app/emailing/gmail.py"

#: The one function allowed to call ``provider.send_reply`` with a diagnosis.
SEND_CALLER = ("app/pipeline/orchestrator.py", "_send_authorised")

#: The second, and only other, function allowed to call ``provider.send_reply``.
#:
#: It exists because the send gate said *no*, which is why it cannot be held to
#: `test_the_only_caller_of_the_send_function_consults_the_gate_first` -- there
#: is no authorisation for it to wait for. It is held to a different set of
#: guarantees instead, one per test below, and they are the reason a second
#: send site is admissible at all:
#:
#: * its body comes from `build_information_request` and never from a `Draft`,
#:   so no finding, correction or quoted value can reach it;
#: * it passes `validate_outbound` before the provider is called;
#: * it takes `claim_information_request` before the provider is called, which
#:   is what bounds it to one ask per thread for the life of the thread;
#: * it addresses the mail from `recipient`, exactly as the first site does.
#:
#: Adding a third entry to this list is a change to the architecture, not to a
#: constant. Read `app/drafting/information.py` first.
ASK_CALLER = ("app/pipeline/orchestrator.py", "_ask_for_information")

#: The third, and only other, function allowed to call ``provider.send_reply``.
#:
#: Added when documentation answering landed, and widened here deliberately
#: rather than by relaxing the assertion: this list is the whole point of the
#: file, and a test that counted "two or more" would have stopped being a
#: boundary at all.
#:
#: Its claim to the same exemption as `ASK_CALLER` is **narrower**, because it
#: asserts things where the ask asserts nothing. What earns it:
#:
#: * every sentence is a projection of the hash-pinned documentation bundle,
#:   assembled by template in `app.drafting.answer` -- and
#:   `test_documentation_answer.test_no_model_is_reachable_from_this_module`
#:   asserts on the AST that no model is on that path;
#: * it is reached **only** where `diagnosable_evidence` found nothing, so it
#:   can never answer over a request the diagnosis path could have judged;
#: * it declines itself: `Resolution.answerable` is false unless something
#:   resolved against the bundle, so silence is the default;
#: * it has its own gate (`SEND_DOC_ANSWERS`), read together with
#:   `send_replies` and never instead of it, and its own idempotency claim.
ANSWER_CALLER = ("app/pipeline/orchestrator.py", "_answer_documented_question")

#: The fourth function allowed to call ``provider.send_reply`` (2026-10-07,
#: owner request): the "we have your email and will get back to you" reply to a
#: partner nobody answered for a day. Allowed because its body is a constant
#: (`app/drafting/holding.py`) -- nothing from the thread, a diagnosis or a
#: model reaches it -- and because it re-checks its own arming, claims the
#: thread before the call (one per thread, ever) and is addressed only from the
#: recipient decision. Each of those is asserted below.
HOLDING_CALLER = ("app/pipeline/orchestrator.py", "_send_holding_reply")

#: The one function allowed to call ``provider.send_internal`` (2026-10-01).
#:
#: Not a fourth ``send_reply`` site: a different provider method, because it is
#: a different act. It never writes to a partner -- it tells our own staff that
#: a partner got *no* reply, which until it existed was silent. What makes a
#: second outbound method admissible at all, one test each below:
#:
#: * it is called from exactly this function;
#: * this function re-checks `send_replies and send_escalations` itself,
#:   before the call, so an unarmed run cannot reach it whoever calls it;
#: * its addresses come from `escalation_recipients` -- configuration, never a
#:   thread -- and the provider refuses anything outside that list or outside
#:   `@eko.co.in` (`check_internal_recipients`);
#: * it never names a partner's conversation. Since 2026-10-06 (owner) it may
#:   reply into a *staff notice chain* -- ``chain_thread_id`` -- and that value
#:   comes only from `escalation_chain`, which is written only from Gmail's
#:   receipt for our own notice; the provider then refuses any chain holding a
#:   message that is not a ``[reply3]`` notice from our own domain.
NOTICE_CALLER = ("app/pipeline/orchestrator.py", "_send_staff_notice")

#: Transports that would be a second way out of the process. ``smtplib`` was
#: forbidden under draft-only and stays forbidden: the outbound path is the
#: audited Gmail adapter or nothing, and an SMTP client would bypass the
#: threading, the scope and the receipt that adapter is built around.
FORBIDDEN_TRANSPORTS = (
    re.compile(r"\bsmtplib\b"),
    re.compile(r"\bSMTP\b"),
    re.compile(r"\.send_message\s*\("),
    re.compile(r"\bsendmail\b"),
)

#: Gmail endpoints nothing may reach. ``drafts`` in every form, because there
#: are no drafts any more and a surviving draft path is a second outbound route
#: whose status cannot be read back (``drafts.get`` resolves a *trashed*
#: draft). ``messages/batchModify`` and ``trash`` because they mutate the
#: mailbox this pipeline reads its work from.
FORBIDDEN_ENDPOINTS = (
    re.compile(r"/drafts"),
    re.compile(r"\bdrafts\.(?:create|send|get|list)\b"),
    re.compile(r"messages/batch"),
    re.compile(r"messages/[^\s\"']*trash"),
)

#: Scopes granting more than reading mail and sending a reply.
OVERBROAD_SCOPES = ("gmail.modify", "mail.google.com", "gmail.compose")


def _source_files() -> list[Path]:
    files: list[Path] = []
    for directory in CODE_DIRS:
        files.extend(sorted((ROOT / directory).rglob("*.py")))
    return files


def test_there_are_source_files_to_check():
    assert len(_source_files()) > 30


def _prose_lines(path: Path, tree: ast.AST) -> set[int]:
    """Line numbers occupied by docstrings and comments.

    Discussing the send path in prose has to stay allowed -- this file does it
    at length, and so do the adapter, the gate and the orchestrator. Only
    executable code and string literals are scanned, so a real endpoint URL is
    still caught.
    """
    lines: set[int] = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.Module | ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef):
            continue
        body = getattr(node, "body", [])
        if (
            body
            and isinstance(body[0], ast.Expr)
            and isinstance(body[0].value, ast.Constant)
            and isinstance(body[0].value.value, str)
        ):
            doc = body[0]
            lines.update(range(doc.lineno, (doc.end_lineno or doc.lineno) + 1))

    with path.open("rb") as handle:
        for token in tokenize.tokenize(handle.readline):
            if token.type == tokenize.COMMENT:
                lines.add(token.start[0])
    return lines


def _offenders(patterns, *, allow: str = "") -> list[str]:
    found: list[str] = []
    for path in _source_files():
        relative = str(path.relative_to(ROOT))
        if allow and relative == allow:
            continue
        text = path.read_text(encoding="utf-8")
        skip = _prose_lines(path, ast.parse(text))
        for number, line in enumerate(text.splitlines(), start=1):
            if number in skip:
                continue
            for pattern in patterns:
                if pattern.search(line):
                    found.append(f"{relative}:{number}: {line.strip()}")
    return found


# -- 1. one adapter ---------------------------------------------------------
def test_the_send_request_exists_in_exactly_one_file():
    """`messages/send` may appear in the Gmail adapter and nowhere else."""
    pattern = (re.compile(r"messages/send"),)
    assert _offenders(pattern, allow=SEND_ADAPTER) == []
    adapter = (ROOT / SEND_ADAPTER).read_text(encoding="utf-8")
    assert "messages/send" in adapter, (
        f"{SEND_ADAPTER} no longer contains the send request; this test is aimed at the "
        "wrong file"
    )


def test_no_second_mail_transport_exists():
    assert _offenders(FORBIDDEN_TRANSPORTS) == []


def test_no_draft_or_mailbox_mutating_endpoint_is_reachable():
    assert _offenders(FORBIDDEN_ENDPOINTS) == []


def test_no_overbroad_gmail_scope_is_requested():
    for path in _source_files():
        text = path.read_text(encoding="utf-8")
        skip = _prose_lines(path, ast.parse(text))
        for number, line in enumerate(text.splitlines(), start=1):
            if number in skip:
                continue
            for scope in OVERBROAD_SCOPES:
                assert f"auth/{scope}" not in line, (
                    f"{path.relative_to(ROOT)}:{number} requests {scope}"
                )


# -- 2. one caller ----------------------------------------------------------
def _send_reply_call_sites() -> list[tuple[str, str]]:
    """Every ``<something>.send_reply(...)`` call, as (file, enclosing function).

    Found on the AST rather than by grep, so the *provider* attribute name is
    not what is being trusted: any object whose ``send_reply`` is called is a
    call site as far as this is concerned.
    """
    sites: list[tuple[str, str]] = []
    for path in _source_files():
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
                continue
            for inner in ast.walk(node):
                if (
                    isinstance(inner, ast.Call)
                    and isinstance(inner.func, ast.Attribute)
                    and inner.func.attr == "send_reply"
                ):
                    sites.append((str(path.relative_to(ROOT)), node.name))
    return sites


def test_send_reply_is_called_from_exactly_four_functions():
    """The diagnosis send, the information request, the documentation answer,
    and the holding reply (2026-10-07).

    Named individually rather than counted: a new caller must be added to this
    list by somebody who has read why the other four are allowed.
    """
    assert sorted(_send_reply_call_sites()) == sorted(
        [SEND_CALLER, ASK_CALLER, ANSWER_CALLER, HOLDING_CALLER]
    )


def test_the_send_is_addressed_only_from_the_recipient_decision():
    """`to` and `cc` at the one call site both come from `recipient`.

    Property 5 proves the recipient *module* cannot read content. This proves
    the send actually uses it -- for the copies as well as the address, which
    is the half the reply-all change added. A `cc` assembled at the call site
    from anything else (the thread, the draft, a header read off a body) would
    route around the module entirely and mail a partner's diagnosis to whoever
    the text named, which is the exact harm property 5 exists to prevent.
    """
    tree = ast.parse((ROOT / SEND_CALLER[0]).read_text(encoding="utf-8"))
    checked = 0
    for node in ast.walk(tree):
        if not (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "send_reply"
        ):
            continue
        supplied = {kw.arg: kw.value for kw in node.keywords}
        for name in ("to", "cc"):
            value = supplied.get(name)
            assert isinstance(value, ast.Attribute) and isinstance(value.value, ast.Name), (
                f"{name}= is not a plain attribute of the recipient decision"
            )
            assert value.value.id == "recipient", (
                f"{name}= is read from {ast.unparse(value)}, not from the recipient decision"
            )
        checked += 1
    assert checked == 4, (
        "expected the diagnosis send, the information request, the "
        "documentation answer and the holding reply"
    )


def test_the_orchestrator_asks_the_provider_for_nothing_beyond_the_contract():
    source = (ROOT / "app" / "pipeline" / "orchestrator.py").read_text(encoding="utf-8")
    calls = set(re.findall(r"self\.provider\.(\w+)", source))
    assert calls <= {
        "list_thread_ids", "get_thread", "get_messages", "get_attachment",
        "send_reply", "send_internal", "name",
    }
    assert "send_reply" in calls


# -- 3. no path to a send that bypasses the gate ----------------------------
def _function(path: str, name: str) -> ast.FunctionDef:
    tree = ast.parse((ROOT / path).read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef) and node.name == name:
            return node
    raise AssertionError(f"{name} not found in {path}")


def test_the_only_caller_of_the_send_function_consults_the_gate_first():
    """`_deliver` must call `should_send` before it calls `_send_authorised`.

    Asserted on statement order in the AST. A regression here is the whole
    hazard this change introduces: a refactor that moved the send earlier, or
    added a second early-return path to it, would deliver a reply nothing
    authorised -- and no test comparing outcomes would necessarily notice,
    because the reply would look right on the happy path.
    """
    deliver = _function("app/pipeline/orchestrator.py", "_deliver")
    gate_line = send_line = None
    for node in ast.walk(deliver):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "should_send"
        ):
            gate_line = node.lineno
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "_send_authorised"
        ):
            send_line = node.lineno
    assert gate_line is not None, "_deliver no longer consults should_send"
    assert send_line is not None, "_deliver no longer reaches _send_authorised"
    assert gate_line < send_line, "the send is reached before the gate authorises it"


def test_the_information_request_body_never_comes_from_a_draft():
    """The ask is rendered by `information`, and by nothing else.

    This is the whole safety argument for the second send site, asserted rather
    than trusted. `_ask_for_information` must build its text by calling
    `build_information_request`, and the positional arguments it hands the
    provider must be that request's own `subject` and `body` -- not a `Draft`'s,
    which carries the diagnosis the send gate just refused to deliver.
    """
    ask = _function(*ASK_CALLER)
    builders = {
        node.func.id
        for node in ast.walk(ask)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
    }
    assert "build_information_request" in builders, (
        "the ask no longer renders its own body"
    )
    assert "build_draft" not in builders and "build_multi_draft" not in builders, (
        "the ask reaches a diagnosis drafter"
    )

    for node in ast.walk(ask):
        if not (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "send_reply"
        ):
            continue
        sources = {
            ast.unparse(arg) for arg in node.args if isinstance(arg, ast.Attribute)
        }
        assert sources == {"request.subject", "request.body"}, (
            f"the ask sends {sources or 'something positional'}, not the built request"
        )


def test_the_information_request_is_validated_and_claimed_before_it_is_sent():
    """Both checks precede the provider call, on statement order.

    The claim is the one-ask-per-thread guarantee and the validation is the
    outbound sweep. Either of them running *after* the send would be a mail
    already delivered, so the ordering is the property, not the presence.
    """
    ask = _function(*ASK_CALLER)
    lines: dict[str, int] = {}
    send_line = None
    for node in ast.walk(ask):
        if not isinstance(node, ast.Call):
            continue
        if isinstance(node.func, ast.Name) and node.func.id == "validate_outbound":
            lines["validate_outbound"] = node.lineno
        if isinstance(node.func, ast.Attribute):
            if node.func.attr == "claim_information_request":
                lines["claim_information_request"] = node.lineno
            if node.func.attr == "send_reply":
                send_line = node.lineno
    assert send_line is not None, "the ask no longer sends anything"
    for name in ("validate_outbound", "claim_information_request"):
        assert name in lines, f"the ask no longer calls {name}"
        assert lines[name] < send_line, f"{name} runs after the mail has gone"


def test_the_send_function_is_called_from_exactly_one_place():
    """One caller, so the ordering test above covers every route to the send."""
    callers: list[str] = []
    for path in _source_files():
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
                continue
            for inner in ast.walk(node):
                if (
                    isinstance(inner, ast.Call)
                    and isinstance(inner.func, ast.Attribute)
                    and inner.func.attr == "_send_authorised"
                ):
                    callers.append(f"{path.relative_to(ROOT)}::{node.name}")
    assert callers == ["app/pipeline/orchestrator.py::_deliver"]


def test_the_gate_cannot_reach_a_model_or_a_provider():
    """The LLM decides nothing about sending, structurally.

    `sendgate` is a pure function of already-computed facts. It must not be
    able to consult a model, a mailbox, a database or a clock -- an
    authorisation that could ask a question is one whose answer is not
    reproducible from the record.
    """
    tree = ast.parse((ROOT / "app" / "pipeline" / "sendgate.py").read_text(encoding="utf-8"))
    imported: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.append(node.module)
    for forbidden in (
        "app.llm", "app.ocr", "app.emailing.gmail", "app.storage",
        "sqlite3", "urllib", "datetime", "time", "random", "subprocess",
    ):
        assert not any(name.startswith(forbidden) for name in imported), (
            f"sendgate imports {forbidden}; the decision must stay deterministic"
        )


# -- 4. no legacy draft path ------------------------------------------------
def test_no_create_draft_survives_anywhere():
    """Not deprecated -- gone.

    Leaving it would leave two outbound paths, one of them unguarded, which is
    the thing the single-path rule exists to prevent.
    """
    assert _offenders((re.compile(r"\bcreate_draft\b"),)) == []


def test_the_provider_contract_declares_two_outbound_methods():
    """`send_reply` to a partner, `send_internal` to our own staff. Nothing else.

    It was one until 2026-10-01; `NOTICE_CALLER` says why the second exists.
    A third is an architecture change, not a constant to bump.
    """
    from app.emailing.base import EmailProvider

    outbound = {
        name
        for name in dir(EmailProvider)
        if any(word in name for word in ("send", "reply", "forward", "draft", "internal"))
        and not name.startswith("__")
    }
    assert outbound == {"send_reply", "send_internal"}


def _send_internal_call_sites() -> list[tuple[str, str]]:
    sites: list[tuple[str, str]] = []
    for path in _source_files():
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
                continue
            for inner in ast.walk(node):
                if (
                    isinstance(inner, ast.Call)
                    and isinstance(inner.func, ast.Attribute)
                    and inner.func.attr == "send_internal"
                ):
                    sites.append((str(path.relative_to(ROOT)), node.name))
    return sites


def test_send_internal_is_called_from_exactly_one_function():
    assert _send_internal_call_sites() == [NOTICE_CALLER]


def test_the_staff_notice_rechecks_its_arming_before_the_call():
    """An `if` naming both switches stands before the provider call.

    On the AST, as a guard that raises or returns, for the reason
    `test_doc_answer_arming` gives: the expression merely appearing somewhere
    in the function would survive a refactor that moved the send above it.
    """
    function = _function(*NOTICE_CALLER)
    send_line = next(
        node.lineno
        for node in ast.walk(function)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "send_internal"
    )
    guards = [
        node
        for node in ast.walk(function)
        if isinstance(node, ast.If)
        and "send_replies" in ast.unparse(node.test)
        and "send_escalations" in ast.unparse(node.test)
        and any(isinstance(stmt, ast.Raise | ast.Return) for stmt in node.body)
    ]
    assert guards, "_send_staff_notice no longer checks send_replies and send_escalations"
    assert min(g.lineno for g in guards) < send_line


def test_the_staff_notice_is_addressed_only_from_configuration():
    function = _function(*NOTICE_CALLER)
    for node in ast.walk(function):
        if not (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "send_internal"
        ):
            continue
        supplied = {kw.arg: ast.unparse(kw.value) for kw in node.keywords}
        for name in ("to", "cc"):
            assert supplied.get(name, "").startswith("self.escalation_recipients"), (
                f"{name}= is {supplied.get(name)!r}, not the configured staff list"
            )


def test_send_internal_can_name_only_a_notice_chain():
    """Its one thread argument is the staff chain, and nothing else.

    Until 2026-10-06 it took no thread at all. The owner asked for every notice
    about one partner thread to go into one email chain, so it gained
    ``chain_thread_id`` -- and no other way to name a conversation.
    """
    import inspect

    from app.emailing.base import EmailProvider

    parameters = set(inspect.signature(EmailProvider.send_internal).parameters)
    assert parameters == {"self", "subject", "body", "to", "cc", "chain_thread_id"}


def test_the_notice_chain_comes_only_from_the_chain_store():
    """In `_notify`, the chain id is read from `escalation_chain` and recorded
    only from the provider's receipt -- never from the partner's thread."""
    function = _function("app/pipeline/orchestrator.py", "_notify")
    source = ast.unparse(function)
    assert "self.state.escalation_chain(notice.thread_id)" in source
    assert "chain['notice_thread_id']" in source
    for node in ast.walk(function):
        if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)):
            continue
        if node.func.attr == "_send_staff_notice":
            supplied = {kw.arg: ast.unparse(kw.value) for kw in node.keywords}
            assert supplied.get("chain_thread_id", "chain_id") == "chain_id"
        if node.func.attr == "remember_escalation_chain":
            assert ast.unparse(node.args[1]) == "receipt.thread_id"
    staff = _function(*NOTICE_CALLER)
    passed = {
        kw.arg: ast.unparse(kw.value)
        for node in ast.walk(staff)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "send_internal"
        for kw in node.keywords
    }
    assert passed["chain_thread_id"] == "chain_thread_id"


# -- 5. the recipient never comes from content ------------------------------
def test_the_recipient_module_cannot_read_message_content():
    """It never names `body`, `attachments` or `text`, so it cannot read them.

    This is the property that stops a partner -- or anyone who can get a mail
    onto the thread -- choosing where our answer goes by writing an address
    into the text. Asserted on every attribute and name in the module, not
    only on the obvious accesses.
    """
    path = ROOT / "app" / "pipeline" / "recipient.py"
    text = path.read_text(encoding="utf-8")
    tree = ast.parse(text)
    forbidden = {"body", "attachments", "text", "inbound_text", "raw_body", "excerpt"}
    seen: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and node.attr in forbidden:
            seen.append(f"line {node.lineno}: .{node.attr}")
        if isinstance(node, ast.Name) and node.id in forbidden:
            seen.append(f"line {node.lineno}: {node.id}")
    assert seen == [], "the recipient module reads message content: " + "; ".join(seen)


def test_the_recipient_module_reads_no_reply_to_header():
    """`Reply-To` looks like the header to honour and is not.

    It is attacker-controlled in exactly the way the body is, so honouring it
    lets a mail redirect our reply away from its own sender.
    """
    text = (ROOT / "app" / "pipeline" / "recipient.py").read_text(encoding="utf-8")
    tree = ast.parse(text)
    skip = _prose_lines(ROOT / "app" / "pipeline" / "recipient.py", tree)
    for number, line in enumerate(text.splitlines(), start=1):
        if number in skip:
            continue
        assert "reply-to" not in line.lower() or "OUR_DOMAINS" in line


# -- the holding reply (2026-10-07) ------------------------------------------
def test_the_holding_reply_sends_only_the_constant_template():
    """Its subject and body are the built reply's own, and the builder is the
    constant in `holding.py` -- never a draft, a diagnosis or a model."""
    send = _function(*HOLDING_CALLER)
    for node in ast.walk(send):
        if not (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "send_reply"
        ):
            continue
        sources = {ast.unparse(arg) for arg in node.args if isinstance(arg, ast.Attribute)}
        assert sources == {"reply.subject", "reply.body"}, sources
    decide = _function("app/pipeline/orchestrator.py", "_holding_reply_for")
    called = {
        node.func.id
        for node in ast.walk(decide)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
    }
    assert "build_holding_reply" in called and "validate_outbound" in called
    assert not called & {"build_draft", "build_multi_draft", "compose", "build_answer"}
    holding = (ROOT / "app" / "drafting" / "holding.py").read_text(encoding="utf-8")
    tree = ast.parse(holding)
    imported = {
        node.module
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom) and node.module
    }
    assert imported <= {"__future__", "dataclasses", "app.drafting.templates"}, imported


def test_the_holding_reply_rechecks_arming_and_claims_before_the_call():
    """Statement order: the arming check and the claim both precede the send."""
    send = _function(*HOLDING_CALLER)
    claim_line = send_line = None
    for node in ast.walk(send):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            if node.func.attr == "claim_holding_reply":
                claim_line = node.lineno
            if node.func.attr == "send_reply":
                send_line = node.lineno
    assert claim_line is not None and send_line is not None
    assert claim_line < send_line, "the holding reply is sent before it is claimed"
    guard = next(
        node
        for node in send.body
        if isinstance(node, ast.If) and "send_holding_replies" in ast.unparse(node.test)
    )
    assert "send_replies" in ast.unparse(guard.test)
    assert guard.lineno < send_line
