"""Guards for the invariants that must hold across the WHOLE tree, not in one module.

These are cheap, blunt, and deliberately so.  A unit test proves a function behaves; these prove
that a particular *capability does not exist anywhere*, which is a different claim and the only
kind that survives someone adding a file next month.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent.parent
SRC = ROOT / "src"
BIN = ROOT / "bin"

#: Attribute names that would mean "send an email".
_SEND_ATTRS = frozenset({"send", "send_message", "sendmail", "send_mail"})

#: Modules that can send mail without an API at all.
_SEND_MODULES = frozenset({"smtplib", "aiosmtplib", "yagmail"})


def _python_files() -> list[Path]:
    files = sorted(SRC.rglob("*.py")) + sorted(BIN.rglob("*.py"))
    assert files, "found no source files to scan — the guard would pass vacuously"
    return files


def _source_lines(path: Path) -> list[tuple[int, str]]:
    """Code lines only.  A comment saying 'never call messages().send' must not trip the guard."""
    lines: list[tuple[int, str]] = []
    for number, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        stripped = raw.strip()
        if stripped.startswith("#"):
            continue
        code = raw.split("#", 1)[0]
        if code.strip():
            lines.append((number, code))
    return lines


# -- INV-1, as reversed on 2026-08-05: sending exists, but only behind a gate -------------------
#
# Every guard below used to assert that send capability did not exist at all. The owner reversed
# that decision, so the claims are inverted rather than deleted: the capability is now confined to
# three files, unreachable without ALLOW_EMAIL_SEND, and still limited to promoting a draft.

#: The only files in src/ and bin/ allowed to mention a sending verb. A send call appearing in
#: pipeline.py, or in a new module next month, fails the build.
_SEND_ALLOWED_PATHS = frozenset(
    {
        "src/eko_provision/gmail/api.py",
        "src/eko_provision/gmail/ports.py",
        "src/eko_provision/gmail/drafts.py",
    }
)


def test_the_port_send_verb_is_confined_to_three_files() -> None:
    """``send_draft`` -- the actual Gmail call -- may only be named in the allow-listed files.

    Separate from the raw-verb guard below because the two claims differ. This one says the *port
    call* is confined; that one says no module invents a second way to send. A ``send_draft``
    appearing in ``pipeline.py`` would bypass ``DraftBuilder``, and with it the gate.
    """
    offences: list[str] = []
    for path in _python_files():
        rel = path.relative_to(ROOT).as_posix()
        if rel in _SEND_ALLOWED_PATHS:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute) and node.attr == "send_draft":
                offences.append(f"{rel}:{node.lineno}")
    assert not offences, "send_draft named outside the allow-list: " + ", ".join(offences)


def test_send_capability_is_confined_to_three_files() -> None:
    """The capability exists now, so the guarantee becomes *where* it may exist.

    Still ``ast`` rather than regex, for the reason the original guard gave: this codebase discusses
    sending constantly in prose, and a regex scan would either fail on its own documentation or be
    watered down until it caught nothing.
    """
    offences: list[str] = []
    for path in _python_files():
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        rel = path.relative_to(ROOT).as_posix()
        if rel in _SEND_ALLOWED_PATHS:
            continue

        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute) and node.attr in _SEND_ATTRS:
                offences.append(f"{rel}:{node.lineno}: attribute .{node.attr}")
            elif isinstance(node, ast.Name) and node.id in _SEND_ATTRS:
                offences.append(f"{rel}:{node.lineno}: name {node.id}")
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name.split(".")[0] in _SEND_MODULES:
                        offences.append(f"{rel}:{node.lineno}: import {alias.name}")
            elif (
                isinstance(node, ast.ImportFrom)
                and (node.module or "").split(".")[0] in _SEND_MODULES
            ):
                offences.append(f"{rel}:{node.lineno}: from {node.module} import …")

    assert not offences, (
        "send capability outside the three-file allow-list:\n" + "\n".join(offences)
    )


def test_no_send_is_reachable_without_the_gate() -> None:
    """Every send call in drafts.py is lexically preceded by ``require_email_send()``.

    Checked on the function's own statement list, not by looking for a nearby comment. "It is
    gated" is a claim about control flow, and a comment asserting it is worth nothing the moment
    somebody adds a second send path.
    """
    path = SRC / "eko_provision" / "gmail" / "drafts.py"
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))

    checked = 0
    for function in ast.walk(tree):
        if not isinstance(function, ast.FunctionDef):
            continue
        gate_line: int | None = None
        for node in ast.walk(function):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "require_email_send"
            ):
                gate_line = node.lineno if gate_line is None else min(gate_line, node.lineno)
        for node in ast.walk(function):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "send_draft"
            ):
                assert gate_line is not None, (
                    f"{function.name} calls send_draft with no require_email_send() in the same "
                    "function body"
                )
                assert gate_line < node.lineno, (
                    f"{function.name} calls send_draft at line {node.lineno} before the gate check "
                    f"at line {gate_line}"
                )
                checked += 1
    assert checked, "found no send_draft call to check — the guard would pass vacuously"


def test_scopes_are_exactly_read_compose_send() -> None:
    """The token may send now. It still may not modify -- that grants far more than sending."""
    from eko_provision.gmail.auth import SCOPES

    assert SCOPES == (
        "https://www.googleapis.com/auth/gmail.readonly",
        "https://www.googleapis.com/auth/gmail.compose",
        "https://www.googleapis.com/auth/gmail.send",
    )
    assert not any("modify" in s for s in SCOPES)


def test_gmail_port_sends_only_by_promoting_a_draft() -> None:
    """The port exposes send_draft and nothing that destroys or rewrites mail."""
    from eko_provision.gmail.ports import GmailPort

    methods = {name for name in dir(GmailPort) if not name.startswith("_")}
    assert "create_draft" in methods
    assert "send_draft" in methods
    forbidden = methods & {"trash", "delete", "modify", "batchDelete", "send_message"}
    assert not forbidden, f"the port exposes destructive verbs: {sorted(forbidden)}"


def test_messages_send_remains_forbidden() -> None:
    """``drafts.send`` only -- the §3 decision, enforced rather than merely documented.

    A mail must exist as a draft before it can be sent, because the draft is the artifact that
    makes the crash window between "built it" and "sent it" recoverable.
    """
    path = SRC / "eko_provision" / "gmail" / "api.py"
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))

    for node in ast.walk(tree):
        # Match the chain shape `.messages().send(`: a `send` attribute whose value is a call to
        # something named `messages`.
        if not (isinstance(node, ast.Attribute) and node.attr == "send"):
            continue
        inner = node.value
        assert not (
            isinstance(inner, ast.Call)
            and isinstance(inner.func, ast.Attribute)
            and inner.func.attr == "messages"
        ), f"{path.name}:{node.lineno}: messages().send() is forbidden -- use drafts().send()"


def test_the_write_verbs_are_drafts_create_and_drafts_send() -> None:
    """Read the Gmail adapter's AST: exactly two mutating calls, both on ``drafts()``."""
    path = SRC / "eko_provision" / "gmail" / "api.py"
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    attrs = {node.attr for node in ast.walk(tree) if isinstance(node, ast.Attribute)}
    assert "drafts" in attrs
    assert "create" in attrs
    assert "send" in attrs
    forbidden = attrs & {"insert", "trash", "delete", "update", "modify", "batchDelete"}
    assert not forbidden, f"unexpected write verbs in the Gmail adapter: {sorted(forbidden)}"


