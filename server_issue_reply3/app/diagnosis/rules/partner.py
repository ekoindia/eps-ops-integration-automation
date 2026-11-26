"""Did we establish which partner this is?

Production only. Staging credentials are shared by every UAT partner, so there
is nobody to identify and this rule is not in that registry at all.

The rule reports; it does not gate. Every URL, method, header, payload and
response rule still runs on an unidentified partner's request and still finds
what it can -- a wrong port is a wrong port whoever sent it. What an unresolved
partner suppresses is *only* the per-partner credential comparisons, and they
suppress themselves by having nothing to compare against: the profile carries no
expected values, so those rules report ``UNCONFIRMED`` on their own.

That separation is the point. A ticket from a partner we cannot name still gets
a useful reply about the four things that were provably wrong with the request.
"""

from __future__ import annotations

import re

from app.config.environments import CREDENTIALS, looks_masked
from app.diagnosis.context import DiagnosisContext
from app.diagnosis.models import CheckRecord, Issue
from app.diagnosis.registry import ValidationRule
from app.domain.enums import (
    Confidence,
    IssueCategory,
    IssueCode,
    RuleAuthority,
    ValidationStatus,
)
from app.partners.models import ResolutionOutcome


class PartnerResolutionRule(ValidationRule):
    rule_id = "PARTNER.RESOLUTION"
    category = IssueCategory.PARTNER
    authority = RuleAuthority.CONFIGURATION

    def record(self, context: DiagnosisContext) -> list[CheckRecord]:
        """Recorded pass or fail, like the credential checks.

        A reviewer needs to see that identification was attempted and what it
        concluded -- otherwise "no partner issue reported" is indistinguishable
        from "nobody looked".
        """
        outcome = context.partner.outcome
        return [
            CheckRecord(
                rule_id=self.rule_id,
                field_name="partner",
                label="partner identity",
                status=(
                    ValidationStatus.VALID
                    if outcome is ResolutionOutcome.PARTNER_IDENTIFIED
                    else ValidationStatus.UNCONFIRMED
                ),
            )
        ]

    def evaluate(self, context: DiagnosisContext) -> list[Issue]:
        resolution = context.partner
        if resolution.identified:
            return []

        if resolution.outcome is ResolutionOutcome.MULTIPLE_PARTNERS_MATCHED:
            return [self._ambiguous(context)]
        if resolution.outcome is ResolutionOutcome.PARTNER_NOT_FOUND:
            return [self._not_found(context)]
        if resolution.outcome is ResolutionOutcome.LOOKUP_UNAVAILABLE:
            return [self._unavailable(context)]
        return [self._insufficient(context)]

    # -- outcomes ----------------------------------------------------------
    def _issue(
        self,
        context: DiagnosisContext,
        *,
        code: IssueCode,
        explanation: str,
        solution: str,
        provided: str | None = None,
    ) -> Issue:
        return Issue(
            issue_code=code,
            category=self.category,
            field_name="partner",
            status=ValidationStatus.UNCONFIRMED,
            rule_id=self.rule_id,
            authority=self.authority,
            # Never CONFIRMED. "We could not identify you" is a statement about
            # what reached us, not a proven fact about the partner -- the
            # identifier may be in a screenshot we failed to read.
            confidence=Confidence.UNCONFIRMED,
            evidence_reference=context.ref("initiator_id"),
            provided_value=provided,
            explanation=explanation,
            solution=solution,
        )

    def _insufficient(self, context: DiagnosisContext) -> Issue:
        missing = context.partner.missing
        # Ask for what is actually absent, never the full list. A partner who
        # sent their developer_key and is asked for it again reasonably
        # concludes nobody read their mail.
        asked = "; ".join(missing) if missing else "your Eko code (CSP code)"
        return self._issue(
            context,
            code=IssueCode.PARTNER_NOT_IDENTIFIED,
            explanation=(
                "Production credentials are issued per partner, and this thread does not "
                "contain an identifier we could match to your account, so the credentials "
                "in the request could not be checked."
            ),
            solution=f"Please share {asked}, and we will verify the request against your account.",
        )

    def _not_found(self, context: DiagnosisContext) -> Issue:
        code = context.partner.identity.csp_code if context.partner.identity else ""
        return self._issue(
            context,
            code=IssueCode.PARTNER_NOT_FOUND,
            provided=code,
            explanation=(
                f"The Eko code {code} in this thread does not match a partner record "
                "available to this check, so the credentials could not be verified."
            ),
            # Deliberately not "your code is invalid". A partner onboarded
            # before this record existed is legitimately absent from it, and a
            # false accusation is far more expensive than a request to confirm.
            solution=(
                "Please confirm the Eko code for this integration. If it is correct, this "
                "needs a manual check against the production records."
            ),
        )

    def _unavailable(self, context: DiagnosisContext) -> Issue:
        """Our problem, not theirs, and the reply must not imply otherwise.

        The temptation is to reuse ``_not_found``'s wording -- both end in "we
        could not check your credentials". But that one says *your Eko code does
        not match a partner record*, which sends a partner to re-read their
        onboarding mail over an SSH tunnel that timed out on our side. This one
        asks them for nothing, because there is nothing they can do.
        """
        return self._issue(
            context,
            code=IssueCode.PARTNER_NOT_IDENTIFIED,
            explanation=(
                "The partner records could not be reached while this request was "
                "reviewed, so the credentials in it were not checked. Everything else "
                "below was checked normally."
            ),
            solution=(
                "No action is needed from you on this point — please disregard it if the "
                "other items above resolve the issue."
            ),
        )

    def _ambiguous(self, context: DiagnosisContext) -> Issue:
        count = len(context.partner.candidates)
        return self._issue(
            context,
            code=IssueCode.MULTIPLE_PARTNERS_MATCHED,
            explanation=(
                f"The identifiers in this thread point to {count} different partner "
                "accounts, so we could not determine which one this request belongs to."
            ),
            # The candidate codes are deliberately absent from the reply: they
            # are other partners' identifiers and none of this partner's
            # business. The count alone conveys the problem.
            solution=(
                "Please confirm the Eko code for this integration so we can check the "
                "request against the right account."
            ),
        )


