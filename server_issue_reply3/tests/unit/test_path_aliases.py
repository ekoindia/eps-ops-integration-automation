"""A retired path must resolve, and must never displace a documented one.

`config/path_aliases.json` exists because the published bundle has no
previous-path concept and `docs/API_Integration_Guide.txt` -- which had one for
27 endpoints -- was deleted on 2026-09-21. Without it a partner on an old URL
resolves to no endpoint, which silently switches off the method check and every
payload check: a visibly thinner reply, for a reason nothing in the reply says.

Two properties carry the risk, and both are asserted here:

* **An alias can never shadow a documented path.** It is consulted only after an
  exact, case-insensitive and template match have all missed, so a wrong entry
  cannot change the answer for any path the bundle carries. Asserted over *every*
  documented path, not a sample.
* **Every reviewed `to` is a real documented path.** The loader cannot check
  this -- it has no registry -- so a typo would otherwise resolve to nothing and
  look exactly like no alias at all.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.apidocs import path_aliases
from app.apidocs.registry import EndpointRegistry, _normalise_path

BUNDLE = "knowledge/eps_bundle.json"
CONFIG = Path("config/path_aliases.json")
RAW = json.loads(CONFIG.read_text(encoding="utf-8"))
REGISTRY = EndpointRegistry.load(BUNDLE)
TABLE = REGISTRY.path_aliases


def test_the_table_loaded_and_is_not_empty():
    assert len(TABLE) >= 1


def test_a_missing_file_means_no_aliases(tmp_path):
    """Exactly how this behaved before the file existed."""
    assert len(path_aliases.load(tmp_path / "absent.json")) == 0


def test_a_malformed_file_fails_loudly(tmp_path):
    """A silently empty table would restore the thin-reply failure with nothing
    to show for it."""
    broken = tmp_path / "path_aliases.json"
    broken.write_text("{not json", encoding="utf-8")
    with pytest.raises(json.JSONDecodeError):
        path_aliases.load(broken)


@pytest.mark.parametrize(
    "alias",
    [a for a in RAW["aliases"] if a["reviewed"]],
    ids=lambda a: a["from"],
)
def test_every_reviewed_alias_points_at_a_documented_path(alias):
    """The loader has no registry and cannot check this itself. A typo here
    resolves to nothing and is indistinguishable from having no alias."""
    assert REGISTRY.resolve_path(alias["to"]), (
        f"{alias['to']} is not a documented path — the alias from {alias['from']} "
        "resolves to nothing"
    )


@pytest.mark.parametrize(
    "alias",
    [a for a in RAW["aliases"] if a["reviewed"]],
    ids=lambda a: a["from"],
)
def test_every_reviewed_alias_resolves_to_a_usable_contract(alias):
    """Resolving is the point only because it hands the rules a method and a
    parameter set. An endpoint with neither would resolve and change nothing."""
    found = REGISTRY.resolve_path(alias["from"])
    assert found, f"{alias['from']} did not resolve"
    spec = found[0]
    assert spec.method, f"{alias['from']} resolved to an endpoint with no method"
    assert spec.path == _normalise_path(alias["to"])


def test_an_unreviewed_alias_is_inert():
    """The gate, asserted rather than assumed. `fetch-passport` is deliberately
    unreviewed: 'Fetch Passport' and 'Passport Application Validation' are
    plausibly different calls and nobody has confirmed it."""
    unreviewed = [a["from"] for a in RAW["aliases"] if not a["reviewed"]]
    assert unreviewed, "this test is vacuous unless something is actually unreviewed"
    for retired in unreviewed:
        assert TABLE.documented_for(_normalise_path(retired)) is None


def test_no_alias_shadows_a_documented_path():
    """The safety property -- tested against a **synthetic colliding alias**,
    because the real map cannot exercise it.

    The first cut of this test walked every documented path and asserted it
    still resolved to itself. It passed with the alias lookup moved to the front
    of `resolve_path`, which is the exact regression it was written to catch:
    no real alias has a `from` that is also a documented path, so reordering
    changed no answer and the assertion never fired. A guard that cannot fail on
    today's data is not a guard.

    So the collision is manufactured. `/tools/kyc/fetch-pan` is a real documented
    path; an alias pointing it somewhere else must lose to the bundle.
    """
    real = REGISTRY.endpoints()[0]
    victim = _normalise_path("/tools/kyc/fetch-pan")
    assert REGISTRY.resolve_path(victim), "premise: fetch-pan is documented"

    hijacked = EndpointRegistry.load(BUNDLE)
    hijacked.path_aliases = path_aliases.PathAliasTable(
        {victim: path_aliases.PathAlias(victim, real.path, "synthetic collision")}
    )

    found = hijacked.resolve_path(victim)
    assert found, "the documented path stopped resolving entirely"
    assert found[0].path == victim, (
        f"an alias displaced a documented path: {victim} resolved to "
        f"{found[0].path}. `resolve_path` must consult aliases LAST."
    )


def test_every_documented_path_still_resolves_to_itself():
    """The same property over the real map. Weak on its own -- see the test
    above for why -- but it is what catches an alias added tomorrow whose `from`
    collides with a path the bundle already carries."""
    for spec in REGISTRY.endpoints():
        found = REGISTRY.resolve_path(spec.path)
        assert found and spec.path in {hit.path for hit in found}, (
            f"{spec.path} no longer resolves to itself"
        )


def test_an_alias_target_is_never_itself_retired():
    """A -> B -> C would need a second hop that `resolve_path` deliberately does
    not make. Keeping the map one-hop means it cannot loop or drift."""
    retired = {_normalise_path(a["from"]) for a in RAW["aliases"] if a["reviewed"]}
    for alias in (a for a in RAW["aliases"] if a["reviewed"]):
        assert _normalise_path(alias["to"]) not in retired, (
            f"{alias['to']} is both an alias target and a retired path"
        )


@pytest.mark.parametrize("path", RAW["_absent_from_the_bundle"]["paths"])
def test_the_absent_list_really_is_absent(path):
    """The list is the evidence behind the MCP ask in
    `config/business_rules.json`. If the bundle gains one, this fails and the
    path should move out of the list and into `aliases`."""
    assert not REGISTRY.resolve_path(path), (
        f"{path} now resolves — the bundle has gained it, so move it out of "
        "_absent_from_the_bundle and give it an alias entry"
    )


def test_every_reviewed_entry_says_why():
    for alias in RAW["aliases"]:
        assert alias.get("why"), f"{alias['from']} does not say why"


def test_a_retired_path_carrying_a_value_resolves():
    """The v1 Get User's Services path writes the agent code into the path as
    `user_code:<code>`. Web Horizon called it on 2026-10-19 and the thread was
    withheld as unplaced, though the response was Get User's Services' own."""
    found = REGISTRY.resolve_path("/user/services/user_code:225661010")
    assert [spec.slug for spec in found] == ["get-user-services"]


@pytest.mark.parametrize(
    "path",
    [
        "/user/services/user_code:225661010/extra",
        "/user/services/225661010",
        "/user/services/user_code:",
    ],
)
def test_a_value_placeholder_never_spans_a_segment_or_matches_empty(path):
    """Same bound as the bundle's own templates: a placeholder is one non-empty
    run inside one segment, so it cannot claim a deeper or a different path."""
    assert not REGISTRY.resolve_path(path)


def test_a_templated_alias_never_shadows_a_documented_path(tmp_path):
    """Templated entries are tried after the exact ones, and both after every
    documented match, so a pattern that happens to cover a documented path loses."""
    config = tmp_path / "path_aliases.json"
    config.write_text(
        json.dumps(
            {
                "aliases": [
                    {
                        "from": "/tools/kyc/{anything}",
                        "to": "/user/account/services",
                        "reviewed": True,
                        "why": "synthetic, covers every KYC path",
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    hijacked = EndpointRegistry.load(BUNDLE)
    hijacked.path_aliases = path_aliases.load(config, normalise=_normalise_path)
    assert hijacked.resolve_path("/tools/kyc/fetch-pan")[0].path == "/tools/kyc/fetch-pan"
    assert hijacked.resolve_path("/tools/kyc/not-a-real-one")[0].slug == "get-user-services"
