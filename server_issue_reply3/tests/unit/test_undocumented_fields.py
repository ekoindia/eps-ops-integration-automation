"""I2 and I3 — how `PAYLOAD.UNDOCUMENTED_FIELD` findings reach a reply.

From one live daily-KYC reply: thirteen "is not one of the parameters
documented for this endpoint" bullets, each at the weight of the real cause,
one of them about `wadh` -- the field fix #1 of the same reply had just told
the partner to send.
"""

from __future__ import annotations

from app.diagnosis.aggregation import (
    UNDOCUMENTED_GROUP,
    UNDOCUMENTED_INDIVIDUALLY,
    _collapse_undocumented,
    _drop_owned_undocumented,
)
from app.diagnosis.engine import diagnose
from app.diagnosis.models import Issue
from app.domain.enums import (
    Confidence,
    IssueCategory,
    IssueCode,
    RuleAuthority,
    ValidationStatus,
)
from app.domain.models import EvidenceRef
from tests.conftest import good_body, make_context, make_request


def _issue(rule_id: str, field_name: str) -> Issue:
    return Issue(
        issue_code=IssueCode.UNDOCUMENTED_FIELD,
        category=IssueCategory.PAYLOAD,
        field_name=field_name,
        status=ValidationStatus.INVALID,
        rule_id=rule_id,
        authority=RuleAuthority.DOCUMENTATION,
        confidence=Confidence.LIKELY,
        evidence_reference=EvidenceRef.absent(),
        provided_value=field_name,
    )


class TestAFieldAnotherFindingOwns:
    def test_is_not_also_called_undocumented(self):
        issues = [
            _issue("PAYLOAD.WADH", "wadh"),
            _issue("PAYLOAD.UNDOCUMENTED_FIELD", "wadh"),
            _issue("PAYLOAD.UNDOCUMENTED_FIELD", "email"),
        ]
        kept = _drop_owned_undocumented(issues)
        assert [(i.rule_id, i.field_name) for i in kept] == [
            ("PAYLOAD.WADH", "wadh"),
            ("PAYLOAD.UNDOCUMENTED_FIELD", "email"),
        ]

    def test_the_owning_finding_is_never_dropped(self):
        issues = [_issue("PAYLOAD.TYPE", "category"), _issue("PAYLOAD.UNDOCUMENTED_FIELD", "x")]
        assert _drop_owned_undocumented(issues)[0].rule_id == "PAYLOAD.TYPE"


class TestManyUndocumentedFields:
    def test_a_few_stay_one_bullet_each(self):
        names = [f"f{n}" for n in range(UNDOCUMENTED_INDIVIDUALLY)]
        issues = [_issue("PAYLOAD.UNDOCUMENTED_FIELD", n) for n in names]
        assert _collapse_undocumented(issues) == issues

    def test_past_the_threshold_they_become_one(self):
        names = ["account", "email", "ifsc", "modelname", "shop_type"]
        issues = [_issue("PAYLOAD.UNDOCUMENTED_FIELD", n) for n in names]
        issues.append(_issue("PAYLOAD.TYPE", "category"))
        out = _collapse_undocumented(issues)
        group = [i for i in out if i.rule_id == "PAYLOAD.UNDOCUMENTED_FIELD"]
        assert len(group) == 1
        assert group[0].field_name == UNDOCUMENTED_GROUP
        assert all(name in group[0].explanation for name in names)
        assert group[0].confidence is Confidence.LIKELY, "never confident about our snapshot"
        assert any(i.rule_id == "PAYLOAD.TYPE" for i in out), "other findings untouched"

    def test_end_to_end_a_reused_onboarding_payload_is_one_finding(self, registry, profile):
        """The live shape: an onboarding body sent to a call that documents few
        of its fields."""
        body = good_body()
        body.update(
            {
                "account": "1234567890",
                "email": "agent@example.com",
                "ifsc": "SBIN0000001",
                "modelname": "MANTRA",
                "shop_type": "1",
                "office_address": "x",
            }
        )
        result = diagnose(make_context(registry, profile, make_request(body=body)))
        undocumented = result.by_rule("PAYLOAD.UNDOCUMENTED_FIELD")
        assert len(undocumented) == 1
        assert undocumented[0].field_name == UNDOCUMENTED_GROUP

    def test_the_reply_names_the_heading_not_our_field_name(self, registry, profile):
        from app.drafting.drafter import build_draft

        body = good_body()
        body.update({k: "v" for k in ("account", "email", "ifsc", "shop_type", "mobile")})
        context = make_context(registry, profile, make_request(body=body))
        draft = build_draft(context, diagnose(context), subject="KYC")
        assert "Parameters Not in the Documentation" in draft.body
        assert UNDOCUMENTED_GROUP not in draft.body
