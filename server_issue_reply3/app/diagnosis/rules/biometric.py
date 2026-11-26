"""The PID block, and the one thing in it we can check.

AePS eKYC sends a `piddata` string: the PID XML a UIDAI-certified device
produces. Almost none of it is checkable from here -- it is a signed capture and
whether the fingerprint matched is UIDAI's answer, not ours.

**One attribute is the exception, and it is the one that fails.** The Production
API Integration Guide states a fixed `wadh` value that a partner generating the
PID themselves must set, and then says outright:

    If Daily KYC fails with failure reason "Authentication Failed. Invalid
    Biometric data." the agent needs to check and ensure that the Wadh Value as
    stated above is correctly included in the piddata.

A fixed string in a field we can see makes that an exact comparison rather than
a judgement -- so it belongs here, in the deterministic layer, and not in the
"needs a human" pile where an earlier draft of the case catalogue put it.

Two things this rule deliberately does not do:

* it does not parse the PID block. A regex for one attribute is honest about
  what it knows; an XML parse would imply we validate the capture, which we do
  not and cannot;
* it does not fire on an absent `piddata`. That field's presence is the payload
  rules' question, answered from the documentation.

The Wadh value is published to partners in their integration guide, so unlike a
credential it may be stated in full in a reply -- which is the whole point: the
useful answer here *is* the literal string.
"""

from __future__ import annotations

import re

from app.diagnosis.context import DiagnosisContext
from app.diagnosis.models import Issue
from app.diagnosis.registry import ValidationRule
from app.domain.enums import (
    Confidence,
    IssueCategory,
    IssueCode,
    RuleAuthority,
    ValidationStatus,
)

#: Not a secret: it is published to every partner, and quoting it back is the
#: answer to this failure rather than a disclosure.
#:
#: **This comment used to say the value came only from `docs/API_Integration_Guide.txt`,
#: and that was wrong.** The published bundle carries it too, in the prose
#: `description` of `aeps-fingpay-biometric-ekyc`: *"If you generate the PID block
#: with your own code rather than the RD service default, set `wadh=...`"*. Found
#: on 2026-09-22 by `tests/unit/test_business_rules.py`, which checks the register's
#: claim that a fact is absent from the bundle instead of trusting it -- the claim
#: was false, and had been since before the Guide was deleted.
#:
#: So the rule stamps `DOCUMENTATION` (since 2026-09-22; it said `BUSINESS_RULE`):
#: the value is on https://eps.eko.in/docs/aeps-fingpay-biometric-ekyc, a page a
#: partner can be linked to, which is what that authority means. It was left open
#: at first as "partner-visible", and it is not: `authority` is stored with the
#: finding and read by no template, so no reply's wording moves -- only the
#: audit record and golden `prod_022`. And since C2 the rule fires on that one
#: endpoint only, so the page the reply already links is the page with the value.
DOCUMENTED_WADH = "E0jzJ/P8UopUHAieZn8CKqS4WPMi5ZSYXgfnlfkWjrc="

#: The wadh Fino DMT sender eKYC needs (2026-10-11, a business rule). The
#: `dmt-fino-sender-ekyc` page says only "include the wadh value", naming none,
#: and the AePS value above fails there with 2135 "EKYC Verification failed".
#: This one was confirmed working on 2026-09-25. It was a composer house fact
#: until the owner ruled that Claude answers only from the MCP.
FINO_DMT_WADH = "18f4CEiXeXcfGXvgWA/blxD+w2pw7hfQPY45JMytkPw="

#: The endpoints whose documentation states that value. **One**, and the set is
#: a statement about the bundle, not a guess: six endpoints document a `piddata`
#: field and they say different things about `wadh` --
#:
#: * `aeps-fingpay-biometric-ekyc` -- set `wadh=E0jzJ/…=` (the value above);
#: * `aeps-fingpay-daily-auth` -- "the value of `wadh` must be **blank/empty**
#:   for Daily KYC", so reporting it missing tells the partner to do what the
#:   documentation forbids;
#: * `dmt-fino-sender-ekyc` -- "include the `wadh` value", naming none;
#: * the three AePS transactions -- say nothing about `wadh` at all.
#:
#: The rule keyed on `piddata` alone until 2026-09-22 and fired on all six.
#: An endpoint that did not resolve is not in the set: a wrong instruction is
#: worse than a missing one.
WADH_ENDPOINTS = frozenset({"aeps-fingpay-biometric-ekyc"})

#: `wadh="..."` as it appears in the PID XML. Accepts either quote style, and
#: `wadh=` unquoted, because partners paste PID blocks out of logs as often as
#: out of XML.
_WADH = re.compile(r"""wadh\s*=\s*["']?([A-Za-z0-9+/=]{16,})["']?""", re.IGNORECASE)

#: A placeholder where the PID block should be: `<PID block>`, `...`, `<xml>`.
#: A partner who redacted their capture has not made a mistake, and reporting a
#: missing Wadh against a redaction would be confidently wrong about a
#: deliberate act -- the same rule the masked-credential check follows.
_PLACEHOLDER = re.compile(r"^\s*(?:<[^>]*>|\.{3,}|x{3,}|\*{3,})\s*$", re.IGNORECASE)


