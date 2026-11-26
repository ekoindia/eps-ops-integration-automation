"""Engine invariants, proven with fake rules before any real rule is involved."""

from __future__ import annotations

import pytest

from app.diagnosis.engine import diagnose
from app.diagnosis.models import CheckRecord, Issue
from app.diagnosis.registry import (
    KNOWN_PROFILES,
    RuleRegistry,
    ValidationRule,
    default_registry,
    registry_for,
)
from app.domain.enums import (
    Confidence,
    IssueCategory,
    IssueCode,
    RuleAuthority,
    ValidationStatus,
)
from app.domain.errors import RuleDefinitionError
from app.domain.models import EvidenceRef
from tests.conftest import good_body, make_context, make_request


def _issue(rule_id: str, field: str = "f") -> Issue:
    return Issue(
        issue_code=IssueCode.WRONG_HOST,
        category=IssueCategory.URL,
        field_name=field,
        status=ValidationStatus.INVALID,
        rule_id=rule_id,
        authority=RuleAuthority.CONFIGURATION,
        confidence=Confidence.CONFIRMED,
        evidence_reference=EvidenceRef.absent(),
    )


class RaisingRule(ValidationRule):
    rule_id = "FAKE.RAISES"
    category = IssueCategory.URL
    authority = RuleAuthority.CONFIGURATION

    def evaluate(self, context):
        raise RuntimeError("deliberate")


class FindingRule(ValidationRule):
    rule_id = "FAKE.FINDS"
    category = IssueCategory.URL
    authority = RuleAuthority.CONFIGURATION

    def evaluate(self, context):
        return [_issue(self.rule_id)]


class SilentRule(ValidationRule):
    rule_id = "FAKE.SILENT"
    category = IssueCategory.URL
    authority = RuleAuthority.CONFIGURATION

    def evaluate(self, context):
        return []


class RaisesButRecordsRule(ValidationRule):
    """Throws while looking for a fault, but still knows what it checked."""

    rule_id = "FAKE.RAISES_BUT_RECORDS"
    category = IssueCategory.AUTH
    authority = RuleAuthority.CONFIGURATION

    def evaluate(self, context):
        raise RuntimeError("deliberate")

    def record(self, context):
        return [CheckRecord(self.rule_id, "some_field", "Some field", ValidationStatus.VALID)]


class RecordRaisesRule(ValidationRule):
    """Finds a real fault, then throws while recording its coverage."""

    rule_id = "FAKE.RECORD_RAISES"
    category = IssueCategory.URL
    authority = RuleAuthority.CONFIGURATION

    def evaluate(self, context):
        return [_issue(self.rule_id)]

    def record(self, context):
        raise RuntimeError("deliberate")


def test_a_raising_rule_does_not_cost_the_others(registry, profile):
    ctx = make_context(registry, profile)
    result = diagnose(ctx, RuleRegistry([RaisingRule(), FindingRule()]))
    assert result.has_rule("FAKE.FINDS")
    assert result.has_rule("ENGINE.RULE_ERROR.FAKE.RAISES")
    assert result.degradations == ("rule FAKE.RAISES raised RuntimeError",)


def test_a_raising_rule_still_records_what_it_checked(registry, profile):
    """`evaluate` and `record` answer different questions, so a throw in one
    must not erase the other. They shared a single `try`, which meant a
    credential rule that threw while comparing also erased the proof it had
    compared -- and `test_credential_coverage` asserts all six leave a record."""
    ctx = make_context(registry, profile)
    result = diagnose(ctx, RuleRegistry([RaisesButRecordsRule()]))
    assert result.has_rule("ENGINE.RULE_ERROR.FAKE.RAISES_BUT_RECORDS")
    assert [c.field_name for c in result.checks] == ["some_field"]


def test_a_rule_whose_record_raises_keeps_its_findings(registry, profile):
    """The other direction: bookkeeping failing must not cost a real finding,
    and it is reported as a degradation rather than as a partner-facing issue."""
    ctx = make_context(registry, profile)
    result = diagnose(ctx, RuleRegistry([RecordRaisesRule()]))
    assert result.has_rule("FAKE.RECORD_RAISES")
    assert not result.has_rule("ENGINE.RULE_ERROR.FAKE.RECORD_RAISES")
    assert result.checks == ()
    assert result.degradations == (
        "rule FAKE.RECORD_RAISES could not record what it checked (RuntimeError)",
    )


