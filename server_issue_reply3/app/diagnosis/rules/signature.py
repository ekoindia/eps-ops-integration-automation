"""The ``secret-key`` and its timestamp, recomputed rather than looked up.

Production's signature is derived per request, so there is no stored value to
compare against -- but the derivation is published and deterministic, so the
correct answer can be *computed* from the partner's own timestamp and their
Authenticator Key. That makes this the strongest verdict in the production rule
set: no clock, no stored secret, no inference.

Four separate findings, and the separation is the design:

``AUTH.SECRET_KEY.RAW_AUTH_KEY``
    They sent the Authenticator Key where the signature belongs. Checked
    **before** the derivation rule, because "that value is the input to the
    signature, not the signature" is a completely different instruction from
    "your signature does not match", and a partner who gets the second one will
    go and check their HMAC code, which is fine.

``AUTH.SECRET_KEY.DERIVATION``
    The recomputed signature against the one sent.

``AUTH.SECRET_KEY_TIMESTAMP.SHAPE``
    Is it a millisecond epoch at all.

``AUTH.SECRET_KEY_TIMESTAMP.FRESHNESS``
    Is it plausibly current -- and this one is deliberately soft. See below.

**Two independent facts, reported independently.** The signature is recomputed
using whatever timestamp the partner actually sent, *even when that timestamp is
itself flagged*. A stale-but-well-formed timestamp is still a valid HMAC input,
and "your signature maths is wrong" is separately actionable from "your clock is
off". Only a timestamp that is not digit-shaped at all stops the derivation
check, because then there is no message to sign.

**Freshness is anchored to the email, never to now.** A ticket arrives hours or
days after the request it describes. Judging the partner's timestamp against our
current clock would report every production ticket as stale -- a finding that is
both wrong and, being wrong on every ticket, quickly ignored. ``context.now`` is
the carrying message's own timestamp, and even then the verdict is ``LIKELY``:
a partner may well have pasted a request from the previous day.
"""

from __future__ import annotations

from datetime import UTC, datetime

from app.config.environments import (
    MaskedMatch,
    compare_masked,
    credential_spec,
    find_credential,
    looks_masked,
    visible_edges,
)
from app.config.masking import Secret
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
from app.signing import eps

#: How far a `secret-key-timestamp` may sit from the mail that carried it before
#: it is worth mentioning. Twenty-four hours, which is generous on purpose:
#: partners paste yesterday's failing request constantly, and the cost of a
#: false "your clock is wrong" is a partner chasing a problem they do not have.
DEFAULT_TOLERANCE_MS = 24 * 60 * 60 * 1000

#: `now` left at its default means nobody supplied a message timestamp, so there
#: is nothing to measure freshness against.
_NO_CLOCK = datetime(1970, 1, 1, tzinfo=UTC)

#: Past this, measured against the server's own ``Date``, a timestamp has
#: expired: the two-minute window plus the second the ``Date`` header rounds
#: away. See `eps.SIGNATURE_VALIDITY_MS`.
_EXPIRY_MS = eps.SIGNATURE_VALIDITY_MS + eps.DATE_HEADER_SLACK_MS
_WINDOW_MINUTES = eps.SIGNATURE_VALIDITY_MS // 60_000

#: Older than this before the mail that carried it, a timestamp is **proven**
#: expired, with no server ``Date`` needed (owner, 2026-10-13). The email is no
#: anchor for a two-minute window -- partners paste yesterday's failure all the
#: time, which is why `DEFAULT_TOLERANCE_MS` only ever says LIKELY -- but nobody
#: reports a call made a week ago as "we are now getting a 401". Topaz's
#: production PAN Lite 401 carried a timestamp from April in an October mail, and
#: the bot refused it five times as ours because a LIKELY staleness may not lift
#: the production-401 refusal. Older only: a timestamp ahead of the mail stays a
#: clock suspicion.
PROVEN_STALE_AFTER_MS = 7 * 24 * 60 * 60 * 1000

#: A millisecond timestamp has thirteen digits, which is what lets the visible
#: lead of a masked one bound the hidden rest.
_MS_DIGITS = 13


def _visible_quote(provided: str) -> str:
    """The partner's redaction, echoed back so they know which value we read."""
    edges = visible_edges(provided.strip())
    if edges is None:
        return provided.strip()
    prefix, suffix = edges
    return f"{prefix}…{suffix}" if suffix else f"{prefix}…"


def _provided(context: DiagnosisContext, canonical: str) -> str | None:
    spec = credential_spec(canonical)
    if spec is None:  # pragma: no cover -- the catalogue is a module constant
        return None
    value, _location = find_credential(context.request, spec)
    return value


def _declared(context: DiagnosisContext, canonical: str) -> bool:
    """Whether the partner named this header as sent and kept its value back."""
    spec = credential_spec(canonical)
    return spec is not None and context.declares_credential(spec)


