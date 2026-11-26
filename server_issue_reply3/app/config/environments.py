"""Environment profiles -- the one place environment-specific truth lives.

No validation rule contains a host, a port, a prefix, or a credential. Rules
ask the profile. That is what makes adding Production a matter of adding a
profile rather than editing the rule engine.
"""

from __future__ import annotations

import re
from abc import ABC, abstractmethod
from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum

from app.apidocs.models import ErrorCodeTable
from app.apidocs.status_codes import field_map as status_code_field_map
from app.apidocs.status_codes import load as load_status_codes
from app.config.masking import Secret
from app.domain.enums import IssueCode, RuleAuthority, ValidationStatus
from app.domain.models import NormalizedRequest
from app.signing import eps


@dataclass(frozen=True, slots=True)
class CredentialSpec:
    """Where a credential may appear in a request, and how to talk about it.

    ``header_names`` is consulted before ``body_names``, in the order given, so
    lookup is a total order and therefore deterministic.
    """

    canonical: str
    label: str
    issue_code: IssueCode
    header_names: tuple[str, ...] = ()
    body_names: tuple[str, ...] = ()
    sensitive: bool = False
    #: Whether this credential may be *asked for* in a reply. ``sensitive``
    #: governs whether the value may be quoted; this governs whether the
    #: credential belongs in partner-facing output at all. The Authenticator
    #: Key is the only one where the answer is no: it is not a header of any
    #: documented API, it is the key a ``secret-key`` is derived from, and
    #: `AuthKeyExposureRule` reports a partner who sends it. Where it is
    #: false the credential is still *checked* -- an operator sees it in the
    #: check record -- but never becomes a finding, and never enters a
    #: corrected cURL.
    partner_facing: bool = True
    #: Whether the bundle documents this credential per endpoint, as a request
    #: **parameter**. True for the two that travel in the payload; the other
    #: four are transport headers the bundle documents on all 101 endpoints.
    #: Where it is true, an *absent* credential is only reported on an endpoint
    #: whose own documentation lists it -- `user_code` appears in the parameter
    #: set of 15 of the 101, so demanding it everywhere told a partner who had
    #: correctly omitted it to add it, and wrote it into the corrected command.
    #: A *wrong* value is still always reported: that is a fact about what they
    #: sent, not a claim about what the endpoint takes.
    payload_field: bool = False
    #: Whether a value is even *shaped* like this credential. ``None`` where no
    #: shape is certain, and that is not laziness: `user_code` is textual
    #: (`C7728001` is a real one) and `initiator_id` is a mobile number, so a
    #: shape test on either would abstain on values that are perfectly correct.
    #:
    #: Read **only** beside `Evidence.ocr_only`, to abstain rather than accuse
    #: (G3). Declared here rather than in a rule because both
    #: `rules/authentication.py` and `rules/partner.py` need it, and the
    #: alternative -- importing `partner._DEVELOPER_KEY_SHAPE` -- is a
    #: non-``\b`` *search* pattern never written for `.fullmatch()`.
    shape: Callable[[str], bool] | None = None

    def well_formed(self, value: str | None) -> bool | None:
        """``True``/``False`` against the declared shape, ``None`` if none is.

        Three-valued on purpose. "We have no shape for this credential" and
        "this value is the wrong shape" must not collapse into one answer: the
        first has to leave the existing verdict alone, and a boolean would make
        every unshaped credential read as malformed.
        """
        if self.shape is None:
            return None
        if not value:
            return None
        return self.shape(value.strip())


#: A Developer Key is 32 hexadecimal characters. `.fullmatch` on the whole
#: value, which is what makes this usable as a shape test and what
#: `partner._DEVELOPER_KEY_SHAPE` -- a *search* pattern with adjacency
#: lookarounds -- is not.
_DEVELOPER_KEY_HEX = re.compile(r"[0-9a-fA-F]{32}")


def _developer_key_shaped(value: str) -> bool:
    return bool(_DEVELOPER_KEY_HEX.fullmatch(value))