# -- INV-6: nothing hardcoded, everything from .env ---------------------------------------------


def test_only_config_reads_the_environment() -> None:
    """Every other module must receive configuration as an argument, so every other module is
    testable by construction."""
    offenders: list[str] = []
    for path in SRC.rglob("*.py"):
        if path.name == "config.py":
            continue
        for number, code in _source_lines(path):
            if re.search(r"os\.environ|os\.getenv", code):
                offenders.append(f"{path.relative_to(ROOT)}:{number}")
    assert not offenders, "modules other than config.py read the environment: " + ", ".join(
        offenders
    )


def test_no_real_credentials_are_committed() -> None:
    """A live secret in a tracked file is the leak no runtime redaction can undo."""
    tracked = sorted(SRC.rglob("*.py")) + sorted(BIN.rglob("*.py"))
    tracked += [ROOT / ".env.example"]
    patterns = (
        re.compile(r"GOCSPX-[A-Za-z0-9_\-]{10,}"),
        re.compile(r"1//[A-Za-z0-9_\-]{20,}"),
        re.compile(r"\b[0-9a-f]{32}\b"),
    )
    offences: list[str] = []
    for path in tracked:
        if not path.exists():
            continue
        text = path.read_text(encoding="utf-8")
        for pattern in patterns:
            for match in pattern.finditer(text):
                offences.append(f"{path.relative_to(ROOT)}: {match.group(0)[:12]}…")
    assert not offences, "possible committed credential:\n" + "\n".join(offences)


