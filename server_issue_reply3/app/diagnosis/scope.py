"""Which environment is this ticket actually about?

One support mailbox receives both staging and production tickets, so the
environment must be established from the request itself rather than assumed
from where the mail arrived.

This matters more than it sounds. The staging rules know one correct user code,
one correct port, and one correct set of credentials. Applied to a production
request they would confidently instruct a production partner to switch to
staging credentials -- a confident, specific, and completely wrong answer, which
is worse than no answer at all.

So the gate is deterministic, runs before any rule, and cannot be bypassed.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from app.config.environments import CREDENTIALS, EnvironmentProfile, find_credential
from app.domain.enums import DetectedEnvironment
from app.domain.models import NormalizedRequest

#: Re-exported: ``find_credential`` moved to sit beside ``CredentialSpec``, which
#: declares the header and body names it searches. Importing it from here still
#: works, and reads correctly at the call sites that ask "what did they send?".
__all__ = [
    "PRODUCTION_HOSTS",
    "PRODUCTION_PATH_MARKERS",
    "EnvironmentVerdict",
    "bare_path_of",
    "classify_environment",
    "find_credential",
]

#: Host and path markers that identify a production request.
#: Production's base is ``https://api.eko.in:25002/ekoicici/v3`` -- note that the
#: host, the port *and* the path prefix all differ from staging.
PRODUCTION_HOSTS: tuple[str, ...] = ("api.eko.in",)
PRODUCTION_PATH_MARKERS: tuple[str, ...] = ("/ekoicici/",)


#: The credentials whose *value* is evidence of an environment.
#:
#: `user_code` and `initiator_id` are excluded, and both for cause. This
#: project's own notes say `user_code` "is **not** a production credential" --
#: it comes back from Onboard User per network -- and `initiator_id` is the
#: partner's own mobile number. Neither is secret, and rung 4's justification
#: ("a production partner holds their own key and would never send the UAT
#: one") simply does not hold for them: a request with a foreign production
#: `developer_key` and the published UAT `user_code` classified STAGING with
#: the reason "the fixed staging user_code, which only UAT uses", which is
#: false. And a wrong STAGING verdict is the expensive direction -- staging
#: sharing is on, so it hands the partner UAT credentials as the correct ones.
_ENVIRONMENT_PROVING = ("developer_key", "secret_key", "auth_key")


def _uses_staging_credentials(
    request: NormalizedRequest, profile: EnvironmentProfile
) -> str | None:
    """The name of the first staging credential the request matches exactly.

    Used to tell a production ticket apart from a staging partner who simply
    sent their request to the wrong host.

    **Only meaningful against the staging profile.** Staging credentials are
    fixed constants shared by every UAT partner, so an exact match against them
    really does say "this is a UAT request". A production profile carries *this
    partner's own* values, and matching those means the opposite -- it is a
    correct production request. Answering the question with the wrong profile
    classified every valid production request as a misdirected staging one.
    """
    if profile.name != "staging":
        return None
    for spec in CREDENTIALS:
        if spec.canonical not in _ENVIRONMENT_PROVING:
            continue
        provided, _ = find_credential(request, spec)
        if provided is None:
            continue
        expected = profile.expected_credential(spec.canonical)
        if not expected.is_empty and expected.matches(provided):
            return spec.canonical
    return None


@dataclass(frozen=True, slots=True)
class EnvironmentVerdict:
    detected: DetectedEnvironment
    reason: str
    signal: str | None = None
    #: Every rung of the ladder that was *considered*, in order, whether or not
    #: it fired. `signal` says what decided it; this says what was weighed --
    #: which is the difference between "we could not establish the environment"
    #: and a reviewer being able to see why. Field names only, never a
    #: credential value: this reaches the operator log.
    signals: tuple[str, ...] = ()
    #: True when the only thing that decided this was the partner *saying* so.
    #: Every other rung reads the request itself; this one reads prose, so it is
    #: the one verdict that must not unlock credential sharing --
    #: `DiagnosisContext.may_share_secrets` reads it. See
    #: :mod:`app.evidence.environment_statement`.
    from_statement: bool = False

    @property
    def is_staging(self) -> bool:
        return self.detected is DetectedEnvironment.STAGING

    @property
    def is_production(self) -> bool:
        return self.detected is DetectedEnvironment.PRODUCTION

    def to_json_obj(self) -> dict[str, Any]:
        return {
            "detected": str(self.detected),
            "reason": self.reason,
            "signal": self.signal,
            "signals": list(self.signals),
            "from_statement": self.from_statement,
        }


def classify_environment(
    request: NormalizedRequest, profile: EnvironmentProfile
) -> EnvironmentVerdict:
    """Classify from the evidence, in a fixed order of checks.

    Production is checked *before* staging so that a request somehow carrying
    both markers is treated as production -- the cautious direction, since the
    cost of mistaking production for staging is a confidently wrong answer,
    while the cost of the reverse is only a skipped ticket.

    **Why this is a ladder rather than a URL test.** It used to read the host
    and the path and nothing else, so a ticket with no usable URL was
    `UNKNOWN` and the pipeline refused it outright. That was the single largest
    outcome in the operator log -- 43 `refused_environment_unknown` against 11
    drafts ever created, with `URL.NO_URL` firing on 36 of them. Partners
    describe a failure without repeating a base URL they configured months ago.

    Every rung considered is recorded in `EnvironmentVerdict.signals`, so
    "could not establish the environment" is an answer a reviewer can audit
    rather than a shrug. Field names only -- this reaches the operator log.
    """
    considered: list[str] = []
    parsed = request.parsed_url()
    host = parsed.host.lower() if parsed and parsed.host else ""
    path = (parsed.path or "").lower() if parsed and parsed.host else bare_path_of(request.url)
    port = parsed.port if parsed and parsed.host else None

    def verdict(
        detected: DetectedEnvironment,
        reason: str,
        signal: str | None = None,
        *,
        from_statement: bool = False,
    ) -> EnvironmentVerdict:
        return EnvironmentVerdict(
            detected, reason, signal, tuple(considered), from_statement
        )

    # -- rung 1: a production host or the production path prefix ------------
    considered.append("production host or path marker")
    production_signal = _production_signal(host, path)
    if production_signal is not None:
        # A production marker is not on its own proof of a production ticket.
        # The commonest way a staging partner gets here is by sending their
        # staging request to the production host by mistake -- and refusing that
        # ticket would be refusing exactly the mistake we exist to catch.
        #
        # Their credentials settle it: fixed staging credentials in the request
        # mean a staging partner who used the wrong host, and the URL rules will
        # tell them so. Anything else, we do not guess.
        #
        # Skipped when there is no host: that check exists to catch a staging
        # request misdirected to a production *host*, and there is none here to
        # have got wrong.
        if host:
            considered.append("fixed staging credential")
            matched = _uses_staging_credentials(request, profile)
            if matched is not None:
                return verdict(
                    DetectedEnvironment.STAGING,
                    "request was sent to a production host, but carries staging "
                    f"credentials ({matched}), so it is a staging request sent to the "
                    "wrong host",
                    host,
                )
        reason = production_signal[0]
        if not host:
            reason += " (no host was stated, so the path decided it)"
        return verdict(DetectedEnvironment.PRODUCTION, reason, production_signal[1])

    # -- rung 2: the staging host --------------------------------------------
    considered.append("staging host")
    if host and host == profile.base_host.lower():
        return verdict(DetectedEnvironment.STAGING, "request host is the staging host", host)

    # -- rung 3: this profile's own port -------------------------------------
    # Reached only for an unrecognised host -- a partner calling through their
    # own gateway or proxy. Nothing else runs on the platform ports.
    #
    # Read from the profile rather than a module constant. A hardcoded
    # `{25004: STAGING, 25002: PRODUCTION}` would go stale the moment
    # `STAGING_BASE_PORT` were overridden, which is the same divergence already
    # recorded for `UrlPortRule` and `port_authority`. The cost is that only
    # the *loaded* profile's port is recognised: a production port behind an
    # unknown host is left UNKNOWN rather than guessed at, which is the
    # cautious direction and is usually accompanied by the production path
    # marker rung 1 already reads.
    considered.append("platform port")
    if port is not None and port == profile.base_port:
        return verdict(
            _environment_of(profile),
            f"the host is not one of ours, but port {port} is the "
            f"{profile.name} platform port",
            str(port),
        )

    # -- rung 4: a fixed staging credential, on its own ----------------------
    # The rung that answers a ticket with no usable URL at all, which is most
    # of them. The staging credentials are fixed constants shared by every UAT
    # partner, so an exact match really does say "this is a UAT request": a
    # production partner holds their own key and would never send the UAT one.
    #
    # This is not a new kind of trust. Rung 1 already treats the same evidence
    # as strong enough to *override a production host marker*, which is a far
    # bolder claim than deciding a case where there is no host to contradict.
    considered.append("fixed staging credential")
    matched = _uses_staging_credentials(request, profile)
    if matched is not None:
        return verdict(
            DetectedEnvironment.STAGING,
            f"the request carries the fixed staging {matched}, which only UAT uses",
            matched,
        )

    # -- rung 5: the partner said which environment they are on -------------
    # **Last, and the only rung that reads prose rather than the request.**
    # Placed here so anything the request itself proves outranks it -- and it
    # never unlocks credential sharing, because a wrong STAGING verdict hands a
    # production partner UAT credentials as the correct values. That asymmetry
    # is what keeps the staging *path prefix* off the ladder entirely (see
    # below); a statement earns a place the prefix does not because the partner
    # is telling us directly rather than copying a string out of the docs.
    #
    # `stated_environment` has already refused every unclear case: an
    # environment named only inside a plan ("move towards production"), and a
    # thread naming both. What arrives here is a single unambiguous statement.
    #
    # The ticket this exists for: "UAT Blocked: ... we are integrating in your
    # Sandbox/UAT environment", answered with a draft *asking* which
    # environment the request was against.
    considered.append("stated environment")
    stated = request.stated_environment
    if stated:
        excerpt = request.stated_environment_excerpt
        reason = f"the partner states they are on {stated}"
        if excerpt:
            reason += f': "{excerpt}"'
        return verdict(
            DetectedEnvironment.PRODUCTION
            if stated == "production"
            else DetectedEnvironment.STAGING,
            reason,
            stated,
            from_statement=True,
        )

    # -- nothing decided ----------------------------------------------------
    # **The staging path prefix is deliberately not a rung.** `/ekoapi/` is as
    # much a staging marker as `/ekoicici/` is a production one, and the
    # symmetry is tempting -- but the costs are not symmetric. Classifying a
    # production partner's ticket as staging hands them UAT credentials as the
    # "correct" values, because staging sharing is on. A path prefix they may
    # simply have copied from the docs is not worth that. Where the prefix is
    # accompanied by a matching fixed credential, rung 4 has already decided.
    return verdict(
        DetectedEnvironment.UNKNOWN,
        "nothing in this thread -- host, port, credential or the partner's own "
        "words -- identifies an environment"
        if not host
        else "request host matches neither the staging nor a known production host",
        host or None,
    )


def _environment_of(profile: EnvironmentProfile) -> DetectedEnvironment:
    return (
        DetectedEnvironment.PRODUCTION
        if profile.name == "production"
        else DetectedEnvironment.STAGING
    )


def bare_path_of(url: str, *, lower: bool = True) -> str:
    """The path of a rooted, host-less URL. Empty for anything else.

    Deliberately narrow. It answers only "is this a bare path, and what is it",
    so a full URL -- which :meth:`parsed_url` already handles properly, scheme,
    host, port and all -- can never arrive here and be re-parsed by a weaker
    rule than the one built for it.

    Public, and shared with `context._endpoint_path`, because two spellings of
    "get the path out of a possibly host-less URL" is two answers to one
    question -- and they had already diverged: the environment gate read a bare
    path while endpoint resolution did not, so a host-less request classified
    as production and then resolved to no endpoint at all.

    ``lower`` because the environment markers are matched lowercased, while an
    endpoint path is reported back to a partner and keeps its casing.
    """
    candidate = (url or "").strip()
    if not candidate.startswith("/"):
        return ""
    path = candidate.split("?", 1)[0].split("#", 1)[0]
    return path.lower() if lower else path


def _production_signal(host: str, path: str) -> tuple[str, str] | None:
    for marker in PRODUCTION_HOSTS:
        if host == marker or host.endswith(f".{marker}"):
            return "request host is a production host", host
    for marker in PRODUCTION_PATH_MARKERS:
        if marker in path:
            return "request path uses the production API prefix", marker
    return None


#: Rule-id prefixes whose verdict does **not** depend on which environment the
#: request was for. Lives here rather than in the drafter because two consumers
#: now need it and two spellings of one rule is two answers to one question:
#: the drafter drops the *dependent* ones from a reply it cannot stand behind,
#: and `aggregation` refuses to stamp one `CONFIRMED` when the environment was
#: never established.
ENVIRONMENT_INDEPENDENT: tuple[str, ...] = (
    "METHOD.",
    # `HEADER.REQUIRED` reads the endpoint spec. `HEADER.CONTENT_TYPE` is
    # **excluded**: it judges against `profile.accepted_content_types`, which
    # differs by environment on purpose -- production accepts form-encoded and
    # staging reports it as `LIKELY` wrong -- so listing the prefix told a
    # partner who might be live on production that the form-encoded body Eko's
    # own Integration Guide teaches them is wrong.
    "HEADER.REQUIRED",
    "PAYLOAD.",
    "RESPONSE.",
    "SERVICE.",
    "URL.ENDPOINT",
)


#: Rule ids whose **verdict itself** was computed by comparing the request
#: against a value the loaded profile supplied. E6 caps these to `UNCONFIRMED`
#: when the environment was never established.
#:
#: Deliberately **not** `ENVIRONMENT_INDEPENDENT` inverted, and the first cut of
#: E6 was exactly that. The two lists answer different questions:
#:
#:   * `ENVIRONMENT_INDEPENDENT` asks *may this finding appear in a reply we
#:     cannot pin to an environment?* -- so it excludes anything that **states**
#:     a profile constant, however it was decided.
#:   * this list asks *was this verdict decided by a profile constant?*
#:
#: `URL.MALFORMED` is where they part, and where the inversion broke a golden
#: case. It fires because `htp:/api.eko.in:25002 ekoicici/...` will not parse --
#: a structural fact, certain in both environments -- and merely *quotes*
#: `profile.base_url()` in the correction it offers. Under the inverted list it
#: was downgraded to `UNCONFIRMED`, which records "we could not confirm this URL
#: is malformed" about a string that cannot be a URL anywhere. It stays out of
#: `ENVIRONMENT_INDEPENDENT` for its own good reason -- the advice it carries
#: names a host and a port -- and the drafter withholds it on that basis. Both
#: are right; one list could not say both.
#:
#: `URL.NO_HOST` and the `prerequisite_command` builders are the same shape: a
#: profile value in the prose, never in the judgement.
PROFILE_DERIVED_VERDICT: tuple[str, ...] = (
    # Every credential rule compares against `profile.expected_credential` or
    # `profile.access_key`, and the staging values are fixed constants -- so a
    # production `initiator_id` under an unproven profile is compared against a
    # UAT constant and comes back INVALID. That is E6's own case.
    "AUTH.",
    # `profile.accepted_content_types`.
    "HEADER.CONTENT_TYPE",
    # `profile.base_host`, `profile.base_port`, `profile.version_prefix`.
    # `URL.HOST` does not prefix-match `URL.NO_HOST`, which is the one to be
    # careful of here.
    "URL.API_VERSION",
    "URL.HOST",
    "URL.PORT",
)
