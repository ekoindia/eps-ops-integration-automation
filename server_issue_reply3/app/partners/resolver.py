"""Work out which partner a production ticket is about.

Deterministic, and deliberately unwilling to guess. Production credentials are
per-partner, so resolving to the wrong one does not produce a vague answer -- it
produces a specific, confident instruction to change values that were already
correct. Refusing is cheap; being wrong here is not.

**Every signal is gathered, then compared.** The obvious shape is "try each
source in order and take the first hit", and it hides the case that matters: a
thread naming CSP code A while carrying partner B's Developer Key. First-hit
ordering resolves that silently to whichever source was listed first. Collecting
all of them makes the contradiction visible and reportable.

**The whole thread is read, not the latest message.** A partner states their Eko
code in their opening mail and pastes the failing request four replies later;
reading only the newest message loses the identifier and asks them for something
they already sent. :meth:`Thread.inbound_text` spans every inbound message and
its attachment text.

**Three signals, and one deliberately absent.** The sender's email address is
*not* used. Nothing in the verified credential pipeline maps an address to a CSP
code -- ``server_creds_share`` reads the code out of the mail body, never out of
the From header -- and inventing that mapping would be exactly the guess this
module exists to avoid.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from app.config.environments import credential_spec, find_credential
from app.domain.models import NormalizedRequest, Thread
from app.evidence.text import normalise
from app.partners.developer_keys import ThreescaleEdges
from app.partners.fingerprints import fingerprint
from app.partners.models import (
    PartnerCredentials,
    PartnerIdentity,
    PartnerResolution,
    ResolutionOutcome,
)
from app.partners.mysql import LookupUnavailable
from app.partners.provisioning_store import ProvisioningStore
from app.partners.repository import PartnerCredentialRepository

#: A CSP code as the live schema stores it: ``ekocsp.CSPCode`` is ``char(16)``
#: and textual, so lettered codes like ``C7728001`` are real. Anchored to 4-16
#: alphanumerics with at least one digit.
_CODE = r"[A-Za-z0-9]{4,16}"

#: The labels partners and our own mail actually use. ``cspid`` is in here
#: because the credential mail this pipeline's sibling sends ends with
#: "test it for the cspid: <code>", so it comes back quoted in replies.
#:
#: **Both guards are load-bearing, and the leading one was a live bug.** An AePS
#: ticket pastes the base64 PID block, and one of those blocks contains
#: ``...VsicSp2v42FfO6tfUALQq+...`` -- the letters ``cSp`` sit inside the
#: ciphertext, and with no leading guard the label matched there and the next
#: 15 base64 characters became a "CSP code stated in the thread". That invented
#: a second candidate beside the real one, the resolver refused with
#: ``MULTIPLE_PARTNERS_MATCHED``, and every credential in the request went
#: unverified -- the partner was told we could not identify them, on a thread
#: naming them twice. A label must start a word; a code must end one.
_CSP_LABEL = re.compile(
    r"(?<![A-Za-z0-9])"
    r"(?:eko[\s_-]*(?:id|code)|csp[\s_-]*(?:id|code)?|cspid|merchant[\s_-]*code)"
    r"\s*(?:is|=|:|-)?\s*"
    rf"(?P<code>{_CODE})"
    r"(?![A-Za-z0-9])",
    re.IGNORECASE,
)

#: The subject shape onboarding uses: ``... Account_<PARTNER NAME>_<CODE>``.
#: Only the trailing token counts, and only when it is code-shaped.
_SUBJECT_CODE = re.compile(rf"_(?P<code>{_CODE})\s*$")


def looks_like_csp_code(value: str) -> bool:
    """Code-shaped: 4-16 alphanumerics, at least one digit, not all digits-free.

    A bare number is deliberately *not* enough on its own -- see
    :func:`csp_codes_in`. This only answers "could this token be a code".
    """
    if not (4 <= len(value) <= 16) or not value.isalnum():
        return False
    return any(ch.isdigit() for ch in value)


def csp_codes_in(text: str, subject: str = "") -> tuple[str, ...]:
    """Every labelled CSP code in ``text``, plus the subject's trailing token.

    **The label is required.** ``server_creds_share`` learned this the expensive
    way and wrote it down: a bare eight-digit run in a support mail is far more
    often an amount, a user code or a transaction id than a CSP code, and
    ``42200001`` (a partner code) and ``37468001`` (a user code) are the same
    shape. Only the word next to it separates them.

    Returned in first-seen order with duplicates collapsed, so the result is
    stable for a given input.
    """
    seen: dict[str, None] = {}
    for match in _CSP_LABEL.finditer(normalise(text)):
        code = match.group("code")
        if looks_like_csp_code(code):
            seen.setdefault(code.upper(), None)
    subject_match = _SUBJECT_CODE.search(normalise(subject).strip())
    if subject_match and looks_like_csp_code(subject_match.group("code")):
        seen.setdefault(subject_match.group("code").upper(), None)
    return tuple(seen)


@dataclass(frozen=True, slots=True)
class _Claim:
    """One signal's answer: a set of candidate codes and where they came from."""

    signal: str
    codes: tuple[str, ...]


