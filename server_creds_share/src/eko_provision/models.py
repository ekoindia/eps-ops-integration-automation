"""The typed vocabulary every stage boundary speaks.

All models are frozen with ``extra="forbid"``.  Frozen because a stage should never mutate what
an earlier stage established -- if PROVISION wants a different username than DB_LOOKUP derived,
that is a bug, and it should be a loud one.  ``extra="forbid"`` because a silently-accepted
misspelled field is how a credential ends up empty in a rendered email.

Secrets are ``SecretStr``, so an accidental f-string renders ``**********`` rather than the
value.  That is belt to the redaction filter's braces (INV-3): the filter catches what reaches a
log, ``SecretStr`` catches what never should have been interpolated in the first place.
"""

from __future__ import annotations

import re
import string
from enum import Enum
from typing import Annotated
from uuid import UUID

from pydantic import (
    BaseModel,
    ConfigDict,
    EmailStr,
    IPvAnyAddress,
    SecretStr,
    StringConstraints,
    field_validator,
    model_validator,
)

from .errors import QuarantineError
from .logging_setup import get_logger

log = get_logger(__name__)

#: Characters kept when deriving a 3scale username from a DisplayName.
#:
#: The exact set 3scale rejects is NOT yet known -- it gets confirmed during the Phase 5
#: recording session, by deliberately tripping the form's validation.  Alphanumeric-only is the
#: conservative assumption: it cannot produce a character the portal refuses, at the cost of
#: possibly stripping one it would have accepted.
USERNAME_ALLOWED = frozenset(string.ascii_letters + string.digits)

#: Sample values from the specification.  If any of these reaches a CredentialBundle it means a
#: fixture leaked into a production path, so refuse to build one (spec 4.5 pre-flight).
SPEC_SAMPLE_VALUES = frozenset(
    {
        "NjkxYWMyYjEtMzlmZi1iM2MwLTUxNjYtOGY1MjIzMmYxYjhh",
        "691ac2b1-39ff-b3c0-5166-8f52232f1b8a",
        "6000005341",
    }
)

#: A CSP / Eko id.  Alphanumeric, NOT digits-only.
#:
#: Both shapes occur in real approval mail: ``41570001`` (spec example, taken from the subject's
#: trailing underscore token) and ``C7728001`` (a letter-prefixed id from an ``EKO id :`` body
#: label).  A digits-only rule would quarantine every lettered account, so the constraint is
#: "alphanumeric, at least four characters, at least one digit" -- tight enough to reject a
#: mis-parsed label or a stray word, loose enough for both real formats.
_CSP_CODE = re.compile(r"^(?=.*\d)[A-Za-z0-9]{4,}$")

CspCodeString = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


def normalise_csp_code(candidate: str) -> str | None:
    """Upper-case a CSP/Eko id if it is shaped like one, else ``None``.

    Public so Phase 2 can check a code found in support mail against the **same** rule Phase 1
    parses approval mail with. A second copy of the regex is how ``C7728001`` ends up accepted by
    one half of the system and quarantined by the other -- and the shape here was already widened
    once, from digits-only, because lettered ids are real.

    Returns rather than raises: a support mail carrying a malformed code is an ordinary thing to
    report back to the partner, not an exception. ``ApprovalRequest._valid_csp_code`` still raises,
    because there a bad code means a request that cannot be provisioned.
    """
    normalised = candidate.strip().upper()
    return normalised if _CSP_CODE.match(normalised) else None