#: A Developer Key: 32 hexadecimal characters, delimited on "not another
#: alphanumeric" at both ends.
#:
#: **Never `\b`.** `_` is a word character, so `\b[0-9a-f]{32}\b` does not match
#: `<32-hex>_` -- the exact defect that wrote a live Developer Key into the
#: sibling project's corpus, and the fourth time an anchoring bug has cost this
#: codebase something. Case-insensitive for the same reason its audit is: a
#: bearer value pasted in capitals is still a bearer value.
_DEVELOPER_KEY_SHAPE = re.compile(r"(?<![0-9a-zA-Z])[0-9a-fA-F]{32}(?![0-9a-zA-Z])")


class ForeignCredentialRule(ValidationRule):
    """A credential in this thread that belongs to somebody else.

    Production only, and it produces **no draft**: it hands the thread to a
    human. Two things can put a second partner's Developer Key in front of us
    and they need opposite answers -- a partner debugging with a key that is not
    theirs, and a support thread where two partners' requests have been pasted
    together -- and an automated reply cannot tell them apart. What it must
    never do is confirm to one partner that the other's key is valid, or quote
    it back, or name whose it is.

    **A second value is necessary and no longer sufficient.** What fires this
    is a second value *plus* proof, from the provisioning ledger, that a key in
    the thread was issued to a different CSP. See the `foreign_credential_owners`
    gate in `evaluate` for why, and for what that concedes.

    **It is a second value, not a wrong one.** A single Developer Key that does
    not match is `AUTH.DEVELOPER_KEY`'s finding and always was -- a partner who
    mistypes their own key has one problem and it is not this one. What this
    rule needs is *two* key values in one thread, because at least one of them
    then belongs to somebody who is not on this ticket. The first cut lacked
    that clause and duplicated the credential rule on every wrong-key ticket in
    the golden suite: one symptom, two owners, for the third time.

    The second value comes from the evidence index rather than from the request.
    Fusion keeps one winner per field, so by the time a rule sees the request
    the other value is gone; `ambiguous` is the record that it was there, and it
    is the same flag that already downgrades a confidence when two values
    disagree.

    Scoped to the `developer_key` **field**, deliberately. A bare 32-hex run is
    genuinely ambiguous -- the sibling project records a CloudFront asset digest
    being indistinguishable from a User Key by shape -- so scanning every value
    in the request would refuse a draft every time a partner pasted a request
    id. A value sitting under `developer_key` is a credential because the
    partner put it there.

    `LIKELY`, never `CONFIRMED`: we know two keys are present and that they
    cannot both be this partner's, which is not the same as knowing whose the
    other one is. And the finding carries no `provided_value`, so no path can
    carry either key into a reply, a log line or a prompt.
    """

    rule_id = "PARTNER.FOREIGN_CREDENTIAL"
    category = IssueCategory.PARTNER
    authority = RuleAuthority.VERIFIED

    def evaluate(self, context: DiagnosisContext) -> list[Issue]:
        credentials = context.credentials
        if not context.partner.identified or not credentials.can_verify_developer_key:
            # Without a held fingerprint there is no "not theirs" to establish,
            # and `PARTNER.RESOLUTION` already reports an unidentified partner.
            return []
        if not context.is_ambiguous(_DEVELOPER_KEY_FIELD):
            return []
        if context.is_ocr_only(_DEVELOPER_KEY_FIELD):
            # G3. Two differing Developer Keys read out of screenshots and
            # nothing else are far better explained by one key transcribed
            # twice, badly, than by two partners' requests pasted together --
            # and a shape gate does not separate them, because `1`/`7` and
            # `0`/`8` misreads stay 32-hex. Measured: the key was misread on 2
            # of the 4 images carrying one.
            #
            # This rule's cost is the reason it abstains rather than softens.
            # It refuses the draft outright (`refused_foreign_credential`), so
            # firing on a misread throws away the whole reply -- every provable
            # fault on the ticket included -- to report a second partner who
            # was never there. Where a *typed* copy exists the flag is off and
            # the rule fires exactly as before.
            return []
        if not _key_shaped(context):
            # Two values, neither of which is even key-shaped, is a parsing
            # artefact rather than somebody else's credential.
            return []
        if not context.foreign_credential_owners:
            # G4. Two keys are not two partners, and treating them as such
            # refused a whole answerable ticket. The shape that forced this:
            # one partner, one message, their production key and their UAT key
            # side by side under "CASE 1" and "CASE 2", asking which of the two
            # is live -- the most natural way there is to ask that question,
            # and the reply it threw away had four provable faults in it.
            #
            # So the second value is no longer the finding; *proof of a second
            # owner* is. `resolver.foreign_key_owners` answers that against the
            # provisioning ledger, over every key the thread carried rather
            # than the one fusion kept.
            #
            # This trades a false positive for a false negative and the trade
            # is deliberate. A foreign key we never issued -- a partner not in
            # the ledger, or one onboarded before it existed -- now passes
            # here. What still stands behind it is `app.drafting.outbound`,
            # which reads every reply before it becomes mail and refuses one
            # carrying a value it must not carry; this rule was never the only
            # thing keeping another partner's key out of a reply, and it is the
            # only one of the two that also throws the answer away.
            return []
        return [
            Issue(
                issue_code=IssueCode.FOREIGN_CREDENTIAL_PRESENT,
                category=self.category,
                field_name=_DEVELOPER_KEY_FIELD,
                status=ValidationStatus.UNCONFIRMED,
                rule_id=self.rule_id,
                authority=self.authority,
                confidence=Confidence.LIKELY,
                evidence_reference=context.ref(_DEVELOPER_KEY_FIELD),
                # Deliberately empty. One of these values may be another
                # partner's live production key, and this finding exists to keep
                # it out of every downstream surface rather than to describe it.
                provided_value=None,
                expected_value=None,
                explanation=(
                    "This thread carries more than one Developer Key value, so at least "
                    "one of them was not issued to this partner. A key belonging to a "
                    "different partner must not be confirmed or discussed in a reply to "
                    "this one."
                ),
                solution=(
                    "This thread needs a person: confirm which account the request belongs "
                    "to before answering it."
                ),
            )
        ]


#: The one field this rule reads. Named once, because the evidence index and the
#: credential catalogue have to agree on the spelling.
_DEVELOPER_KEY_FIELD = "developer_key"


def _key_shaped(context: DiagnosisContext) -> bool:
    """Whether the value that survived fusion looks like a Developer Key.

    A masked key passes deliberately: a redaction has no whole value, and
    refusing to notice a second key because the partner protected the first is
    the wrong way round. What this excludes is a `developer_key` field holding
    something that is not a key at all.
    """
    spec = next(c for c in CREDENTIALS if c.canonical == _DEVELOPER_KEY_FIELD)
    for name in (*spec.header_names, *spec.body_names):
        value = context.request.header(name) or context.request.field_anywhere(name)
        if value and (
            _DEVELOPER_KEY_SHAPE.fullmatch(str(value).strip()) or looks_masked(str(value))
        ):
            return True
    return False


def partner_rules() -> list[ValidationRule]:
    return [PartnerResolutionRule(), ForeignCredentialRule()]
