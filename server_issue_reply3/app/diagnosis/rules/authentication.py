"""Credential rules.

Staging credentials are fixed constants shared by every UAT partner, so each is
judged by exact equality against configuration -- the simplest deterministic
rule there is. No signature is recomputed, no timestamp freshness window is
applied, and no clock is read.

Production credentials are per-partner and judged the same way *through the same
rule*: the profile supplies the expected value and the comparison strategy, so
the rule body below is environment-agnostic and has not changed to support it.
What differs is which credentials this rule owns -- production's ``secret-key``
and its timestamp are reported by :mod:`app.diagnosis.rules.signature`, because
a derived signature needs the request's own timestamp and a strategy never sees
the request. :func:`credential_rules` takes the set it should build, so the two
registries cannot disagree about who reports what.

Each credential is a separate rule, so a request with three wrong credentials
produces three findings that each name the specific field and its correct value.
"""

from __future__ import annotations

from app.config.environments import (
    CREDENTIALS,
    CredentialSpec,
    MaskedMatch,
    looks_masked,
    looks_truncated,
    strip_truncation,
    visible_edges,
)
from app.config.masking import MASK, Secret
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

#: Credentials whose correct value is safe to state in a reply when the
#: environment allows secret sharing. Staging values are shared UAT constants,
#: so telling a blocked partner the right value is the useful answer.
WITHHELD = "<withheld — please refer to your onboarding credentials>"
UNCONFIRMED_ENV = "<please confirm which environment you are integrating on>"