def foreign_key_owners(
    request: NormalizedRequest,
    partner: PartnerResolution,
    provisioning: ProvisioningStore | None,
) -> tuple[str, ...]:
    """CSP codes, other than this partner's, that a key in this thread belongs to.

    The question `PARTNER.FOREIGN_CREDENTIAL` needs answered and cannot answer
    itself: a rule sees the fused request, and the ledger lives out here.

    Every Developer Key the thread carried is checked, not only the one fusion
    kept -- `evidence.competing_fingerprints` is what preserves the others, and
    without it the second key was gone before any rule ran.

    **A positive test, deliberately.** It reports the keys we can *prove* belong
    to somebody else, and says nothing about the rest. The ledger holds only the
    production keys `server_creds_share` issued, so a partner's own UAT key, or
    a production key predating the ledger, matches nothing here -- and a partner
    quoting two of their own keys to ask which is live is the common ticket, not
    the dangerous one.
    """
    if provisioning is None or not provisioning.available or partner.identity is None:
        return ()
    mine = partner.identity.csp_code.strip().upper()

    digests: list[str] = []
    developer_key, _ = _credential(request, "developer_key")
    if developer_key:
        digests.append(fingerprint(developer_key.strip()))
    digests.extend(request.evidence.competing_fingerprints("developer_key"))

    owners: list[str] = []
    for digest in digests:
        for code in provisioning.codes_for_fingerprint(digest):
            code = code.strip().upper()
            if code and code != mine and code not in owners:
                owners.append(code)
    return tuple(owners)


def resolve(
    thread: Thread,
    request: NormalizedRequest,
    repository: PartnerCredentialRepository,
    provisioning: ProvisioningStore | None = None,
    developer_keys: ThreescaleEdges | None = None,
) -> PartnerResolution:
    """Identify the partner, or say precisely why we could not."""
    claims: list[_Claim] = []
    missing: list[str] = []
    unavailable: LookupUnavailable | None = None

    # -- signal 1: a labelled CSP code anywhere in the thread ---------------
    codes = csp_codes_in(thread.inbound_text(), thread.subject)
    if codes:
        claims.append(_Claim("CSP code stated in the thread", codes))
    else:
        missing.append("your Eko code (CSP code)")

    # -- signal 2: the Developer Key, by fingerprint ------------------------
    developer_key, _ = _credential(request, "developer_key")
    if developer_key and provisioning is not None and provisioning.available:
        matched = provisioning.codes_for_fingerprint(fingerprint(developer_key.strip()))
        if matched:
            claims.append(_Claim("developer key fingerprint", tuple(sorted(matched))))
    elif not developer_key:
        missing.append("the developer_key you are sending")

    # -- signal 3: the initiator ID -----------------------------------------
    initiator_id, _ = _credential(request, "initiator_id")
    if initiator_id:
        # An outage here is not fatal to identification: a CSP code stated in
        # the thread is the stronger signal anyway, and it may still resolve
        # once the store is reachable. Recorded, and re-raised below only if
        # nothing else identified them.
        try:
            matched_identities = repository.by_initiator_id(initiator_id)
        except LookupUnavailable as exc:
            unavailable = exc
            matched_identities = ()
        if matched_identities:
            claims.append(
                _Claim(
                    "initiator ID",
                    tuple(sorted(i.csp_code.upper() for i in matched_identities)),
                )
            )
    else:
        missing.append("the initiator_id you are sending")

    if not claims:
        if unavailable is not None:
            return _unavailable(unavailable, code="")
        return PartnerResolution.insufficient(
            tuple(missing),
            detail="no identifier in the thread could be matched to a partner",
        )

    agreed = _agreement(claims)
    if agreed is None:
        # Two signals naming different partners. Never pick one.
        every = sorted({code for claim in claims for code in claim.codes})
        return PartnerResolution(
            ResolutionOutcome.MULTIPLE_PARTNERS_MATCHED,
            candidates=tuple(every),
            signal="; ".join(f"{c.signal} -> {', '.join(c.codes)}" for c in claims),
            detail=(
                f"{len(every)} partners are named by the identifiers in this thread, "
                "so none of them can be used"
            ),
        )

    try:
        identities = repository.by_csp_code(agreed)
    except LookupUnavailable as exc:
        return _unavailable(exc, code=agreed)
    if not identities:
        # A code we can read but cannot look up. Distinct from "no code at all",
        # and distinct from "wrong": a partner onboarded before this store
        # existed is legitimately absent from it.
        return PartnerResolution(
            ResolutionOutcome.PARTNER_NOT_FOUND,
            identity=PartnerIdentity(csp_code=agreed),
            signal=claims[0].signal,
            detail=f"CSP code {agreed} is not in the partner store",
        )
    if len(identities) > 1:  # pragma: no cover -- the store refuses duplicates on load
        return PartnerResolution(
            ResolutionOutcome.MULTIPLE_PARTNERS_MATCHED,
            candidates=tuple(sorted(i.csp_code for i in identities)),
            signal=claims[0].signal,
            detail=f"CSP code {agreed} matches more than one partner record",
        )

    identity = identities[0]
    try:
        held = repository.credentials_for(identity)
    except LookupUnavailable as exc:
        # We know who they are and cannot read their credentials. Reporting them
        # as identified with empty values would say "no expected initiator ID is
        # configured", which reads as a gap in our setup rather than an outage.
        return _unavailable(exc, code=identity.csp_code)
    credentials = _with_provisioned_fingerprint(held, identity, provisioning, developer_keys)
    return PartnerResolution(
        ResolutionOutcome.PARTNER_IDENTIFIED,
        identity=identity,
        credentials=credentials,
        signal="; ".join(c.signal for c in claims),
    )