class _SigningRule(ValidationRule):
    category = IssueCategory.AUTH
    authority = RuleAuthority.DOCUMENTATION

    def _declared_issue(self, context: DiagnosisContext, field_name: str, label: str) -> Issue:
        """Named as sent, value withheld -- see `CredentialRule._declared`.

        Not asked for: a signature is useless without the timestamp it was made
        for, and a partner who kept both out of the mail has told us how they
        want them handled.
        """
        return self._issue(
            context,
            code=IssueCode.MISSING_CREDENTIAL,
            status=ValidationStatus.UNCONFIRMED,
            confidence=Confidence.UNCONFIRMED,
            field_name=field_name,
            explanation=(
                f"You told us the request sends the {label} header, but its value was "
                "not in your email, so we could not check it."
            ),
            solution=(
                f"No change is needed if the {label} is generated per request as "
                "described in https://eps.eko.in/docs/how-auth-works."
            ),
        )

    def _issue(
        self,
        context: DiagnosisContext,
        *,
        code: IssueCode,
        status: ValidationStatus,
        confidence: Confidence,
        field_name: str,
        explanation: str,
        solution: str,
        provided: str | None = None,
        authority: RuleAuthority | None = None,
    ) -> Issue:
        return Issue(
            issue_code=code,
            category=self.category,
            field_name=field_name,
            status=status,
            rule_id=self.rule_id,
            # A finding resting on a business rule says so, even from a rule
            # whose other findings are documented: the two-minute window is
            # not on any published page.
            authority=authority or self.authority,
            confidence=confidence,
            evidence_reference=context.ref(field_name),
            # A signature and a timestamp are the partner's own values and are
            # safe to quote back -- a signature is single-use and derived, and a
            # timestamp is a clock reading. The Authenticator Key never appears.
            provided_value=provided,
            explanation=explanation,
            solution=solution,
        )


