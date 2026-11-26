"""CLI tests.

These exist because every bug found while smoke-testing the entry points was in argument handling
or error reporting -- not in the logic the other 446 tests cover.  An operator's first experience of
this tool is a bad ``.env`` or a mistyped flag, and both must produce one readable line.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest

from eko_provision.cli import main
from eko_provision.errors import ProvisionError
from eko_provision.models import IncomingMessage, Stage
from eko_provision.state import StateStore

CSP = "37728001"


@pytest.fixture
def env_file(valid_env: dict[str, str], tmp_path: Path) -> Path:
    """A real .env on disk, since the CLI takes a path rather than a mapping."""
    valid_env["STATE_DB_PATH"] = str(tmp_path / "state.sqlite3")
    valid_env["GMAIL_TOKEN_PATH"] = str(tmp_path / "token.json")
    path = tmp_path / ".env"
    path.write_text(
        "\n".join(f"{k}={v}" for k, v in valid_env.items() if v) + "\n", encoding="utf-8"
    )
    return path


@pytest.fixture
def seeded(env_file: Path, tmp_path: Path) -> StateStore:
    store = StateStore(tmp_path / "state.sqlite3")
    store.begin(
        CSP,
        IncomingMessage(
            message_id="m1",
            thread_id="t1",
            rfc822_message_id="<a@b>",
            from_addr="onboarding.teamsupport@eko.co.in",  # type: ignore[arg-type]
            subject="s",
            body_text="b",
        ),
    )
    store.advance(CSP, Stage.PARSED)
    return store


# -- argument handling --------------------------------------------------------------------------


def test_no_command_is_a_usage_error() -> None:
    with pytest.raises(SystemExit) as e:
        main([])
    assert e.value.code == 2


def test_unknown_command_is_a_usage_error() -> None:
    with pytest.raises(SystemExit) as e:
        main(["bogus"])
    assert e.value.code == 2


def test_dry_run_requires_a_target(env_file: Path) -> None:
    """--message-id or --latest, not neither."""
    with pytest.raises(SystemExit) as e:
        main(["--env-file", str(env_file), "dry-run"])
    assert e.value.code == 2


def test_invalid_stage_is_a_usage_error_not_a_traceback(env_file: Path) -> None:
    """Regression: `Stage("NONSENSE")` raised a bare ValueError that main() did not catch, so a
    typo produced a stack trace instead of a usage message."""
    with pytest.raises(SystemExit) as e:
        main(["--env-file", str(env_file), "status", "--stage", "NONSENSE"])
    assert e.value.code == 2


def test_stage_filter_is_case_insensitive(
    env_file: Path, seeded: StateStore, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["--env-file", str(env_file), "status", "--stage", "parsed"]) == 0
    assert CSP in capsys.readouterr().out


class _PollsOne:
    """A pipeline stand-in that reports one fresh candidate, so run-once reaches the browser phase.

    Needed because run-once short-circuits twice before that: on an empty poll, and on a poll whose
    candidates are all already finished. Without a fresh candidate the tests below would exit 0
    having proven nothing about error reporting.
    """

    def poll(self) -> list[str]:
        return ["msg-1"]

    def unprocessed(self, candidates: list[str]) -> list[str]:
        return candidates


# -- error reporting ----------------------------------------------------------------------------


def test_a_missing_env_file_reports_one_line(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Regression: Config.load() sat outside main()'s try, so a bad --env-file was a traceback.
    A missing variable is the most likely first-run failure and must read as an instruction."""
    code = main(["--env-file", str(tmp_path / "absent"), "status"])
    assert code == 1
    err = capsys.readouterr().err
    assert err.startswith("error: ")
    assert "GMAIL_ACCOUNT" in err
    assert "Traceback" not in err


