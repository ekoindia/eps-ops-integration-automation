"""`gate.decide` -- the one execution authorisation.

Mutation-minded: the matrix below walks **every** policy entry against every
environment, profile and switch, and compares the gate with an oracle written
independently of it. Inverting any single condition in `decide` -- `is FREE` to
`is not FREE`, `in environments` to `not in` -- makes at least one row disagree.
"""

from __future__ import annotations

import inspect
import itertools
from dataclasses import fields, replace

import pytest

from app.domain.enums import BillingClass, DetectedEnvironment, SideEffect
from app.execution import gate
from app.execution.gate import BLOCK_MEANINGS, ProbeBlock, ProbeFacts, decide
from app.execution.policy import PolicyEntry, load

REAL = load()

FREE_GET = PolicyEntry(
    method="GET",
    path="/tools/reference/banks",
    billing=BillingClass.FREE,
    side_effect=SideEffect.NONE,
    reviewed=True,
    retry_safe=True,
    environments=frozenset({"staging", "production"}),
)

ALLOWED = ProbeFacts(
    armed=True,
    production_armed=True,
    has_state_store=True,
    distinct_calls=1,
    endpoint_known=True,
    endpoint_from_prose=False,
    method_matches=True,
    our_end_advisory=False,
    entry=FREE_GET,
    detected=DetectedEnvironment.STAGING,
    from_statement=False,
    profile_name="staging",
    partner_identified=False,
    foreign_credential=False,
    credentials_available=True,
    missing_inputs=(),
    ocr_inputs=(),
    budget_remaining=5,
)


def test_the_baseline_facts_are_allowed():
    decision = decide(ALLOWED)
    assert decision.allowed and decision.block is None


@pytest.mark.parametrize(
    ("change", "block"),
    [
        ({"armed": False}, ProbeBlock.NOT_ARMED),
        ({"has_state_store": False}, ProbeBlock.NO_STATE_STORE),
        ({"distinct_calls": 2}, ProbeBlock.MULTI_CALL),
        ({"endpoint_known": False}, ProbeBlock.ENDPOINT_UNRESOLVED),
        ({"endpoint_from_prose": True}, ProbeBlock.ENDPOINT_FROM_TEXT),
        ({"method_matches": False}, ProbeBlock.METHOD_MISMATCH),
        ({"our_end_advisory": True}, ProbeBlock.OUR_END_ADVISORY),
        ({"entry": None}, ProbeBlock.POLICY_MISSING),
        ({"entry": replace(FREE_GET, reviewed=False)}, ProbeBlock.POLICY_UNREVIEWED),
        ({"entry": replace(FREE_GET, billing=BillingClass.CHARGED)}, ProbeBlock.BILLING_CHARGED),
        ({"entry": replace(FREE_GET, billing=BillingClass.UNKNOWN)}, ProbeBlock.BILLING_UNKNOWN),
        ({"entry": replace(FREE_GET, side_effect=SideEffect.MONEY)}, ProbeBlock.SIDE_EFFECT),
        (
            {"entry": replace(FREE_GET, side_effect=SideEffect.EXTERNAL_MESSAGE)},
            ProbeBlock.SIDE_EFFECT,
        ),
        ({"entry": replace(FREE_GET, side_effect=SideEffect.UNKNOWN)}, ProbeBlock.SIDE_EFFECT),
        ({"detected": DetectedEnvironment.UNKNOWN}, ProbeBlock.ENVIRONMENT_UNKNOWN),
        ({"from_statement": True}, ProbeBlock.ENVIRONMENT_FROM_STATEMENT),
        ({"profile_name": "production"}, ProbeBlock.ENVIRONMENT_MISMATCH),
        (
            {"entry": replace(FREE_GET, environments=frozenset({"production"}))},
            ProbeBlock.ENVIRONMENT_NOT_PERMITTED,
        ),
        ({"foreign_credential": True}, ProbeBlock.FOREIGN_CREDENTIAL),
        ({"credentials_available": False}, ProbeBlock.CREDENTIALS_UNAVAILABLE),
        ({"missing_inputs": ("ifsc",)}, ProbeBlock.MISSING_INPUT),
        ({"ocr_inputs": ("ifsc",)}, ProbeBlock.MISSING_INPUT_OCR),
        ({"budget_remaining": 0}, ProbeBlock.BUDGET_EXHAUSTED),
    ],
)
def test_each_refusal_is_named(change, block):
    decision = decide(replace(ALLOWED, **change))
    assert not decision.allowed and decision.block is block


