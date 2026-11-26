"""The last read of a reply before it becomes mail.

Sibling of :mod:`app.drafting.guard`, and the two answer different questions.
The fact guard asks *did the model change a fact?* -- it compares a rewrite
against the diagnosis and the baseline, and it only ever runs when there was a
rewrite. This asks *is this text fit to leave the building?*, it runs on every
reply whatever produced it, and it knows nothing about what the reply is
supposed to say.

That split matters because the template path is the fallback when the guard
rejects a rewrite, so a check that only inspected rewritten text would leave
the text that actually gets sent unexamined -- which is the reasoning
``contains_forbidden_value`` already records for the containment pass.

**Why this exists at all now.** Under draft-only every one of these leaks was
caught by the human who opened the draft: a rule id in a heading, a stack trace
where a sentence should be, a path out of somebody's laptop. That reader is
gone. So each of those becomes a refusal rather than an oddity somebody
notices.

**It refuses; it never redacts.** A reply holding a value it must not hold has
a bug behind it, and stripping the value would send whatever else that code
path got wrong. The same decision ``drafter._contained`` records, for the same
reason.

What is deliberately **not** checked here: whether the reply is *correct*. That
is the engine's job and the fact guard's, and a validator that started grading
technical claims would be a second, weaker opinion competing with the
authority.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from enum import StrEnum
from functools import lru_cache

from app.config.masking import never_disclosable_secrets
from app.drafting.guard import contains_forbidden_value


class OutboundViolation(StrEnum):
    """Why a reply may not be sent. One per finding, so the log names it."""

    EMPTY = "EMPTY"
    SECRET = "SECRET"
    INTERNAL_RULE_ID = "INTERNAL_RULE_ID"
    INTERNAL_PATH = "INTERNAL_PATH"
    INTERNAL_INFRASTRUCTURE = "INTERNAL_INFRASTRUCTURE"
    DEBUG_OUTPUT = "DEBUG_OUTPUT"
    MODEL_ARTEFACT = "MODEL_ARTEFACT"
    UNRENDERED_PLACEHOLDER = "UNRENDERED_PLACEHOLDER"


@dataclass(frozen=True, slots=True)
class OutboundVerdict:
    ok: bool
    violations: tuple[str, ...] = field(default_factory=tuple)
    #: The violation kinds, for the audit record and for the send decision.
    kinds: tuple[OutboundViolation, ...] = field(default_factory=tuple)

    @property
    def summary(self) -> str:
        return "; ".join(self.violations) if self.violations else "clean"

    @property
    def leaks_a_secret(self) -> bool:
        """Whether any finding was a secret, which the gate reports separately.

        `SEND_BLOCKED_SECRET_CONTAINMENT` and
        `SEND_BLOCKED_REPLY_VALIDATION` are different alerts: the first says a
        credential nearly went out and needs somebody now, the second says the
        reply was malformed. Collapsing them would bury the one that matters.
        """
        return OutboundViolation.SECRET in self.kinds


#: Absolute paths and filenames that only exist on our side. `data/` and
#: `app/` are matched with their trailing slash on purpose -- `"data"` is a key
#: in every Eko response envelope and a reply quotes it constantly.
_INTERNAL_PATHS = (
    re.compile(r"/Users/"),
    re.compile(r"/home/[a-z]"),
    re.compile(r"\bdata/(?:logs|drafts|sent|ocr_cache)\b"),
    re.compile(r"\bapp/(?:pipeline|diagnosis|drafting|emailing|partners|config)\b"),
    re.compile(r"\.sqlite3\b"),
    re.compile(r"\.venv\b"),
    re.compile(r"(?<![\w.])\.env(?![\w])"),
    re.compile(r"\bsite-packages\b"),
)

#: Names of our own infrastructure. A partner-facing sentence has no use for
#: any of them, and each one tells a reader where to go looking.
#:
#: `3scale` is on the list and `ekoapi`/`ekoicici` are not, and the line is
#: whether the partner is *meant* to know the name: they call `ekoicici` every
#: day and have never heard of the tenant their key lives in.
#:
#: **"Authenticator Key" is deliberately NOT on this list**, and the first cut
#: of this module had it there -- which rejected seven golden production
#: replies, including every signature verdict. The partner *holds* their
#: Authenticator Key; it is the documented input to the signature they
#: generate, and `rules/signature.py` has to be able to say so ("The
#: secret-key header contains your Authenticator Key itself, rather than the
#: signature derived from it"). What may never leave is the **value**, and the
#: secret sweep above is what holds that -- `never_disclose` puts
#: `profile.access_key` at the top of its list for exactly this. Naming a
#: credential and disclosing it are different acts, and conflating them
#: silences the strongest rule in the production set.
_INTERNAL_INFRASTRUCTURE = (
    re.compile(r"\b3scale\b", re.IGNORECASE),
    re.compile(r"\bekocsp\b", re.IGNORECASE),
    re.compile(r"\bserviceproviderauthenticator\b", re.IGNORECASE),
    re.compile(r"\bekodb_icici\b", re.IGNORECASE),
    re.compile(r"\bparamiko\b", re.IGNORECASE),
    re.compile(r"\bPyMySQL\b", re.IGNORECASE),
    re.compile(r"\bSSH tunnel\b", re.IGNORECASE),
    re.compile(r"\bbastion\b", re.IGNORECASE),
)

#: Shapes that only appear when something was printed that should have been
#: rendered. A Python repr, a traceback, a log line, an enum reached through its
#: class.
_DEBUG_OUTPUT = (
    re.compile(r"Traceback \(most recent call last\)"),
    re.compile(r"<[A-Za-z_][A-Za-z0-9_.]* object at 0x[0-9a-f]+>"),
    re.compile(r"\b(?:Confidence|ValidationStatus|IssueCategory|RuleAuthority|EvidenceSource|"
               r"ResolutionOutcome|IssueCode)\.[A-Z_]+"),
    re.compile(r"\b(?:Issue|EvidenceRef|DiagnosisResult|NormalizedRequest|CheckRecord)\("),
    re.compile(r"^(?:DEBUG|INFO|WARNING|ERROR|CRITICAL):", re.MULTILINE),
    re.compile(r"\bevent_fields\b"),
)

#: Text that says a model was in the loop, or that it answered the wrong
#: question. `_rewrite` already discards a refusal-shaped reply, but it does so
#: by comparing facts -- a reply that keeps every fact and opens "As an AI
#: language model" passes that check and must not pass this one.
_MODEL_ARTEFACT = (
    re.compile(r"\bas an? (?:AI|artificial intelligence|language model)\b", re.IGNORECASE),
    re.compile(r"\blanguage model\b", re.IGNORECASE),
    re.compile(r"\bsystem prompt\b", re.IGNORECASE),
    re.compile(r"\byou are an? (?:assistant|expert|AI)\b", re.IGNORECASE),
    re.compile(r"\bhere is the (?:rewritten|revised|improved) (?:draft|reply|email)\b",
               re.IGNORECASE),
    re.compile(r"\bformat_profile\b"),
    re.compile(r"\bdiagnosis(?:_id)?\s*[:=]\s*[0-9a-f]{8,}", re.IGNORECASE),
)

#: A template hole nobody filled -- **our** templating, never the
#: documentation's.
#:
#: `{user_code}` is deliberately **not** on this list, and that is the whole
#: subtlety: 43 of the 101 documented paths carry a `{param}`, the registry
#: matches by template, and a reply legitimately quotes the documented path
#: back. So does the corrected command, which marks a placeholder the partner
#: must substitute. Refusing that shape would block the most useful replies
#: this system writes -- the same mistake as the all-caps rule that decided
#: `IDFB` and `MANTRA` were placeholders.
#:
#: What is left is a shape the EPS documentation never uses and only a
#: half-rendered template of ours can produce.
_PLACEHOLDER = re.compile(r"\$\{[A-Za-z_]+\}|%\([a-z_]+\)s|\{\{\s*[a-z_.]+\s*\}\}")


def _rule_id_pattern() -> re.Pattern[str]:
    """A pattern over the **registered** rule-id prefixes, not a guessed shape.

    A generic `[A-Z_]+\\.[A-Z_]+` would also match a partner's own value -- and
    the project has already been bitten twice by an all-caps pattern deciding a
    real value was ours (`IDFB`, `MANTRA`). Reading the prefixes out of the two
    registries means a rule added tomorrow is covered, and a value that merely
    looks like a rule id is not.
    """
    return _compiled_rule_id_pattern()


@lru_cache(maxsize=1)
def _compiled_rule_id_pattern() -> re.Pattern[str]:
    # Imported here, not at module scope: building a registry constructs every
    # rule, and this module is imported on paths that never need one.
    from app.diagnosis.registry import default_registry, production_registry

    prefixes = {
        rule_id.split(".", 1)[0]
        for registry in (default_registry(), production_registry())
        for rule_id in registry.rule_ids()
        if "." in rule_id
    }
    # `ENGINE` is not a rule and so is in no registry -- it is what
    # `engine._mismatched` stamps on an environment-scope refusal -- but it is
    # a rule id as far as a reply is concerned.
    prefixes.add("ENGINE")
    alternatives = "|".join(sorted(prefixes))
    return re.compile(rf"\b(?:{alternatives})\.[A-Z][A-Z0-9_]+\b")


def validate(
    body: str,
    *,
    never_disclose: tuple[str, ...] = (),
) -> OutboundVerdict:
    """Whether this exact text may be sent to a partner.

    **There is deliberately no ``profile`` parameter.** The first cut took one,
    to make the sweep stricter in production; that widening is reverted for the
    reasons below, and nothing else here is environment-dependent. A parameter
    kept "for later" is one a future caller has to guess the meaning of.

    ``never_disclose`` is the caller's own list -- ``drafter.never_disclose``
    builds it per context, because the production Authenticator Key is only
    knowable from a resolved partner's profile. It is *added to* the registered
    infrastructure secrets rather than replacing them, so a caller that passes
    nothing still gets the floor.

    **The secret sweep is exactly ``drafter._contained``'s scope, and widening
    it was tried and reverted.** The first cut swept *every* registered secret
    whenever ``profile.allow_secret_sharing`` was false -- which reads as the
    stricter, safer rule and is wrong twice over.

    A run over the real samples blocked ``bbps_path_only``, a production
    ticket, on the fixed **UAT ``initiator_id``** -- quoted back to the partner
    as ``Provided:`` because they had pasted a staging cURL against production.
    (The value is deliberately not written here. It is a real mobile number,
    it is in ``.env``, and hard rule 7 is that no secret appears in a committed
    file -- which applies to prose explaining why it is not one.) That is `AUTH.SANDBOX_CREDENTIAL`, the most
    valuable finding on the ticket, and the widening refused the reply that
    reports it. And the value is not a secret at all -- an ``initiator_id`` is
    the partner's own mobile number out of ``ekocsp.CellNumber``; it is
    registered so that logs mask it, not because a reply may not say it.

    The general shape of the mistake: **a value the partner sent us, quoted
    back, is the diagnosis doing its job.** What may never be *disclosed* is a
    value they do not already have -- our infrastructure, and the production
    Authenticator Key, both of which ``never_disclose`` covers. The policy that
    keeps a production reply from stating a *correct* secret is
    ``allow_secret_sharing`` acting on the templates, one layer up, and it is
    the owner-approved one; a second, stricter copy here was neither approved
    nor correct.
    """
    violations: list[str] = []
    kinds: list[OutboundViolation] = []

    def record(kind: OutboundViolation, message: str) -> None:
        violations.append(message)
        if kind not in kinds:
            kinds.append(kind)

    if not body.strip():
        record(OutboundViolation.EMPTY, "the reply is empty")
        # Returned early and deliberately: every check below is about what the
        # text *contains*, and reporting "no rule id in an empty string" as a
        # pass would read as a validated reply.
        return OutboundVerdict(False, tuple(violations), tuple(kinds))

    forbidden = set(never_disclose) | set(never_disclosable_secrets())
    for message in contains_forbidden_value(body, tuple(sorted(forbidden))):
        record(OutboundViolation.SECRET, message)

    if _rule_id_pattern().search(body):
        # The id itself is not quoted. It would name the rule in the run log,
        # which is fine, but the same string in a ticket reads as though the
        # partner had been told it.
        record(
            OutboundViolation.INTERNAL_RULE_ID,
            "the reply names an internal rule id",
        )

    for kind, patterns, message in (
        (OutboundViolation.INTERNAL_PATH, _INTERNAL_PATHS,
         "the reply contains a path from inside this system"),
        (OutboundViolation.INTERNAL_INFRASTRUCTURE, _INTERNAL_INFRASTRUCTURE,
         "the reply names our own infrastructure"),
        (OutboundViolation.DEBUG_OUTPUT, _DEBUG_OUTPUT,
         "the reply contains debug or repr output"),
        (OutboundViolation.MODEL_ARTEFACT, _MODEL_ARTEFACT,
         "the reply carries model or prompt scaffolding"),
    ):
        if any(pattern.search(body) for pattern in patterns):
            record(kind, message)

    placeholder = _PLACEHOLDER.search(body)
    if placeholder is not None:
        record(
            OutboundViolation.UNRENDERED_PLACEHOLDER,
            f"the reply contains an unrendered placeholder {placeholder.group(0)!r}",
        )

    return OutboundVerdict(not violations, tuple(violations), tuple(kinds))