class CredentialRule(ValidationRule):
    category = IssueCategory.AUTH
    authority = RuleAuthority.CONFIGURATION

    def __init__(self, spec: CredentialSpec) -> None:
        self.spec = spec
        self.rule_id = f"AUTH.{spec.canonical.upper()}"

    def _status(self, context: DiagnosisContext) -> tuple[str | None, ValidationStatus]:
        provided, _location = context.credential(self.spec)
        expected = context.profile.expected_credential(self.spec.canonical)
        status = context.profile.strategy_for(self.spec.canonical).compare(provided, expected)
        if status is ValidationStatus.MISSING and context.declares_credential(self.spec):
            # Named as sent, value withheld: not absent, just not checkable.
            # See `_declared`.
            status = ValidationStatus.UNCONFIRMED
        return provided, status

    def record(self, context: DiagnosisContext) -> list[CheckRecord]:
        _provided, status = self._status(context)
        return [
            CheckRecord(
                rule_id=self.rule_id,
                field_name=self.spec.canonical,
                label=self.spec.label,
                status=status,
            )
        ]

    def evaluate(self, context: DiagnosisContext) -> list[Issue]:
        provided, status = self._status(context)
        expected = context.profile.expected_credential(self.spec.canonical)

        if not self.spec.partner_facing:
            # Checked, never spoken. `record()` is untouched, so the check
            # still appears for an operator; what cannot happen is a finding
            # that asks a partner to send the key their signature is made
            # from. See `partner_facing` on `CredentialSpec`.
            return []
        if status is ValidationStatus.VALID:
            return []
        if status is ValidationStatus.NOT_APPLICABLE:
            # Not a stored credential in this environment -- production's
            # `user_code` comes back from the Onboard User API. The check is
            # still recorded, so a reviewer sees it was considered; there is
            # simply nothing to report. Whether the field is *present* when an
            # endpoint requires it is the payload rules' question.
            return []
        if status is ValidationStatus.MISSING:
            if not self._endpoint_documents_it(context):
                return []
            if context.no_request_was_shared:
                # Response-only mail. The body and query rules already stand
                # down here; without this, one reply listed all six credentials
                # as numbered items "not present in the request you shared",
                # about a request nobody had pasted, and buried the one answer
                # the partner asked for as item 1 of 8. The ask for the request
                # covers them.
                return []
            return [self._missing(context)]
        if (
            provided is None
            and status is ValidationStatus.UNCONFIRMED
            and context.declares_credential(self.spec)
        ):
            if not self._endpoint_documents_it(context):
                return []
            return [self._declared(context)]
        if status is ValidationStatus.UNCONFIRMED:
            if provided and looks_masked(provided):
                return [self._masked(context, provided, expected)]
            return [self._unconfigured(context, provided)]
        if self._is_an_ocr_misread(context, provided):
            return [self._ocr_unverifiable(context, provided)]
        return [self._invalid(context, provided, expected)]

    def _is_an_ocr_misread(self, context: DiagnosisContext, provided: str | None) -> bool:
        """Whether the only evidence is a screenshot **and** the value is
        malformed -- which together are far better explained by a misread than
        by a partner sending a credential of the wrong shape.

        Measured: OCR read the `developer_key` wrong on 2 of the 4 images
        carrying one, and both misreads were the wrong *length*. A 31-character
        read of a 32-hex key fails the fingerprint comparison exactly as a
        genuinely wrong key does, so `_invalid` stamped **CONFIRMED** on "The
        developer key being used is incorrect." for a key the partner had
        written correctly (G3).

        **Both clauses are required.** On OCR alone this would abstain on every
        screenshot ticket -- most of the mailbox -- and on shape alone it would
        excuse a partner who really did paste a truncated key as text. Where
        the catalogue declares no shape (`well_formed` returns ``None``)
        nothing changes: an unshaped credential is not a malformed one.

        A misread key can never be *repaired*: production holds only
        `sha256[:16]` fingerprints and 9-character edges, so the real key never
        enters this process. Abstention is the only move available.
        """
        return (
            context.is_ocr_only(self.spec.canonical)
            and self.spec.well_formed(provided) is False
        )

    def _endpoint_documents_it(self, context: DiagnosisContext) -> bool:
        """Whether *this endpoint's* documentation lists this credential.

        Asked only of a payload credential, and only before reporting one
        **absent**. `user_code` is a documented request parameter on 15 of the
        101 endpoints, so on the other 86 a partner who correctly left it out
        was told to add it -- and the builder wrote it into the corrected
        command, which is the same fault as the `auth-key` header one gate up.

        Fails **open** wherever the parameter set is unknown: an unresolved
        endpoint, or a Guide entry, which states one primary input and never
        claims to enumerate its parameters (decision D4, the same gate
        `PAYLOAD.UNDOCUMENTED_FIELD` asks). Not knowing is not evidence that
        the credential is unwanted.
        """
        if not self.spec.payload_field:
            return True
        endpoint = context.endpoint
        if endpoint is None or not endpoint.params:
            return True
        documented = {param.name for param in endpoint.params}
        return any(name in documented for name in self.spec.body_names)

    def _authority(self, context: DiagnosisContext) -> RuleAuthority:
        """Where *this environment's* expected value came from.

        `CONFIGURATION` on staging, where all six really are `.env` constants.
        In production `initiator_id` is read live from `ekocsp.CellNumber` and
        `developer_key` is checked against `server_creds_share`'s provisioning
        ledger, so those two are `VERIFIED` -- and reporting a live database
        lookup as a config value told a reviewer a fact was a setting.

        The class attribute stays as the declared default; the profile narrows
        it. See `EnvironmentProfile.credential_authority`.
        """
        return context.profile.credential_authority(self.spec.canonical)

    # -- masked values ------------------------------------------------------
    def _visible_quote(self, provided: str) -> str:
        """The partner's redaction, echoed back so they know which value we read."""
        edges = visible_edges(provided.strip())
        if edges is None:
            return provided.strip()
        prefix, suffix = edges
        return f"{prefix}…{suffix}" if suffix else f"{prefix}…"

    # -- outcomes ----------------------------------------------------------
    def _expected_display(self, context: DiagnosisContext, expected) -> str:
        if not context.environment_confirmed:
            # Not a secrecy question: if we do not know which environment they
            # are on, every value we might quote is potentially the wrong one.
            return UNCONFIRMED_ENV
        if context.environment.from_statement:
            # Confirmed only because the partner *said* so. Good enough to
            # judge the request and to stop asking a question they already
            # answered; not good enough to hand back a profile constant as the
            # value to use -- which is the same argument `may_share_secrets`
            # makes, and it applies to the non-sensitive credentials for
            # exactly the same reason. On the ticket this was found on, a
            # response-only mail with no request in it, believing the statement
            # printed four numbered instructions quoting the UAT
            # `initiator_id`, `user_code` and a **fixed**
            # `secret-key-timestamp` -- and a fixed timestamp is bad advice in
            # either environment, since it is computed per request.
            return WITHHELD
        if self.spec.sensitive and not context.may_share_secrets():
            # Production. The correct value may not be stated -- but where we
            # hold it, a masked hint lets the partner self-check in seconds
            # instead of hunting for their onboarding mail. Owner's decision,
            # and production-only: staging switching sharing off is an operator
            # deciding to say nothing, which a hint would quietly undo.
            # Where we hold only a fingerprint there is nothing to mask, and
            # `_short_provided` gives them their own value back instead.
            if context.profile.allow_masked_hint:
                # `masked_hint_for` rather than `expected.masked_hint()`: in
                # production the Developer Key is often held only as the edge
                # record `server_creds_share` wrote, and that record *is* a
                # hint. Deriving one from `expected` alone would withhold what
                # we actually know.
                hint = context.profile.masked_hint_for(self.spec.canonical)
                if hint:
                    return hint
            return WITHHELD
        return expected.reveal()

    def _short_provided(self, provided: str | None) -> str:
        """The partner's own value, masked, so they can tell which one they used.

        A partner juggling a UAT key, a production key and a colleague's key
        needs to know *which* of them went out, and that is a fact about their
        request rather than a disclosure of ours.

        Empty when masking cannot be done safely -- a short value masks to
        ``***``, and "(***)" in a sentence is noise, not information.
        """
        if not provided:
            return ""
        hint = Secret(provided).masked_hint()
        return "" if hint == MASK else hint

    def _invalid(self, context: DiagnosisContext, provided: str | None, expected) -> Issue:
        shown = self._expected_display(context, expected)
        return Issue(
            issue_code=self.spec.issue_code,
            category=self.category,
            field_name=self.spec.canonical,
            status=ValidationStatus.INVALID,
            rule_id=self.rule_id,
            authority=self._authority(context),
            confidence=(
                Confidence.LIKELY
                if context.is_ambiguous(self.spec.canonical)
                else Confidence.CONFIRMED
            ),
            evidence_reference=context.ref(self.spec.canonical),
            provided_value=provided,
            expected_value=shown,
            explanation=(
                f"The {self.spec.label} you sent is masked, and the characters left "
                f"visible ({self._visible_quote(provided)}) do not match the "
                f"{self.spec.label} on record for your account."
                if provided and looks_masked(provided)
                else f"The {self.spec.label} being used is incorrect."
            ),
            solution=_invalid_solution(
                context, self.spec, shown, self._short_provided(provided)
            ),
        )

    def _missing(self, context: DiagnosisContext) -> Issue:
        """Absent from what was shared.

        We still state the correct value when we may. Asking a partner what
        their secret-key timestamp is, when the answer is a fixed constant we
        already know, costs a round trip and helps nobody -- so a missing
        credential reads as "here is what it should be", not as a question.
        Confidence stays UNCONFIRMED regardless: absence from a screenshot is
        not proof they omitted it from the real request.
        """
        expected = context.profile.expected_credential(self.spec.canonical)
        shown = None
        if not expected.is_empty:
            shown = self._expected_display(context, expected)

        # Never ask for a secret by email. "Please share the secret key you are
        # sending" went out as a numbered item; `templates._unshown_secrets_line`
        # already says the opposite for the ask list, and one reply must not
        # say both.
        solution = (
            f"Please make sure the request carries the {self.spec.label}. There is no need "
            "to email its value."
            if self.spec.sensitive
            else f"Please share the {self.spec.label} you are sending."
        )
        if shown and shown not in (WITHHELD, UNCONFIRMED_ENV):
            solution = (
                f"Please include the {self.spec.label} in the request, using the "
                f"{context.profile.name} value {shown}."
            )

        return Issue(
            issue_code=IssueCode.MISSING_CREDENTIAL,
            category=self.category,
            field_name=self.spec.canonical,
            status=ValidationStatus.MISSING,
            rule_id=self.rule_id,
            authority=self._authority(context),
            confidence=Confidence.UNCONFIRMED,
            evidence_reference=context.ref(self.spec.canonical),
            provided_value=None,
            expected_value=shown,
            explanation=(
                f"The {self.spec.label} was not present in the request you shared."
            ),
            solution=solution,
        )

    def _declared(self, context: DiagnosisContext) -> Issue:
        """They named it as sent and kept its value out of the mail.

        The live GSTIN ticket this was written for listed "Authentication
        headers: developer_key, secret-key, secret-key-timestamp" and said, in
        so many words, that no key was included. `_missing` told them the
        developer key "was not present in the request you shared" and asked
        them to send it -- wrong on the first point, and on the second it asks
        a careful partner to mail a secret they had deliberately kept back.

        So: UNCONFIRMED, never MISSING, which is what files it under "could
        not verify" rather than "please send". A sensitive credential is not
        asked for at all; `initiator_id` and `user_code` identify the account
        and are asked for, because without one the check cannot happen.
        """
        expected = context.profile.expected_credential(self.spec.canonical)
        shown = None if expected.is_empty else self._expected_display(context, expected)
        if shown and shown not in (WITHHELD, UNCONFIRMED_ENV) and context.may_share_secrets():
            # Staging: the value is a shared UAT constant, and stating it is
            # the whole answer.
            solution = (
                f"Please make sure it is the {context.profile.name} value {shown}."
            )
        elif self.spec.sensitive:
            solution = (
                f"No change is needed if it is the {context.profile.name} "
                f"{self.spec.label} issued to your account. Please do not send it "
                "by email."
            )
        else:
            solution = (
                f"Please share the {self.spec.label} you are sending so we can check it."
            )
        return Issue(
            issue_code=IssueCode.MISSING_CREDENTIAL,
            category=self.category,
            field_name=self.spec.canonical,
            status=ValidationStatus.UNCONFIRMED,
            rule_id=self.rule_id,
            authority=self._authority(context),
            confidence=Confidence.UNCONFIRMED,
            evidence_reference=context.ref(self.spec.canonical),
            provided_value=None,
            expected_value=shown,
            explanation=(
                f"You told us the request sends the {self.spec.label}, but its value "
                "was not in your email, so we could not check it."
            ),
            solution=solution,
        )

    def _masked(self, context: DiagnosisContext, provided: str, expected) -> Issue:
        """They redacted it before sending, and it did not provably differ.

        Two different findings share this method, and telling them apart is the
        point of the whole masked-value path. ``AGREES`` means every character
        they left visible matches the credential we hold -- not a pass, because
        the hidden run is exactly where a wrong key hides, but enough to tell a
        partner to stop looking at this field. ``UNKNOWN`` is the old answer and
        now the rarer one: we hold nothing to compare against.

        A visible character that *disagrees* never reaches here -- the strategy
        returns ``INVALID`` and ``_invalid`` reports it.
        """
        agreement = context.profile.masked_agreement(self.spec.canonical, provided)
        shown = self._expected_display(context, expected)
        visible = self._visible_quote(provided)

        if agreement is MaskedMatch.AGREES:
            explanation = (
                f"The {self.spec.label} was masked in your email. The characters you "
                f"left visible ({visible}) match the {self.spec.label} on record for "
                "your account, so this does not appear to be the problem — but the "
                "hidden portion could not be checked."
            )
            solution = (
                f"No change needed to the {self.spec.label} unless the hidden portion "
                "differs. If you would like it verified in full, please share it "
                "through a secure channel rather than email."
            )
        else:
            explanation = (
                f"The {self.spec.label} was masked in your email, so we could not "
                "check it."
            )
            solution = (
                f"Please confirm it matches the {context.profile.name} "
                f"{self.spec.label} {shown}."
                if shown not in (WITHHELD, UNCONFIRMED_ENV)
                else f"Please confirm the {self.spec.label} you are using."
            )

        return Issue(
            issue_code=IssueCode.MISSING_CREDENTIAL,
            category=self.category,
            field_name=self.spec.canonical,
            status=ValidationStatus.UNCONFIRMED,
            rule_id=self.rule_id,
            authority=self._authority(context),
            confidence=Confidence.UNCONFIRMED,
            evidence_reference=context.ref(self.spec.canonical),
            provided_value=provided,
            expected_value=shown,
            explanation=explanation,
            solution=solution,
        )

    def _ocr_unverifiable(self, context: DiagnosisContext, provided: str | None) -> Issue:
        """We read it from a picture, the read is malformed, so we say so.

        Shaped like `_unconfigured` -- MISSING_CREDENTIAL / UNCONFIRMED /
        UNCONFIRMED -- and deliberately **not** routed through `_masked`, whose
        copy says "was masked in your email". That is false about an OCR
        misread and would tell a partner they redacted something they did not.

        `provided_value` is carried so the corrected-command builder knows this
        value is one it must not reprint, exactly as it does for a redaction.
        """
        return Issue(
            issue_code=IssueCode.MISSING_CREDENTIAL,
            category=self.category,
            field_name=self.spec.canonical,
            status=ValidationStatus.UNCONFIRMED,
            rule_id=self.rule_id,
            authority=self._authority(context),
            confidence=Confidence.UNCONFIRMED,
            evidence_reference=context.ref(self.spec.canonical),
            provided_value=provided,
            explanation=(
                f"The {self.spec.label} was read from a screenshot, and the value we "
                f"read is not a well-formed {self.spec.label}, so we could not check "
                "it."
            ),
            solution=(
                f"Please paste the {self.spec.label} as text so we can verify it."
            ),
        )

    def _unconfigured(self, context: DiagnosisContext, provided: str | None) -> Issue:
        """We hold nothing to compare against -- an operator fact (I5).

        Its own issue code so the drafter can keep it out of a partner reply
        exactly, rather than by authority: `CONFIGURATION` also labels the URL
        rules, which are real partner findings. On one live production reply it
        went out as "No expected developer key is configured for production"
        under a heading asking the partner to confirm it.
        """
        return Issue(
            issue_code=IssueCode.CREDENTIAL_NOT_CONFIGURED,
            category=self.category,
            field_name=self.spec.canonical,
            status=ValidationStatus.UNCONFIRMED,
            rule_id=self.rule_id,
            authority=self._authority(context),
            confidence=Confidence.UNCONFIRMED,
            evidence_reference=context.ref(self.spec.canonical),
            provided_value=provided,
            explanation=(
                f"No expected {self.spec.label} is configured for "
                f"{context.profile.name}, so it could not be checked."
            ),
            solution="Please raise this with the support team for manual verification.",
        )