CREDENTIALS: tuple[CredentialSpec, ...] = (
    CredentialSpec(
        canonical="user_code",
        label="user code",
        issue_code=IssueCode.WRONG_USER_CODE,
        header_names=("user_code", "user-code"),
        body_names=("user_code",),
        payload_field=True,
    ),
    CredentialSpec(
        canonical="initiator_id",
        label="initiator ID",
        issue_code=IssueCode.WRONG_INITIATOR_ID,
        header_names=("initiator_id", "initiator-id"),
        body_names=("initiator_id",),
        payload_field=True,
    ),
    CredentialSpec(
        canonical="developer_key",
        label="developer key",
        issue_code=IssueCode.WRONG_DEVELOPER_KEY,
        header_names=("developer_key", "developer-key"),
        body_names=("developer_key",),
        sensitive=True,
        shape=_developer_key_shaped,
    ),
    CredentialSpec(
        canonical="secret_key",
        label="secret key",
        issue_code=IssueCode.WRONG_SECRET_KEY,
        header_names=("secret-key", "secret_key"),
        body_names=("secret_key",),
        sensitive=True,
        shape=eps.is_base64,
    ),
    CredentialSpec(
        canonical="secret_key_timestamp",
        label="secret key timestamp",
        issue_code=IssueCode.WRONG_SECRET_KEY_TIMESTAMP,
        header_names=("secret-key-timestamp", "secret_key_timestamp"),
        body_names=("secret_key_timestamp",),
        shape=eps.is_timestamp_shaped,
    ),
    CredentialSpec(
        canonical="auth_key",
        label="auth key",
        issue_code=IssueCode.WRONG_AUTH_KEY,
        header_names=("auth-key", "auth_key"),
        body_names=("auth_key",),
        sensitive=True,
        # `StagingFoundation.access_key` returns an empty secret and says why:
        # "The Authenticator Key must never appear there ... fail-closed by
        # construction rather than by remembering to exclude it in three
        # places." That held for `access_key` and was defeated here -- the same
        # key is also loaded into the credential catalogue as `auth_key`, which
        # *is* the route generic consumers walk. So a staging reply reported the
        # header as a missing credential, printed the Authenticator Key as the
        # value to use, and the builder added `--header 'auth-key: <it>'` to
        # every corrected cURL, while `AuthKeyExposureRule` told production
        # partners to remove exactly that header and no documented API lists it.
        partner_facing=False,
    ),
)


def find_credential(
    request: NormalizedRequest, spec: CredentialSpec
) -> tuple[str | None, str | None]:
    """Locate a credential value in a request. Returns ``(value, location)``.

    Lives beside :class:`CredentialSpec` because it is the operational half of
    what that class declares. Headers are searched before body fields, each in
    declared order, so the search is a total order and therefore deterministic.
    """
    for name in spec.header_names:
        value = request.header(name)
        if value is not None:
            return value, f"header:{name}"
    for name in spec.body_names:
        value = request.body_field(name)
        if value is not None:
            return str(value), f"body:{name}"
    # Last, the URL's own query string. Every BBPS and DMT GET carries
    # `initiator_id` there, and searching only headers and body reported it
    # `MISSING` -- "the initiator ID was not present in the request you
    # shared" -- on a URL reading `?initiator_id=9876543210`. Asking a partner
    # for a value printed in the request we are answering is the specific
    # annoyance this whole extractor exists to prevent.
    for name in spec.body_names:
        value = request.query_params().get(name)
        if value is not None:
            return value, f"query:{name}"
    return None, None


def credential_spec(canonical: str) -> CredentialSpec | None:
    """The catalogue entry for a canonical credential name, if there is one."""
    for spec in CREDENTIALS:
        if spec.canonical == canonical:
            return spec
    return None


#: How ``server_creds_share`` writes the visible ends of a Developer Key it
#: harvested: ``443a5…8622``. The separator is the character it stores, so a
#: value missing it is not an edge record and is refused rather than guessed at.
EDGE_SEPARATOR = "\u2026"

#: The three media types this platform uses. Named here rather than spelled out
#: at each comparison because a mistyped media type reads as a real one and the
#: rule would silently stop matching.
JSON = "application/json"
FORM_ENCODED = "application/x-www-form-urlencoded"
MULTIPART = "multipart/form-data"


class ComparisonStrategy(ABC):
    """How a credential's provided value is judged against the expected one.

    Staging uses exact match against a fixed constant. Production credentials
    are per-partner and two of them are not comparable this way at all, so the
    strategies below cover the other shapes -- a hash comparison, and "this
    field is not a stored credential in this environment". Signature derivation
    is deliberately *not* a strategy: it needs the partner's own timestamp from
    the request, which a strategy never sees, so it lives in a dedicated rule.
    """

    @abstractmethod
    def compare(self, provided: str | None, expected: Secret) -> ValidationStatus: ...


#: A value the partner deliberately obscured before pasting it into an email:
#: ``becb**************40567``, ``d2fe....7dcf46df30``, ``abcdXXXXXXXX1234``.
#:
#: An ellipsis *between* visible characters is a redaction too: ``7d3f9a…b21c``
#: or ``d2fe...7dcf``. It was read as a whole value -- which first crashed the
#: constant-time compare on the non-ASCII ``…``, and once that was fixed would
#: have reported a key whose visible ends were right as CONFIRMED wrong. The
#: leading and trailing ellipses keep their own patterns below.
_MASKED = re.compile(r"[*\u2022]{3,}|\.{4,}|X{5,}|#{4,}|(?<=\S)(?:\u2026|\.{3})(?=\S)")

