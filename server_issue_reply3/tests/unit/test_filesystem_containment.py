"""A thread id cannot take the filesystem provider outside its directories (M14).

It reaches `FilesystemProvider` from `run_pipeline.py --thread`, which the API's
`POST /runs` fills from a request body. Joined raw, `../x` walked out and a
leading `/` made `Path.__truediv__` discard the base -- `send_reply` would have
written wherever the caller said.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from app.domain.errors import ProviderError
from app.emailing.filesystem import FilesystemProvider

BAD = ["../outside", "/tmp/eko-m14-probe", "a/b", "..\\\\x", "x\0y"]


@pytest.fixture
def provider(tmp_path: Path) -> FilesystemProvider:
    (tmp_path / "inbox").mkdir()
    (tmp_path / "inbox" / "ok.txt").write_text("hello", encoding="utf-8")
    return FilesystemProvider(tmp_path / "inbox", tmp_path / "sent")


@pytest.mark.parametrize("thread_id", BAD)
def test_a_reply_is_never_written_outside_the_sent_directory(provider, tmp_path, thread_id):
    with pytest.raises(ProviderError):
        provider.send_reply(thread_id, "s", "b", to="p@example.invalid", in_reply_to="<m@x>")
    assert not Path("/tmp/eko-m14-probe.sent.txt").exists()
    assert not (tmp_path / "outside.sent.txt").exists()


@pytest.mark.parametrize("thread_id", BAD)
def test_a_thread_is_never_read_from_outside_the_inbox(provider, thread_id):
    with pytest.raises(ProviderError):
        provider.get_thread(thread_id)


def test_a_plain_thread_id_still_works(provider, tmp_path):
    assert provider.get_thread("ok").thread_id == "ok"
    provider.send_reply("ok", "s", "b", to="p@example.invalid", in_reply_to="<m@x>")
    assert (tmp_path / "sent" / "ok.sent.txt").exists()


fastapi = pytest.importorskip("fastapi", reason="the operator API is the optional `api` extra")


@pytest.mark.parametrize("thread_id", ["../etc/passwd", "/tmp/x", "..", "a/b"])
def test_the_run_trigger_refuses_a_path_as_a_thread_id(tmp_path, thread_id):
    from fastapi.testclient import TestClient

    from app.api.factory import create_app
    from app.config.settings import Settings
    from tests.unit.test_api import ROOT, env_mapping

    client = TestClient(create_app(Settings.from_mapping(env_mapping(tmp_path)), cwd=ROOT))
    response = client.post("/api/v1/runs", json={"mode": "dry-run", "threads": [thread_id]})
    assert response.status_code == 422
