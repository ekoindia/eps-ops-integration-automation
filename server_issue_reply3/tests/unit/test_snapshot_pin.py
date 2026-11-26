"""The canonical EPS knowledge is a committed, hash-pinned file.

`data/eps_bundle.json` used to be the source of truth *and* gitignored, so the
one artifact every verdict is measured against could not be diffed, reviewed or
reverted -- and twelve test modules loaded it by literal path, which meant a
fresh clone could not run them at all without a network fetch.

It lives in `knowledge/` now, and these are the properties that make it a source
of truth rather than a cache.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from app.apidocs.registry import EndpointRegistry
from app.apidocs.snapshot import bundle_sha256
from app.domain.errors import DocumentationError

ROOT = Path(__file__).resolve().parents[2]
SNAPSHOT = ROOT / "knowledge" / "eps_bundle.json"
PIN = ROOT / "knowledge" / "eps_bundle.sha256"


def _payload() -> dict:
    return json.loads(SNAPSHOT.read_text(encoding="utf-8"))


def test_the_snapshot_lives_in_knowledge_and_exists():
    assert SNAPSHOT.exists(), (
        "the pinned EPS bundle is missing. It is committed now, not fetched: "
        "if this fails on a fresh clone, the file was not added to the repo."
    )


def test_the_snapshot_is_not_gitignored():
    """The whole point of moving it out of `data/`.

    A source of truth you cannot diff, review or `git revert` is a cache with
    opinions. Asserted against git itself rather than by reading `.gitignore`,
    because a later rule can re-ignore it from anywhere.
    """
    result = subprocess.run(
        ["git", "check-ignore", str(SNAPSHOT)],
        check=False,
        cwd=ROOT,
        capture_output=True,
        text=True,
    )
    # exit 1 == "not ignored". exit 0 means some rule matched it again.
    assert result.returncode == 1, (
        f"{SNAPSHOT} is gitignored again (matched by: {result.stdout.strip()}). "
        "The canonical knowledge must stay committed."
    )


def _with_pin(directory: Path) -> None:
    (directory / "eps_bundle.sha256").write_text(PIN.read_text(encoding="utf-8"), encoding="utf-8")


def test_the_pin_is_committed_beside_the_snapshot_and_matches_it():
    """M2: the hash is its own file now, so one edit cannot change a fact and its hash together."""
    assert PIN.exists(), "knowledge/eps_bundle.sha256 is missing. Re-run: python scripts/snapshot_docs.py"
    assert PIN.read_text(encoding="utf-8").strip() == bundle_sha256(_payload()["bundle"])
    ignored = subprocess.run(["git", "check-ignore", str(PIN)], check=False, cwd=ROOT)
    assert ignored.returncode == 1, "the pin must be committed, like the snapshot"


def test_the_committed_snapshot_records_its_hash():
    """The embedded copy stays, and must agree with the pin beside it."""
    assert _payload().get("snapshot_sha256"), (
        "the committed snapshot has no snapshot_sha256. "
        "Re-run: python scripts/snapshot_docs.py"
    )


def test_the_committed_snapshot_matches_its_hash():
    payload = _payload()
    assert bundle_sha256(payload["bundle"]) == payload["snapshot_sha256"], (
        "the committed snapshot does not hash to its recorded value -- it was "
        "edited by hand. Re-run: python scripts/snapshot_docs.py"
    )


def test_the_envelope_still_names_the_version_and_the_count():
    payload = _payload()
    assert payload["bundle_version"] == payload["bundle"]["meta"]["bundleVersion"]
    assert payload["endpoint_count"] == len(payload["bundle"]["apis"])


def test_a_hand_edited_snapshot_is_refused(tmp_path):
    """The failure this pin exists for, reproduced rather than described."""
    payload = _payload()
    payload["bundle"]["apis"][0]["method"] = "TRACE"
    tampered = tmp_path / "eps_bundle.json"
    tampered.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    _with_pin(tmp_path)

    with pytest.raises(DocumentationError) as caught:
        EndpointRegistry.load(tampered)
    message = str(caught.value)
    assert "does not match its recorded hash" in message
    assert "snapshot_docs.py" in message


def test_an_edit_that_rewrites_the_embedded_hash_too_is_refused(tmp_path):
    """The attack an in-envelope hash could not stop: change a fact, recompute the hash, save."""
    payload = _payload()
    payload["bundle"]["apis"][0]["method"] = "TRACE"
    payload["snapshot_sha256"] = bundle_sha256(payload["bundle"])
    tampered = tmp_path / "eps_bundle.json"
    tampered.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    _with_pin(tmp_path)

    with pytest.raises(DocumentationError, match="does not match its recorded hash"):
        EndpointRegistry.load(tampered)


def test_a_snapshot_with_no_pin_is_refused(tmp_path):
    """Absent used to mean "no check at all", which only ever let a stripped file through --
    the committed snapshot always carried a hash. It is a refusal now."""
    unpinned = tmp_path / "eps_bundle.json"
    unpinned.write_text(SNAPSHOT.read_text(encoding="utf-8"), encoding="utf-8")

    with pytest.raises(DocumentationError, match="has no pin"):
        EndpointRegistry.load(unpinned)


def test_an_embedded_hash_that_disagrees_with_the_pin_is_refused(tmp_path):
    payload = _payload()
    payload["snapshot_sha256"] = "0" * 64
    odd = tmp_path / "eps_bundle.json"
    odd.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    _with_pin(tmp_path)

    with pytest.raises(DocumentationError, match="disagrees"):
        EndpointRegistry.load(odd)


def test_writing_a_snapshot_writes_its_pin(tmp_path):
    """The rack refreshes its own snapshot with this writer, so the pin has to come with it."""
    from app.apidocs.snapshot import write_snapshot

    class Fixed:
        def fetch(self):
            return _payload()["bundle"]

    write_snapshot(Fixed(), tmp_path / "eps_bundle.json")
    assert EndpointRegistry.load(tmp_path / "eps_bundle.json").endpoints()


def test_reformatting_the_snapshot_is_not_a_content_change(tmp_path):
    """The hash answers "same knowledge?", never "same bytes?".

    Indentation, key order and the Python version that wrote the file must not
    read as the documentation having changed.
    """
    payload = _payload()
    reformatted = tmp_path / "eps_bundle.json"
    reformatted.write_text(
        json.dumps(payload, indent=2, sort_keys=True, ensure_ascii=False), encoding="utf-8"
    )
    _with_pin(tmp_path)
    registry = EndpointRegistry.load(reformatted)
    assert registry.docs_version.startswith(payload["bundle_version"])
