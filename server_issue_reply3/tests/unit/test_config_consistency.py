"""The committed config must satisfy this project's own rules.

Three hand-edited or derived files decide what a partner is told:
``config/service_advisories.json``, ``config/field_expectations.json`` and
``config/guide_endpoints.json``. Nothing checked them against the engine that
reads them, and the first thing that check found was real: the advisory's
``fallback_url`` omitted port 25002, so the same reply that tells a partner
their production URL needs the port would have handed them one without it.

Also here: the release-readiness guards the plan asks for. A rule added without
an authority entry, a `MEANINGS` entry or a golden case is a rule nobody has
reviewed, and the suite should say so rather than the reviewer noticing.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

from app.apidocs.registry import EndpointRegistry
from app.config.environments import ProductionFoundation, StagingFoundation
from app.diagnosis.context import build_context
from app.diagnosis.engine import diagnose
from app.diagnosis.registry import registry_for
from app.domain.models import NormalizedRequest
from tests.conftest import make_prod_profile, make_request

CONFIG = Path("config")


# -- the advisory fallback URLs ---------------------------------------------
def _profile_for(url: str):
    """The environment profile whose host a URL names, or ``None``.

    Built from the same constants the engine uses rather than from a literal,
    so a changed port in `.env.example` cannot make this test pass while the
    engine disagrees.
    """
    if "api.eko.in" in url:
        return make_prod_profile()
    if "staging.eko.in" in url:
        return StagingFoundation(
            host="staging.eko.in",
            port=25004,
            version_prefix="/ekoapi/v3",
            credentials={},
        )
    return None


def _advisory_entries():
    raw = json.loads((CONFIG / "service_advisories.json").read_text(encoding="utf-8"))
    for environment, entries in raw.items():
        if environment.startswith("_") or not isinstance(entries, dict):
            continue
        for path, entry in entries.items():
            if entry.get("fallback_url"):
                yield f"{environment}{path}", entry["fallback_url"]


@pytest.mark.parametrize("name,url", list(_advisory_entries()))
def test_a_fallback_url_satisfies_our_own_url_rules(name, url, registry):
    """The URL we send a partner must be one this engine would not correct.

    Ours read `https://api.eko.in/ekoicici/v3/...` with **no port**, and
    `URL.PORT` reports a missing 25002 as a fault on every production request --
    so the reply would have contained, a few lines apart, an instruction to add
    the port and a URL without it.
    """
    profile = _profile_for(url)
    assert profile is not None, f"{name}: fallback_url names neither environment"
    context = build_context(
        request=NormalizedRequest.build(url=url, method="POST"),
        profile=profile,
        registry=registry,
    )
    result = diagnose(context, registry_for(profile.name))
    offending = [
        issue.rule_id
        for issue in result.issues
        if issue.rule_id in {"URL.HOST", "URL.PORT", "URL.API_VERSION", "URL.MALFORMED"}
    ]
    assert offending == [], f"{name}: our own rules would correct this URL ({offending})"


_CURL_URL = re.compile(r"curl[^\n]*?'(https://[^']+)'")


def _fallback_curls():
    raw = json.loads((CONFIG / "service_advisories.json").read_text(encoding="utf-8"))
    for environment, entries in raw.items():
        if environment.startswith("_") or not isinstance(entries, dict):
            continue
        for path, entry in entries.items():
            if entry.get("fallback_curl"):
                yield f"{environment}{path}", entry


@pytest.mark.parametrize("name,entry", list(_fallback_curls()))
def test_the_url_inside_a_fallback_command_satisfies_our_own_url_rules(name, entry, registry):
    """Same check as `fallback_url`, on the string the partner actually copies.

    The command is what they paste into a terminal; the bare `fallback_url`
    beside it is not printed when a command is present. Checking only the field
    that is not shown is checking the wrong string.
    """
    found = _CURL_URL.search(entry["fallback_curl"])
    assert found, f"{name}: no quoted https URL in fallback_curl"
    url = found.group(1)
    assert url == entry["fallback_url"], (
        f"{name}: fallback_curl calls {url}, fallback_url says {entry['fallback_url']}"
    )
    profile = _profile_for(url)
    assert profile is not None, f"{name}: fallback_curl names neither environment"
    context = build_context(
        request=NormalizedRequest.build(url=url, method=entry["fallback_method"]),
        profile=profile,
        registry=registry,
    )
    result = diagnose(context, registry_for(profile.name))
    offending = [
        issue.rule_id
        for issue in result.issues
        if issue.rule_id in {"URL.HOST", "URL.PORT", "URL.API_VERSION", "URL.MALFORMED"}
    ]
    assert offending == [], f"{name}: our own rules would correct this URL ({offending})"


@pytest.mark.parametrize("name,entry", list(_fallback_curls()))
def test_no_fallback_command_carries_an_auth_key_header(name, entry):
    """The one header that must never appear in a command we hand a partner.

    No documented API takes it, and the value behind it is the key a
    `secret-key` is derived from. The builder strips it from every corrected
    command; a hand-written command in this file bypasses the builder entirely,
    so the same rule is asserted against the config.
    """
    assert "auth-key" not in entry["fallback_curl"].lower(), name


def test_every_advisory_carries_a_since_date():
    """A stale advisory silently suppresses drafts for a healthy endpoint, and
    the only thing that makes staleness visible is a date."""
    raw = json.loads((CONFIG / "service_advisories.json").read_text(encoding="utf-8"))
    for environment, entries in raw.items():
        if environment.startswith("_") or not isinstance(entries, dict):
            continue
        for path, entry in entries.items():
            assert entry.get("since"), f"{environment}{path} has no `since`"


# -- release readiness ------------------------------------------------------
def test_every_rule_has_an_authority_entry():
    """The table in `test_authority.py` is the contract. Re-asserted here so
    the release check is one file rather than a habit."""
    from tests.unit.test_authority import DECLARED

    live = set(registry_for("staging").rule_ids()) | set(
        registry_for("production").rule_ids()
    )
    assert live <= set(DECLARED), sorted(live - set(DECLARED))


def test_every_refusal_code_the_drafter_can_emit_has_a_meaning():
    """Read out of `drafter.py`, not from a list somebody remembered.

    `refused_production` had no `MEANINGS` entry for months because the outcome
    was believed dead, so the operator log printed "no description recorded for
    this outcome" on a live refusal path.
    """
    import ast

    from app.observability.runlog import MEANINGS

    source = Path("app/drafting/drafter.py").read_text(encoding="utf-8")
    codes = {
        node.value.value
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.keyword)
        and node.arg == "refusal_code"
        and isinstance(node.value, ast.Constant)
        and isinstance(node.value.value, str)
        and node.value.value
    }
    assert codes, "no refusal codes found — has the drafter changed shape?"
    missing = sorted(code for code in codes if f"refused_{code}" not in MEANINGS)
    assert missing == [], missing


def test_every_rule_that_can_fire_has_a_golden_case():
    """A rule with no golden case is a rule whose output nobody has read.

    The exceptions are listed by name and each has a reason: a rule that only
    fires on an input the golden harness cannot express, or one whose entire
    behaviour is a refusal covered by a unit test.
    """
    covered = _rules_appearing_in_a_golden_file()
    live = set(registry_for("staging").rule_ids()) | set(
        registry_for("production").rule_ids()
    )
    #: Rules deliberately without a golden case, and why. Three, and each
    #: reason is a fact about the harness rather than a shrug.
    exempt = {
        # Fires only where a **reviewed** `config/field_expectations.json` is
        # loaded. The golden harness builds its registry with `from_bundle`,
        # which deliberately carries no expectation table, so a case here would
        # be asserting on a file the harness does not read.
        # `test_field_expectations.py` covers the rule against a real table.
        "PAYLOAD.FIELD_SHAPE",
        # All three read `config/endpoint_field_values.json`, and are exempt for
        # exactly the reason above: `from_bundle` carries no value table either,
        # so a golden case would assert on a file the harness does not read.
        # `test_field_values.py` covers all three against a real table --
        # including the `refused_our_end` refusal, which is most of the point of
        # the second one.
        "PAYLOAD.KNOWN_VALUE",
        "PAYLOAD.DOCUMENTED_EXAMPLE_REJECTED",
        "PAYLOAD.ALSO_CHECK",
        # Both need an advisory registry, and `build_context` in the harness is
        # called without one -- on purpose: a golden file must not change when
        # somebody edits a short-lived hand-maintained outage list.
        # `test_advisories.py` and `test_guide_layer.py` cover each end to end,
        # including the `refused_our_end` refusal that is most of their point.
        "SERVICE.ADVISORY",
        # Unreachable against the pinned bundle, and measured rather than
        # assumed: **zero** of the 101 documented endpoints require a header
        # that is not one of the three credentials or `Content-Type`, and the
        # rule skips all four by design because the AUTH rules and
        # `HEADER.CONTENT_TYPE` own them. A golden case would have to invent a
        # documented header, which is a case about the fixture rather than
        # about the platform. `test_the_required_header_rule_is_currently_
        # unreachable` below is what keeps that claim true.
        "HEADER.REQUIRED",
    }
    uncovered = sorted(live - covered - exempt)
    assert uncovered == [], (
        f"{uncovered} can fire and no golden case reads its output. Add a case, or "
        "add it to `exempt` above with the reason."
    )


def test_the_required_header_rule_is_currently_unreachable():
    """The measurement behind `HEADER.REQUIRED`'s exemption above.

    It is exempt because no documented endpoint requires a header it would
    report on -- not because nobody got round to a case. The moment the bundle
    documents one, this fails and the exemption has to go.
    """
    from app.diagnosis.rules.headers import (
        _CONTENT_TYPE,
        _CREDENTIAL_HEADERS,
        _canonical,
    )

    registry = EndpointRegistry.load("knowledge/eps_bundle.json")
    reportable = [
        (spec.slug, header.name)
        for spec in registry.endpoints()
        for header in spec.required_headers()
        if _canonical(header.name) != _CONTENT_TYPE
        and _canonical(header.name) not in _CREDENTIAL_HEADERS
    ]
    assert reportable == [], (
        "the bundle now documents a required header HEADER.REQUIRED would report on; "
        "remove its exemption and give it a golden case"
    )


def _rules_appearing_in_a_golden_file() -> set[str]:
    """Every rule id that shows up in a committed golden file.

    Read from the files rather than from `expect_rules`, which is only the
    *declared* intent of a case: several rules are exercised by a case built
    for something else, and counting only the declaration understated coverage
    by eleven rules and would have pushed each of them onto an exemption list.
    """
    seen: set[str] = set()
    for path in sorted(Path("tests/golden/cases").glob("*.json")):
        payload = json.loads(path.read_text(encoding="utf-8"))
        for section in ("issues", "checks"):
            for entry in payload.get(section, []):
                seen.add(entry["rule_id"])
    return seen


def test_the_exempt_list_holds_no_rules_that_no_longer_exist():
    """An exemption for a deleted rule reads as coverage and provides none."""
    import inspect

    source = inspect.getsource(test_every_rule_that_can_fire_has_a_golden_case)
    live = set(registry_for("staging").rule_ids()) | set(
        registry_for("production").rule_ids()
    )
    # Only the rule-id literals: a docstring line also starts with a quote and
    # contains a full stop, and scraping those made this assert about English
    # rather than about rule ids.
    named = set(re.findall(r'^\s*"([A-Z][A-Z_]*\.[A-Z_]+)",\s*$', source, re.MULTILINE))
    assert named <= live, sorted(named - live)


# -- determinism across processes -------------------------------------------
def test_a_diagnosis_equals_itself(registry, profile):
    request = make_request()
    first = diagnose(build_context(request=request, profile=profile, registry=registry))
    second = diagnose(build_context(request=request, profile=profile, registry=registry))
    assert first.to_json() == second.to_json()


@pytest.mark.parametrize("seed", ["0", "1", "12345"])
def test_the_golden_suite_is_byte_identical_across_hash_seeds(seed):
    """In a **separate process**, because `PYTHONHASHSEED` is fixed at start-up.

    A set or dict iteration order leaking into the output is invisible in one
    process and is exactly what a golden file cannot tolerate: the diff would
    read as a behaviour change on somebody else's machine.
    """
    completed = subprocess.run(
        [sys.executable, "-m", "pytest", "tests/golden", "-q", "--no-header"],
        env={"PYTHONHASHSEED": seed, "PATH": "/usr/bin:/bin"},
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed.returncode == 0, completed.stdout[-4000:]


def test_the_docs_version_names_the_bundle_and_the_reviewed_config():
    """A diagnosis states the knowledge it was produced against.

    It was `<bundle>+<guide>` while a Guide entry could resolve an endpoint, then
    the bundle alone once the Guide was deleted (2026-09-21) -- which left out the
    four reviewed config files that also change verdicts (M3). `<bundle>+<config>`
    now, and the second half is never the Guide's."""
    from app.apidocs.registry import config_digest

    registry = EndpointRegistry.load("knowledge/eps_bundle.json")
    bundle, _, config = registry.docs_version.partition("+")
    assert bundle and "guide" not in registry.docs_version.lower()
    assert config == config_digest()
    assert re.fullmatch(r"[0-9a-f]{8}", config)