#: Where `wadh` could have been written. In the RD protocol `wadh` is an
#: **input** to the capture call -- it goes in the `<PidOptions>`/`<Opts>` the
#: partner sends to the RD service, or on the `<Pid ...>` element when they build
#: the PID themselves. The RD service's own **output**, `<PidData>` wrapping
#: `<Resp>`, `<DeviceInfo>`, `<Skey>`, `<Hmac>` and `<Data>`, does not echo it.
#:
#: So absence is proof only when the paste contains one of these. I1: on a live
#: daily-KYC reply a Mantra MFS110 capture with `errCode="0"` -- the RD output,
#: with no place the attribute could have been -- was told at CONFIRMED, as fix
#: #1, that its wadh was missing. The only PID shape the suite had ever seen
#: (`samples/biometric_ekyc.eml`) is synthetic and carries `wadh` inline.
_CARRIES_THE_INPUT = re.compile(r"<\s*(?:Pid|Opts|PidOptions)\b", re.IGNORECASE)


class WadhRule(ValidationRule):
    rule_id = "PAYLOAD.WADH"
    category = IssueCategory.PAYLOAD
    #: The endpoint's own published page -- see `DOCUMENTED_WADH`.
    authority = RuleAuthority.DOCUMENTATION
    #: Which endpoints this rule judges, and the value it expects there.
    endpoints: frozenset[str] = WADH_ENDPOINTS
    expected: str = DOCUMENTED_WADH

    def evaluate(self, context: DiagnosisContext) -> list[Issue]:
        if context.endpoint is None or context.endpoint.slug not in self.endpoints:
            return []
        piddata = context.request.body_field("piddata")
        if piddata is None:
            return []
        text = str(piddata)
        if not text.strip() or _PLACEHOLDER.match(text):
            return [self._redacted(context)]

        match = _WADH.search(text)
        if match is None:
            if _CARRIES_THE_INPUT.search(text):
                return [self._absent(context)]
            return [self._not_echoed(context)]
        if match.group(1) == self.expected:
            return []
        return [self._wrong(context, match.group(1))]

    # -- outcomes ----------------------------------------------------------
    def _wrong(self, context: DiagnosisContext, provided: str) -> Issue:
        return self._issue(
            context,
            status=ValidationStatus.INVALID,
            confidence=Confidence.CONFIRMED,
            provided=provided,
            explanation=(
                "The PID block carries a wadh value that is not the one required for eKYC."
            ),
            solution=(
                "Please regenerate the PID data with "
                f"wadh={self.expected} set alongside fCount, fType and the other "
                "attributes. This is the usual cause of "
                '"Authentication Failed. Invalid Biometric data."'
            ),
        )

    def _absent(self, context: DiagnosisContext) -> Issue:
        return self._issue(
            context,
            status=ValidationStatus.MISSING,
            confidence=Confidence.CONFIRMED,
            provided=None,
            explanation="The PID block does not contain a wadh attribute.",
            solution=(
                "eKYC requires the PID data to be generated with "
                f"wadh={self.expected}, alongside fCount, fType and the other attributes. "
                'Without it the capture fails as "Authentication Failed. Invalid Biometric '
                'data."'
            ),
        )

    def _not_echoed(self, context: DiagnosisContext) -> Issue:
        """A capture that structurally cannot show `wadh` -- RD output.

        The same treatment `_redacted` gives a withheld block: `UNCONFIRMED`,
        phrased as could-not-check, with the literal value offered rather than
        demanded. Right whichever of the two sources turns out to be correct
        about echoing: if the RD service was expected to echo it, absence is
        still not something we can prove from a capture that does not.
        """
        return self._issue(
            context,
            status=ValidationStatus.UNCONFIRMED,
            confidence=Confidence.UNCONFIRMED,
            provided=None,
            explanation=(
                "The PID data you shared is the RD service's capture output, which does "
                "not include the wadh value that was passed in, so it could not be "
                "checked from here."
            ),
            solution=(
                "If the error is \"Authentication Failed. Invalid Biometric data.\", please "
                f"confirm the capture request sets wadh={self.expected}."
            ),
        )

    def _redacted(self, context: DiagnosisContext) -> Issue:
        return self._issue(
            context,
            status=ValidationStatus.UNCONFIRMED,
            confidence=Confidence.UNCONFIRMED,
            provided=None,
            explanation=(
                "The PID block was not included in what you shared, so the wadh value "
                "could not be checked."
            ),
            solution=(
                "If the error is \"Authentication Failed. Invalid Biometric data.\", please "
                f"confirm the PID data is generated with wadh={self.expected}."
            ),
        )

    def _issue(
        self,
        context: DiagnosisContext,
        *,
        status: ValidationStatus,
        confidence: Confidence,
        explanation: str,
        solution: str,
        provided: str | None,
    ) -> Issue:
        return Issue(
            issue_code=IssueCode.WRONG_WADH,
            category=self.category,
            field_name="wadh",
            status=status,
            rule_id=self.rule_id,
            authority=self.authority,
            confidence=confidence,
            evidence_reference=context.ref("piddata"),
            provided_value=provided,
            expected_value=self.expected,
            explanation=explanation,
            solution=solution,
        )


class FinoDmtWadhRule(WadhRule):
    """The same check on Fino DMT sender eKYC, with Fino's own wadh (2026-10-11).

    `BUSINESS_RULE`, not `DOCUMENTATION`: the page for this endpoint names no
    value, so the one it expects is ours (`FINO_DMT_WADH`), and citing the
    docs for it would be a false citation.
    """

    rule_id = "PAYLOAD.FINO_DMT_WADH"
    authority = RuleAuthority.BUSINESS_RULE
    endpoints = frozenset({"dmt-fino-sender-ekyc"})
    expected = FINO_DMT_WADH


def biometric_rules() -> list[ValidationRule]:
    return [WadhRule(), FinoDmtWadhRule()]