#: A value an API client's grid **clipped** because the column was too narrow:
#: ``12ePTZolsOAaZbXd7qaA+7hUIJT+TjbUXbV...``. Not a redaction -- the partner
#: obscured nothing and believes they showed us the whole thing -- but it is
#: equally not a whole value, and it must be judged the same way: on the
#: characters that are visible, never as a mismatch against the full one.
#:
#: It needs its own pattern because ``_MASKED`` requires **four** dots (so
#: ``d2fe....7dcf`` is a redaction and an ordinary sentence's full stop is not).
#: A UI truncates with exactly three, or with a single ellipsis character, and
#: on the ticket this was written for that three-dot tail sat on a `secret-key`
#: whose visible run matched perfectly -- so the old rule would have compared a
#: clipped string against the real one and called the partner's key wrong.
_TRUNCATED = re.compile(r"(?:\.{3}|\u2026)\s*$")

#: The mirror of :data:`_TRUNCATED`, and the shape a partner writes when they
#: name a credential by its **tail**: ``Developer Key: ending ...04a3``. The
#: ellipsis leads and the only visible run is the suffix.
#:
#: It needs its own pattern for exactly the reason ``_TRUNCATED`` does --
#: ``_MASKED`` requires four dots, and a person writing this types three or the
#: single character -- and it must not be folded into ``looks_truncated``,
#: whose callers read the visible run as a **prefix**
#: (``_matches_possibly_truncated`` compares it with ``startswith``). Same
#: evidence class, opposite end, so it is judged through ``visible_edges``
#: where the position is carried rather than assumed.
#:
#: On the ticket this was written for the visible run was ``04a3``, which is
#: exactly ``MIN_VISIBLE_CHARS``: four characters of a 32-hex Developer Key
#: cannot confirm it, and a mismatch there would still have been proof.
_TRUNCATED_LEAD = re.compile(r"^\s*(?:\.{3}|\u2026)")


def looks_truncated(value: str) -> bool:
    """Whether a UI clipped this value rather than the partner hiding it.

    Trailing clips only. A leading ellipsis is :func:`looks_tail_visible`, and
    conflating them would hand a suffix to a caller comparing prefixes.
    """
    return bool(_TRUNCATED.search(value))


def looks_tail_visible(value: str) -> bool:
    """Whether the partner showed only the **end** of the value: ``...04a3``."""
    return bool(_TRUNCATED_LEAD.search(value))


def strip_truncation(value: str) -> str:
    """``value`` without its clipping marker."""
    return _TRUNCATED.sub("", value).strip()


def looks_masked(value: str) -> bool:
    return bool(_MASKED.search(value)) or looks_truncated(value) or looks_tail_visible(value)


#: Below this many visible characters a masked value says nothing useful.
#: ``**********22`` narrows a 32-hex key to one in 16 million, which is not
#: evidence of anything -- and calling it a mismatch would be a coin toss
#: dressed up as a verdict.
MIN_VISIBLE_CHARS = 4


class MaskedMatch(StrEnum):
    """What the *visible* characters of a redacted value prove.

    The asymmetry is the whole point and it is not a limitation to be worked
    around. A visible character that disagrees is **proof** the value is wrong:
    the partner showed us that character themselves. Every visible character
    agreeing proves nothing about the hidden run, so it can never be VALID --
    but it is still worth saying, because "the part you showed us is right"
    tells a partner to stop looking at that credential.
    """

    #: A character the partner left visible disagrees with the one we hold.
    DIFFERS = "DIFFERS"
    #: Every visible character agrees. The hidden run is still unverified.
    AGREES = "AGREES"
    #: Nothing to compare against, or too little left visible to mean anything.
    UNKNOWN = "UNKNOWN"


def visible_edges(value: str) -> tuple[str, str] | None:
    """The leading and trailing plain text of a partially masked value.

    ``443a5**************8622`` -> ``("443a5", "8622")``. ``None`` when the
    value carries no mask run at all.

    Only the outer two segments are used. The run of ``*`` is **not** a reliable
    count of what it hides -- in the observed case eighteen stars stand in for
    twenty-three characters -- so nothing here may depend on its length, and any
    interior visible segment cannot be positioned and is therefore ignored.
    """
    runs = list(_MASKED.finditer(value))
    if runs:
        return value[: runs[0].start()], value[runs[-1].end() :]
    # ``...04a3`` -- a leading ellipsis, so there is no prefix at all and the
    # whole visible run is the suffix. Returned as an empty prefix rather than
    # ``None`` so ``compare_masked`` reaches its ``endswith`` arm: without this
    # the shape read as UNKNOWN ("we could not check it") when the partner had
    # in fact shown us four characters we could check.
    if looks_tail_visible(value):
        return "", _TRUNCATED_LEAD.sub("", value).strip()
    return None