# -- internals -------------------------------------------------------------
def _unavailable(exc: LookupUnavailable, *, code: str) -> PartnerResolution:
    """The store could not be reached. Say that, and nothing about the partner."""
    return PartnerResolution(
        ResolutionOutcome.LOOKUP_UNAVAILABLE,
        identity=PartnerIdentity(csp_code=code) if code else None,
        signal="partner store unreachable",
        detail=str(exc),
    )


def _agreement(claims: list[_Claim]) -> str | None:
    """The one code every signal allows, or ``None`` if they disagree.

    Intersection rather than majority: a signal that names two candidates has
    not failed, it has narrowed. Only an *empty* intersection, or one still
    holding several codes, is a genuine failure to identify.
    """
    common: set[str] | None = None
    for claim in claims:
        common = set(claim.codes) if common is None else common & set(claim.codes)
    if not common or len(common) != 1:
        return None
    return next(iter(common))


def _with_provisioned_fingerprint(
    credentials: PartnerCredentials,
    identity: PartnerIdentity,
    provisioning: ProvisioningStore | None,
    developer_keys: ThreescaleEdges | None = None,
) -> PartnerCredentials:
    """Fill in the Developer Key fingerprint and edge record from the ledger.

    The partner store may not carry either -- the authoritative record of what
    was issued is ``server_creds_share``'s ledger, written at the moment the key
    was harvested from 3scale. A fingerprint already present in the partner
    store wins, so a hand-corrected entry is not overwritten by a stale row.

    **Both are fetched, because they answer different questions.** The
    fingerprint judges a whole key the partner sent. The edges judge a redacted
    one, which the fingerprint cannot: there is no whole value to hash. Fetching
    only the first is what left every masked Developer Key reported as
    "we could not check it".
    """
    if credentials.developer_key_fingerprint and credentials.developer_key_edges:
        return credentials

    stored = credentials.developer_key_fingerprint
    edges = credentials.developer_key_edges
    if provisioning is not None:
        stored = stored or (provisioning.fingerprint_for(identity.csp_code) or "")
        edges = edges or provisioning.edges_for(identity.csp_code)

    # Last, and only for a partner the ledger has no edges for -- which is every
    # partner this pipeline never provisioned, i.e. most of the mailbox. 3scale
    # is where the key actually lives, so it is the only remaining answer; it is
    # also the expensive one, which is why it is asked last and never asked at
    # all when something cheaper already answered.
    if not edges and developer_keys is not None:
        edges = developer_keys.edges_for(identity.csp_code)

    if not stored and not edges:
        return credentials
    return PartnerCredentials(
        initiator_id=credentials.initiator_id,
        access_key=credentials.access_key,
        developer_key=credentials.developer_key,
        developer_key_fingerprint=stored.lower(),
        developer_key_edges=edges,
    )


def _credential(request: NormalizedRequest, canonical: str) -> tuple[str | None, str | None]:
    spec = credential_spec(canonical)
    return find_credential(request, spec) if spec else (None, None)