class Stage(str, Enum):
    """Where a request has got to.  Transition legality lives in ``state.LEGAL``."""

    NEW = "NEW"
    PARSED = "PARSED"
    DB_RESOLVED = "DB_RESOLVED"
    ACCOUNT_CREATED = "ACCOUNT_CREATED"
    ACCOUNT_REUSED = "ACCOUNT_REUSED"
    APP_ACCEPTED = "APP_ACCEPTED"
    WHITELISTED = "WHITELISTED"
    KEY_HARVESTED = "KEY_HARVESTED"
    #: The credential mail is out of our hands: created, and sent if ``ALLOW_EMAIL_SEND`` is on.
    #: Renamed from ``DRAFT_CREDS_CREATED`` when direct send landed; ``state`` migrates the old
    #: string on open, so the three historic rows still render.
    CREDS_SENT = "CREDS_SENT"
    COMPLETED = "COMPLETED"
    IGNORED = "IGNORED"
    QUARANTINED = "QUARANTINED"
    FAILED = "FAILED"
    #: A gate refused. ROUTINE and expected: under the cron division of labour a new-account partner
    #: waits here for a human to run it with ALLOW_ACCOUNT_CREATION=1. It is a work queue, not an
    #: alarm -- it does NOT affect /health, because a signal that is red most weeks is dead.
    BLOCKED = "BLOCKED"
    #: Attempts exhausted (MAX_ATTEMPTS). ABNORMAL: something kept failing that we expected to work,
    #: so this alerts and marks /health unhealthy. Kept distinct from BLOCKED for the same reason
    #: both are kept distinct from QUARANTINED -- mixing routine with abnormal makes both unreadable.
    PARKED = "PARKED"


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class IncomingMessage(_Frozen):
    """One Gmail message, with everything a correct reply-all needs.

    ``rfc822_message_id`` is the ``Message-ID`` *header*, not the Gmail API's ``message_id`` --
    they are different identifiers and only the header threads correctly in a client.
    """

    message_id: str
    thread_id: str
    rfc822_message_id: str
    references: str | None = None
    in_reply_to: str | None = None
    date_header: str | None = None
    from_addr: EmailStr
    from_display: str | None = None
    to: tuple[EmailStr, ...] = ()
    cc: tuple[EmailStr, ...] = ()
    subject: str
    body_text: str


class ApprovalRequest(_Frozen):
    """A parsed approval mail.

    Required fields are only the four the pipeline genuinely cannot proceed without: the id to
    look up, the address to send credentials to, the partner name that becomes the 3scale
    username, and the organisation name.  Everything else is optional.

    That split is deliberate.  Real approval mail varies: the specification's example carries
    Developer Name / Number / Indian IP / Services / Language, and other live mail carries only
    an ``EKO id``, a credential address, and an organisation name.  Requiring the full set would
    quarantine a perfectly actionable request over a field nothing reads.

    ``csp_code`` is authoritative for lookup.  ``eko_code`` is whatever the *other* source said
    -- body label when the code came from the subject, or vice versa -- and exists only to be
    cross-checked.  ``None`` means there was only one source, which is not ambiguity.
    """

    csp_code: CspCodeString
    eko_code: CspCodeString | None = None
    partner_name_from_subject: str
    org_name_from_mail: str
    credential_email: EmailStr
    developer_name: str = ""
    developer_email: EmailStr | None = None
    developer_phone: str = ""
    indian_ips: tuple[IPvAnyAddress, ...] = ()
    services: str = ""
    language: str = ""
    message: IncomingMessage

    @field_validator("csp_code", "eko_code")
    @classmethod
    def _valid_csp_code(cls, v: str | None) -> str | None:
        """Normalise to upper case so ``c7728001`` and ``C7728001`` compare equal.

        The cross-check in ``_codes_agree`` is a string comparison, so a casing difference
        between subject and body would otherwise read as a mismatch and quarantine a healthy
        request.  ``None`` on ``eko_code`` means there was only one source.
        """
        if v is None:
            return None
        normalised = normalise_csp_code(v)
        if normalised is None:
            raise ValueError(
                f"expected an alphanumeric CSP/Eko id with at least one digit, got {v.strip()!r}"
            )
        return normalised

    @model_validator(mode="after")
    def _codes_agree(self) -> ApprovalRequest:
        """INV-4: where both sources name a code, they must name the same one.

        ``eko_code is None`` means only one source carried a code -- nothing to disagree with, so
        nothing to quarantine.
        """
        if self.eko_code is not None and self.csp_code != self.eko_code:
            raise QuarantineError(
                f"CSP code mismatch: one source says {self.csp_code}, the other says "
                f"{self.eko_code} -- refusing to guess which partner this is",
                stage=Stage.PARSED.value,
                csp_code=self.csp_code,
            )
        return self


