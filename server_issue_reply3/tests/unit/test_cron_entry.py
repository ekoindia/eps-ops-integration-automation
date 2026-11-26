"""The cron entry point: exit codes and the wrapper's contract.

Cron judges a run by its exit code, so these are the operator-facing behaviour.

**No test here may reach the real mailbox, the partner database, or 3scale.** An
earlier version invoked ``run_pipeline.py --limit 1`` against the project's own
``.env`` to exercise the "no Gmail token" path. That was correct only while no
token existed -- the day one was authorised, the same test ran the live pipeline
and created a real draft in the support inbox. Every test now builds its own
throwaway ``.env``, so the outcome depends on the fixture rather than on what
happens to be configured on the machine.

**The fixture starts from the real ``.env`` and must blank every outward key it
grows.** That inheritance is deliberate -- it is what keeps the sandbox "real
enough to load" -- and it is also the trap: adding a key to ``.env`` silently
adds it here. ``samples/`` contains a production ticket, so the day
``SSH_BASTION_HOST`` was filled in, this suite began trying to open an SSH
tunnel to a production database. :data:`_NEUTRALISED` is the list, and it must
grow whenever ``.env`` does.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
PYTHON = ROOT / ".venv" / "bin" / "python"


#: Keys whose *presence* makes the pipeline reach outside this machine. Blanked
#: rather than redirected: there is no harmless value for an SSH host, and a
#: wrong one would spend the suite's time on a connection timeout instead.
_NEUTRALISED = (
    "SSH_BASTION_HOST",
    "SSH_BASTION_PASSWORD",
    "SSH_INTERNAL_HOST",
    "SSH_INTERNAL_PASSWORD",
    "MYSQL_HOST",
    "MYSQL_USER",
    "MYSQL_PASSWORD",
    "MYSQL_DATABASE",
    "DEVELOPER_KEY_TOOL",
    "PROVISIONING_DB_PATH",
)


@pytest.fixture
def sandbox_env(tmp_path) -> Path:
    """A .env that is real enough to load, and cannot touch anything outside tmp."""
    source = (ROOT / ".env").read_text(encoding="utf-8")
    redirected = {
        "GMAIL_TOKEN_PATH": str(tmp_path / "no-such-token.json"),
        "DB_PATH": str(tmp_path / "state.sqlite3"),
        "OCR_CACHE_DIR": str(tmp_path / "ocr"),
        "DEVELOPER_KEY_CACHE": str(tmp_path / "edges.json"),
    }
    for key, value in redirected.items():
        source = re.sub(rf"^{key}=.*$", f"{key}={value}", source, flags=re.MULTILINE)
    for key in _NEUTRALISED:
        source = re.sub(rf"^{key}=.*$", f"{key}=", source, flags=re.MULTILINE)

    path = tmp_path / ".env"
    path.write_text(source, encoding="utf-8")
    assert not Path(redirected["GMAIL_TOKEN_PATH"]).exists()
    return path


def test_the_sandbox_reaches_nothing_outside_this_machine():
    """The guard on the fixture itself.

    ``samples/`` holds a production ticket, so a sandbox that inherited a filled
    ``SSH_BASTION_HOST`` would open a tunnel to a production database from the
    test suite -- silently, and only on a machine where that key happened to be
    set. Asserted on the loaded settings rather than on the text, because the
    question is what the pipeline would *do*.
    """
    import sys

    sys.path.insert(0, str(ROOT))
    from app.config.settings import Settings

    env = Settings.load(str(_written_sandbox()))
    assert not env.partner_db.configured
    assert env.developer_key_tool is None
    assert env.provisioning_db_path is None


def _written_sandbox() -> Path:
    """The fixture's output, without pytest's tmp_path -- so the guard above can
    run as a plain function and cannot be skipped by a fixture change."""
    import tempfile

    directory = Path(tempfile.mkdtemp())
    source = (ROOT / ".env").read_text(encoding="utf-8")
    for key in _NEUTRALISED:
        source = re.sub(rf"^{key}=.*$", f"{key}=", source, flags=re.MULTILINE)
    path = directory / ".env"
    path.write_text(source, encoding="utf-8")
    return path


def run(env_file: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [str(PYTHON), "scripts/run_pipeline.py", "--env", str(env_file), *args],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )


def test_a_saved_inbox_run_succeeds_and_sends_nothing(sandbox_env):
    """The sandbox `.env` has no `SEND_REPLIES=1` and no `--send` is passed.

    So the run does every other thing -- reads the saved threads, diagnoses,
    builds the replies, runs every gate -- and delivers nothing. The stdout
    line is the operator-facing proof of that, and it names how many replies
    *would* have gone, which is what makes a dry run worth reading.
    """
    result = run(sandbox_env, "--inbox", "samples", "--no-llm", "--no-state")
    assert result.returncode == 0, result.stderr
    assert "Nothing was sent: sending is not armed." in result.stdout
    assert "would have gone" in result.stdout


def test_a_saved_inbox_run_writes_no_reply_even_when_armed(sandbox_env, tmp_path):
    """`--send` against `--inbox` delivers to a directory, never to a mailbox.

    `--inbox` forces the filesystem provider whatever `.env` says, which is the
    precedence that keeps "arm the switch to try it out" from mailing a real
    partner about a ticket read off disk.
    """
    result = run(
        sandbox_env, "--inbox", "samples", "--no-llm", "--send",
        "--run-log", str(tmp_path / "runs.log"),
    )
    assert result.returncode == 0, result.stderr
    assert "sent to partners" in result.stdout
    # Delivered to the directory beside the sandbox state database -- never to
    # `data/sent` in the repository, and never to Gmail. The sandbox token does
    # not exist, so a Gmail path would have exited 2 instead.
    written = list((sandbox_env.parent / "sent").glob("*.sent.txt"))
    assert written, "an armed --inbox run must write its replies somewhere"
    for path in written:
        assert path.read_text(encoding="utf-8").startswith("To: ")


def test_a_missing_gmail_token_exits_two_with_a_clear_message(sandbox_env):
    """Not a crash: a known condition with a known fix."""
    result = run(sandbox_env, "--limit", "1")
    assert result.returncode == 2, result.stdout + result.stderr
    assert "not configured" in result.stderr
    assert "gmail_authorize.py" in result.stderr
    assert "Traceback" not in result.stderr


def test_the_health_check_reports_readiness_without_doing_work(sandbox_env):
    result = run(sandbox_env, "--health")
    assert "staging credentials" in result.stdout
    assert "documentation snapshot" in result.stdout
    assert result.returncode in (0, 1)


def test_no_test_in_this_file_can_reach_the_live_mailbox():
    """A structural guard, not a behavioural one.

    Every invocation must either read a saved inbox or use the sandbox env whose
    token cannot exist. Without this, adding one convenient `run("--limit", "1")`
    against the project .env silently turns the suite into a mailbox client.
    """
    import ast

    tree = ast.parse(Path(__file__).read_text(encoding="utf-8"))
    offenders: list[str] = []
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)):
            continue
        if node.func.id != "run" or not node.args:
            continue
        first = node.args[0]
        if not (isinstance(first, ast.Name) and first.id in {"sandbox_env", "env_file"}):
            offenders.append(f"line {node.lineno}")
    assert offenders == [], f"run() called without the sandbox env at {offenders}"


def test_the_wrapper_delegates_rather_than_reimplementing():
    """Logic in the shell script cannot be tested and drifts per platform."""
    script = (ROOT / "scripts" / "cron_run.sh").read_text()
    assert "run_pipeline.py" in script
    assert "flock" not in script, "locking belongs in Python; flock is not portable"
    assert "date -Is" not in script, "not supported by BSD date on macOS"


def test_the_wrapper_is_executable():
    assert (ROOT / "scripts" / "cron_run.sh").stat().st_mode & 0o111
