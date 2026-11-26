"""The exposure guard judges the address uvicorn actually binds (H3).

`api:app` built its Config from `.env` and the guard read `API_HOST` there, while uvicorn
bound its own `--host` (default 127.0.0.1, whatever `.env` says). So the documented
`uvicorn eko_provision.api:app --host 0.0.0.0` with an empty JWT_SECRET started silently and
served every partner's provisioning state to the network, unauthenticated.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from eko_provision.config import uvicorn_bind_host

ROOT = Path(__file__).resolve().parents[2]
UVICORN = str(Path(sys.executable).with_name("uvicorn"))


@pytest.mark.parametrize(
    ("argv", "environ", "expected"),
    [
        ([UVICORN, "eko_provision.api:app", "--host", "0.0.0.0"], {}, "0.0.0.0"),
        ([UVICORN, "eko_provision.api:app", "--host=0.0.0.0", "--reload"], {}, "0.0.0.0"),
        ([UVICORN, "eko_provision.api:app"], {"UVICORN_HOST": "10.1.2.3"}, "10.1.2.3"),
        ([UVICORN, "eko_provision.api:app"], {}, "127.0.0.1"),  # uvicorn's own default
        ([UVICORN, "eko_provision.api:app", "--uds", "/tmp/api.sock"], {}, "127.0.0.1"),
        (["/venv/lib/python3.14/site-packages/uvicorn/__main__.py", "m:app", "--host", "::"], {}, "::"),
        (["/venv/bin/pytest", "-q"], {}, None),  # not uvicorn: the .env value stands
    ],
)
def test_the_bound_host_is_read_the_way_uvicorn_reads_it(
    argv: list[str], environ: dict[str, str], expected: str | None
) -> None:
    assert uvicorn_bind_host(argv, environ) == expected


def test_uvicorn_on_a_network_host_with_no_secret_refuses_to_start(
    valid_env: dict[str, str], tmp_path: Path
) -> None:
    """End to end, through the real CLI. A timeout here means the server started: the bug."""
    env = {**valid_env, "API_HOST": "127.0.0.1", "JWT_SECRET": "",
           "STATE_DB_PATH": str(tmp_path / "state.sqlite3"),
           "INTAKE_DB_PATH": str(tmp_path / "intake.sqlite3"),
           "AUTH_DB_PATH": str(tmp_path / "auth.sqlite3")}
    (tmp_path / ".env").write_text("".join(f"{k}={v}\n" for k, v in env.items()), encoding="utf-8")
    clean = {k: v for k, v in os.environ.items()
             if k not in env and not k.startswith(("API_", "UVICORN_"))}
    clean["PYTHONPATH"] = str(ROOT / "src")
    done = subprocess.run(
        # `-m uvicorn`, not the console script: this venv has none since the repo moved, and
        # argv[0] then reads `.../uvicorn/__main__.py`, which is the other shape the guard knows.
        [sys.executable, "-m", "uvicorn", "eko_provision.api:app", "--host", "0.0.0.0", "--port", "0"],
        cwd=tmp_path, env=clean, capture_output=True, text=True, timeout=60, check=False,
    )
    assert done.returncode != 0, done.stderr[-2000:]
    assert "refusing to serve the API on 0.0.0.0" in done.stderr