class WhitelistRequest(_Frozen):
    """A mail asking for an IP to be whitelisted on an account that is already live.

    The common case it exists for: a partner had no IP ready at onboarding, so the approval mail
    carried no ``Indian IP`` line and the account went live without Referrer Filters. Weeks later
    they send one in. Until now that mail reached nobody -- ``parse_approval`` refuses it for
    ``no_credential_email``, and even if it parsed, the CSP row is ``COMPLETED`` and the pipeline
    returns ``ALREADY_PROCESSED``.

    **Three fields, and the absence of the rest is the point.** No credential address, no developer
    details, no organisation name: this request cannot send anything, cannot create anything, and
    needs nothing looked up in the DB. It is deliberately not an ``ApprovalRequest`` with optional
    fields -- sharing the model would let a whitelist mail walk into the provisioning path, and
    that path creates 3scale accounts.

    ``ips`` is non-empty by construction: a whitelist request with nothing to whitelist is not a
    whitelist request, and the parser refuses it before this is built.
    """

    csp_code: CspCodeString
    ips: tuple[IPvAnyAddress, ...]
    message: IncomingMessage

    @field_validator("csp_code")
    @classmethod
    def _valid_csp_code(cls, v: str) -> str:
        normalised = normalise_csp_code(v)
        if normalised is None:
            raise ValueError(
                f"expected an alphanumeric CSP/Eko id with at least one digit, got {v.strip()!r}"
            )
        return normalised

    @field_validator("ips")
    @classmethod
    def _at_least_one_ip(cls, v: tuple[IPvAnyAddress, ...]) -> tuple[IPvAnyAddress, ...]:
        if not v:
            raise ValueError("a whitelist request with no IP in it is not a whitelist request")
        return v


class CspRecord(_Frozen):
    """One row of ``ekocsp``, reduced to the three fields the derivations need."""

    display_name: str
    service_provider: str
    cell: str


def account_org_name(org_name: str, csp_code: str) -> str:
    """The 3scale "Organization/Group Name": the org name with the CSP code in brackets.

    ``QUILLON SERVICES PRIVATE LIMITED`` + ``41750001`` -> ``QUILLON SERVICES PRIVATE LIMITED
    (41750001)``.

    Two reasons this is not decoration. It matches the convention Eko's own ``ekocsp.DisplayName``
    already uses, so an account created by this pipeline is named the same way as one created by
    hand. And ``find_existing`` searches the CSP code *first*, so putting the code in the account
    name makes the duplicate check (INV-2) stronger rather than weaker -- an account named this way
    is findable by code even if the org name was later edited.

    Idempotent: a mail whose ``Organization Name`` already carries the code is left alone rather than
    ending up ``NAME (41750001) (41750001)``. Some do -- the DB's ``DisplayName`` carries it, and an
    operator copying from there into the mail is an obvious way for it to arrive pre-suffixed.
    """
    org_name = org_name.strip()
    return org_name if f"({csp_code})" in org_name else f"{org_name} ({csp_code})"


def _strip_code_suffix(display_name: str, csp_code: str | None) -> str:
    """The inverse of :func:`account_org_name`, for a ``DisplayName`` that already carries the code.

    ``DisplayName`` is filled in by humans and some rows follow the ``NAME (41750001)`` convention
    that ``account_org_name`` reproduces -- that convention is where it came from.  Adopting such a
    value verbatim would be wrong in one specific way: ``DerivedIdentity.org_name`` is documented
    to hold the name *without* the code because ``find_existing`` uses it as a duplicate-search
    term (INV-2), and searching for the bracketed string would miss an account a human created
    under the plain name.  The 3scale form is unaffected either way -- ``account_org_name`` is
    idempotent -- so this exists for the search, not the form.

    Only the exact code is stripped, never a shape that merely looks like one: ``ACME (INDIA)``
    keeps its suffix, and so does ``ACME (41750001)`` when the request is for a different code,
    because at that point the mismatch is a fact worth carrying into the search rather than
    tidying away.
    """
    if not csp_code:
        return display_name
    suffix = f"({csp_code.strip()})"
    if display_name.endswith(suffix):
        return display_name[: -len(suffix)].strip() or display_name
    return display_name