def auth_rule_owns(context: DiagnosisContext, name: str) -> bool:
    """Whether the AUTH rule for this body field will speak for its absence.

    H2. The payload rules skip every credential-named field "to avoid
    duplicate findings", and the AUTH rule returns nothing on
    `NOT_APPLICABLE` because "whether the field is present is the payload
    rules' question". Each deferred to the other, so on production -- where
    `user_code` comes back from Onboard User and is not a stored credential --
    nothing ever reported it absent on the 15 endpoints that require it, and
    the corrected command silently left it out.

    True (skip) when the AUTH rule reports, or when the credential is not
    partner-facing: the payload rule must never ask a partner for a key their
    signature is made from. False only for `NOT_APPLICABLE`, which is exactly
    the hole -- so no finding is duplicated.
    """
    spec = next((s for s in CREDENTIALS if name in s.body_names), None)
    if spec is None:
        return False
    if not spec.partner_facing:
        return True
    _provided, status = CredentialRule(spec)._status(context)
    return status is not ValidationStatus.NOT_APPLICABLE


def _invalid_solution(
    context: DiagnosisContext, spec: CredentialSpec, shown: str, provided_hint: str
) -> str:
    if shown == UNCONFIRMED_ENV:
        return (
            f"Please confirm whether you are integrating on {context.profile.name} or "
            f"production, and we will share the correct {spec.label}."
        )
    if shown == WITHHELD:
        # The correct value may not be stated: either sharing is switched off,
        # or -- in production -- we hold only a fingerprint of it. Give them
        # back their own value so they know which key went out, and point at
        # the mail that carried the right one.
        where = f" ({provided_hint})" if provided_hint else ""
        return (
            f"The {spec.label} in this request{where} does not match the configured "
            f"{context.profile.name} credential. Please use the {spec.label} from your "
            "onboarding credential email."
        )
    return f"Please use the {context.profile.name} {spec.label} {shown}."