#: Keys whose VALUES are secrets. Hostnames, ports, URLs and paths are excluded on purpose --
#: they legitimately appear throughout the code and docs, and flagging them would make this test
#: noise that gets skipped.
SECRET_ENV_KEYS = (
    "MYSQL_PASSWORD",
    "SSH_BASTION_PASSWORD",
    "SSH_INTERNAL_PASSWORD",
    "THREESCALE_PASSWORD",
    "THREESCALE_USERNAME",
    "GMAIL_CLIENT_SECRET",
    "GMAIL_CLIENT_ID",
    "RACK_PASSWORD",
    # The token signing key. This list said `API_KEY` until 2026-09-22 -- the shared key JWT
    # replaced on 2026-09-21 -- so the live secret was the one value the guard did not know, and
    # none of the shape scans below matches it either (`token_urlsafe(32)` is 43 base64url chars).
    # It is worse than the key it replaced: whoever holds it can FORGE a token for both services,
    # any subject, any expiry.
    "JWT_SECRET",
    # The bearer key for the Developer Key write path into ekodb_icici. Missing for the same
    # reason: added to .env after this list was written, and nothing made the two meet.
    "QUERYGATE_API_KEY",
)


def test_no_real_env_value_appears_in_a_tracked_file() -> None:
    """The strongest form of the INV-3 guard: compare against the developer's ACTUAL .env.

    Every other check in this file reasons about shapes.  This one reads the real secrets and
    asserts none of them appears in anything git would commit -- source, tests, fixtures, or docs.

    It exists because the weaker version missed a real leak: an earlier draft of
    ``test_config.py`` used the live MySQL password as a fixture, because that value's ``#``
    demonstrated a genuine parsing bug.  Runtime redaction cannot help with a credential in git
    history, so this has to be caught before the commit, not after.

    Skips when there is no ``.env`` -- CI has no secrets to leak.

    Also skips outside a git work tree. The whole test is defined by "what git would commit", and
    ``git check-ignore`` answers *non-zero* both for "not ignored" and for "there is no repository
    here". A deployed copy of this project ships without ``.git`` (``deploy_rack.py`` excludes it),
    so on the rack every path -- including ``.env`` itself -- read as committable and the test
    reported the real ``.env`` leaking its own values. That is a false positive with the worst
    possible wording: a fresh production install looked like a credential leak. Without a repo
    there is no answer to give, so decline to guess.
    """
    import subprocess

    env_path = ROOT / ".env"
    if not env_path.exists():
        pytest.skip("no .env on this machine — nothing to compare against")

    inside_repo = subprocess.run(
        ["git", "rev-parse", "--is-inside-work-tree"],
        cwd=ROOT,
        check=False,
        capture_output=True,
        text=True,
    )
    if inside_repo.returncode != 0 or inside_repo.stdout.strip() != "true":
        pytest.skip("not a git work tree — nothing here can be committed")

    secrets: dict[str, str] = {}
    for line in env_path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        value = value.strip().strip("'\"")
        # Short values would match by coincidence and make this test useless.
        if key.strip() in SECRET_ENV_KEYS and len(value) >= 6:
            secrets[key.strip()] = value
    if not secrets:
        pytest.skip(".env carries no populated secret values")

    leaks: list[str] = []
    for path in sorted(ROOT.rglob("*")):
        if not path.is_file():
            continue
        # Skip the wholly-ignored trees BEFORE spawning, not after.
        #
        # This runs one subprocess per file, and `.venv/` holds tens of thousands of them -- so
        # checking them costs that many `git check-ignore` processes to learn what `.gitignore`
        # says statically about all of them. Each directory here is ignored in full; there is
        # nothing inside git could commit.
        #
        # `corpus/` used to head this list and went to the other repo at the split. The rule it
        # leaves behind is the general one: a tree that is ignored wholesale is skipped here, and
        # a new one has to be added by hand -- so keep this in step with `.gitignore`.
        if path.relative_to(ROOT).parts[0] in {".venv", ".git", "node_modules"}:
            continue
        if subprocess.run(
            ["git", "check-ignore", "-q", str(path)], cwd=ROOT, check=False
        ).returncode == 0:
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        for key, value in secrets.items():
            if value in text:
                leaks.append(f"{path.relative_to(ROOT)} contains the value of {key}")

    assert not leaks, "a real credential is in a committable file:\n" + "\n".join(leaks)