PRODUCTION = replace(
    ALLOWED,
    detected=DetectedEnvironment.PRODUCTION,
    profile_name="production",
    partner_identified=True,
)


def test_production_is_allowed_only_with_every_production_condition():
    assert decide(PRODUCTION).allowed
    blocked = decide(replace(PRODUCTION, production_armed=False))
    assert blocked.block is ProbeBlock.PRODUCTION_NOT_ARMED
    unresolved = decide(replace(PRODUCTION, partner_identified=False))
    assert unresolved.block is ProbeBlock.PARTNER_UNRESOLVED


def test_every_block_has_an_operator_sentence():
    assert set(BLOCK_MEANINGS) == set(ProbeBlock)
    for block, sentence in BLOCK_MEANINGS.items():
        assert sentence and sentence.lower() != block.lower().replace("_", " ")


def _oracle(entry: PolicyEntry, facts: ProbeFacts) -> bool:
    """Written from the owner's rule, not from `decide`."""
    environment = {
        DetectedEnvironment.STAGING: "staging",
        DetectedEnvironment.PRODUCTION: "production",
    }.get(facts.detected)
    return (
        facts.armed
        and entry.reviewed is True
        and entry.billing is BillingClass.FREE
        and entry.side_effect is SideEffect.NONE
        and environment is not None
        and not facts.from_statement
        and environment == facts.profile_name
        and environment in entry.environments
        and (environment != "production" or facts.production_armed)
    )


def test_the_gate_agrees_with_the_owner_rule_for_every_entry_and_switch():
    """The mutation net. 101 entries x every environment and switch."""
    rows = 0
    for entry, reviewed, detected, profile_name, armed, production_armed, stated in (
        itertools.product(
            REAL.entries.values(),
            (True, False),
            tuple(DetectedEnvironment),
            ("staging", "production"),
            (True, False),
            (True, False),
            (True, False),
        )
    ):
        opened = replace(
            entry,
            reviewed=reviewed,
            environments=frozenset({"staging", "production"}),
        )
        facts = replace(
            ALLOWED,
            entry=opened,
            detected=detected,
            profile_name=profile_name,
            armed=armed,
            production_armed=production_armed,
            from_statement=stated,
            partner_identified=True,
        )
        assert decide(facts).allowed is _oracle(opened, facts), (entry.key, facts)
        rows += 1
    assert rows == 75 * 2 * 3 * 2 * 2 * 2 * 2


def test_no_charged_entry_is_ever_allowed_whatever_else_is_true():
    charged = [e for e in REAL.entries.values() if e.billing is BillingClass.CHARGED]
    assert len(charged) == 40
    for entry in charged:
        forced = replace(
            entry,
            reviewed=True,
            side_effect=SideEffect.NONE,
            environments=frozenset({"staging", "production"}),
        )
        for detected, name in (
            (DetectedEnvironment.STAGING, "staging"),
            (DetectedEnvironment.PRODUCTION, "production"),
        ):
            decision = decide(replace(PRODUCTION, entry=forced, detected=detected,
                                      profile_name=name))
            assert decision.block is ProbeBlock.BILLING_CHARGED, entry.key


def test_the_gate_reads_nothing_a_model_or_a_partner_command_could_supply():
    """Its one input is `ProbeFacts`, and none of its fields is text."""
    assert list(inspect.signature(decide).parameters) == ["facts"]
    names = {f.name for f in fields(ProbeFacts)}
    for forbidden in ("curl", "draft", "llm", "text", "body", "response", "command"):
        assert not any(forbidden in name for name in names), forbidden


def test_the_gate_imports_no_io():
    source = inspect.getsource(gate)
    for module in ("urllib", "socket", "sqlite3", "app.llm", "app.drafting", "time", "datetime"):
        assert f"import {module}" not in source and f"from {module}" not in source
