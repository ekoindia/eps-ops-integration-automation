"""The immutable input bundle every rule reads.

Endpoint resolution happens *here*, while the context is being built, rather
than in a rule. If it were a rule, a resolution failure would suppress the
method and payload rules that depend on it. Instead resolution failure is
recorded as ``endpoint_status = UNCONFIRMED`` and each dependent rule reports
its own honest "cannot confirm".
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from app.apidocs.identify import NAMED_OUTRIGHT
from app.apidocs.models import EndpointSpec
from app.apidocs.registry import EndpointRegistry
from app.config.environments import EnvironmentProfile
from app.diagnosis.advisories import AdvisoryRegistry
from app.diagnosis.models import RULES_VERSION, compute_diagnosis_id
from app.diagnosis.scope import (
    EnvironmentVerdict,
    bare_path_of,
    classify_environment,
    find_credential,
)
from app.domain.enums import DetectedEnvironment, ValidationStatus
from app.domain.models import NormalizedRequest, NormalizedResponse, ParsedUrl, ProbeEvidence
from app.partners.models import NOT_REQUIRED, PartnerCredentials, PartnerResolution


@dataclass(frozen=True, slots=True)
class DiagnosisContext:
    request: NormalizedRequest
    response: NormalizedResponse | None
    profile: EnvironmentProfile
    registry: EndpointRegistry
    advisories: AdvisoryRegistry
    endpoint: EndpointSpec | None
    endpoint_status: ValidationStatus
    endpoint_path: str | None
    #: Required, with no default: the environment must always be established
    #: before any rule runs, never left to fall back to an assumption.
    environment: EnvironmentVerdict
    #: Who wrote in. ``NOT_REQUIRED`` for staging, where every UAT partner
    #: shares one credential set and there is nobody to identify.
    partner: PartnerResolution = NOT_REQUIRED
    #: True when the endpoint was identified from what the partner wrote rather
    #: than read out of their URL -- a console screenshot names the endpoint as a
    #: heading and shows only the base URL. Recorded so the operator log says
    #: which of the two happened; a rule must not soften a finding on it, since
    #: an identification is only ever accepted when it is unambiguous.
    endpoint_from_text: bool = False
    #: The path the partner's own URL gave, before any fallback -- kept even when
    #: `endpoint_path` is replaced by an endpoint identified from the text, so the
    #: operator log can still say the reply is about a different call than the
    #: one in their URL (H8). ``None`` when their URL named no endpoint.
    stated_endpoint_path: str | None = None
    #: Injected rather than read from the clock, and in production it is the
    #: **carrying message's** timestamp rather than now. A ticket arrives hours
    #: or days after the request it describes; judging the partner's
    #: secret-key-timestamp against our current clock would report every
    #: production ticket as stale. Staging never reads it at all -- its
    #: credentials are fixed constants.
    now: datetime = datetime(1970, 1, 1, tzinfo=UTC)
    #: The **fixed UAT constants**, carried only while judging a production
    #: request. Never the profile a rule judges against -- it exists so a rule
    #: can ask the one question a single profile cannot answer: *is this
    #: production request carrying the sandbox credentials?*
    #:
    #: `scope._uses_staging_credentials` deliberately returns early unless the
    #: profile is staging, and it is right to: a production profile holds that
    #: partner's own values, so matching them means the request is **correct**.
    #: The question here is the other one, and it needs both sets at once.
    staging_reference: EnvironmentProfile | None = None
    #: CSP codes, other than this partner's, that a Developer Key in this
    #: thread provably belongs to.
    #:
    #: Computed in `app.pipeline.environment.context_for`, because answering it
    #: needs the provisioning ledger and a rule has no access to one. Empty
    #: means *not proven*, never *proven absent*: the ledger records only the
    #: production keys `server_creds_share` issued, so a key we never issued --
    #: a partner's own UAT key, or one from before the ledger existed --
    #: resolves to nobody and is reported here as nobody.
    foreign_credential_owners: tuple[str, ...] = ()
    #: What happened when the pipeline considered calling the API itself --
    #: see `app.execution`. ``None`` when API testing is switched off, which is
    #: what keeps a disarmed run identical to one before this field existed.
    #:
    #: Never merged into ``response``: that is what the *partner* reported.
    probe: ProbeEvidence | None = None

    @property
    def docs_version(self) -> str:
        return self.registry.docs_version

    @property
    def no_request_was_shared(self) -> bool:
        """True when we know the endpoint but have never seen a request.

        The shape `identify`'s response-code signal opened up: a partner pastes
        the **response** and nothing else, the documented id names the endpoint,
        and so the payload rules -- which until now could only run on a request
        somebody had shown us -- suddenly have a spec to check an empty request
        against. On the BBPS ticket that produced *eight* `CONFIRMED`
        "required field missing" findings about a request nobody had pasted.

        `request.body` cannot answer this on its own, and that is the whole
        reason this exists. The extractor scrapes a labelled prose line --
        "Initiator ID: 9000023811" -- into `body`, so a thread containing one
        typed field and no request at all has a non-empty body and reads as a
        request that is missing everything else.

        The three it does read are the things only an actual request carries: a
        URL, a method, and a raw body. A console screenshot has at least a base
        URL and usually a request line, so the screenshot path this module's
        identification was originally built for is untouched -- deliberately,
        since a screenshot really does show a request.
        """
        return (
            self.endpoint_from_text
            and not self.request.url
            and not self.request.method
            and self.request.raw_body is None
        )

    def advisory(self):
        """A known problem on our side affecting this endpoint, if any.

        Tried against the path the partner used **and** against the documented
        path it resolved to. 43 of the documented paths carry a `{param}`, so
        an advisory on `/admin/network/agent/{user_code}/…` can never match
        `/admin/network/agent/36855003/…` by string equality -- and the
        registry has already done that template match, so asking it a second
        time is a lookup rather than a second implementation.
        """
        found = self.advisories.for_endpoint(self.profile.name, self.endpoint_path)
        if found is not None or self.endpoint is None:
            return found
        return self.advisories.for_endpoint(self.profile.name, self.endpoint.path)

    def parsed_url(self) -> ParsedUrl | None:
        return self.request.parsed_url()

    @property
    def environment_confirmed(self) -> bool:
        """Whether we actually established which environment this request is for.

        Both staging and production count. ``UNKNOWN`` does not -- and that is
        the case this guards: quoting a value for an environment we have not
        established is bad advice however non-secret the value is.
        """
        return self.environment.detected is not DetectedEnvironment.UNKNOWN

    @property
    def credentials(self) -> PartnerCredentials:
        """The identified partner's credentials, or an empty set.

        Empty is a normal state, not an error: it is what an unresolved partner,
        or a machine with no partner store, looks like. Rules read
        ``can_verify_signature`` / ``can_verify_developer_key`` and report
        ``UNCONFIRMED`` rather than guessing.
        """
        if self.partner.credentials is None:
            return PartnerCredentials()
        return self.partner.credentials

    def may_share_secrets(self) -> bool:
        """Whether a *sensitive* credential value may be stated in the reply.

        Two separate conditions gate a value, and conflating them was a bug:

        * the environment must be confirmed -- otherwise *any* staging value is
          the wrong answer, not merely a secret one. Telling a partner who might
          be on production to use the staging initiator ID is bad advice
          regardless of how sensitive that value is;
        * the sharing policy must allow it -- which governs only the sensitive
          subset, once the environment *is* confirmed.

        :attr:`environment_confirmed` covers the first; this covers both.

        **A verdict reached from the partner's own words does not count for
        this.** Every other environment signal is a fact about the request -- a
        host, a port, a credential matching a fixed constant. A statement is
        prose, and the cost of believing a wrong one is not symmetric: telling
        a production partner to use the UAT credentials is the specific harm
        `app.diagnosis.scope` weighs when it keeps the staging path prefix off
        the ladder. So a stated environment is good enough to *judge* the
        request and to stop asking a question they already answered, and not
        good enough to hand over a value.
        """
        if self.environment.from_statement:
            return False
        return self.profile.allow_secret_sharing and self.environment_confirmed

    def credential(self, spec: Any) -> tuple[str | None, str | None]:
        """Find a credential value. Returns ``(value, location)``."""
        return find_credential(self.request, spec)

    def declares_credential(self, spec: Any) -> bool:
        """Whether the partner **named** this credential as sent, value unshown.

        "Authentication headers: developer_key, secret-key, secret-key-timestamp"
        is a statement that the request carries them. Either list counts for
        either kind of name, because `find_credential` also searches both: a
        partner who lists `initiator_id` among their headers is still telling
        us it was sent.
        """
        names = (*spec.header_names, *spec.body_names)
        return any(
            self.request.declares_header(name) or self.request.declares_body_field(name)
            for name in names
        )

    def ref(self, field_name: str):
        return self.request.evidence.ref(field_name)

    def is_ambiguous(self, field_name: str) -> bool:
        return self.request.evidence.is_ambiguous(field_name)

    def is_ocr_only(self, field_name: str) -> bool:
        """Whether this field was read **only** out of a screenshot.

        A rule reads it to abstain rather than to accuse: OCR misreads
        lookalike glyphs (``I``/``l``, ``O``/``0``, ``S``/``5``), and a
        credential is exactly the kind of value where one wrong character is
        indistinguishable from a genuinely wrong credential. Gating on this
        **alone** would abstain on every screenshot ticket, so every consumer
        pairs it with a shape test.
        """
        return self.request.evidence.is_ocr_only(field_name)

    def fingerprint(self) -> str:
        payload: dict[str, Any] = {}
        if self.partner.identity is not None:
            # The partner is part of the identity of a production diagnosis:
            # the same request judged against two partners is two different
            # results and must not dedupe against itself. Added only when there
            # *is* one, so staging fingerprints -- and the golden baseline built
            # from them -- are byte-identical to what they were before
            # production existed.
            payload["partner"] = self.partner.identity.csp_code
        if self.endpoint_from_text:
            # Added only when it applies, for the same reason `partner` is: an
            # endpoint identified from the text genuinely changes the diagnosis
            # -- it is what makes a service advisory reachable -- so it must not
            # dedupe against the same thread's earlier, endpoint-less result.
            # Absent otherwise, so every existing fingerprint is unchanged.
            payload["endpoint_from_text"] = self.endpoint_path
        if self.request.declared_headers or self.request.declared_body:
            # Names the partner said they sent change the findings, so they are
            # part of the identity -- and only when present, so every
            # fingerprint without them is unchanged.
            payload["declared"] = {
                "headers": list(self.request.declared_headers),
                "body": list(self.request.declared_body),
            }
        if self.probe is not None and self.probe.executed:
            # Only a call that was made changes the evidence. A blocked probe
            # adds a sentence to the reply and nothing to what we know, so it
            # must not give every thread a new identity the day testing is armed.
            payload["probe"] = {
                "fingerprint": self.probe.request_fingerprint,
                "http_status": self.probe.http_status,
                "transport": self.probe.transport_class,
                "body": [[k, str(v)] for k, v in self.probe.body],
            }
        return compute_diagnosis_id(
            {
                **payload,
                "environment": self.profile.name,
                "docs_version": self.docs_version,
                "rules_version": RULES_VERSION,
                "url": self.request.url,
                "method": self.request.method,
                "headers": [list(h) for h in self.request.headers],
                "body": [[k, str(v)] for k, v in self.request.body],
                "response_status": self.response.http_status if self.response else None,
                "response_body": (
                    [[k, str(v)] for k, v in self.response.body] if self.response else []
                ),
            }
        )


def build_context(
    *,
    request: NormalizedRequest,
    profile: EnvironmentProfile,
    registry: EndpointRegistry,
    response: NormalizedResponse | None = None,
    advisories: AdvisoryRegistry | None = None,
    partner: PartnerResolution | None = None,
    now: datetime | None = None,
    staging_reference: EnvironmentProfile | None = None,
    foreign_credential_owners: tuple[str, ...] = (),
) -> DiagnosisContext:
    endpoint_path = _endpoint_path(request, profile)
    # A base URL with nothing after the version prefix names no endpoint, and is
    # what a console screenshot yields. Fall back to the endpoint the partner
    # named in the text -- see `app.apidocs.identify` for why that is a separate
    # signal and why it is only trusted when unambiguous.
    endpoint_from_text = False
    endpoint: EndpointSpec | None = None
    if endpoint_path not in (None, "/"):
        endpoint = registry.lookup(endpoint_path, request.method)

    # The named endpoint is tried whenever the URL did not *resolve*, not only
    # when it was absent. `_endpoint_path` now returns an unrecognised path
    # rather than `None`, and gating the fallback on `None` therefore disabled
    # it: a gateway or proxy URL such as `https://gw.partner/proxy/eko/pan`
    # beat the endpoint the partner had actually named in a screenshot, so the
    # method and every payload check went silent again -- the exact suppression
    # the change was meant to lift.
    #
    # **But a prose match does not override a path the partner actually sent**
    # (H8). Where their URL named an endpoint we could not place, only an
    # identification the documentation-answer path would also act on -- a slug,
    # a documented response code, a path -- may replace it. A `summary` or
    # `name` match is word overlap, and on this send-capable path it produced
    # confident replies about an API the partner never called ("answers the
    # wrong API on undocumented paths"). With nothing stated at all -- a console
    # screenshot with only a base URL -- a prose match is still all there is,
    # and is still used.
    stated = endpoint_path if endpoint_path not in (None, "/") else None
    if (
        endpoint is None
        and request.identified_endpoint_path
        and (stated is None or request.identified_endpoint_basis in NAMED_OUTRIGHT)
    ):
        endpoint_path = request.identified_endpoint_path
        endpoint_from_text = True
        endpoint = registry.lookup(endpoint_path, request.method)

    if endpoint_path is None:
        status = ValidationStatus.MISSING
    else:
        status = ValidationStatus.VALID if endpoint else ValidationStatus.UNCONFIRMED

    return DiagnosisContext(
        environment=classify_environment(request, profile),
        request=request,
        response=response,
        profile=profile,
        registry=registry,
        advisories=advisories or AdvisoryRegistry.empty(),
        endpoint=endpoint,
        endpoint_status=status,
        endpoint_path=endpoint_path,
        partner=partner if partner is not None else NOT_REQUIRED,
        endpoint_from_text=endpoint_from_text,
        stated_endpoint_path=stated,
        now=now or datetime(1970, 1, 1, tzinfo=UTC),
        staging_reference=staging_reference,
        foreign_credential_owners=foreign_credential_owners,
    )


#: Any ``/<api>/v<n>`` style prefix, so an endpoint can still be located when
#: the partner used the wrong API version.
_ANY_VERSION_PREFIX = re.compile(r"^/[A-Za-z][A-Za-z0-9_-]*/v\d+", re.IGNORECASE)


def _endpoint_path(request: NormalizedRequest, profile: EnvironmentProfile) -> str | None:
    """The endpoint path, with the version prefix stripped, or None.

    The configured prefix is matched case-insensitively: ``/EkoApi/V3/tools/...``
    names the same endpoint as ``/ekoapi/v3/tools/...``. Whether that casing is
    itself acceptable is the URL rule's business, not ours.

    If the configured prefix does not match, any ``/<api>/v<n>`` prefix is
    stripped instead. That matters for issue coverage: a partner calling
    ``/ekoapi/v2/tools/kyc/pan-advanced`` has one problem -- the version -- and
    we should still confirm their endpoint, method and payload rather than
    letting the version error suppress four other checks.
    """
    parsed = request.parsed_url()
    # A rooted, host-less path is still a path. `parsed_url` returns `None`
    # without a hostname, so a partner pasting
    # `Request: GET /ekoicici/v1/customer/payment/bbps/bill?…` -- which is how
    # they write it in their own notes -- produced no endpoint at all. The
    # environment gate already read that path and classified the ticket
    # production; only endpoint resolution did not, so `METHOD.MATCH` read the
    # `MISSING` status as "no URL at all" and every payload rule stayed silent.
    path = parsed.path if parsed and parsed.path else bare_path_of(request.url or "", lower=False)
    if not path:
        return None
    prefix = profile.version_prefix.lower()
    if path.lower().startswith(prefix):
        return path[len(prefix) :] or "/"
    generic = _ANY_VERSION_PREFIX.match(path)
    if generic:
        return path[generic.end() :] or "/"
    # No recognisable version prefix. Use the path as it stands rather than
    # giving up: the registry's own documented paths carry no prefix, so a
    # partner who pasted only the endpoint still resolves. Returning `None`
    # here made the status `MISSING`, and a path we cannot place is honestly
    # `UNCONFIRMED` -- we looked and could not confirm it -- not absent.
    return path