def test_rule_order_does_not_decide_what_is_reported(registry, profile):
    ctx = make_context(registry, profile)
    forward = diagnose(ctx, RuleRegistry([FindingRule(), RaisingRule()]))
    reverse = diagnose(ctx, RuleRegistry([RaisingRule(), FindingRule()]))
    assert {i.rule_id for i in forward.issues} == {i.rule_id for i in reverse.issues}


def test_silent_rules_produce_no_issues(registry, profile):
    ctx = make_context(registry, profile)
    assert diagnose(ctx, RuleRegistry([SilentRule()])).issues == ()


def test_duplicate_rule_ids_fail_fast():
    with pytest.raises(RuleDefinitionError, match="duplicate rule_id"):
        RuleRegistry([FindingRule(), FindingRule()])


def test_rule_without_an_id_fails_fast():
    class Anonymous(FindingRule):
        rule_id = ""

    with pytest.raises(RuleDefinitionError, match="no rule_id"):
        RuleRegistry([Anonymous()])


def test_issue_cannot_be_created_with_status_valid():
    with pytest.raises(ValueError, match="status VALID"):
        Issue(
            issue_code=IssueCode.WRONG_HOST,
            category=IssueCategory.URL,
            field_name="host",
            status=ValidationStatus.VALID,
            rule_id="X.Y",
            authority=RuleAuthority.CONFIGURATION,
            confidence=Confidence.CONFIRMED,
            evidence_reference=EvidenceRef.absent(),
        )


def test_issue_requires_a_rule_id_and_evidence():
    with pytest.raises(ValueError, match="rule_id"):
        _issue("")
    with pytest.raises(ValueError, match="EvidenceRef"):
        Issue(
            issue_code=IssueCode.WRONG_HOST,
            category=IssueCategory.URL,
            field_name="host",
            status=ValidationStatus.INVALID,
            rule_id="X.Y",
            authority=RuleAuthority.CONFIGURATION,
            confidence=Confidence.CONFIRMED,
            evidence_reference="msg-1",  # type: ignore[arg-type]
        )


def test_default_registry_is_complete_and_unique():
    ids = default_registry().rule_ids()
    assert len(ids) == len(set(ids))
    for expected in (
        "URL.NO_URL",
        "URL.MALFORMED",
        "URL.HOST",
        "URL.PORT",
        "URL.API_VERSION",
        "URL.ENDPOINT",
        "METHOD.MATCH",
        "AUTH.USER_CODE",
        "AUTH.SECRET_KEY_TIMESTAMP",
        "HEADER.REQUIRED",
        "PAYLOAD.REQUIRED_FIELD",
        "RESPONSE.HTTP_STATUS",
    ):
        assert expected in ids


def test_diagnosis_is_reproducible(registry, profile):
    ctx = make_context(registry, profile, make_request(url="http://wrong.example.com/x"))
    first = diagnose(ctx)
    second = diagnose(ctx)
    assert first.to_json() == second.to_json()
    assert first.diagnosis_id == second.diagnosis_id


def test_diagnosis_id_is_a_content_hash_not_a_random_id(registry, profile):
    a = diagnose(make_context(registry, profile, make_request()))
    b = diagnose(make_context(registry, profile, make_request()))
    c = diagnose(make_context(registry, profile, make_request(method="GET")))
    assert a.diagnosis_id == b.diagnosis_id
    assert a.diagnosis_id != c.diagnosis_id


def test_output_order_is_total_and_stable(registry, profile):
    ctx = make_context(
        registry,
        profile,
        make_request(
            url="https://wrong.host:1234/ekoapi/v3/tools/kyc/pan-advanced",
            method="GET",
            body={"user_code": "12345678", "initiator_id": "1", "name": "x"},
        ),
    )
    orders = {tuple(i.rule_id for i in diagnose(ctx).issues) for _ in range(20)}
    assert len(orders) == 1
    keys = [i.sort_key for i in diagnose(ctx).issues]
    assert keys == sorted(keys)


