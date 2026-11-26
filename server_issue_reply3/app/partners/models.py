"""Partner identity, credentials and the outcome of trying to establish them.

Pure data. Nothing here reads a file, opens a connection or reveals a secret
through a string conversion -- see :class:`app.config.masking.Secret` for the
last of those.

The four-state :class:`ResolutionOutcome` exists for the same reason
:class:`app.domain.enums.ValidationStatus` has five: "we could not identify the
partner" is three genuinely different situations, and each one earns a different
reply. "No identifier was supplied" asks for one. "This identifier matches no
partner" says so. "It matches two" asks which. Collapsing them into a single
failure would send the wrong one of those three every time.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum

from app.config.masking import Secret


def _no_access_key() -> Secret:
    """The default access key: absent.

    A factory rather than a shared constant so that "we have no key for this
    partner" is a fresh object each time, and so ruff's dataclass-default rule
    is satisfied without reaching for a mutable default.
    """
    return Secret("")


class ResolutionOutcome(StrEnum):
    PARTNER_IDENTIFIED = "PARTNER_IDENTIFIED"
    PARTNER_NOT_FOUND = "PARTNER_NOT_FOUND"
    #: We had an identifier and could not look it up -- the database was
    #: unreachable. Distinct from NOT_FOUND on purpose: "your Eko code does not
    #: match a partner record" is a claim about the partner, and making it
    #: because an SSH tunnel refused a connection is a false accusation.
    LOOKUP_UNAVAILABLE = "LOOKUP_UNAVAILABLE"
    MULTIPLE_PARTNERS_MATCHED = "MULTIPLE_PARTNERS_MATCHED"
    INSUFFICIENT_INFORMATION = "INSUFFICIENT_INFORMATION"


@dataclass(frozen=True, slots=True)
class PartnerIdentity:
    """Who the partner is. No credential material.

    ``service_provider`` is the ``ekocsp`` column that keys the Authenticator
    Key lookup. It is carried as text because it arrives as text from every
    source; whoever queries with it casts it, as ``mysql_client`` already does.
    """

    csp_code: str
    display_name: str = ""
    service_provider: str = ""

    def to_json_obj(self) -> dict[str, str]:
        return {
            "csp_code": self.csp_code,
            "display_name": self.display_name,
            "service_provider": self.service_provider,
        }


@dataclass(frozen=True, slots=True)
class PartnerCredentials:
    """What this partner's production requests should carry.

    Three fields, three different kinds of thing, and the differences are the
    reason this is not a plain dict:

    * ``initiator_id`` is not secret -- it is the partner's own mobile number,
      which they send in every request and quote in every support mail;
    * ``access_key`` is the Authenticator Key. It is **never** sent in a request
      and must never appear in a reply. It exists here only so a signature can
      be recomputed, so it is a :class:`Secret`;
    * ``developer_key_fingerprint`` is a hash, not a key. The real Developer Key
      lives in 3scale and this system deliberately never holds it -- a
      fingerprint is enough to answer "is the one you sent the right one?"
      without being enough to tell anybody what the right one is.
    """

    initiator_id: str = ""
    access_key: Secret = field(default_factory=_no_access_key)
    developer_key_fingerprint: str = ""
    #: The real Developer Key, and **normally empty**. Verification runs on the
    #: fingerprint precisely so this system need not hold it. It exists because
    #: a fingerprint answers exactly one question -- "is this whole value the
    #: right one?" -- and a partner who redacts their key before emailing has
    #: not sent a whole value to hash. Only a held key can judge
    #: `443a5**************8622`. An operator who puts one here is choosing that
    #: capability for that partner; nothing populates it by default.
    developer_key: Secret = field(default_factory=_no_access_key)
    #: ``443a5…8622`` -- the visible ends of the Developer Key, as
    #: ``server_creds_share`` recorded them when it harvested the key from
    #: 3scale. Not a secret and not a hash: it is the only thing that can judge
    #: a partner's *redacted* key, because a redaction has no whole value to
    #: fingerprint. Empty for a partner provisioned before that column existed.
    developer_key_edges: str = ""

    @property
    def can_verify_signature(self) -> bool:
        """Whether a ``secret-key`` verdict is possible at all."""
        return not self.access_key.is_empty

    @property
    def can_verify_developer_key(self) -> bool:
        return bool(self.developer_key_fingerprint) or not self.developer_key.is_empty

    @property
    def can_verify_a_masked_developer_key(self) -> bool:
        """A hash cannot be compared against a prefix. A held key or the edge
        record from the provisioning ledger can."""
        return not self.developer_key.is_empty or bool(self.developer_key_edges)


@dataclass(frozen=True, slots=True)
class PartnerResolution:
    """The result of trying to work out who wrote in.

    ``signal`` names *what* identified them -- "csp code in the thread",
    "developer key fingerprint" -- so a reviewer can see the chain, and so a
    disagreement between two signals can be reported rather than silently
    resolved by ordering.
    """

    outcome: ResolutionOutcome
    identity: PartnerIdentity | None = None
    credentials: PartnerCredentials | None = None
    signal: str | None = None
    #: Populated only for MULTIPLE_PARTNERS_MATCHED, so the reply can say how
    #: many candidates there were without naming other partners' codes.
    candidates: tuple[str, ...] = ()
    #: Which identifiers were absent, for INSUFFICIENT_INFORMATION. This is what
    #: turns a refusal into a specific request rather than "please send more".
    missing: tuple[str, ...] = ()
    detail: str = ""

    @classmethod
    def insufficient(cls, missing: tuple[str, ...], detail: str = "") -> PartnerResolution:
        return cls(
            ResolutionOutcome.INSUFFICIENT_INFORMATION, missing=missing, detail=detail
        )

    @property
    def identified(self) -> bool:
        return self.outcome is ResolutionOutcome.PARTNER_IDENTIFIED

    def to_json_obj(self) -> dict[str, object]:
        return {
            "outcome": str(self.outcome),
            "identity": self.identity.to_json_obj() if self.identity else None,
            "signal": self.signal,
            "candidates": list(self.candidates),
            "missing": list(self.missing),
            "detail": self.detail,
        }


#: The resolution used when the environment is staging, where identity is not a
#: question: every UAT partner shares one credential set.
NOT_REQUIRED = PartnerResolution(
    ResolutionOutcome.PARTNER_IDENTIFIED,
    signal="staging -- credentials are shared, so no partner needs identifying",
)