def compare_masked(provided: str, expected: Secret) -> MaskedMatch:
    """Judge a redacted value by the characters the partner chose to show.

    Case-insensitive, and deliberately so. A Developer Key is hex, partners
    retype it by hand, and reporting ``443A5`` against ``443a5`` as "your key is
    wrong" would be the confidently-incorrect reply this whole rule set exists
    to avoid. The direction of that error is the safe one: a case-only
    difference reads as AGREES, which claims nothing.
    """
    if expected.is_empty:
        return MaskedMatch.UNKNOWN
    edges = visible_edges(provided.strip())
    if edges is None:
        return MaskedMatch.UNKNOWN
    prefix, suffix = edges
    if len(prefix) + len(suffix) < MIN_VISIBLE_CHARS:
        return MaskedMatch.UNKNOWN

    known = expected.reveal().lower()
    # More visible characters than the real value has: they cannot all fit, so
    # whatever they sent is not this credential.
    if len(prefix) + len(suffix) > len(known):
        return MaskedMatch.DIFFERS
    if prefix and not known.startswith(prefix.lower()):
        return MaskedMatch.DIFFERS
    if suffix and not known.endswith(suffix.lower()):
        return MaskedMatch.DIFFERS
    return MaskedMatch.AGREES


def compare_masked_to_edges(provided: str, known_edges: str) -> MaskedMatch:
    """Judge a redacted value against a *partially* known one.

    This is the Developer Key case, and it exists because neither side is whole.
    We hold ``443a5…8622`` -- the ends ``server_creds_share`` recorded, because
    the key itself lives in 3scale and is never persisted. The partner sent
    ``443a5**************8622`` -- the ends they chose to leave visible. Two
    partial values, and the overlap is still a real verdict.

    Only the *overlapping* characters are compared, and the comparison is capped
    by whichever side shows fewer. If they reveal eight leading characters and we
    stored five, five is what can be checked; claiming more would be comparing
    their key against nothing.
    """
    if EDGE_SEPARATOR not in known_edges:
        return MaskedMatch.UNKNOWN
    known_lead, _, known_tail = known_edges.partition(EDGE_SEPARATOR)
    edges = visible_edges(provided.strip())
    if edges is None:
        return MaskedMatch.UNKNOWN
    prefix, suffix = edges

    lead = min(len(prefix), len(known_lead))
    tail = min(len(suffix), len(known_tail))
    if lead + tail < MIN_VISIBLE_CHARS:
        return MaskedMatch.UNKNOWN

    if lead and prefix[:lead].lower() != known_lead[:lead].lower():
        return MaskedMatch.DIFFERS
    if tail and suffix[-tail:].lower() != known_tail[-tail:].lower():
        return MaskedMatch.DIFFERS
    return MaskedMatch.AGREES


class ExactMatchStrategy(ComparisonStrategy):
    """Staging credentials are fixed constants, so equality is the whole rule.

    With one exception: a value the partner masked before sending. A redaction
    can never equal the real credential, so equality alone would report every
    masked value as wrong -- confidently wrong about something the partner did
    on purpose, which is the kind of reply that costs their trust.

    So a masked value is judged on the characters they *left visible*
    (:func:`compare_masked`). That is a real verdict in one direction only: a
    visible character that disagrees proves the value is wrong, while every
    visible character agreeing proves nothing about the hidden run and stays
    ``UNCONFIRMED``.
    """

    def compare(self, provided: str | None, expected: Secret) -> ValidationStatus:
        if provided is None or provided == "":
            return ValidationStatus.MISSING
        if expected.is_empty:
            return ValidationStatus.UNCONFIRMED
        if expected.matches(provided):
            return ValidationStatus.VALID
        if looks_masked(provided):
            if compare_masked(provided, expected) is MaskedMatch.DIFFERS:
                return ValidationStatus.INVALID
            return ValidationStatus.UNCONFIRMED
        return ValidationStatus.INVALID