class TestRegistrySelection:
    """`registry_for` is the one place an environment picks its rule set."""

    def test_each_known_profile_gets_a_rule_set(self):
        for name in KNOWN_PROFILES:
            assert len(registry_for(name)) > 0

    def test_an_unrecognised_profile_name_fails_closed(self):
        """It used to fall through to staging, which is exactly the mistake the
        engine's environment gate exists to prevent -- one layer earlier.
        Staging knows one correct port, one user code and one credential set, so
        a production request judged by it tells a live partner to switch to UAT
        credentials. A misspelled profile name is a bug, and the safe answer to
        a bug is to stop."""
        with pytest.raises(RuleDefinitionError) as exc:
            registry_for("Production")  # capital P -- a real typo shape
        assert "no rule set for profile" in str(exc.value)

    def test_the_staging_and_production_sets_are_different(self):
        staging = set(registry_for("staging").rule_ids())
        production = set(registry_for("production").rule_ids())
        assert "PARTNER.RESOLUTION" in production - staging
        assert "ACCESS.IP_WHITELIST" in production - staging

    def test_the_rule_counts_are_pinned(self):
        """Nothing pinned these, and both `CLAUDE.md` and `ARCHITECTURE.md` had
        already drifted -- they claimed 25/28 against a real 26/29. A count in a
        document nobody can fail is a count that stops being true. Changing
        these numbers is fine; changing them without updating the two documents
        is what this test is for."""
        assert len(registry_for("staging")) == 40
        assert len(registry_for("production")) == 45


class TestConflictingEvidence:
    """R-04. Two values for one field in one thread, and the guarantee that no
    finding about that field then reaches `CONFIRMED`.

    **Not a rule, deliberately.** A rule cannot change another rule's verdict,
    and the acceptance criterion is that *no* conflicting-evidence path produces
    a confirmed verdict -- which only the aggregation step can promise. Several
    rules already downgrade themselves on `is_ambiguous`; this makes the
    guarantee universal, so a rule written tomorrow cannot miss it.
    """

    def _context(self, registry, profile, *, ambiguous):
        return make_context(
            registry,
            profile,
            make_request(
                body=good_body(user_code="12345678"), ambiguous=ambiguous
            ),
        )

    def test_a_confirmed_finding_is_capped_at_likely(self, registry, profile):
        clean = diagnose(self._context(registry, profile, ambiguous=set()))
        assert clean.by_rule("AUTH.USER_CODE")[0].confidence is Confidence.CONFIRMED

        conflicted = diagnose(
            self._context(registry, profile, ambiguous={"user_code"})
        )
        assert conflicted.by_rule("AUTH.USER_CODE")[0].confidence is Confidence.LIKELY

    def test_the_conflict_is_asked_about_and_recorded(self, registry, profile):
        result = diagnose(self._context(registry, profile, ambiguous={"user_code"}))
        assert any("which value of user_code" in ask for ask in result.asks)
        assert any("two values for user_code" in note for note in result.degradations)

    def test_no_value_is_quoted_in_the_question(self, registry, profile):
        """Quoting either value would print a credential into a reply -- and
        would assert which of the two we believe, which is the thing we could
        not establish."""
        result = diagnose(self._context(registry, profile, ambiguous={"user_code"}))
        for ask in result.asks:
            assert "12345678" not in ask
            assert "20810200" not in ask

    def test_an_unreported_ambiguous_field_is_not_asked_about(self, registry, profile):
        """A partner who pasted two `name` values in a thread where neither is
        wrong does not need a question about it, and an ask nobody can act on is
        how an ask stops being read."""
        result = diagnose(self._context(registry, profile, ambiguous={"name"}))
        assert not any("which value of name" in ask for ask in result.asks)
        assert result.degradations == ()

    def test_nothing_changes_without_a_conflict(self, registry, profile):
        result = diagnose(self._context(registry, profile, ambiguous=set()))
        assert result.degradations == ()
        assert not any("which value of" in ask for ask in result.asks)