def test_a_reviewed_config_change_moves_the_version(tmp_path):
    """Flipping one entry used to change every reply and no recorded version."""
    import shutil

    from app.apidocs.registry import config_digest

    names = (
        "field_expectations.json",
        "endpoint_field_values.json",
        "path_aliases.json",
        "production_status_codes.json",
    )
    for name in names:
        shutil.copy(Path("config") / name, tmp_path / name)
    paths = tuple(tmp_path / name for name in names)
    before = config_digest(paths)

    reformatted = json.loads((tmp_path / names[0]).read_text(encoding="utf-8"))
    (tmp_path / names[0]).write_text(json.dumps(reformatted, indent=4), encoding="utf-8")
    assert config_digest(paths) == before, "reformatting is not a knowledge change"

    data = json.loads((tmp_path / names[2]).read_text(encoding="utf-8"))
    data["_touched_by_test"] = True
    (tmp_path / names[2]).write_text(json.dumps(data), encoding="utf-8")
    assert config_digest(paths) != before


def test_the_production_profile_is_the_one_the_guide_documents():
    """Port 25002 and `/ekoicici/v3`, from all four Integration Guide title
    blocks. Pinned because the advisory test above builds a real URL from it."""
    profile = make_prod_profile()
    assert isinstance(profile, ProductionFoundation)
    assert profile.base_url() == "https://api.eko.in:25002/ekoicici/v3"


def test_the_auth_headers_are_declared_once():
    """Three literal `--header` flags, in one place.

    `rules/payload.py` carried a byte-identical copy of `commands.AUTH_HEADERS`
    inline until 2026-09-22. Three strings in two files is a change that updates
    one of them and leaves the other emitting a command the partner cannot run —
    the unrunnable-corrected-command failure this codebase has recorded several
    times, arriving by a different route.

    Scoped to the rendered flag form. `app/curlgen/reference.py` holds the same
    three header *names* as `(name, value)` pairs, which is a different shape for
    a different job and deliberately not shared.
    """
    from pathlib import Path as _Path

    flag = "--header 'developer_key: <your developer_key>'"
    owners = [
        path
        for path in _Path("app").rglob("*.py")
        if flag in path.read_text(encoding="utf-8")
    ]
    assert owners == [_Path("app/diagnosis/rules/commands.py")], (
        f"the rendered auth-header flags appear in {[str(p) for p in owners]} — "
        "they belong to commands.AUTH_HEADERS alone"
    )