#: Which credentials prove an environment by their *value*.
#:
#: The same three `scope._ENVIRONMENT_PROVING` uses, and for the same reasons
#: written down there: `user_code` is published and comes back from Onboard
#: User per network, and `initiator_id` is the partner's own mobile number.
#: Neither is secret, so neither says which environment a request was built for.
_SANDBOX_PROVING = ("developer_key", "secret_key", "auth_key")

#: A value an API client's grid clipped, so a prefix is all we have to compare.
#: 16 characters of a base64 signature or a hex key is not a coincidence.
_MIN_PREFIX = 16


def is_sandbox_value(provided: str, expected: Secret) -> bool:
    """Whether ``provided`` is the UAT constant, allowing for a clipped tail.

    Exact equality is the normal case. The prefix arm exists because the
    evidence is often a **screenshot of a headers grid**, and the grid clips a
    long value to fit its column: `12ePTZolsOAaZbXd7qaA+7hUIJT+TjbUXbV...` is
    the sandbox `secret-key` and cannot equal it. Refusing to match there would
    lose the finding on exactly the tickets that carry it.

    Only a *truncated* value gets the prefix arm. A short value that merely
    starts the same way is not evidence of anything, hence `_MIN_PREFIX`.
    """
    if expected.is_empty:
        return False
    if expected.matches(provided):
        return True
    if not looks_truncated(provided):
        return False
    visible = strip_truncation(provided)
    return len(visible) >= _MIN_PREFIX and expected.reveal().startswith(visible)