class SecretKeyRule(_SigningRule):
    """Recompute the signature and compare. Owns the ``secret_key`` check record."""

    rule_id = "AUTH.SECRET_KEY"

    def _status(self, context: DiagnosisContext) -> ValidationStatus:
        provided = _provided(context, "secret_key")
        if not provided:
            if _declared(context, "secret_key"):
                return ValidationStatus.UNCONFIRMED
            return ValidationStatus.MISSING
        timestamp = _provided(context, "secret_key_timestamp")
        if not context.profile.access_key or not eps.is_timestamp_shaped(timestamp):
            return ValidationStatus.UNCONFIRMED
        assert timestamp is not None  # is_timestamp_shaped rejected None
        access_key = context.profile.access_key.reveal()
        if eps.looks_like_access_key(provided, access_key):
            return ValidationStatus.INVALID
        if looks_masked(provided):
            expected = Secret(eps.compute_secret_key(access_key, timestamp.strip()))
            if compare_masked(provided, expected) is MaskedMatch.DIFFERS:
                return ValidationStatus.INVALID
            return ValidationStatus.UNCONFIRMED
        if eps.matches(provided, access_key, timestamp.strip()):
            return ValidationStatus.VALID
        return ValidationStatus.INVALID

    def record(self, context: DiagnosisContext) -> list[CheckRecord]:
        return [
            CheckRecord(
                rule_id=self.rule_id,
                field_name="secret_key",
                label="secret key",
                status=self._status(context),
            )
        ]

    def evaluate(self, context: DiagnosisContext) -> list[Issue]:
        provided = _provided(context, "secret_key")
        if not provided:
            if _declared(context, "secret_key"):
                return [self._declared_issue(context, "secret_key", "secret-key")]
            if context.no_request_was_shared:
                # Response-only mail: the same stand-down the credential, body
                # and method rules make. Absent from a request nobody pasted.
                return []
            return [self._missing(context)]

        access_key = context.profile.access_key
        if not access_key:
            return [self._unverifiable(context, "we do not hold the Authenticator Key")]

        if eps.looks_like_access_key(provided, access_key.reveal()):
            return [self._raw_key(context, provided)]

        # Before the base64 check, not after. A redaction is not base64, so the
        # other order answered every partner who masked their signature with
        # "your secret-key is malformed" -- a confident, wrong, and unhelpful
        # verdict about something they did deliberately.
        if looks_masked(provided):
            return [self._masked(context, provided, access_key)]

        if not eps.is_base64(provided):
            if context.is_ocr_only("secret_key"):
                # G3. A signature is base64, and base64 is exactly where OCR's
                # lookalike glyphs land -- `I`/`l`, `O`/`0`, `S`/`5` are all
                # legal base64 characters, and `+`/`/`/`=` are read wrong
                # routinely. Two screenshots of the *same* request gave signing
                # secrets differing in five characters, so at most one can be
                # right and nothing in the image says which. "Your secret-key
                # is not a base64 value" at CONFIRMED about a value we
                # transcribed ourselves is a false accusation; the existing
                # `_unverifiable` already says the true thing.
                return [
                    self._unverifiable(
                        context,
                        "it was read from a screenshot and the value we read is not a "
                        "base64 signature",
                    )
                ]
            return [self._malformed(context, provided)]

        timestamp = _provided(context, "secret_key_timestamp")
        if not timestamp and _declared(context, "secret_key_timestamp"):
            # They listed the timestamp and kept its value back. The timestamp
            # rule already says "you told us"; asking again for the headers here
            # would be the double ask `_declared_issue` exists to stop.
            return [
                self._unverifiable(
                    context,
                    "the secret-key-timestamp it was generated with was not in your email",
                    solution=(
                        "No change is needed if the secret-key is generated from the same "
                        "timestamp you send in the secret-key-timestamp header, as described "
                        "in https://eps.eko.in/docs/how-auth-works."
                    ),
                )
            ]
        if not eps.is_timestamp_shaped(timestamp):
            # No usable message to sign, so no verdict is possible. Distinct
            # from a mismatch: the timestamp rule reports the timestamp, and
            # inventing one here would compute a signature for a request that
            # was never sent.
            return [
                self._unverifiable(
                    context,
                    "the request carries no usable secret-key-timestamp to check it against",
                )
            ]

        assert timestamp is not None
        if eps.matches(provided, access_key.reveal(), timestamp.strip()):
            return []
        return [self._mismatch(context, provided, timestamp.strip())]

    # -- outcomes ----------------------------------------------------------
    def _raw_key(self, context: DiagnosisContext, provided: str) -> Issue:
        """The single most useful finding in this rule set."""
        return self._issue(
            context,
            code=IssueCode.SECRET_KEY_IS_AUTH_KEY,
            status=ValidationStatus.INVALID,
            confidence=Confidence.CONFIRMED,
            field_name="secret_key",
            # Their own Authenticator Key, so it is never quoted back: a value
            # that must not appear in a reply does not become quotable by the
            # partner having mislaid it into a header.
            provided=None,
            explanation=(
                "The secret-key header contains your Authenticator Key itself, rather than "
                "a signature generated from it."
            ),
            solution=(
                "The Authenticator Key is the input used to generate the secret-key; it is "
                "never sent as a header. Generate the secret-key for each request as "
                "described in the authentication guide "
                "(https://eps.eko.in/docs/how-auth-works), and send that value instead."
            ),
        )

    def _mismatch(self, context: DiagnosisContext, provided: str, timestamp: str) -> Issue:
        return self._issue(
            context,
            code=IssueCode.SECRET_KEY_NOT_DERIVED,
            status=ValidationStatus.INVALID,
            confidence=Confidence.CONFIRMED,
            field_name="secret_key",
            provided=provided,
            explanation=(
                "The secret-key does not match the signature generated from your "
                f"Authenticator Key and the secret-key-timestamp {timestamp} that was sent "
                "with it."
            ),
            solution=(
                "Please regenerate the secret-key using the same timestamp you send in the "
                "secret-key-timestamp header, following "
                "https://eps.eko.in/docs/how-auth-works. The two must be generated together "
                "for each request."
            ),
        )

    def _masked(self, context: DiagnosisContext, provided: str, access_key: Secret) -> Issue:
        """A redacted signature, judged on the characters left visible.

        The signature is the one credential here we can always reconstruct: it
        is derived, not stored, so given the partner's own timestamp we compute
        exactly what they should have sent and compare their visible characters
        against it. A disagreement is proof, and it is worth as much as a full
        mismatch -- more, in a way, because they showed us the evidence.
        """
        timestamp = _provided(context, "secret_key_timestamp")
        visible = _visible_quote(provided)

        if not eps.is_timestamp_shaped(timestamp):
            return self._unverifiable(
                context,
                "it is masked and the request carries no usable secret-key-timestamp to "
                "reconstruct it from",
            )

        assert timestamp is not None  # is_timestamp_shaped rejected None
        stamp = timestamp.strip()
        expected = Secret(eps.compute_secret_key(access_key.reveal(), stamp))
        agreement = compare_masked(provided, expected)

        if agreement is MaskedMatch.DIFFERS:
            return self._issue(
                context,
                code=IssueCode.SECRET_KEY_NOT_DERIVED,
                status=ValidationStatus.INVALID,
                confidence=Confidence.CONFIRMED,
                field_name="secret_key",
                provided=provided,
                explanation=(
                    f"The secret-key you sent is masked, and the characters left visible "
                    f"({visible}) do not match the signature generated from your "
                    f"Authenticator Key and the secret-key-timestamp {stamp} sent with it."
                ),
                solution=(
                    "Please regenerate the secret-key using the same timestamp you send in "
                    "the secret-key-timestamp header, following "
                    "https://eps.eko.in/docs/how-auth-works. The two must be generated "
                    "together for each request."
                ),
            )

        if agreement is MaskedMatch.AGREES:
            return self._issue(
                context,
                code=IssueCode.MISSING_CREDENTIAL,
                status=ValidationStatus.UNCONFIRMED,
                confidence=Confidence.UNCONFIRMED,
                field_name="secret_key",
                provided=provided,
                explanation=(
                    f"The secret-key was masked in your email. The characters you left "
                    f"visible ({visible}) match the signature generated from your "
                    f"Authenticator Key and the secret-key-timestamp {stamp}, so the "
                    "signature does not appear to be the problem — but the hidden portion "
                    "could not be checked."
                ),
                solution=(
                    "No change needed to the secret-key unless the hidden portion differs. "
                    "If the call is still failing, the cause is more likely one of the "
                    "other items above."
                ),
            )

        return self._unverifiable(
            context, "it is masked and too little of it was left visible to compare"
        )

    def _malformed(self, context: DiagnosisContext, provided: str) -> Issue:
        return self._issue(
            context,
            code=IssueCode.SECRET_KEY_MALFORMED,
            status=ValidationStatus.INVALID,
            confidence=Confidence.CONFIRMED,
            field_name="secret_key",
            provided=provided,
            explanation=(
                "The secret-key is not a base64 value, so it cannot be a generated "
                "signature."
            ),
            solution=(
                "Please generate the secret-key as described in "
                "https://eps.eko.in/docs/how-auth-works and send the resulting value."
            ),
        )

    def _missing(self, context: DiagnosisContext) -> Issue:
        return self._issue(
            context,
            code=IssueCode.MISSING_CREDENTIAL,
            status=ValidationStatus.MISSING,
            confidence=Confidence.UNCONFIRMED,
            field_name="secret_key",
            explanation="The secret-key header was not present in the request you shared.",
            solution=(
                "Please include the secret-key header, generated per request as described "
                "in https://eps.eko.in/docs/how-auth-works."
            ),
        )

    def _unverifiable(
        self, context: DiagnosisContext, why: str, *, solution: str | None = None
    ) -> Issue:
        """We could not reach a verdict. The partner's own value still travels
        with the finding -- a signature is derived and single-use, so quoting it
        back discloses nothing, and the corrected-command builder needs it to
        know their value was a redaction it must not reprint."""
        return self._issue(
            context,
            code=IssueCode.MISSING_CREDENTIAL,
            status=ValidationStatus.UNCONFIRMED,
            confidence=Confidence.UNCONFIRMED,
            field_name="secret_key",
            provided=_provided(context, "secret_key"),
            explanation=f"The secret-key could not be verified because {why}.",
            solution=solution
            or (
                "Please share the full request headers, including the "
                "secret-key-timestamp used to generate the secret-key."
            ),
        )


