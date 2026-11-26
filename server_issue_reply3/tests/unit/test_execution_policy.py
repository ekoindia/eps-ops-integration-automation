"""The execution policy: one file, loaded strictly, bound to the bundle.

Every loader rule here fails closed -- a typo in a safety file is never a
permission. And the real file is checked against the real bundle both ways, so
the policy cannot describe an endpoint that does not exist or silently omit one
that does.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from app.domain.enums import BillingClass, SideEffect
from app.execution.policy import ExecutionPolicy, PolicyError, load
from tests.unit.probe_support import IFSC, REGISTRY

sys.path.insert(0, str(Path("scripts").resolve()))
import import_billing_map

REAL = load()


def _write(tmp_path, entries, **top):
    path = tmp_path / "policy.json"
    path.write_text(json.dumps({"entries": entries, **top}), encoding="utf-8")
    return path


def _free_get(**overrides):
    return {
        "billing": "FREE",
        "side_effect": "NONE",
        "environments": ["staging"],
        "reviewed": True,
        **overrides,
    }


# -- the real file --------------------------------------------------------------
def test_the_real_policy_carries_the_whole_billing_map():
    counts = REAL.counts()
    # Bundle 0.1.33 (2026-10-06): 26 PPI endpoints gone, one AePS OTP call added
    # with billing UNKNOWN, so it never runs until somebody classifies it.
    assert (counts["entries"], counts["free"], counts["charged"]) == (75, 34, 40)


def test_every_policy_key_is_exactly_one_documented_endpoint_and_back():
    documented = {f"{spec.method.upper()} {spec.path}" for spec in REGISTRY.endpoints()}
    assert set(REAL.entries) == documented


def test_no_charged_endpoint_is_callable_in_the_real_policy():
    for entry in REAL.entries.values():
        if entry.billing is BillingClass.CHARGED:
            assert not entry.executable, entry.key


def test_every_free_endpoint_that_is_not_a_get_is_marked_as_changing_something():
    """The review this file ships with: a FREE refund, OTP or onboarding call is
    FREE and still does something in the world."""
    for entry in REAL.entries.values():
        if entry.billing is BillingClass.FREE and entry.method != "GET":
            assert entry.side_effect is not SideEffect.NONE, entry.key


# -- fail closed ----------------------------------------------------------------
def test_a_missing_file_is_an_empty_policy(tmp_path):
    empty = load(tmp_path / "absent.json")
    assert empty.entries == {} and empty.entry_for("GET", "/tools/reference/banks") is None


@pytest.mark.parametrize(
    "text",
    ["{not json", "[]", '{"entries": []}', '{"entries": {"GET /x": 1}}'],
)
def test_a_malformed_file_raises(tmp_path, text):
    path = tmp_path / "policy.json"
    path.write_text(text, encoding="utf-8")
    with pytest.raises(PolicyError):
        load(path)


def test_a_duplicate_key_raises(tmp_path):
    path = tmp_path / "policy.json"
    path.write_text(
        '{"entries": {"GET /a": {"billing": "FREE"}, "GET /a": {"billing": "CHARGED"}}}',
        encoding="utf-8",
    )
    with pytest.raises(PolicyError, match="duplicate"):
        load(path)


def test_an_unknown_field_raises(tmp_path):
    with pytest.raises(PolicyError, match="unknown field"):
        load(_write(tmp_path, {IFSC: _free_get(allowed=True)}))


@pytest.mark.parametrize("key", ["/tools/reference/banks", "get /x", "GET  /x", "FETCH /x"])
def test_a_badly_shaped_key_raises(tmp_path, key):
    with pytest.raises(PolicyError):
        load(_write(tmp_path, {key: _free_get()}))


def test_an_unknown_environment_raises(tmp_path):
    with pytest.raises(PolicyError):
        load(_write(tmp_path, {IFSC: _free_get(environments=["uat"])}))


@pytest.mark.parametrize("spelling", ["free", "Free", "FREE ", "", None, 1, True])
def test_only_the_exact_string_free_is_free(tmp_path, spelling):
    entry = load(_write(tmp_path, {IFSC: _free_get(billing=spelling)})).entries[IFSC]
    assert entry.billing is BillingClass.UNKNOWN and not entry.executable


@pytest.mark.parametrize("spelling", ["none", "None", "", None, "READ_ONLY"])
def test_only_the_exact_string_none_is_side_effect_free(tmp_path, spelling):
    entry = load(_write(tmp_path, {IFSC: _free_get(side_effect=spelling)})).entries[IFSC]
    assert entry.side_effect is SideEffect.UNKNOWN and not entry.executable


@pytest.mark.parametrize("value", ["yes", "true", 1, None, False])
def test_reviewed_must_be_literally_true(tmp_path, value):
    entry = load(_write(tmp_path, {IFSC: _free_get(reviewed=value)})).entries[IFSC]
    assert not entry.reviewed and not entry.executable


def test_an_entry_with_no_environments_is_not_callable(tmp_path):
    entry = load(_write(tmp_path, {IFSC: _free_get(environments=[])})).entries[IFSC]
    assert not entry.executable


def test_a_callable_entry_must_be_a_get_in_v1(tmp_path):
    with pytest.raises(PolicyError, match="only GETs"):
        load(_write(tmp_path, {"POST /tools/kyc/pan-lite": _free_get()}))


def test_nothing_is_inferred_for_an_endpoint_with_no_entry():
    """A GET lookup the file does not list is not free by resemblance."""
    policy = ExecutionPolicy(entries={}, version="x")
    assert policy.entry_for("GET", "/tools/reference/banks") is None


def test_the_version_is_a_hash_of_the_bytes(tmp_path):
    first = load(_write(tmp_path, {IFSC: _free_get()}))
    second = load(_write(tmp_path, {IFSC: _free_get(why="edited")}))
    assert first.version != second.version and len(first.version) == 12


def test_the_policy_is_not_part_of_the_knowledge_version():
    """A policy edit changes what may be called, not what the docs say."""
    from app.apidocs import registry

    assert "execution_policy" not in Path(registry.__file__).read_text(encoding="utf-8")


# -- the import script ----------------------------------------------------------
def test_the_import_keeps_a_reviewed_side_effect():
    existing = {"entries": {IFSC: {**_free_get(), "why": "reviewed by hand"}}}
    merged, _ = import_billing_map.merge(
        existing, {IFSC: {"billing": "FREE", "billing_why": "x", "name": "n", "section": "s"}}
    )
    kept = merged["entries"][IFSC]
    assert kept["side_effect"] == "NONE" and kept["reviewed"] is True
    assert kept["why"] == "reviewed by hand" and kept["billing_why"] == "x"


def test_a_billing_change_resets_the_review():
    existing = {"entries": {IFSC: _free_get()}}
    merged, changes = import_billing_map.merge(
        existing, {IFSC: {"billing": "CHARGED", "billing_why": "", "name": "", "section": ""}}
    )
    assert merged["entries"][IFSC]["reviewed"] is False
    assert any("review reset" in line for line in changes)


def test_a_new_endpoint_arrives_inert():
    merged, _ = import_billing_map.merge(
        {"entries": {}}, {IFSC: {"billing": "FREE", "billing_why": "", "name": "", "section": ""}}
    )
    entry = merged["entries"][IFSC]
    assert entry["side_effect"] == "UNKNOWN" and entry["reviewed"] is False