class SandboxCredentialRule(ValidationRule):
    """A production request carrying the UAT sandbox credentials.

    The single most common way a partner's first production call fails, and
    until now nothing could say so. Every other credential rule asks *does this
    match what we expect?*, and in production the answer for an unidentified
    partner is "we hold nothing to compare against" -- so a request built
    entirely from sandbox keys produced a reply full of "could not be checked",
    a corrected command reprinting those same sandbox keys, and no mention of
    the one thing that was actually wrong.

    Here the platform had already said it. The partner's own screenshot carried
    the API's 403 body: **"Kindly use your production key"**.

    What makes this answerable without knowing the partner: staging credentials
    are *fixed constants shared by every UAT partner*, so an exact match is
    proof of provenance and needs no per-partner lookup. That is the same
    property rung 4 of the environment ladder already relies on.

    `CONFIRMED`: the value is ours, we know which environment we issued it for,
    and the request went to the other one. Nothing about the partner's identity
    can change that.
    """

    rule_id = "AUTH.SANDBOX_CREDENTIAL"
    category = IssueCategory.AUTH
    authority = RuleAuthority.CONFIGURATION

    def _matches(self, context: DiagnosisContext) -> list[tuple[CredentialSpec, str]]:
        reference = context.staging_reference
        if reference is None or context.profile.name == reference.name:
            # Staging judged against staging: matching the constants is the
            # *correct* request, not a misdirected one. Same trap
            # `_uses_staging_credentials` documents.
            return []
        found: list[tuple[CredentialSpec, str]] = []
        for spec in CREDENTIALS:
            if spec.canonical not in _SANDBOX_PROVING:
                continue
            provided, _location = context.credential(spec)
            if not provided:
                continue
            if is_sandbox_value(provided, reference.expected_credential(spec.canonical)):
                found.append((spec, provided))
        return found

    def record(self, context: DiagnosisContext) -> list[CheckRecord]:
        # Nothing is recorded when there is no reference set to compare against.
        # `VALID` there would read as "we checked the credentials' provenance
        # and they are fine", which is the `VERIFIED`-without-a-lookup mistake
        # this codebase already paid for once: a label is only worth having if
        # it can be false.
        if context.staging_reference is None or context.profile.name == "staging":
            return []
        return [
            CheckRecord(
                rule_id=self.rule_id,
                field_name="sandbox_credential",
                label="environment of the credentials",
                status=(
                    ValidationStatus.INVALID
                    if self._matches(context)
                    else ValidationStatus.VALID
                ),
            )
        ]

    def evaluate(self, context: DiagnosisContext) -> list[Issue]:
        matched = self._matches(context)
        if not matched:
            return []
        names = ", ".join(
            spec.header_names[0] if spec.header_names else spec.canonical
            for spec, _ in matched
        )
        plural = "s" if len(matched) > 1 else ""
        # The field is the *set*, not one credential. Reporting it per
        # credential would put one symptom under three owners -- the failure
        # this codebase has recorded four times -- and the partner has one
        # thing to do either way.
        return [
            Issue(
                issue_code=IssueCode.SANDBOX_CREDENTIAL_IN_PRODUCTION,
                category=self.category,
                field_name="sandbox_credential",
                status=ValidationStatus.INVALID,
                rule_id=self.rule_id,
                authority=self.authority,
                confidence=Confidence.CONFIRMED,
                evidence_reference=context.ref(matched[0][0].canonical),
                explanation=(
                    f"The request was sent to the production environment, but the "
                    f"{names} header{plural} carr{'y' if plural else 'ies'} the "
                    f"UAT/sandbox credential{plural} issued for "
                    f"https://staging.eko.in. UAT credentials are shared test "
                    f"constants and are not valid on production, which is why the "
                    f"call is refused with HTTP 403."
                ),
                solution=(
                    "Please use your own production credentials for this call. They "
                    "are issued per partner and are different from the UAT values: "
                    "the production developer_key, and a secret-key generated from "
                    "your production Authenticator Key. If you do not have them yet, "
                    "reply here and we will share them."
                ),
            )
        ]


def credential_rules(
    specs: tuple[CredentialSpec, ...] = CREDENTIALS,
) -> list[CredentialRule]:
    """One rule per credential in ``specs``.

    Parameterised because production hands two of them to
    :mod:`app.diagnosis.rules.signature`. Passing the set explicitly means the
    registry decides once, rather than each rule deciding for itself whether it
    applies -- which is how two rules end up both reporting one field, or
    neither doing.
    """
    return [CredentialRule(spec) for spec in specs]