class SecretKeyTimestampRule(_SigningRule):
    """Shape, then freshness. Owns the ``secret_key_timestamp`` check record."""

    rule_id = "AUTH.SECRET_KEY_TIMESTAMP"

    def __init__(self, tolerance_ms: int = DEFAULT_TOLERANCE_MS) -> None:
        self.tolerance_ms = tolerance_ms

    def _status(self, context: DiagnosisContext) -> ValidationStatus:
        provided = _provided(context, "secret_key_timestamp")
        if not provided:
            if _declared(context, "secret_key_timestamp"):
                return ValidationStatus.UNCONFIRMED
            return ValidationStatus.MISSING
        if looks_masked(provided):
            if self._masked_proven_stale(context, provided) is not None:
                return ValidationStatus.INVALID
            return ValidationStatus.UNCONFIRMED
        if not eps.is_timestamp_shaped(provided):
            return ValidationStatus.INVALID
        if eps.timestamp_unit(provided) != "milliseconds":
            return ValidationStatus.INVALID
        # Freshness is part of this record, not only of the finding. It used to
        # stop at the shape, so a stale timestamp recorded VALID *and* produced
        # a staleness finding -- and the drafter's "these are correct" line
        # reads the records, so one reply listed the timestamp as verified and
        # as unverifiable at the same time. UNCONFIRMED, not INVALID, to match
        # the finding: staleness is measured against the email, so it is a
        # suspicion rather than a proof.
        #
        # The server's own `Date` comes first. Measured against it the window
        # is the real two minutes and the verdict is a fact either way: past it
        # is INVALID, inside it is VALID, and the email is not consulted.
        age = self._server_age_ms(context, provided)
        if age is not None:
            if age > _EXPIRY_MS:
                return ValidationStatus.INVALID
            if -age > _EXPIRY_MS:
                return ValidationStatus.UNCONFIRMED
            return ValidationStatus.VALID
        anchor = self._anchor_ms(context)
        if anchor is None:
            return ValidationStatus.UNCONFIRMED
        if anchor - int(provided.strip()) > PROVEN_STALE_AFTER_MS:
            return ValidationStatus.INVALID
        if self._staleness_ms(anchor, provided) is not None:
            return ValidationStatus.UNCONFIRMED
        return ValidationStatus.VALID

    def record(self, context: DiagnosisContext) -> list[CheckRecord]:
        return [
            CheckRecord(
                rule_id=self.rule_id,
                field_name="secret_key_timestamp",
                label="secret key timestamp",
                status=self._status(context),
            )
        ]

    def evaluate(self, context: DiagnosisContext) -> list[Issue]:
        provided = _provided(context, "secret_key_timestamp")
        if not provided and _declared(context, "secret_key_timestamp"):
            return [
                self._declared_issue(
                    context, "secret_key_timestamp", "secret-key-timestamp"
                )
            ]
        if not provided and context.no_request_was_shared:
            return []  # response-only mail -- see `SecretKeyRule.evaluate`
        if not provided:
            return [
                self._issue(
                    context,
                    code=IssueCode.MISSING_CREDENTIAL,
                    status=ValidationStatus.MISSING,
                    confidence=Confidence.UNCONFIRMED,
                    field_name="secret_key_timestamp",
                    explanation=(
                        "The secret-key-timestamp header was not present in the request "
                        "you shared."
                    ),
                    solution=(
                        "Please include the secret-key-timestamp header, carrying the same "
                        "millisecond timestamp used to generate the secret-key."
                    ),
                )
            ]

        if looks_masked(provided):
            # Before the shape check. A redaction is not digits, so the other
            # order told a partner who masked their timestamp that it "is not a
            # Unix timestamp in milliseconds" -- confidently wrong about
            # something they did on purpose, and the same mistake the masked
            # secret-key branch above exists to prevent.
            #
            # Unless what they left visible already settles it: `1775****5166`
            # is some time in early April 2026 whatever the hidden digits are.
            stale = self._masked_proven_stale(context, provided)
            if stale is not None:
                return [stale]
            return [self._masked_timestamp(context, provided)]

        if not eps.is_timestamp_shaped(provided):
            return [
                self._issue(
                    context,
                    code=IssueCode.TIMESTAMP_MALFORMED,
                    status=ValidationStatus.INVALID,
                    confidence=Confidence.CONFIRMED,
                    field_name="secret_key_timestamp",
                    provided=provided,
                    explanation=(
                        "The secret-key-timestamp is not a Unix timestamp in milliseconds."
                    ),
                    solution=(
                        "Please send the current time in milliseconds since the Unix epoch "
                        "(a 13-digit number), and generate the secret-key from that same "
                        "value."
                    ),
                )
            ]

        unit = eps.timestamp_unit(provided)
        if unit != "milliseconds":
            return [self._wrong_unit(context, provided, unit)]

        age = self._server_age_ms(context, provided)
        if age is not None:
            if age > _EXPIRY_MS:
                return [self._expired(context, provided, age)]
            if -age > _EXPIRY_MS:
                return [self._ahead_of_server(context, provided, age)]
            return []

        anchor = self._anchor_ms(context)
        if anchor is None:
            return [self._freshness_unmeasured(context, provided)]

        stamp = int(provided.strip())
        if anchor - stamp > PROVEN_STALE_AFTER_MS:
            return [
                self._expired_before_the_mail(
                    context,
                    provided,
                    when=eps.describe_epoch_ms(stamp),
                    gap_ms=anchor - stamp,
                )
            ]

        stale = self._staleness_ms(anchor, provided)
        if stale is None:
            return []
        return [
            self._issue(
                context,
                code=IssueCode.TIMESTAMP_STALE,
                status=ValidationStatus.UNCONFIRMED,
                # LIKELY, never CONFIRMED: this is measured against when the
                # email was sent, not when the request was made, and a partner
                # pasting yesterday's failure is completely ordinary.
                confidence=Confidence.LIKELY,
                field_name="secret_key_timestamp",
                provided=provided,
                explanation=(
                    "The secret-key-timestamp is "
                    f"{'ahead of' if stale < 0 else 'well before'} the time this request "
                    "was reported, which usually means the timestamp is not being "
                    "regenerated for each call."
                ),
                solution=(
                    "The secret-key and secret-key-timestamp must both be generated fresh "
                    "for every request. Please confirm the server clock is correct and that "
                    "neither value is being cached or reused."
                ),
            )
        ]

    def _masked_proven_stale(
        self, context: DiagnosisContext, provided: str
    ) -> Issue | None:
        """A masked timestamp whose visible lead already puts it past
        `PROVEN_STALE_AFTER_MS`, or ``None``.

        Judged on the **latest** value the hidden digits allow -- the lead
        padded with nines to thirteen digits -- so the verdict holds whatever
        was hidden. Only the lead counts: `visible_edges` cannot position the
        tail, and the tail of a timestamp says nothing about its date anyway.
        ``None`` for anything it cannot bound: no anchor, no lead, a lead that
        is not all digits, or one already thirteen digits long.
        """
        anchor = self._anchor_ms(context)
        edges = visible_edges(provided.strip())
        if anchor is None or edges is None:
            return None
        lead = edges[0].strip()
        if not lead.isdigit() or len(lead) >= _MS_DIGITS:
            return None
        earliest = int(lead.ljust(_MS_DIGITS, "0"))
        latest = int(lead.ljust(_MS_DIGITS, "9"))
        if anchor - latest <= PROVEN_STALE_AFTER_MS:
            return None
        return self._expired_before_the_mail(
            context,
            provided,
            when=(
                f"some time between {eps.describe_epoch_ms(earliest)} and "
                f"{eps.describe_epoch_ms(latest)}, whatever the hidden digits are, "
                f"since it starts with {lead}"
            ),
            gap_ms=anchor - latest,
            at_least=True,
        )

    def _expired_before_the_mail(
        self,
        context: DiagnosisContext,
        provided: str,
        *,
        when: str,
        gap_ms: int,
        at_least: bool = False,
    ) -> Issue:
        """More than `PROVEN_STALE_AFTER_MS` before the mail: proven expired.

        ``CONFIRMED``/``INVALID`` like `_expired`, and for the same reason it
        can lift the production-401 refusal (`our_end.signing_fault_proven`):
        a timestamp days older than the report cannot have been inside a
        two-minute window when the call was made, so the 401 is the partner's
        to fix. ``BUSINESS_RULE`` -- both the window and the seven days are
        ours, not the published page's.
        """
        return self._issue(
            context,
            code=IssueCode.TIMESTAMP_EXPIRED,
            status=ValidationStatus.INVALID,
            confidence=Confidence.CONFIRMED,
            field_name="secret_key_timestamp",
            provided=provided,
            authority=RuleAuthority.BUSINESS_RULE,
            explanation=(
                f"The secret-key-timestamp ({_visible_quote(provided)}) is {when}. "
                f"That is {'at least ' if at_least else ''}{eps.describe_gap_ms(gap_ms)} "
                "before you reported this request to us. A secret-key-timestamp, and "
                f"the secret-key generated from it, are valid for {_WINDOW_MINUTES} "
                "minutes, so a request carrying this one is refused. This usually "
                "means one timestamp and secret-key are being stored and reused "
                "instead of being generated for each call."
            ),
            solution=(
                "Please generate a new secret-key-timestamp (the current time in "
                "milliseconds, 13 digits) and a new secret-key from it immediately "
                "before every request, and send the request straight away — within "
                f"{_WINDOW_MINUTES} minutes. Do not store, reuse or queue them, and "
                "make sure your server clock is correct."
            ),
        )

    def _masked_timestamp(self, context: DiagnosisContext, provided: str) -> Issue:
        """They redacted a value that is not secret, and it costs them the
        signature check too.

        Unlike a key, there is nothing to compare a timestamp against -- the
        correct value is the clock at the moment they sent the request, which we
        do not have and could not know. So this asks, and the useful part of the
        ask is *why*: a clock reading is not sensitive, and hiding it is what
        stopped the signature being verified, since the signature is derived
        from this exact string.
        """
        return self._issue(
            context,
            code=IssueCode.MISSING_CREDENTIAL,
            status=ValidationStatus.UNCONFIRMED,
            confidence=Confidence.UNCONFIRMED,
            field_name="secret_key_timestamp",
            provided=provided,
            explanation=(
                f"The secret-key-timestamp ({_visible_quote(provided)}) was masked in "
                "your email, so it could not be checked — and because the secret-key is "
                "generated from this exact value, the signature could not be checked "
                "either."
            ),
            solution=(
                "The secret-key-timestamp is not a sensitive value — it is only a clock "
                "reading — so please resend the request with it in full. It should be a "
                "13-digit millisecond timestamp."
            ),
        )

    def _wrong_unit(self, context: DiagnosisContext, provided: str, unit: str | None) -> Issue:
        """Digit-shaped, but not milliseconds.

        Reported instead of staleness, never alongside it. A seconds epoch read
        as milliseconds lands in 1970, so the freshness rule would fire too and
        say the clock is decades out -- true of the number, useless to the
        partner, and it buries the one-line fix underneath it.

        ``CONFIRMED``: this needs no clock and no tolerance. The specification
        says milliseconds, thirteen digits is what milliseconds looks like, and
        the value in front of us is not that.
        """
        digits = len(provided.strip())
        named = (
            f"a Unix timestamp in {unit}"
            if unit in ("seconds", "microseconds")
            else f"a {digits}-digit value"
        )
        return self._issue(
            context,
            code=IssueCode.TIMESTAMP_WRONG_UNIT,
            status=ValidationStatus.INVALID,
            confidence=Confidence.CONFIRMED,
            field_name="secret_key_timestamp",
            provided=provided,
            explanation=(
                f"The secret-key-timestamp {provided.strip()} is {named}. The API expects "
                "milliseconds since the Unix epoch, which is a 13-digit number."
            ),
            solution=(
                "Please send the current time in milliseconds — multiply your current "
                "value by 1000 if you are generating seconds — and generate the "
                "secret-key from that same 13-digit value. Both must be generated "
                "together for every request."
            ),
        )

    def _freshness_unmeasured(self, context: DiagnosisContext, provided: str) -> Issue:
        """We never measured freshness, and we say so.

        This used to be a bare ``return []``. Nothing landed in the findings,
        the check record said ``VALID``, and nothing appeared in
        ``missing_information`` -- so a reviewer could not tell "the timestamp
        was fresh" from "freshness was never looked at". Those want different
        next actions, and the silent one is the dangerous one.

        ``UNCONFIRMED``/``UNCONFIRMED``, so the drafter renders it in the
        "could not verify" list rather than as a numbered fix: nothing here is
        the partner's mistake. The ask is still theirs to answer, though -- they
        are the only ones who know when the call was made.
        """
        return self._issue(
            context,
            code=IssueCode.TIMESTAMP_FRESHNESS_UNMEASURED,
            status=ValidationStatus.UNCONFIRMED,
            confidence=Confidence.UNCONFIRMED,
            field_name="secret_key_timestamp",
            provided=provided,
            explanation=(
                "The secret-key-timestamp is a valid 13-digit millisecond value, but we "
                "could not tell whether it was generated fresh for this call: nothing in "
                "the thread said when the request was actually sent."
            ),
            solution=(
                "Please confirm roughly when this request was made. The secret-key and "
                "secret-key-timestamp must both be generated fresh for every call, so a "
                "reused timestamp is worth ruling out."
            ),
        )

    def _server_age_ms(self, context: DiagnosisContext, provided: str) -> int | None:
        """How long after its timestamp the server answered, or ``None``.

        Read off a pasted response ``Date:`` header -- the server's clock at the
        moment it answered, which is the clock the two-minute window runs on.
        Negative when the timestamp is *after* the server's time. ``None`` when
        no such header was pasted, which leaves the email-anchored check below
        exactly as it was.
        """
        response = context.response
        if response is None or response.server_date_ms is None:
            return None
        return response.server_date_ms - int(provided.strip())

    def _expired(self, context: DiagnosisContext, provided: str, age_ms: int) -> Issue:
        """Proven past the two-minute window, against the server's own clock.

        ``CONFIRMED``: both numbers are in the partner's own paste -- the
        timestamp they sent and the ``Date`` the server answered with -- and
        nothing about it depends on when they emailed us. ``BUSINESS_RULE``,
        because the window is not on any published page
        (`config/business_rules.json` -> ``secret_key_validity_window``).
        """
        server_ms = int(provided.strip()) + age_ms
        return self._issue(
            context,
            code=IssueCode.TIMESTAMP_EXPIRED,
            status=ValidationStatus.INVALID,
            confidence=Confidence.CONFIRMED,
            field_name="secret_key_timestamp",
            provided=provided,
            authority=RuleAuthority.BUSINESS_RULE,
            explanation=(
                f"The secret-key-timestamp {provided.strip()} is "
                f"{eps.describe_epoch_ms(int(provided.strip()))}, and our server "
                f"answered this request at {eps.describe_epoch_ms(server_ms)} — "
                f"{eps.describe_gap_ms(age_ms)} later. A secret-key-timestamp, and the "
                f"secret-key generated from it, are valid for "
                f"{_WINDOW_MINUTES} minutes, so this request had already expired when "
                "it reached us."
            ),
            solution=(
                "Please generate a new secret-key-timestamp and a new secret-key "
                "immediately before sending each request, and send the request "
                f"straight away — within {_WINDOW_MINUTES} minutes. Do not store, "
                "reuse or queue them, and make sure your server clock is correct."
            ),
        )

    def _ahead_of_server(
        self, context: DiagnosisContext, provided: str, age_ms: int
    ) -> Issue:
        """The timestamp is later than the server's own clock.

        ``LIKELY``, not ``CONFIRMED``: the rule we were given is about expiry,
        and whether the platform also refuses a timestamp from the future is not
        established. What is certain is that their clock and ours disagree.
        """
        server_ms = int(provided.strip()) + age_ms
        return self._issue(
            context,
            code=IssueCode.TIMESTAMP_STALE,
            status=ValidationStatus.UNCONFIRMED,
            confidence=Confidence.LIKELY,
            field_name="secret_key_timestamp",
            provided=provided,
            authority=RuleAuthority.BUSINESS_RULE,
            explanation=(
                f"The secret-key-timestamp {provided.strip()} is "
                f"{eps.describe_epoch_ms(int(provided.strip()))}, which is "
                f"{eps.describe_gap_ms(age_ms)} ahead of our server's time when it "
                f"answered ({eps.describe_epoch_ms(server_ms)}). Your server clock "
                "appears to be running fast."
            ),
            solution=(
                "Please correct your server clock (sync it with an NTP time source), "
                "then generate a new secret-key-timestamp and secret-key for each "
                "request."
            ),
        )

    def _anchor_ms(self, context: DiagnosisContext) -> int | None:
        """The carrying message's time in milliseconds, or ``None``.

        ``None`` means nobody supplied one. Deliberately never the wall clock:
        a ticket arrives hours or days after the request it describes, so
        against our own clock every production ticket reads as stale -- and
        reading a clock here would break determinism outright.
        """
        if context.now == _NO_CLOCK:
            return None
        return int(context.now.timestamp() * 1000)

    def _staleness_ms(self, anchor_ms: int, provided: str) -> int | None:
        """Signed distance from the carrying message, or ``None`` if in tolerance.

        Takes the anchor rather than the context so that "no anchor" cannot be
        confused with "in tolerance" -- one `None` used to mean both, which is
        what made the unmeasured case silent.
        """
        difference = anchor_ms - int(provided.strip())
        if abs(difference) <= self.tolerance_ms:
            return None
        return difference


