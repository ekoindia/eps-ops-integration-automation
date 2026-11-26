"""The offline replay tool must not disagree with a real run.

`scripts/diagnose_file.py` exists to show what the pipeline would do, and its
own docstring says so. It took `context_for`'s default for one argument --
`advisories=AdvisoryRegistry.empty()` -- while `app/pipeline/factory.py` loads
the real registry. So a thread on an endpoint we know to be down replayed here
as a tidy numbered list of the partner's own mistakes ending in "retry the
request", when a real run refused the thread and handed it to a human. Nothing
failed; the two simply answered differently, which is the failure this file
guards.

A subprocess rather than an import: the wiring being tested is the argument the
script passes, and only running it proves the argument is passed.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "diagnose_file.py"
ADVISORIES = ROOT / "config" / "service_advisories.json"


def _an_advised_staging_path() -> str:
    """A path the live config marks as down on staging, or skip.

    Read rather than hardcoded: these entries are meant to be short-lived, and
    a test naming one would fail the day the service came back -- turning the
    good news into a red suite.
    """
    raw = json.loads(ADVISORIES.read_text(encoding="utf-8"))
    staging = raw.get("staging", {})
    for path, entry in staging.items():
        if isinstance(entry, dict) and entry.get("our_end", True) and entry.get("summary"):
            return path
    pytest.skip("no our-end staging advisory configured to exercise")


def _replay(tmp_path: Path, path: str, *flags: str) -> str:
    sample = tmp_path / "advised_endpoint.txt"
    sample.write_text(
        "Subject: UAT verification not working\n"
        "\n"
        "Hi Team, this call is failing for us:\n"
        "\n"
        f"curl --location 'https://staging.eko.in:25004/ekoapi/v3{path}' \\\n"
        "--header 'developer_key: a1b2c3d4e5f60718293a4b5c6d7e8f90'\n"
        "\n"
        "Regards,\nPartner\n",
        encoding="utf-8",
    )
    done = subprocess.run(
        [sys.executable, str(SCRIPT), str(sample), *flags],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    return done.stdout


def test_the_replay_tool_sees_the_same_advisories_the_pipeline_loads(tmp_path):
    output = _replay(tmp_path, _an_advised_staging_path())
    assert "SERVICE.ADVISORY" in output
    # The outcome, not just the finding: an our-end advisory refuses.
    assert "NO DRAFT CREATED" in output
    assert "our-end issue" in output


def test_the_replay_tool_never_promises_a_retry_under_an_our_end_advisory(tmp_path):
    """The specific sentence the old wiring produced."""
    output = _replay(tmp_path, _an_advised_staging_path())
    assert "retry the request" not in output


def test_allow_our_end_shows_the_reply_a_human_now_has_to_send(tmp_path):
    """The override `run_pipeline.py` already carried, so the advisory branch of
    the template can be read here too."""
    output = _replay(tmp_path, _an_advised_staging_path(), "--allow-our-end")
    assert "NO DRAFT CREATED" not in output
    assert "apologies for the delay" in output
    assert "Our team is working on it" in output