def test_env_example_documents_every_key_config_reads() -> None:
    """A key config reads but .env.example does not document is a key nobody knows to set.

    **Two holes in this pattern, both found in the other repo on 2026-08-18 and fixed here before
    they could bite.** The character class was ``[A-Z_]+``, which cannot match a digit -- so a key
    like ``PHASE1_STATE_DB_PATH`` was never collected and its absence was never reported. And the
    coercer alternation omitted ``_float``, so every float-valued key read as one nothing consumed.

    A guard whose pattern cannot express the thing it is guarding does not fail; it passes
    vacuously, which is worse. Same family as ``redact.py``'s ``\b`` lesson: the pattern described
    the tidy case and the real name did not match it. **Keep the alternation in step with the
    helpers in ``config.py``** -- a helper added later and not added here removes its keys from the
    guard silently.
    """
    config_text = (SRC / "eko_provision" / "config.py").read_text(encoding="utf-8")
    example = (ROOT / ".env.example").read_text(encoding="utf-8")
    keys = set(
        re.findall(
            r'_(?:get|require|int|float|bool|path|secret|literal)\(\s*\w+,\s*"([A-Z][A-Z0-9_]*)"',
            config_text,
        )
    )
    assert keys, "found no env keys in config.py — the guard would pass vacuously"
    undocumented = sorted(k for k in keys if k not in example)
    assert not undocumented, f".env.example is missing: {undocumented}"


# -- fixture integrity --------------------------------------------------------------------------


#: The attributes a Page Object actually selects on. Redaction anywhere else in a fixture is
#: expected and harmless: asset URLs carry 32-hex cache-busting digests indistinguishable from a
#: real User Key, and page content can carry a genuinely-secret username. Redaction inside one of
#: THESE, though, means a selector built from the fixture would target text the server never sent.
_SELECTOR_ATTRS = re.compile(r'\b(?:class|id|name|for|type|role|aria-label)="([^"]*)"', re.I)


@pytest.mark.parametrize("fixture_dir", ["threescale_html", "golden"])
def test_fixtures_are_not_corrupted_in_selector_attributes(fixture_dir: str) -> None:
    """Regression guard for the `-p` bug, which rewrote `pf-m-primary` inside a class attribute
    and `csrf-param` inside a name attribute.

    Checks only the attributes selectors are built from, because over-redaction elsewhere is the
    deliberate trade -- mangling an asset URL is a fair price for never committing a User Key.
    """
    directory = ROOT / "tests" / "fixtures" / fixture_dir
    if not directory.exists():
        pytest.skip(f"{fixture_dir} fixtures not captured yet")
    for path in sorted(directory.glob("*.html")):
        for value in _SELECTOR_ATTRS.findall(path.read_text(encoding="utf-8")):
            assert "***REDACTED***" not in value, (
                f"{path.name} has a redaction inside a selector attribute ({value!r}) — "
                "re-capture it"
            )


def test_captured_dom_carries_no_live_user_key() -> None:
    """The application page shows a real User Key. It must never reach a committed fixture."""
    directory = ROOT / "tests" / "fixtures" / "threescale_html"
    if not directory.exists():
        pytest.skip("threescale fixtures not captured yet")
    bare_hex = re.compile(r">\s*([0-9a-f]{32})\s*<")
    for path in sorted(directory.glob("*.html")):
        found = bare_hex.findall(path.read_text(encoding="utf-8"))
        assert not found, (
            f"{path.name} contains what looks like a live 32-hex key in element text: "
            f"{found[0][:8]}… — scrub or delete this fixture"
        )


# -- every account this pipeline creates is named "ORG NAME (CSPCODE)" ---------------------------