class FingerprintMatchStrategy(ComparisonStrategy):
    """Judge a credential we deliberately do not hold.

    The production Developer Key lives in 3scale. ``server_creds_share`` records
    only a truncated SHA-256 of the one it issued, and that is enough to answer
    the question a ticket asks -- *is this the right key?* -- while leaving this
    system unable to disclose the answer to *what is the right key?*

    No stored fingerprint means ``UNCONFIRMED``, never ``INVALID``. A partner
    onboarded before that ledger existed is legitimately absent from it, and
    telling them their key is wrong on that basis is a false accusation.
    """

    def __init__(self, expected_fingerprint: str, expected_edges: str = "") -> None:
        self.expected_fingerprint = expected_fingerprint
        #: ``443a5…8622`` from the provisioning ledger, where there is one. The
        #: hash cannot judge a redaction -- there is no whole value to hash --
        #: and this is the only thing that can.
        self.expected_edges = expected_edges

    def compare(self, provided: str | None, expected: Secret) -> ValidationStatus:
        if provided is None or provided == "":
            return ValidationStatus.MISSING
        # A value we actually hold beats a hash of it: same verdict, better
        # reply, because a held value can be shown back as a masked hint.
        if not expected.is_empty:
            return ExactMatchStrategy().compare(provided, expected)
        if looks_masked(provided):
            # Checked before the fingerprint, because hashing a redaction gives
            # a hash of the redaction -- which matches nothing, and would read
            # as "your key is wrong" for a key that may be perfectly correct.
            if compare_masked_to_edges(provided, self.expected_edges) is MaskedMatch.DIFFERS:
                return ValidationStatus.INVALID
            return ValidationStatus.UNCONFIRMED
        if not self.expected_fingerprint:
            return ValidationStatus.UNCONFIRMED
        from app.partners.fingerprints import matches  # local: keeps config free of partners

        return (
            ValidationStatus.VALID
            if matches(provided, self.expected_fingerprint)
            else ValidationStatus.INVALID
        )


class NotApplicableStrategy(ComparisonStrategy):
    """This field is not a stored credential in this environment.

    Production's ``user_code`` is the clearest case: the Integration Guide says
    it is *returned by the Onboard User API* and reused per network, so there is
    no per-partner constant to compare against and any comparison would be
    invented. Whether it is present when an endpoint requires it is a payload
    question, answered by the payload rules against the documentation.

    Distinct from ``UNCONFIRMED`` on purpose. "We could not check this" invites
    the partner to send more; "this is not a value we hold" does not.
    """

    def compare(self, provided: str | None, expected: Secret) -> ValidationStatus:
        return ValidationStatus.NOT_APPLICABLE


