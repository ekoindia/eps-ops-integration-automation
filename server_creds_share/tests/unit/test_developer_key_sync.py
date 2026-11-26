"""The 3scale -> ekodb Developer Key sync: save when empty, replace when different, else nothing.

Most cases are refusals, because the overwrite is the dangerous half: it replaces a live key, so
anything short of an unambiguous 3scale answer must stop before the broker is asked to write.
"""

from __future__ import annotations

import ast
import json
from pathlib import Path

from eko_provision.db.querygate import WriteResult
from eko_provision.developer_key_sync import SyncResult, sync_developer_key
from eko_provision.errors import ProvisionError, TransientError
from eko_provision.state import fingerprint, key_edges

#: Assembled, never written out: a literal 32-hex run in a tracked file is what
#: ``test_no_real_credentials_are_committed`` flags.
KEY_3SCALE = "abc123" * 5 + "ab"
KEY_OTHER = "def456" * 5 + "de"

BIN = Path(__file__).resolve().parents[2] / "bin" / "sync_developer_key.py"


class FakeStore:
    def __init__(self, stored: str | None, *, fail_read: bool = False, lose_write: bool = False):
        self.stored = stored
        self.fail_read = fail_read
        self.lose_write = lose_write
        self.writes: list[tuple[str, str, str]] = []

    def read_developer_key(self, service_provider: str) -> str | None:
        if self.fail_read:
            raise TransientError("QueryGate timed out")
        return self.stored

    def set_developer_key(
        self, service_provider: str, user_key: str, *, csp_code: str, reason: str
    ) -> WriteResult:
        self.writes.append((service_provider, user_key, reason))
        before = self.stored
        if not self.lose_write:
            self.stored = user_key
        return WriteResult(1, key_edges(before or ""), key_edges(user_key))


def _sync(store: FakeStore, *, key: str = KEY_3SCALE, write: bool = True, mailed: str | None = None):
    return sync_developer_key(
        csp_code="49790001",
        service_provider="1234",
        threescale_key=key,
        store=store,
        mailed_fingerprint=mailed,
        write=write,
        reason="test",
    )


def test_an_empty_row_gets_the_3scale_key() -> None:
    store = FakeStore(None)
    report = _sync(store)
    assert report.result is SyncResult.SAVED
    assert store.writes == [("1234", KEY_3SCALE, "test")]
    assert report.before == "" and report.after == key_edges(KEY_3SCALE)


def test_a_different_key_is_replaced() -> None:
    store = FakeStore(KEY_OTHER)
    report = _sync(store)
    assert report.result is SyncResult.UPDATED
    assert store.stored == KEY_3SCALE
    assert report.before == key_edges(KEY_OTHER)
    assert report.after == key_edges(KEY_3SCALE)


def test_the_same_key_is_left_alone() -> None:
    store = FakeStore(KEY_3SCALE)
    assert _sync(store).result is SyncResult.UNCHANGED
    assert store.writes == []


def test_a_dry_run_says_what_it_would_do_and_writes_nothing() -> None:
    empty, other = FakeStore(None), FakeStore(KEY_OTHER)
    assert _sync(empty, write=False).result is SyncResult.WOULD_SAVE
    assert _sync(other, write=False).result is SyncResult.WOULD_UPDATE
    assert empty.writes == [] and other.writes == []


def test_a_value_that_is_not_a_user_key_is_refused_before_ekodb_is_read() -> None:
    store = FakeStore(KEY_OTHER, fail_read=True)  # a read would fail loudly
    for bad in ("", "443a5**************8622", KEY_3SCALE.upper(), KEY_3SCALE[:-1]):
        assert _sync(store, key=bad).result is SyncResult.REFUSED
    assert store.writes == []


def test_a_key_other_than_the_one_we_mailed_is_refused() -> None:
    """The ledger knows what this pipeline mailed; a different 3scale key is not ours to push."""
    store = FakeStore(KEY_OTHER)
    report = _sync(store, mailed=fingerprint(KEY_OTHER))
    assert report.result is SyncResult.REFUSED
    assert store.writes == []


def test_the_mailed_key_passes_the_ledger_check() -> None:
    store = FakeStore(None)
    assert _sync(store, mailed=fingerprint(KEY_3SCALE)).result is SyncResult.SAVED


def test_an_unreachable_broker_is_a_failure_not_a_verdict() -> None:
    report = _sync(FakeStore(None, fail_read=True))
    assert report.result is SyncResult.FAILED


def test_a_refused_write_is_a_failure() -> None:
    class Refusing(FakeStore):
        def set_developer_key(self, *a: object, **k: object) -> WriteResult:
            raise ProvisionError("QueryGate refused the request: POLICY_DENIED")

    assert _sync(Refusing(KEY_OTHER)).result is SyncResult.FAILED


def test_a_write_that_does_not_read_back_is_a_failure() -> None:
    report = _sync(FakeStore(KEY_OTHER, lose_write=True))
    assert report.result is SyncResult.FAILED
    assert "read-back" in report.detail


def test_no_key_ever_reaches_the_report() -> None:
    for store in (FakeStore(None), FakeStore(KEY_OTHER), FakeStore(KEY_3SCALE)):
        line = _sync(store).as_json()
        assert KEY_3SCALE not in line and KEY_OTHER not in line
        assert json.loads(line)["result"] in {r.value for r in SyncResult}


def test_the_tool_names_no_3scale_write() -> None:
    """Read-only on 3scale: nothing that creates, accepts or whitelists is reachable from it."""
    tree = ast.parse(BIN.read_text(encoding="utf-8"))
    names = {node.attr for node in ast.walk(tree) if isinstance(node, ast.Attribute)}
    names |= {node.id for node in ast.walk(tree) if isinstance(node, ast.Name)}
    for forbidden in (
        "provision",
        "accept_application",
        "whitelist_ips",
        "whitelist_on_request",
        "add_referrer_filter",
        "find_account",  # the first-match lookup; this tool needs the sole one
    ):
        assert forbidden not in names, f"bin/sync_developer_key.py names {forbidden}"
    assert "find_sole_account" in names