def test_keyboard_interrupt_exits_cleanly(
    env_file: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Ctrl-C during a poll cycle -- not just during the sleep -- must not print a stack trace.

    Both the poll and the browser are patched. run-once now POLLS FIRST and only opens a browser if
    there is work, so patching _with_browser alone would fail on the real Gmail call instead of
    reaching the code under test; and patching only _build would let a real Chromium launch, which
    is what once took the suite from 34s to 105s.
    """
    import eko_provision.cli as cli_module

    @contextmanager
    def interrupted(_cfg: object) -> Iterator[object]:
        raise KeyboardInterrupt
        yield  # pragma: no cover

    monkeypatch.setattr(cli_module, "_build", lambda _cfg: _PollsOne())
    monkeypatch.setattr(cli_module, "_with_browser", interrupted)
    assert main(["--env-file", str(env_file), "run-once"]) == 130
    assert "interrupted" in capsys.readouterr().err


def test_a_provision_error_reports_one_line(
    env_file: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import eko_provision.cli as cli_module

    @contextmanager
    def failing(_cfg: object) -> Iterator[object]:
        raise ProvisionError("the tunnel could not be opened")
        yield  # pragma: no cover

    monkeypatch.setattr(cli_module, "_build", lambda _cfg: _PollsOne())
    monkeypatch.setattr(cli_module, "_with_browser", failing)
    assert main(["--env-file", str(env_file), "run-once"]) == 1
    assert "the tunnel could not be opened" in capsys.readouterr().err


def test_no_test_opens_a_browser(env_file: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A guard on the guard: if a future change routes a CLI command past _with_browser, this
    fails loudly instead of the suite quietly getting three times slower and hitting the network."""
    import eko_provision.cli as cli_module

    launched: list[str] = []

    @contextmanager
    def watched(_cfg: object) -> Iterator[object]:
        launched.append("browser")
        raise ProvisionError("stopped before launching")
        yield  # pragma: no cover

    monkeypatch.setattr(cli_module, "_with_browser", watched)
    main(["--env-file", str(env_file), "status"])
    main(["--env-file", str(env_file), "dry-run", "--message-id", "x"])
    assert launched == [], "status and dry-run must never open a browser"


# -- status output ------------------------------------------------------------------------------


def test_status_without_a_store_is_not_an_error(
    env_file: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["--env-file", str(env_file), "status"]) == 0
    assert "nothing has been processed" in capsys.readouterr().out


def test_status_lists_a_seeded_request(
    env_file: Path, seeded: StateStore, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["--env-file", str(env_file), "status"]) == 0
    out = capsys.readouterr().out
    assert CSP in out
    assert "PARSED" in out


def test_status_detail_shows_transitions(
    env_file: Path, seeded: StateStore, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["--env-file", str(env_file), "status", "--csp-code", CSP]) == 0
    out = capsys.readouterr().out
    assert "transitions:" in out
    assert "-> PARSED" in out


def test_status_detail_for_an_unknown_code_returns_one(
    env_file: Path, seeded: StateStore, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["--env-file", str(env_file), "status", "--csp-code", "00000000"]) == 1
    assert "no request for CSP code" in capsys.readouterr().out


def test_status_never_prints_a_fingerprint(
    env_file: Path, seeded: StateStore, capsys: pytest.CaptureFixture[str]
) -> None:
    """`status --csp-code` dumps the row, so it must not dump a secret marker with it."""
    from eko_provision.state import fingerprint

    seeded.advance(CSP, Stage.DB_RESOLVED)
    seeded.advance(
        CSP,
        Stage.ACCOUNT_CREATED,
        account_path="created",
        password_fingerprint=fingerprint("a-generated-password"),
    )
    main(["--env-file", str(env_file), "status", "--csp-code", CSP])
    assert fingerprint("a-generated-password") not in capsys.readouterr().out


# -- scheduled-run guards: lock, timeout, cheap empty runs ---------------------------------------


class _PollsNothing:
    def poll(self) -> list[str]:
        return []

    def unprocessed(self, candidates: list[str]) -> list[str]:
        return candidates


def test_an_empty_poll_opens_no_browser(
    env_file: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Most scheduled runs find nothing, and must cost one Gmail call.

    The previous shape opened headless Chromium and logged into the SHARED 3scale account before
    discovering there was no work -- eleven times a day, for nothing.
    """
    import eko_provision.cli as cli_module

    launched: list[str] = []

    @contextmanager
    def watched(_cfg: object) -> Iterator[object]:
        launched.append("browser")
        yield None  # pragma: no cover

    monkeypatch.setattr(cli_module, "_build", lambda _cfg: _PollsNothing())
    monkeypatch.setattr(cli_module, "_with_browser", watched)

    assert main(["--env-file", str(env_file), "run-once"]) == 0
    assert launched == [], "an empty poll must not open a browser"
    assert "no approval mail" in capsys.readouterr().out


def test_a_second_run_exits_quietly_while_the_lock_is_held(
    env_file: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Exit 0, not an error: an overlapping run is expected, not a fault.

    Without this a collision surfaces as SQLite OperationalError -> TransientError, which reads as a
    flaky database rather than as two runs fighting over one browser and one state file.
    """
    import fcntl

    import eko_provision.cli as cli_module
    from eko_provision.config import Config

    cfg = Config.load(env_file=str(env_file))
    lock_path = Path(cfg.pipeline.state_db_path).parent / cli_module.RUN_LOCK_NAME
    lock_path.parent.mkdir(parents=True, exist_ok=True)

    launched: list[str] = []
    monkeypatch.setattr(cli_module, "_build", lambda _cfg: launched.append("polled"))  # type: ignore[func-returns-value]

    with lock_path.open("w") as holder:
        fcntl.flock(holder.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        assert main(["--env-file", str(env_file), "run-once"]) == 0

    assert launched == [], "the blocked run must not even poll"
    assert "another run is in progress" in capsys.readouterr().out


def test_the_lock_is_released_after_a_run(
    env_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """flock over a pidfile: the kernel releases on process death, so two runs in a row both work."""
    import eko_provision.cli as cli_module

    monkeypatch.setattr(cli_module, "_build", lambda _cfg: _PollsNothing())
    assert main(["--env-file", str(env_file), "run-once"]) == 0
    assert main(["--env-file", str(env_file), "run-once"]) == 0


def test_a_run_that_exceeds_the_timeout_fails_cleanly(
    env_file: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A browser wedged against 3scale must not hold the run -- and the lock -- all day.

    Reported as a one-line error, not a traceback, and the state row is left resumable because every
    stage persists its transition before the next begins (INV-5).
    """
    import eko_provision.cli as cli_module

    class _Hangs:
        def poll(self) -> list[str]:
            raise TimeoutError("run exceeded RUN_TIMEOUT_SECONDS (1800s)")

        def unprocessed(self, candidates: list[str]) -> list[str]:
            return candidates  # pragma: no cover

    monkeypatch.setattr(cli_module, "_build", lambda _cfg: _Hangs())

    assert main(["--env-file", str(env_file), "run-once"]) == 1
    err = capsys.readouterr().err
    assert "RUN_TIMEOUT_SECONDS" in err
    assert "Traceback" not in err


def test_the_time_box_raises_its_own_type(monkeypatch: pytest.MonkeyPatch) -> None:
    """The pipeline's last-resort handlers re-raise ``RunTimeLimitExceeded`` and nothing else, so
    the alarm must raise exactly that -- a bare TimeoutError would be caught as one request
    failing, spend its attempt, and let the run carry on past its budget holding the lock."""
    import signal

    from eko_provision.cli import _time_limit
    from eko_provision.errors import RunTimeLimitExceeded

    handlers: list[Any] = []
    monkeypatch.setattr(signal, "alarm", lambda seconds: 0)
    monkeypatch.setattr(signal, "signal", lambda sig, handler: handlers.append(handler))

    with _time_limit(1800), pytest.raises(RunTimeLimitExceeded, match="RUN_TIMEOUT_SECONDS"):
        handlers[0](signal.SIGALRM, None)
    assert issubclass(RunTimeLimitExceeded, TimeoutError)  # cli's own handler still sees it


def test_a_time_box_expiring_inside_processing_ends_the_run_cleanly(
    env_file: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Raised from deep inside a request, it passes every pipeline handler and reaches cli."""
    import eko_provision.cli as cli_module
    from eko_provision.errors import RunTimeLimitExceeded

    class _Live:
        def run_once(self, *, candidates: list[str]) -> list[Any]:
            raise RunTimeLimitExceeded("run exceeded RUN_TIMEOUT_SECONDS (1800s)")

    class _HasWork:
        def poll(self) -> list[str]:
            return ["m1"]

        def unprocessed(self, candidates: list[str]) -> list[str]:
            return candidates

    @contextmanager
    def _browser(_cfg: Any) -> Iterator[_Live]:
        yield _Live()

    monkeypatch.setattr(cli_module, "_build", lambda _cfg: _HasWork())
    monkeypatch.setattr(cli_module, "_with_browser", _browser)

    assert main(["--env-file", str(env_file), "run-once"]) == 1
    err = capsys.readouterr().err
    assert "RUN_TIMEOUT_SECONDS" in err
    assert "Traceback" not in err


def test_every_result_has_a_marker() -> None:
    """A ``Result`` with no marker crashed the summary *after* the work was already done.

    ``BLOCKED`` reached production this way: the 15:00 run on 2026-08-07 provisioned as far as the
    ``ALLOW_ACCOUNT_CREATION`` gate, logged its ``run_summary``, then died on ``KeyError:
    Result.BLOCKED`` while printing the report.  ``PARKED`` had the same hole behind it.
    """
    from eko_provision.cli import _MARKERS
    from eko_provision.pipeline import Result

    assert set(_MARKERS) == set(Result), (
        f"Result members without a marker: {sorted(r.value for r in set(Result) - set(_MARKERS))}"
    )


def test_a_blocked_outcome_prints_and_exits_zero(capsys: pytest.CaptureFixture[str]) -> None:
    """A gate refusing is routine while the provisioning gates are off, so it must not exit 1.

    PARKED is the opposite -- attempts exhausted is abnormal and needs a human.
    """
    from eko_provision.cli import _report
    from eko_provision.pipeline import Outcome, Result

    blocked = Outcome(Result.BLOCKED, "m1", "33100001", detail="ALLOW_ACCOUNT_CREATION is not set")
    assert _report([blocked]) == 0
    out = capsys.readouterr().out
    assert "33100001" in out
    assert "BLOCKED" in out

    parked = Outcome(Result.PARKED, "m2", "33100002", detail="attempts exhausted")
    assert _report([parked]) == 1


# -- the heartbeat --------------------------------------------------------------------------------
#
# The dashboard's "Last activity" read the newest stage transition, so on 2026-09-23 it said
# "17:30, 1 hour ago" through six runs that found no work. A run that finds nothing leaves no
# transition, so it has to leave something else.


def _heartbeat(env_file: Path) -> tuple[str | None, bool | None]:
    from eko_provision.config import Config
    from eko_provision.runlock import read_heartbeat

    return read_heartbeat(Path(Config.load(env_file=str(env_file)).pipeline.state_db_path))


def test_an_empty_poll_still_stamps_the_heartbeat(
    env_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import eko_provision.cli as cli_module

    monkeypatch.setattr(cli_module, "_build", lambda _cfg: _PollsNothing())
    assert main(["--env-file", str(env_file), "run-once"]) == 0

    finished_at, ok = _heartbeat(env_file)
    assert finished_at is not None
    assert ok is True


def test_a_timed_out_run_stamps_the_heartbeat_as_not_ok(
    env_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """It ran and did not finish; the dashboard has to be able to tell that from a clean run."""
    import eko_provision.cli as cli_module

    class _Hangs:
        def poll(self) -> list[str]:
            raise TimeoutError("run exceeded RUN_TIMEOUT_SECONDS (1800s)")

    monkeypatch.setattr(cli_module, "_build", lambda _cfg: _Hangs())
    assert main(["--env-file", str(env_file), "run-once"]) == 1
    assert _heartbeat(env_file)[1] is False


def test_a_run_blocked_by_the_lock_does_not_stamp(
    env_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The run holding the lock stamps when it finishes; the one that stepped aside did nothing."""
    import fcntl

    import eko_provision.cli as cli_module
    from eko_provision.config import Config

    cfg = Config.load(env_file=str(env_file))
    lock_path = Path(cfg.pipeline.state_db_path).parent / cli_module.RUN_LOCK_NAME
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(cli_module, "_build", lambda _cfg: _PollsNothing())

    with lock_path.open("w") as holder:
        fcntl.flock(holder.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        assert main(["--env-file", str(env_file), "run-once"]) == 0

    assert _heartbeat(env_file) == (None, None)


def test_an_unreadable_heartbeat_reads_as_no_run(tmp_path: Path) -> None:
    """A status field never raises; a torn or foreign file is simply no answer."""
    from eko_provision.runlock import heartbeat_path, read_heartbeat

    db = tmp_path / "state.sqlite3"
    assert read_heartbeat(db) == (None, None)
    heartbeat_path(db).write_text("not json", encoding="utf-8")
    assert read_heartbeat(db) == (None, None)
    heartbeat_path(db).write_text('["a list"]', encoding="utf-8")
    assert read_heartbeat(db) == (None, None)