class DerivedIdentity(_Frozen):
    """Everything the 3scale form and the credential email need, derived from ``CspRecord``."""

    username: str
    #: The clean name from the mail, WITHOUT the CSP code. The bracketed form used on the 3scale
    #: account form is built by ``account_org_name()`` -- kept separate because this value is also a
    #: duplicate-search term, and searching for the bracketed string would miss an account created
    #: by hand under the plain name.
    org_name: str
    initiator_id: str
    authenticator_key: UUID
    #: ``ekocsp.service_provider``, carried here rather than re-read later.  It is the key the
    #: Developer Key is written back under, and the read that produces it already happens in
    #: DB_LOOKUP -- fetching it a second time would mean a second trip down two SSH hops for a
    #: number this object was holding all along.  Empty only for a Config built by hand in a test.
    service_provider: str = ""

    @classmethod
    def from_sources(
        cls,
        record: CspRecord,
        authenticator_key: UUID,
        *,
        partner_name: str,
        org_name: str,
        csp_code: str | None = None,
        allow_single_token: bool = False,
    ) -> DerivedIdentity:
        """Combine what the approval mail says about identity with what the DB knows.

        The split matters and is not arbitrary:

        * ``username`` and ``org_name`` come from the **mail** -- the partner name in the subject
          and the ``Organization Name`` label.
        * ``initiator_id`` and ``authenticator_key`` come from the **DB**, because the mail does
          not carry them at all.

        The two sources genuinely disagree in production and that is normal, not an error.  For
        CSPCode ``41520001`` the subject names ``RAMANA SURESH BABU`` (the proprietor) while
        ``DisplayName`` says ``CORVEL SERVICES`` (the trading name).  A hard gate on them matching
        would quarantine a healthy request, so a difference is logged at WARNING and recorded --
        visible, but never blocking.

        **Where the mail is silent, the DB speaks.**  The 2026-08-14 template dropped
        ``Organization Name``, and a two-token subject cannot yield a partner name without
        loosening the CSP-24190001 boilerplate guard.  Both names then come from ``DisplayName``,
        which is the same row the Initiator ID and the Authenticator Key already come from -- so
        this widens no trust boundary.  "The mail wins" is unchanged: it only ever applies to a
        mail that said something.
        """
        display_name = _strip_code_suffix(record.display_name.strip(), csp_code)

        display_parts: list[str] | None = None
        try:
            display_parts = _username_parts(
                display_name, source="DisplayName", allow_single_token=allow_single_token
            )
        except QuarantineError:
            # A DisplayName that yields no username at all (a bare phone number, say -- CSPCode
            # 27728001 holds '9000094737') is not a problem while the mail is authoritative.  It
            # becomes one only if the mail is also silent, which is caught below.
            display_parts = None

        partner_name = partner_name.strip()
        if partner_name:
            parts = _username_parts(
                partner_name,
                source="approval mail partner name",
                allow_single_token=allow_single_token,
            )
            if display_parts is not None and [p.upper() for p in display_parts] != [
                p.upper() for p in parts
            ]:
                log.warning(
                    "approval mail and DisplayName name the partner differently; using the mail",
                    extra={
                        "event": "identity_name_mismatch",
                        "from_mail": ".".join(parts),
                        "from_display_name": ".".join(display_parts),
                    },
                )
        elif display_parts is not None:
            log.info(
                "approval mail names no partner -- using ekocsp.DisplayName for the username",
                extra={
                    "event": "username_from_display_name",
                    "from_display_name": ".".join(display_parts),
                },
            )
            parts = display_parts
        else:
            raise QuarantineError(
                "neither the approval mail nor ekocsp.DisplayName yields a 3scale username",
                stage=Stage.DB_RESOLVED.value,
                csp_code=csp_code,
            )

        if not record.cell.strip():
            raise QuarantineError(
                "ekocsp.CellNumber is empty, so there is no Initiator ID to send",
                stage=Stage.DB_RESOLVED.value,
            )

        org_name = org_name.strip()
        if not org_name:
            if not display_name:
                raise QuarantineError(
                    "neither the approval mail nor ekocsp.DisplayName carries an organisation "
                    "name, so 3scale has nothing to put in the Organization/Group Name field",
                    stage=Stage.DB_RESOLVED.value,
                    csp_code=csp_code,
                )
            log.info(
                "approval mail carries no organisation name -- using ekocsp.DisplayName",
                extra={"event": "org_name_from_display_name", "org_name": display_name},
            )
            org_name = display_name

        if len(parts) == 1:
            # Loud on purpose: this row only got a username because its CSP code is on the
            # single-token exception list, and a one-token 3scale username is not what any other
            # partner gets.  It should be readable in the run log without opening the DB.
            log.warning(
                "single-token username allowed by the per-CSP exception",
                extra={
                    "event": "single_token_username",
                    "username": parts[0],
                },
            )

        return cls(
            username=".".join(parts),
            org_name=org_name,
            initiator_id=record.cell.strip(),
            authenticator_key=authenticator_key,
            service_provider=record.service_provider,
        )