class AuthKeyExposureRule(_SigningRule):
    """The Authenticator Key is travelling in a request header.

    Not fatal to the call -- the platform ignores the header -- so it is never
    the headline. It is reported because a signing key in a request header is
    logged by every proxy between them and us, and a partner who is doing this
    should be told once, plainly.

    Fires only on an exact match against the key we hold for this partner. A
    heuristic ("this header looks like a UUID") would flag ordinary requests and
    teach people to ignore the finding.
    """

    rule_id = "AUTH.AUTH_KEY_EXPOSED"
    category = IssueCategory.AUTH
    authority = RuleAuthority.BUSINESS_RULE

    def evaluate(self, context: DiagnosisContext) -> list[Issue]:
        access_key = context.profile.access_key
        if not access_key:
            return []
        if not self._is_present(context, access_key):
            return []
        return [
            self._issue(
                context,
                code=IssueCode.AUTH_KEY_EXPOSED,
                status=ValidationStatus.INVALID,
                confidence=Confidence.CONFIRMED,
                field_name="auth_key",
                # Never quoted back, in any form.
                provided=None,
                explanation=(
                    "The request includes your Authenticator Key. It is not one of the "
                    "API's headers, and it is the key used to generate the secret-key."
                ),
                solution=(
                    "Please remove the Authenticator Key from the request. It should be held "
                    "on your server and used only to generate the secret-key for each call."
                ),
            )
        ]

    #: Owned by :class:`SecretKeyRule`. The key sitting in ``secret-key`` is one
    #: mistake, not two, and it already gets the finding that tells them what to
    #: do about it -- generate a signature. Reporting the exposure as well would
    #: hand a partner two entries for one line of their code.
    _OWNED_ELSEWHERE = ("secret-key", "secret_key")

    @classmethod
    def _is_present(cls, context: DiagnosisContext, access_key: Secret) -> bool:
        """Anywhere in the request except where another rule already reports it.

        Checking only the ``auth-key`` header would miss the partner who put it
        in the payload, which is the same disclosure. Checking the raw body is
        what catches it inside a pasted JSON blob the parser did not split.
        """
        raw = access_key.reveal()
        for name, value in context.request.headers:
            if name.strip().lower() in cls._OWNED_ELSEWHERE:
                continue
            if value.strip() == raw:
                return True
        for key, value in context.request.body:
            if key.strip().lower() in cls._OWNED_ELSEWHERE:
                continue
            if str(value).strip() == raw:
                return True
        if raw not in (context.request.raw_body or ""):
            return False
        # In the raw body we cannot see which field holds it, so fall back to
        # asking whether some *other* field already accounts for it.
        return not any(
            value.strip() == raw
            for name, value in context.request.headers
            if name.strip().lower() in cls._OWNED_ELSEWHERE
        )


def signature_rules(tolerance_ms: int = DEFAULT_TOLERANCE_MS) -> list[ValidationRule]:
    return [
        SecretKeyRule(),
        SecretKeyTimestampRule(tolerance_ms),
        AuthKeyExposureRule(),
    ]