def test_the_org_name_field_is_only_ever_written_through_account_org_name() -> None:
    """A whole-tree guard, because "always" is the requirement.

    Every account created from now on must carry the CSP code in brackets -- the convention Eko's
    own ``ekocsp.DisplayName`` uses, and what makes an account findable by code in the duplicate
    search even if its org name is edited later.

    Today there is exactly one write to the field. The point of this test is the day there are two:
    a second path filling it with the plain ``identity.org_name`` would create a wrongly-named
    account on the live tenant, and INV-2 forbids replacing it once it exists. So the guarantee is
    structural rather than a convention someone has to remember.
    """
    path = SRC / "eko_provision" / "threescale" / "pages" / "new_account.py"
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))

    writes: list[str] = []
    for node in ast.walk(tree):
        # Match `self._page.fill(ORG_NAME, <value>)`.
        if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)):
            continue
        if node.func.attr != "fill" or not node.args:
            continue
        target = node.args[0]
        if not (isinstance(target, ast.Name) and target.id == "ORG_NAME"):
            continue
        assert len(node.args) >= 2, f"fill(ORG_NAME) with no value at line {node.lineno}"
        value = ast.unparse(node.args[1])
        writes.append(value)
        assert value.startswith("account_org_name("), (
            f"{path.name}:{node.lineno} writes the Organization/Group Name as {value!r}. It must go "
            "through account_org_name(), or the account is created without its CSP code in brackets"
        )

    assert writes, "found no write to ORG_NAME — the guard would pass vacuously"


def test_no_other_module_fills_the_org_name_field() -> None:
    """The selector must not be reachable from a second place, or the guard above proves nothing."""
    offenders = [
        f"{path.relative_to(ROOT)}"
        for path in _python_files()
        if path.name != "new_account.py" and "ORG_NAME" in path.read_text(encoding="utf-8")
    ]
    assert not offenders, f"ORG_NAME is referenced outside new_account.py: {offenders}"


# -- the standalone whitelist path cannot create an account --------------------------------------
#
# A whitelist request asks for one IP on an account that is already live. Reaching account creation
# from it would burn a real CSP code under INV-2 for a mail that never asked for an account. Both
# tests below are structural for the same reason the send tests are: a comment claiming "this
# cannot create" is worth nothing the moment somebody adds a call.


def test_the_whitelist_port_cannot_say_create() -> None:
    """``WhitelistPort`` declares only what the unattended path is allowed to do.

    The same device INV-9 uses for sending: the dangerous operation is absent from the vocabulary
    rather than guarded inside it. ``ThreescaleProvisioner`` implements both protocols, so nothing
    at runtime stops a caller reaching ``provision()`` -- what stops it is that this path names
    ``WhitelistPort``, and ``WhitelistPort`` cannot spell it.
    """
    path = SRC / "eko_provision" / "threescale" / "ports.py"
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))

    port = next(
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.ClassDef) and node.name == "WhitelistPort"
    )
    methods = {n.name for n in port.body if isinstance(n, ast.FunctionDef)}
    assert methods == {"find_account", "whitelist_on_request"}, methods
    assert not [m for m in methods if "creat" in m or "provision" in m or "accept" in m]


def test_the_whitelist_pipeline_branch_never_names_provision() -> None:
    """``_process_whitelist`` may not call anything that writes a new account.

    ``find_account`` deliberately returns ``None`` where ``provision`` would create; a future edit
    "fixing" that by falling back to ``provision`` is the exact mistake this catches.
    """
    path = SRC / "eko_provision" / "pipeline.py"
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))

    function = next(
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.FunctionDef) and node.name == "_process_whitelist"
    )
    called = {
        node.func.attr
        for node in ast.walk(function)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
    }
    assert not called & {"provision", "accept_application", "create", "send_draft"}, called


def test_no_whitelist_write_is_reachable_without_the_gate() -> None:
    """``require_ip_whitelist()`` lexically precedes the write in ``whitelist_on_request``.

    The gate sits one call above the click rather than immediately before it, because the click
    lives in ``add_referrer_filter``, which is shared with the ungated provisioning path. So the
    ordering is asserted inside the one function that owns the gate instead.
    """
    path = SRC / "eko_provision" / "threescale" / "provision.py"
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))

    function = next(
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.FunctionDef) and node.name == "whitelist_on_request"
    )
    gate = next(
        (
            node.lineno
            for node in ast.walk(function)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "require_ip_whitelist"
        ),
        None,
    )
    assert gate is not None, "whitelist_on_request does not consult require_ip_whitelist()"
    writes = [
        node.lineno
        for node in ast.walk(function)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "add_referrer_filter"
    ]
    assert writes, "whitelist_on_request no longer writes anything -- has it been renamed?"
    assert all(gate < line for line in writes), (
        f"add_referrer_filter is called at {writes} before the gate at line {gate}"
    )