class EnvironmentProfile(ABC):
    name: str
    docs_environment_id: str
    #: Whether a draft may state literal credential values for this environment.
    allow_secret_sharing: bool
    #: Whether a withheld value may still be shown as a masked hint
    #: (``becb…40567``). Production only, by owner decision: there the correct
    #: value may never be stated, and a hint is what saves the partner a round
    #: trip. Staging switching sharing *off* is a deliberate operator choice to
    #: say nothing, and a hint would quietly undo it.
    allow_masked_hint: bool = False

    @property
    @abstractmethod
    def base_host(self) -> str: ...

    @property
    @abstractmethod
    def base_port(self) -> int | None: ...

    @property
    @abstractmethod
    def version_prefix(self) -> str: ...

    @property
    @abstractmethod
    def port_authority(self) -> RuleAuthority:
        """Where the port requirement comes from. Staging: BUSINESS_RULE -- the
        published documentation omits the port entirely."""

    @abstractmethod
    def expected_credential(self, canonical: str) -> Secret: ...

    @abstractmethod
    def strategy_for(self, canonical: str) -> ComparisonStrategy: ...

    def masked_agreement(self, canonical: str, provided: str) -> MaskedMatch:
        """What the visible characters of a redacted value prove, for this field.

        On the profile rather than in the rule for the reason every other lookup
        is: the rule must not know whether we hold a whole credential, an edge
        record from the provisioning ledger, or nothing at all. It asks, and
        phrases the answer.
        """
        return compare_masked(provided, self.expected_credential(canonical))

    def masked_hint_for(self, canonical: str) -> str:
        """A hint at the correct value, or ``""`` when there is nothing to hint at.

        Two sources, and the second is why this is a method. Where the whole
        value is held, the hint is derived from it. Where only the ledger's edge
        record exists, that record *is* already a hint -- the same shape, written
        by the code that harvested the key -- and withholding it because we
        happen not to hold the middle would tell the partner less than we know.
        """
        expected = self.expected_credential(canonical)
        return "" if expected.is_empty else expected.masked_hint()

    def base_url(self) -> str:
        port = f":{self.base_port}" if self.base_port else ""
        return f"https://{self.base_host}{port}{self.version_prefix}"

    @property
    def access_key(self) -> Secret:
        """The key a ``secret-key`` is derived *from*, if we hold it.

        Reached through its own property rather than through
        :meth:`expected_credential`, and that separation is load-bearing. Every
        generic consumer -- the credential rules, the corrected-cURL builder --
        walks the credential catalogue and writes expected values into
        partner-facing output. The Authenticator Key must never appear there, so
        it is not reachable by that route at all: fail-closed by construction
        rather than by remembering to exclude it in three places.
        """
        return Secret("")

    def extra_status_codes(self) -> ErrorCodeTable:
        """Documented codes this environment knows and the bundle does not.

        Empty for staging: everything UAT returns is in the published table.
        Production overrides it with the Integration Guide's own codes, which
        are what production tickets are actually about.
        """
        return ErrorCodeTable()

    def status_code_fields(self) -> dict[int, set[str]]:
        """Which proven field each extra code corroborates, where stated."""
        return {}

    def version_authority(self) -> RuleAuthority:
        """How firmly a "wrong API version" verdict may be stated.

        ``CONFIGURATION`` by default, matching where the prefix comes from --
        a setting, not a doc page. Staging serves one version, so a path that
        does not carry its prefix is a fault. Production still serves ``v1`` and
        ``v2`` alongside ``v3`` and overrides this to ``BUSINESS_RULE``, which
        the URL rule reads as "report it, but as advice".
        """
        return RuleAuthority.CONFIGURATION

    def credential_authority(self, canonical: str) -> RuleAuthority:
        """Where this environment's expected value for a credential comes from.

        `CONFIGURATION` on staging, and accurately so: all six are fixed
        constants read out of `.env`. Production overrides it, because two of
        them are not settings at all -- `initiator_id` is read live from
        `ekocsp.CellNumber` and `developer_key` is checked against
        `server_creds_share`'s provisioning ledger. Reporting those as
        `CONFIGURATION` told a reviewer a live database lookup was a config
        value, which is the difference between a fact and a setting.
        """
        return RuleAuthority.CONFIGURATION

    def accepted_content_types(self, documented: str) -> tuple[str, ...]:
        """Media types this environment accepts for an endpoint, lowercase.

        A *set*, not one value, and that is the whole point. The published
        bundle declares `content-type: application/json`, `required: true`, on
        100 of its 101 endpoints -- while `docs/API_Integration_Guide.txt` says
        production takes `application/x-www-form-urlencoded` **or**
        `application/json` ("can use any of the both"), and **every** one of its
        sample cURLs uses form-encoded. Judging a request against the single
        documented value therefore reports the form the Guide itself teaches as
        `INVALID`/`CONFIRMED`.

        Default is the documented value alone, which is right for staging: the
        Guide is a production document and says nothing about UAT.
        """
        return (documented,)

    def tolerated_content_types(self, documented: str) -> tuple[str, ...]:
        """Types worth reporting, but not worth claiming certainty about.

        The gap between "documented as required" and "proven to be rejected".
        Nothing states whether UAT accepts form-encoded, and the same platform
        demonstrably accepts it in production -- so a staging form-encoded
        request is reported as *probably* wrong rather than certainly wrong.
        Absence of documentation is not evidence of a wrong value.
        """
        return ()


class StagingFoundation(EnvironmentProfile):
    """UAT. Credentials are fixed constants shared by every partner."""

    name = "staging"
    docs_environment_id = "sandbox"

    def __init__(
        self,
        *,
        host: str,
        port: int,
        version_prefix: str,
        credentials: dict[str, Secret],
        allow_secret_sharing: bool = True,
    ) -> None:
        self._host = host
        self._port = port
        self._prefix = version_prefix if version_prefix.startswith("/") else f"/{version_prefix}"
        self._credentials = dict(credentials)
        self._strategy = ExactMatchStrategy()
        self.allow_secret_sharing = allow_secret_sharing

    @property
    def base_host(self) -> str:
        return self._host

    @property
    def base_port(self) -> int | None:
        return self._port

    @property
    def version_prefix(self) -> str:
        return self._prefix

    @property
    def port_authority(self) -> RuleAuthority:
        return RuleAuthority.BUSINESS_RULE

    def expected_credential(self, canonical: str) -> Secret:
        return self._credentials.get(canonical, Secret(""))

    def strategy_for(self, canonical: str) -> ComparisonStrategy:
        return self._strategy

    def accepted_content_types(self, documented: str) -> tuple[str, ...]:
        """Form-encoded **and** the documented type. Measured, not inferred.

        This shipped as `tolerated` -- reported `LIKELY` -- because no document
        describes UAT and the honest reading of silence was "probably fine".
        Probed on 2026-09-06 (`scripts/probe_staging.py --content-type form`):
        staging answered `POST /tools/kyc/name-match` and `POST /tools/kyc/cin`
        with HTTP 200 and `status: 0` to a form-encoded body, and **echoed the
        submitted fields back** -- `name_1`/`name_2` and `cin` -- each with a
        fresh `tid`. Echoed values are the proof: an endpoint that accepted the
        request but never parsed the form would have answered on empty input.

        `multipart/form-data` stays alone for the same reason it does in
        production: three of ``activate-aeps-fingpay``'s required fields are
        file uploads, so the alternatives are not alternatives there.

        JSON is deliberately *not* added on top. It is the documented type on
        100 of the bundle's 101 endpoints, so `documented` already carries it
        wherever it applies, and asserting it for the one endpoint that
        documents something else would claim a thing this probe never tested.
        """
        if documented == MULTIPART:
            return (MULTIPART,)
        # `dict.fromkeys` rather than a set: order is part of the output.
        return tuple(dict.fromkeys((documented, FORM_ENCODED)))

    def tolerated_content_types(self, documented: str) -> tuple[str, ...]:
        """Nothing. The one open question here was settled by measurement.

        Kept as an explicit empty override rather than deleted, so that the
        docstring above stays next to the behaviour it explains.
        """
        return ()