class ProvisionedAccount(_Frozen):
    """The outcome of the PROVISION stage.

    ``created`` is the INV-2 audit trail: it records which path the idempotency gate took, so
    "did we create a duplicate?" is answerable from state alone.
    """

    account_id: str
    application_id: str
    created: bool
    password_fingerprint: str


class CredentialBundle(_Frozen):
    """The three values that go into the credential email.

    Guarded against fixture leakage: if a spec sample value appears here, something has wired a
    test double into a production path and the draft must not be built.
    """

    user_key: SecretStr
    initiator_id: str
    authenticator_key: SecretStr

    @model_validator(mode="after")
    def _reject_spec_samples(self) -> CredentialBundle:
        for label, value in (
            ("user_key", self.user_key.get_secret_value()),
            ("initiator_id", self.initiator_id),
            ("authenticator_key", self.authenticator_key.get_secret_value()),
        ):
            if value in SPEC_SAMPLE_VALUES:
                raise QuarantineError(
                    f"{label} is a sample value from the specification -- a fixture has leaked "
                    "into a live path, refusing to build a credential email"
                )
            if not value.strip():
                raise QuarantineError(f"{label} is empty; refusing to build a credential email")
        return self


def _username_parts(text: str, *, source: str, allow_single_token: bool = False) -> list[str]:
    """First two whitespace tokens, stripped to characters 3scale accepts.

    Shared by both derivation routes so the subject and the DisplayName are reduced by exactly
    the same rule -- otherwise the cross-check would fire on a punctuation difference alone,
    e.g. ``M/S ABC`` against ``MS ABC``.

    ``allow_single_token`` is the per-CSP exception carried by
    ``PipelineConfig.single_token_username_csps``.  It lowers the floor from two tokens to one for
    the listed codes only; every other code keeps the two-token rule exactly as written.  A name
    that survives on one token yields a one-token username -- ``Ramanuaj``, not ``Ramanuaj.X`` --
    because there is no second name anywhere to build the other half from.
    """
    tokens = text.split()
    minimum = 1 if allow_single_token else 2
    if len(tokens) < minimum:
        raise QuarantineError(
            f"{source} {text!r} has fewer than {'one' if allow_single_token else 'two'} "
            "whitespace-delimited tokens, so no username can be derived",
            stage=Stage.DB_RESOLVED.value,
        )
    parts = ["".join(c for c in token if c in USERNAME_ALLOWED) for token in tokens[:2]]
    if not all(parts):
        raise QuarantineError(
            f"{source} {text!r} yields an empty username part after stripping characters "
            "3scale rejects",
            stage=Stage.DB_RESOLVED.value,
        )
    return parts


class ReplyPlan(_Frozen):
    """A fully-resolved reply-all, ready to become a draft.

    Built by ``gmail.reply``: recipients unioned and de-duplicated, the authenticated account
    removed, threading headers carried from the original.
    """

    to: tuple[EmailStr, ...]
    cc: tuple[EmailStr, ...]
    subject: str
    thread_id: str
    in_reply_to: str
    references: str
    quoted_body: str

    @field_validator("to")
    @classmethod
    def _at_least_one_recipient(cls, v: tuple[EmailStr, ...]) -> tuple[EmailStr, ...]:
        if not v:
            raise ValueError("a reply needs at least one To recipient")
        return v
