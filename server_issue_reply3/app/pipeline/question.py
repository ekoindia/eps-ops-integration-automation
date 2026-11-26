"""What a partner asked, resolved against the documentation — or refused.

This is the half of the mailbox the diagnosis engine cannot reach. A rule
contradicts a request against a contract; a mail carrying no request has
nothing to contradict, so `relevance.diagnosable_evidence` drops it and the
partner hears nothing. On the live box that is 22 threads, several of them the
easiest tickets in the inbox: a documented fact, no environment to guess, no
partner to identify.

**Retrieval is the gate, not phrasing.** There is no "is this a question?"
classifier here, and that is deliberate — measured over the real corpus, an
ask-phrase count ranks a billing chase-up ("Month Invoice", 9 hits) above a
genuine device-enum question (2 hits). A detector built on that would route on
noise. Instead every candidate is looked up, and a lookup that succeeds *is*
the evidence that the question was answerable. Nothing resolved means nothing
claimed, and the caller falls through to the paths that already exist.

Three refusals are encoded rather than trusted to wording, because each is a
real incident:

* **An undocumented code is never explained.** `1367` and `2137` appear nowhere
  in the bundle or in `config/production_status_codes.json`; `1367` alone hit
  three partners on three endpoints in one week. Inventing a meaning for a
  number our own platform returned is the most confident kind of wrong.
* **A documented example is never an accepted value.** `modelname` carries the
  example `Morpho 1300E3` and names `Mantra MFS100` in its own description, and
  a partner sending `Mantra MFS100` was rejected by the API.
  `config/endpoint_field_values.json` exists for exactly this and says so.
  Only a `reviewed: true` entry there may state what a field accepts.
* **Account state is not a documentation fact.** Whether AePS is enabled for a
  CSP, whether an IP is allow-listed, whether credentials were issued — the
  bundle cannot know, and a page that does not mention your account is not
  evidence about your account.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from enum import StrEnum

from app.apidocs.identify import NAMED_OUTRIGHT, identify
from app.apidocs.models import EndpointSpec
from app.apidocs.registry import EndpointRegistry
from app.config.environments import EnvironmentProfile
from app.domain.enums import RuleAuthority


class QuestionKind(StrEnum):
    """What the partner wanted to know. One per shape of answer, not per phrasing."""

    ENDPOINT_CONTRACT = "endpoint_contract"
    AUTH_HEADERS = "auth_headers"
    ENVIRONMENT_BASE_URL = "environment_base_url"
    RESPONSE_CODE = "response_code"
    FIELD_ACCEPTED_VALUE = "field_accepted_value"
    ACCOUNT_STATE = "account_state"


# `NAMED_OUTRIGHT` lives in `app.apidocs.identify` now; imported above.


class Refusal(StrEnum):
    """Why a candidate produced no fact. Each is an audit reason, not a shrug."""

    UNDOCUMENTED_CODE = "undocumented_code"
    EXAMPLE_IS_NOT_AN_ENUM = "example_is_not_an_enum"
    NOT_A_DOCUMENTATION_FACT = "not_a_documentation_fact"
    ENDPOINT_AMBIGUOUS = "endpoint_ambiguous"


@dataclass(frozen=True, slots=True)
class Fact:
    """One thing the documentation says, with where it says it.

    ``authority`` is the existing vocabulary, unchanged: `DOCUMENTATION` for the
    published bundle, `BUSINESS_RULE` for the reviewed local tables whose whole
    premise is that the published page is silent or wrong. A `BUSINESS_RULE`
    fact carries no ``docs_url`` — citing a page for a value it contradicts
    would be a false citation.
    """

    kind: QuestionKind
    subject: str
    statement: str
    authority: RuleAuthority = RuleAuthority.DOCUMENTATION
    docs_url: str = ""
    endpoint_slug: str = ""

    def __post_init__(self) -> None:
        if self.authority is not RuleAuthority.DOCUMENTATION and self.docs_url:
            raise ValueError(
                "a non-documentation fact may not cite a documentation URL"
            )


@dataclass(frozen=True, slots=True)
class Unanswered:
    """Something asked that the documentation cannot settle."""

    kind: QuestionKind
    quoted: str
    refusal: Refusal


@dataclass(frozen=True, slots=True)
class Resolution:
    facts: tuple[Fact, ...] = ()
    unanswered: tuple[Unanswered, ...] = ()
    endpoint: EndpointSpec | None = None
    #: Why the endpoint was identified, for the audit trail.
    endpoint_basis: str = ""

    @property
    def answerable(self) -> bool:
        """Is there enough here to be worth a partner's attention?

        Facts alone are not the bar. The four auth header names, with no
        endpoint resolved, are a canned list that answers no particular
        question -- and on the real mailbox that fired on our *own* outgoing
        credential mails, where the header names appear because we wrote them.
        A reply saying only "here are the four headers" to someone who did not
        ask is noise wearing the shape of an answer.

        So a generic fact needs something specific beside it: an endpoint, or a
        fact of another kind.
        """
        if not self.facts:
            return False
        if self.endpoint is not None:
            return True
        return any(f.kind is not QuestionKind.AUTH_HEADERS for f in self.facts)

    @property
    def partial(self) -> bool:
        return bool(self.facts) and bool(self.unanswered)


# -- what routes a candidate to a lookup ------------------------------------
#
# These select *which* lookup to try. They never decide the answer: a match with
# no successful lookup behind it produces nothing at all.

_ASKS_AUTH = re.compile(
    r"\b(header names?|required headers?|auth(?:entication)? header|"
    r"secret[- _]key|secret[- _]key[- _]timestamp|developer[- _]key|"
    r"signature|how (?:do|should) (?:we|i) (?:sign|authenticate))\b",
    re.IGNORECASE,
)

_ASKS_BASE_URL = re.compile(
    r"\b(base ?url|production (?:api )?(?:endpoint|url)|exact .{0,20}endpoint|"
    r"which (?:url|host)|uat url|staging url|sandbox url)\b",
    re.IGNORECASE,
)

#: Account state, never a documentation fact. Deliberately broad: a false
#: positive costs one honest "a person is looking at this", a false negative
#: costs a confident claim about somebody's account.
_ACCOUNT_STATE = re.compile(
    r"\b(enabled|activated?|activation|whitelist(?:ed|ing)?|allow ?list(?:ed)?|"
    r"reissue|re-?issue|not received|mapped|provision(?:ed|ing)?|"
    r"approved?|credentials? (?:for|to)|refund|invoice|commission)\b",
    re.IGNORECASE,
)

#: A reported status or response-type number, however the partner writes it.
_CODE = re.compile(
    r"\b(?:response[_ ]type[_ ]id|status|error(?: code)?|code)\b\s*[:=]?\s*(\d{2,4})\b",
    re.IGNORECASE,
)

#: "the accepted value for X", "what value does X take", "exact string for X".
_ASKS_FIELD_VALUE = re.compile(
    r"\b(accepted|allowed|valid|exact|correct|whitelisted)\s+"
    r"(?:value|values|string|enum|format)?\s*(?:for|of)?\s+[`\"']?([a-z_][a-z0-9_]{2,})[`\"']?",
    re.IGNORECASE,
)


def _excerpt(text: str, match: re.Match[str], width: int = 90) -> str:
    start = max(0, match.start() - width // 3)
    return " ".join(text[start : match.end() + width].split())[:width]


def _endpoint_facts(spec: EndpointSpec) -> list[Fact]:
    """What the contract states, field by field. No prose is generated here."""
    facts: list[Fact] = [
        Fact(
            QuestionKind.ENDPOINT_CONTRACT,
            subject=spec.name,
            statement=f"{spec.method} {spec.path}",
            docs_url=spec.docs_url,
            endpoint_slug=spec.slug,
        )
    ]
    required = [p.name for p in spec.required_params()]
    if required:
        facts.append(
            Fact(
                QuestionKind.ENDPOINT_CONTRACT,
                subject="Required parameters",
                statement=", ".join(required),
                docs_url=spec.docs_url,
                endpoint_slug=spec.slug,
            )
        )
    return facts


def _reviewed_value_facts(
    spec: EndpointSpec, registry: EndpointRegistry
) -> list[Fact]:
    """Reviewed accepted values for this endpoint, stated **unasked**.

    Not conditional on the partner having phrased a question about the field,
    and that is the point. A reply carrying a reference command prints the
    documented example for every field -- so on `activate-aeps-fingpay` it
    prints `modelname: "Morpho 1300E3"`, which the reviewed table records as
    *refused by the API*. Saying nothing would hand a partner our own wrong
    example inside a command captioned "a complete request".

    The prose is the table's own `solution`, which exists because neither
    sentence can be generated from a value list without inventing the reason it
    is the answer. `BUSINESS_RULE`, never `DOCUMENTATION`: citing the page for a
    value it contradicts would be a false citation.
    """
    facts: list[Fact] = []
    for entry in registry.field_values.values:
        if entry.endpoint != spec.path or not entry.accepted:
            continue
        facts.append(
            Fact(
                QuestionKind.FIELD_ACCEPTED_VALUE,
                subject=entry.field_name,
                statement=entry.solution or ", ".join(entry.accepted),
                authority=RuleAuthority.BUSINESS_RULE,
                endpoint_slug=spec.slug,
            )
        )
    return facts


def _code_fact(
    code: int,
    spec: EndpointSpec | None,
    registry: EndpointRegistry,
    profile: EnvironmentProfile | None,
) -> Fact | None:
    """Endpoint first, then the published table, then the reviewed local one.

    The same order every response rule already uses, and for the same reason:
    `status: 97` means "invalid Aadhaar encryption" on one API and "a required
    field is missing" on another, so a global table has to pick one and be
    wrong about the other.
    """
    if spec is not None:
        for scope in ("transaction", "http"):
            documented = spec.status_code(code, scope=scope)
            if documented is not None:
                return Fact(
                    QuestionKind.RESPONSE_CODE,
                    subject=str(code),
                    statement=documented.meaning,
                    docs_url=spec.docs_url,
                    endpoint_slug=spec.slug,
                )

    published = registry.error_codes.transaction(code) or registry.error_codes.http(code)
    if published is not None:
        return Fact(
            QuestionKind.RESPONSE_CODE,
            subject=str(code),
            statement=published.meaning,
            docs_url=registry.topics.errors_docs_url,
        )

    # The reviewed local table, reached exactly as `rules/response.py` reaches
    # it -- through the profile, never off the registry. It holds eight codes
    # the published bundle omits.
    local = None
    if profile is not None:
        extra = profile.extra_status_codes()
        local = extra.transaction(code) or extra.http(code)
    if local is not None:
        # `production_status_codes.json` declares its own authority:
        # "BUSINESS_RULE -- the Integration Guide is Eko's own document but is
        # not a published doc page we can link a partner to". So no docs_url,
        # which `Fact.__post_init__` enforces anyway.
        return Fact(
            QuestionKind.RESPONSE_CODE,
            subject=str(code),
            statement=local.meaning,
            authority=RuleAuthority.BUSINESS_RULE,
        )
    return None


def _field_value_fact(
    name: str, spec: EndpointSpec | None, registry: EndpointRegistry
) -> Fact | None:
    """Only a reviewed entry may say what a field accepts. An example may not.

    `EndpointSpec.param(name).example` is deliberately *not* consulted: the
    bundle ships one worked example per field, and the entire reason
    `endpoint_field_values.json` exists is that the example is not what the API
    takes.
    """
    if spec is None:
        return None
    entry = registry.field_values.accepted_for(spec.path, name)
    # `accepted` may be empty on a real, reviewed entry: "we know our published
    # example is refused and cannot say what works" is a state the table models
    # deliberately. Nothing to state is nothing to state.
    if entry is None or not entry.accepted:
        return None
    return Fact(
        QuestionKind.FIELD_ACCEPTED_VALUE,
        subject=name,
        statement=", ".join(entry.accepted),
        authority=RuleAuthority.BUSINESS_RULE,
        endpoint_slug=spec.slug,
    )


def resolve(
    text: str,
    registry: EndpointRegistry,
    *,
    profile: EnvironmentProfile | None = None,
    endpoints: Iterable[EndpointSpec] | None = None,
) -> Resolution:
    """Everything the documentation can settle in this text, and what it cannot.

    Pure: no clock, no I/O, no model. Handed the thread's text and the registry,
    it returns facts and refusals and decides nothing about sending.
    """
    if not text or not text.strip():
        return Resolution()

    catalogue = tuple(endpoints) if endpoints is not None else registry.endpoints()
    identification = identify(catalogue, text)
    spec = identification.spec if identification is not None else None
    basis = identification.basis if identification is not None else ""

    if identification is not None and identification.basis not in NAMED_OUTRIGHT:
        # **A prose match is not enough to answer on.** Measured over the real
        # mailbox, every wrong identification came in on `summary`: a console
        # login problem resolved to the PPI OTP endpoint, a refund request to
        # `get-refund-otp`, an e-sign failure to `bbps-pay-bill`. Each scored
        # well because the words overlap, and each would have produced a
        # confident reply about an API the partner never called.
        #
        # The diagnosis path can afford a weaker signal: there the endpoint
        # supports a verdict about a request we can see, and the rest of the
        # ticket contradicts a bad guess. Here the identification *is* the
        # answer, so the same signal that is merely helpful there is the whole
        # error here. This is the recorded "answers the wrong API" failure, and
        # the bar is raised rather than the scorer retuned -- `identify` is
        # right for its own caller.
        spec, basis = None, ""

    if spec is not None:
        # `identify` scores slugs, names and summaries and can land on one
        # endpoint while the text plainly names a different one by path -- "we
        # call /tools/kyc/gstin and also /tools/kyc/pan-advanced" resolved to
        # `pan-advanced` on the slug alone. Two endpoints in one text is a
        # thread about two calls, and answering one of them is the "reply
        # describes the call the partner said was fine" failure this codebase
        # already records. Refuse instead.
        named = _endpoints_named_by_path(text, registry)
        if any(other.slug != spec.slug for other in named):
            spec, basis = None, ""

    if spec is None:
        # `identify` reads slugs, names, summaries and documented response
        # codes -- deliberately not paths, because a path in a ticket is
        # normally the *request* and belongs to the diagnosis side. A question
        # often pastes the documented path verbatim ("PUT /admin/network/agent/
        # {user_code}/aeps-fingpay/activate") and nothing else identifying, so
        # it is tried here as a fallback and only when nothing else resolved.
        spec, basis = _from_a_documented_path(text, registry)

    facts: list[Fact] = []
    unanswered: list[Unanswered] = []

    if spec is not None:
        facts.extend(_endpoint_facts(spec))
        facts.extend(_reviewed_value_facts(spec, registry))

    if _ASKS_AUTH.search(text):
        auth = registry.topics.auth
        required = auth.required_headers()
        if required:
            facts.append(
                Fact(
                    QuestionKind.AUTH_HEADERS,
                    subject="",
                    statement=", ".join(h.name for h in required),
                    docs_url=auth.docs_url,
                )
            )

    for match in _CODE.finditer(text):
        code = int(match.group(1))
        fact = _code_fact(code, spec, registry, profile)
        if fact is not None:
            facts.append(fact)
        else:
            unanswered.append(
                Unanswered(
                    QuestionKind.RESPONSE_CODE,
                    quoted=_excerpt(text, match),
                    refusal=Refusal.UNDOCUMENTED_CODE,
                )
            )

    for match in _ASKS_FIELD_VALUE.finditer(text):
        name = match.group(2).lower()
        fact = _field_value_fact(name, spec, registry)
        if fact is not None:
            facts.append(fact)
        else:
            unanswered.append(
                Unanswered(
                    QuestionKind.FIELD_ACCEPTED_VALUE,
                    quoted=_excerpt(text, match),
                    refusal=Refusal.EXAMPLE_IS_NOT_AN_ENUM,
                )
            )

    for match in _ACCOUNT_STATE.finditer(text):
        unanswered.append(
            Unanswered(
                QuestionKind.ACCOUNT_STATE,
                quoted=_excerpt(text, match),
                refusal=Refusal.NOT_A_DOCUMENTATION_FACT,
            )
        )

    return Resolution(
        facts=tuple(facts),
        unanswered=_deduplicate(unanswered),
        endpoint=spec,
        endpoint_basis=basis,
    )


#: At most this many "needs a person" lines in one reply, per refusal reason.
#:
#: Measured, not guessed: XEOTEC's ticket produced **30** account-state matches
#: and the GSTIN thread 15, because a long mail names activation, credentials
#: and whitelisting many times over and quotes our own earlier replies back.
#: Thirty closing bullets is how a reply stops being read, and the partner
#: gains nothing from the twenty-ninth. The count is still honest -- the reply
#: says how many there were.
MAX_PER_REFUSAL = 3


def _deduplicate(items: list[Unanswered]) -> tuple[Unanswered, ...]:
    """A few representative lines per refusal, in the order they were raised.

    Deduplicated on the **refusal**, not on the quote: two different sentences
    both meaning "is this enabled for our account?" are one thing to say, and
    keying on the excerpt kept them both.
    """
    seen_quotes: set[str] = set()
    per_refusal: dict[str, int] = {}
    kept: list[Unanswered] = []
    for item in items:
        quote = " ".join(item.quoted.lower().split())
        if quote in seen_quotes:
            continue
        taken = per_refusal.get(str(item.refusal), 0)
        if taken >= MAX_PER_REFUSAL:
            continue
        seen_quotes.add(quote)
        per_refusal[str(item.refusal)] = taken + 1
        kept.append(item)
    return tuple(kept)


#: A path that looks documented: at least two segments, no host, no spaces.
#: A path that looks documented. Two shapes, and the second needs an extra
#: segment to earn its place:
#:
#: * leading slash, two or more segments -- `/tools/kyc/gstin`, and the tail
#:   of any full URL;
#: * **no** leading slash, three or more segments -- `tools/kyc/gstin`, which
#:   is how a partner writes a path in prose. Two segments would match
#:   ordinary text ("and/or", a date), so three is the floor.
_PATH_IN_TEXT = re.compile(
    r"(?<![\w./])("
    r"/[A-Za-z0-9_{}.-]+(?:/[A-Za-z0-9_{}.-]+)+"
    r"|[A-Za-z0-9_{}.-]+(?:/[A-Za-z0-9_{}.-]+){2,}"
    r")"
)


def _from_a_documented_path(
    text: str, registry: EndpointRegistry
) -> tuple[EndpointSpec | None, str]:
    """One documented endpoint named by its path, or nothing.

    Refuses on ambiguity exactly as `identify` does: two different endpoints in
    the text is a thread about two calls, and picking one is a guess.
    """
    found = _endpoints_named_by_path(text, registry)
    if len(found) != 1:
        return None, ""
    return found[0], "path"


def _endpoints_named_by_path(
    text: str, registry: EndpointRegistry
) -> list[EndpointSpec]:
    """Every documented endpoint whose path appears in this text, deduplicated."""
    found: dict[str, EndpointSpec] = {}
    for match in _PATH_IN_TEXT.finditer(text):
        candidate = match.group(1)
        if not candidate.startswith("/"):
            candidate = "/" + candidate
        for spec in registry.resolve_path(candidate):
            found[spec.slug] = spec
    return list(found.values())


def fingerprint(resolution: Resolution, docs_version: str = "") -> str:
    """A stable id for *what was answered*, for the idempotency claim.

    Over the facts rather than over the thread, and that distinction is the
    whole point: a partner asking a second, different question on a thread we
    already answered must be answerable again, while a re-run over unchanged
    evidence must be a no-op.

    ``docs_version`` is folded in so that a bundle refresh which genuinely
    changes an answer produces a new fingerprint -- the same reasoning
    `diagnosis_id` already applies to the documentation snapshot.

    Unanswered items are deliberately **excluded**. They are the part a person
    is following up, they are capped and order-dependent, and letting them move
    the fingerprint would re-answer a thread because the phrasing of what we
    could not settle happened to change.
    """
    import hashlib

    material = "|".join(
        sorted(
            f"{fact.kind}:{fact.subject}:{fact.statement}" for fact in resolution.facts
        )
    )
    slug = resolution.endpoint.slug if resolution.endpoint is not None else ""
    digest = hashlib.sha256(
        f"{docs_version}|{slug}|{material}".encode()
    ).hexdigest()
    return digest[:16]