class ProductionFoundation(EnvironmentProfile):
    """LIVE. Credentials are issued per partner, so a profile is per ticket.

    Built after the partner has been identified, and only then -- an unidentified
    partner never reaches a credential comparison, because comparing against an
    arbitrary partner's values produces a specific, confident, wrong answer.

    **Which credential is judged how, and why each differs:**

    ================== ====================================================
    ``initiator_id``   Exact match. It is the partner's own mobile number
                       (``ekocsp.CellNumber``), not a secret, so the correct
                       value may be stated back to them in full.
    ``developer_key``  Fingerprint. The real key lives in 3scale and this
                       system deliberately never holds it.
    ``secret_key``     Recomputed, by ``rules/signature.py`` -- it needs the
                       partner's own timestamp, which a strategy never sees.
    ``secret_key_ts``  Shape here; freshness is a separate, softer finding.
    ``user_code``      Not applicable. The Integration Guide says it comes
                       back from the Onboard User API, per network -- there
                       is no per-partner constant to compare it against.
    ``auth_key``       Not applicable, and never disclosed. It is the input
                       to the signature, not a header, and it is unreachable
                       through :meth:`expected_credential` by design.
    ================== ====================================================

    ``allow_secret_sharing`` is ``False`` and is not a constructor argument.
    There is no configuration under which a production reply states a secret.
    """

    name = "production"
    docs_environment_id = "production"
    allow_secret_sharing = False
    allow_masked_hint = True

    #: Deferred to ``rules/signature.py``. Listed here so the rule registry and
    #: this profile cannot drift apart about who reports what.
    SIGNATURE_OWNED: tuple[str, ...] = ("secret_key", "secret_key_timestamp")

    def __init__(
        self,
        *,
        host: str,
        port: int | None,
        version_prefix: str,
        initiator_id: str = "",
        access_key: Secret | None = None,
        developer_key: Secret | None = None,
        developer_key_fingerprint: str = "",
        developer_key_edges: str = "",
        status_codes: ErrorCodeTable | None = None,
        status_code_fields: dict[int, set[str]] | None = None,
    ) -> None:
        self._status_codes = status_codes if status_codes is not None else load_status_codes()
        self._status_code_fields = (
            status_code_fields if status_code_fields is not None else status_code_field_map()
        )
        self._host = host
        self._port = port
        self._prefix = version_prefix if version_prefix.startswith("/") else f"/{version_prefix}"
        self._access_key = access_key or Secret("")
        self._developer_key = developer_key or Secret("")
        self._credentials: dict[str, Secret] = {
            "initiator_id": Secret(initiator_id),
            # Usually empty: verification runs on the fingerprint. Populated
            # only where an operator has put the real key in the partner store,
            # in which case the reply can show a masked hint of it.
            "developer_key": self._developer_key,
        }
        self._developer_key_edges = developer_key_edges
        self._developer_key_fingerprint = developer_key_fingerprint
        self._strategies: dict[str, ComparisonStrategy] = {
            "initiator_id": ExactMatchStrategy(),
            "developer_key": FingerprintMatchStrategy(
                developer_key_fingerprint, developer_key_edges
            ),
        }
        self._not_applicable = NotApplicableStrategy()

    @property
    def base_host(self) -> str:
        return self._host

    @property
    def base_port(self) -> int | None:
        return self._port

    @property
    def version_prefix(self) -> str:
        return self._prefix

    def version_authority(self) -> RuleAuthority:
        """``BUSINESS_RULE``, and softer than staging's.

        ``v1`` and ``v2`` are still served in production -- the support corpus
        has live traffic on ``/ekoicici/v1/aeps/...`` and
        ``/ekoicici/v2/aeps/dailyKyc``. Telling those partners their API version
        is wrong would be confidently incorrect, so the URL rule reports a
        version difference here as a suggestion rather than a fault.

        **Deliberately left as ``BUSINESS_RULE`` when the port became
        ``GUIDE``.** `UrlApiVersionRule` keys its *softness* on this value being
        ``BUSINESS_RULE``, so changing the label alone would turn the v1/v2
        advice back into a confident fault -- the one mistake this method exists
        to prevent. Authority is doing double duty as a severity switch here and
        the two want separating; until they are, the label stays.
        """
        return RuleAuthority.BUSINESS_RULE

    @property
    def port_authority(self) -> RuleAuthority:
        """`GUIDE`. `docs/API_Integration_Guide.txt` states the production base
        as `https://api.eko.in:25002/ekoicici/v3` in all four of its title
        blocks, and carries the port in every sample cURL. The published bundle
        omits it, which is why it is not `DOCUMENTATION` -- but it is written
        down, which is why it is no longer `BUSINESS_RULE`."""
        return RuleAuthority.BUSINESS_RULE

    def credential_authority(self, canonical: str) -> RuleAuthority:
        """`VERIFIED` **only where something was actually looked up.**

        Returning it unconditionally reproduced the very fault this enum was
        widened to remove: on an unidentified partner, two findings whose own
        text reads *"No expected developer key is configured for production, so
        it could not be checked"* were stamped `VERIFIED` -- which the enum
        documents as a live `ekocsp` lookup or a fingerprint against the
        provisioning ledger. Nothing was looked up. A label is only worth
        having if it can be false.

        `CONFIGURATION` is the honest fallback: what the finding is really
        reporting then is the absence of a configured expectation.
        """
        if canonical == "initiator_id" and not self.expected_credential("initiator_id").is_empty:
            return RuleAuthority.VERIFIED
        # Any of the three things a Developer Key can be checked against: the
        # ledger's fingerprint, the 3scale edge record, or -- rarely -- the
        # whole key an operator put in the partner store.
        if canonical == "developer_key" and (
            self._developer_key_fingerprint
            or self._developer_key_edges
            or not self._developer_key.is_empty
        ):
            return RuleAuthority.VERIFIED
        return RuleAuthority.CONFIGURATION

    def accepted_content_types(self, documented: str) -> tuple[str, ...]:
        """Form-encoded **and** JSON, per the Integration Guide.

        Stated three times in it -- the AePS, DMT and BBPS "Common request
        headers" sections all say `application/x-www-form-urlencoded` or
        `application/json`, and BBPS adds "with identical field names". Every
        form-bearing sample cURL in the document uses form-encoded, which is
        what partners copy.

        `multipart/form-data` is the exception and stays alone: three of
        ``activate-aeps-fingpay``'s required fields are file uploads, so the
        alternatives are not alternatives there -- a JSON body cannot carry a
        file part, and that endpoint answers a JSON call with 461 and an empty
        reason.
        """
        if documented == MULTIPART:
            return (MULTIPART,)
        # `dict.fromkeys` rather than a set: order is part of the output.
        return tuple(dict.fromkeys((documented, FORM_ENCODED, JSON)))

    @property
    def access_key(self) -> Secret:
        return self._access_key

    def expected_credential(self, canonical: str) -> Secret:
        """Note what is *absent* here: ``auth_key`` has no entry, so no generic
        consumer can reach the Authenticator Key. See :attr:`access_key`."""
        return self._credentials.get(canonical, Secret(""))

    def strategy_for(self, canonical: str) -> ComparisonStrategy:
        return self._strategies.get(canonical, self._not_applicable)

    def masked_agreement(self, canonical: str, provided: str) -> MaskedMatch:
        """The Developer Key is the one field where we may hold only the ends."""
        expected = self.expected_credential(canonical)
        if canonical == "developer_key" and expected.is_empty:
            return compare_masked_to_edges(provided, self._developer_key_edges)
        return compare_masked(provided, expected)

    def masked_hint_for(self, canonical: str) -> str:
        expected = self.expected_credential(canonical)
        if canonical == "developer_key" and expected.is_empty:
            # The ledger's edge record, written by the code that harvested the
            # key. Already a hint, and in the same shape `masked_hint` produces.
            return self._developer_key_edges
        return "" if expected.is_empty else expected.masked_hint()

    def extra_status_codes(self) -> ErrorCodeTable:
        return self._status_codes

    def status_code_fields(self) -> dict[int, set[str]]:
        return dict(self._status_code_fields)
