"""`config/business_rules.json` must describe the code, not a memory of it.

The register exists because deleting `docs/API_Integration_Guide.txt` left a
handful of facts true, still stated to partners, and backed by nothing anybody
can open. A register that drifts from the constants it describes would be worse
than no register: it would look like provenance while pointing at a value the
code stopped holding.

So three properties are asserted here, and the second is the one with teeth:

1. every entry is complete and honest about what established it;
2. every entry naming a module constant **matches that constant**;
3. every entry claiming the bundle does not carry the fact is **checked against
   the bundle** -- so when the MCP absorbs one, this suite says so and the entry
   can be deleted rather than quietly outliving its reason.
"""

from __future__ import annotations

import importlib
import json
from pathlib import Path

import pytest

from app.apidocs import business_rules
from app.config.settings import Settings

CONFIG = Path("config")
REGISTER = business_rules.load()


def test_the_register_loads_and_is_not_empty():
    assert len(REGISTER) >= 1
    assert REGISTER.by_id("aeps_ekyc_wadh") is not None


def test_a_missing_file_is_not_an_error(tmp_path):
    """Provenance is documentation. A checkout without it still diagnoses."""
    assert len(business_rules.load(tmp_path / "absent.json")) == 0


def test_a_malformed_file_fails_loudly(tmp_path):
    """The opposite case: somebody edited it and the register is now silently
    smaller than they think."""
    broken = tmp_path / "business_rules.json"
    broken.write_text("{not json", encoding="utf-8")
    with pytest.raises(json.JSONDecodeError):
        business_rules.load(broken)


def test_every_id_is_unique():
    ids = [rule.id for rule in REGISTER.rules]
    assert len(ids) == len(set(ids))


@pytest.mark.parametrize("rule", REGISTER.rules, ids=lambda r: r.id)
def test_every_entry_carries_its_provenance(rule):
    assert rule.id and rule.fact and rule.lives_in
    assert rule.established_by, f"{rule.id} says nothing about what established it"
    # A date where one is known, and an explicit admission where it is not.
    # Inventing dates would make the register less trustworthy, not more.
    assert rule.established_on or rule.predates_the_deletion, (
        f"{rule.id} has neither a date nor an admission that it predates the deletion"
    )


@pytest.mark.parametrize("rule", REGISTER.rules, ids=lambda r: r.id)
def test_every_entry_points_at_something_real(rule):
    """`lives_in` names a file that exists -- a register pointing at a deleted
    module is exactly the failure this file was written to stop."""
    head = rule.lives_in.split("::", 1)[0].split(" ", 1)[0]
    for candidate in head.split(","):
        candidate = candidate.strip()
        if candidate.endswith((".py", ".json")):
            assert Path(candidate).exists(), f"{rule.id} points at a missing {candidate}"


@pytest.mark.parametrize(
    "rule",
    [r for r in REGISTER.rules if r.bindable],
    ids=lambda r: r.id,
)
def test_the_register_matches_the_constant(rule):
    """The teeth. A register that says the wadh is X while the rule holds Y is
    worse than no register."""
    module_name, symbol = rule.bindable
    module = importlib.import_module(module_name)
    assert hasattr(module, symbol), f"{module_name} no longer defines {symbol}"
    assert getattr(module, symbol) == rule.value, (
        f"{rule.id}: the register says {rule.value!r}, {module_name}.{symbol} holds "
        f"{getattr(module, symbol)!r}"
    )


def test_the_ports_match_the_settings_defaults(tmp_path):
    """The two port entries are prose-bound rather than symbol-bound, so they are
    checked against what `Settings` actually defaults to."""
    from tests.unit.test_api import env_mapping

    mapping = env_mapping(tmp_path)
    for key in ("STAGING_BASE_PORT", "PRODUCTION_BASE_PORT"):
        mapping.pop(key, None)
    settings = Settings.from_mapping(mapping)

    assert REGISTER.by_id("staging_base_port").value == str(
        settings.staging_profile().base_port
    )
    assert REGISTER.by_id("production_base_port").value == str(
        settings.production_profile().base_port
    )


def test_the_bundle_still_carries_the_wadh_in_prose():
    """The premise, checked rather than asserted -- and it failed first time.

    This entry was written claiming the eKYC `wadh` was Guide-only, because
    `biometric.py` says so and so does `CLAUDE.md`. The check below found it in
    the published bundle: not as a structured field, but in the prose
    `description` of `aeps-fingpay-biometric-ekyc`, on an endpoint that carries a
    `docsUrl`. The register now records that, and `mcp_ask` is false because
    there is nothing to ask for.

    Kept pointing the other way so the fact stays honest: if a bundle refresh
    ever drops the sentence, the value becomes genuinely unsourced and this says
    so.
    """
    rule = REGISTER.by_id("aeps_ekyc_wadh")
    assert rule is not None
    assert rule.mcp_ask is False, "the bundle carries it; there is nothing to ask for"

    bundle = json.loads(Path("knowledge/eps_bundle.json").read_text(encoding="utf-8"))
    ekyc = [
        api
        for api in bundle["bundle"]["apis"]
        if api["slug"] == "aeps-fingpay-biometric-ekyc"
    ]
    assert ekyc, "aeps-fingpay-biometric-ekyc is no longer in the bundle"
    assert rule.value in ekyc[0].get("description", ""), (
        "the bundle no longer documents the eKYC wadh in its endpoint description — "
        "the value is now genuinely unsourced, so set `mcp_ask` true on the "
        "`aeps_ekyc_wadh` entry and raise it with the bundle owners"
    )


def test_the_status_code_file_it_names_is_still_there():
    """`production_transaction_status_codes` deliberately keeps its own file
    rather than folding its table in here. The register has to know that file
    still exists, and that it still holds the eight codes it claims."""
    rule = REGISTER.by_id("production_transaction_status_codes")
    assert rule is not None
    table = json.loads((CONFIG / "production_status_codes.json").read_text(encoding="utf-8"))
    assert {code["code"] for code in table["codes"]} == {
        97,
        319,
        346,
        461,
        1259,
        1295,
        1297,
        1714,
    }
