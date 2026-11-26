"""Answer a partner the way Claude does in chat: read the mail, ask the eps MCP.

Added 2026-10-06 on the owner's instruction. The rule engine answers only what
it can *prove*; everything else -- a question, a request with no URL, a case
where nothing was provably wrong -- used to end in silence or a stock ask. This
module covers that gap and nothing else:

1. `compose_input` turns the thread into the composer's input: the partner's
   own words with quoted history removed and every secret masked
   (`escalation.scrub`, the same scrubber the staff notices use), plus what the
   rule engine found, as hints.
2. `ComposeRunner` (`app/llm/compose_runner.py`) runs Claude with the pinned
   eps MCP and returns structured facts.
3. `grounding.check` proves every point is a word-for-word quote of a unit of
   the same pinned documentation (`doc_units`).
4. `render` builds the email from our own template around those verified
   quotes, with a cURL built from the endpoint's **contract**
   (`build_reference_curl`) -- never from the model.

**Since 2026-10-11 the composer answers only from the eps MCP** (owner
decision). The model writes no sentence a partner reads, the eight hand-written
"house facts" are gone from this path (the rule engine keeps the ones it needs
as reviewed business rules), and `compose` refuses to run when the MCP and the
pinned bundle are different versions -- a quote checked against one would not
prove what the other said.

Nothing here sends. The orchestrator hands the rendered draft to the send gate
(`sendgate.should_send_composed`) and then to the one send site that already
exists, so this path adds no new way out of the process.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from app.apidocs.models import EndpointSpec
from app.config.environments import EnvironmentProfile
from app.curlgen.builder import CurlPair
from app.curlgen.reference import build_reference_curl
from app.diagnosis.models import DiagnosisResult
from app.domain.models import Thread
from app.drafting.doc_units import Unit, build_units
from app.drafting.drafter import Draft
from app.drafting.grounding import Grounding, Knowledge, check
from app.drafting.information import ask_text
from app.drafting.request_notes import address_note, path_note, relevant
from app.evidence.quoting import strip_quoted
from app.llm.compose_runner import ComposeResult, ComposeRunner
from app.llm.prompts.compose import SCHEMA, ComposeInput, build
from app.pipeline.escalation import scrub

logger = logging.getLogger(__name__)

#: How much of the thread the composer reads. A 28-message thread fused into
#: one bogus request once (`reply3-long-thread-topic-bleed`); the latest message
#: is what is answered, the earlier ones are context.
MAX_EARLIER = 3
MAX_CHARS = 6000


@dataclass(frozen=True, slots=True)
class Library:
    """Everything the composer and its checks read, loaded once per run."""

    knowledge: Knowledge
    specs: dict[str, EndpointSpec]
    #: Reviewed accepted values (`endpoint_field_values.json`), for the cURL.
    field_values: Any = None
    #: `topics.auth.docsUrl` from the same pinned bundle, linked in every reply.
    auth_docs_url: str = ""
    #: `meta.bundleVersion` of the pinned bundle, compared with the MCP's.
    bundle_version: str = ""

    @classmethod
    def load(
        cls,
        bundle_path: Path | str,
        specs: tuple[EndpointSpec, ...],
        *,
        field_values: Any = None,
    ) -> Library:
        bundle = json.loads(Path(bundle_path).read_text(encoding="utf-8"))["bundle"]
        return cls(
            knowledge=Knowledge(
                units=build_units(bundle),
                endpoints={
                    str(api["slug"]): str(api.get("productId") or "")
                    for api in bundle.get("apis", ())
                },
            ),
            specs={spec.slug: spec for spec in specs},
            field_values=field_values,
            auth_docs_url=str(bundle.get("topics", {}).get("auth", {}).get("docsUrl") or ""),
            bundle_version=str(bundle.get("meta", {}).get("bundleVersion") or ""),
        )


class ComposeBudget:
    """Composer runs left this run. Each costs subscription quota and minutes."""

    __slots__ = ("limit", "spent")

    def __init__(self, limit: int = 8) -> None:
        self.limit = limit
        self.spent = 0

    def reset(self) -> None:
        self.spent = 0

    @property
    def exhausted(self) -> bool:
        return self.spent >= self.limit

    def take(self) -> None:
        self.spent += 1


# -- the input -----------------------------------------------------------
def partner_messages(thread: Thread) -> list[str]:
    """Each partner message, quoted history removed, secrets masked, oldest first."""
    return [
        scrub(strip_quoted(message.body or ""))[:MAX_CHARS]
        for message in thread.messages
        if not message.outbound and not message.is_draft
    ]


def compose_input(
    thread: Thread,
    library: Library,
    *,
    why_no_reply: str = "",
    result: DiagnosisResult | None = None,
) -> ComposeInput:
    messages = partner_messages(thread)
    latest = messages[-1] if messages else ""
    earlier = tuple(messages[:-1][-MAX_EARLIER:])
    attachments = "\n".join(
        scrub(attachment.text or "")[:MAX_CHARS]
        for message in thread.messages
        if not message.outbound
        for attachment in message.attachments
        if attachment.text
    )[:MAX_CHARS]
    findings = ()
    if result is not None:
        findings = tuple(
            scrub(
                f"{issue.rule_id} on {issue.field_name or 'the request'}: "
                f"{issue.explanation}"[:300]
            )
            for issue in result.partner_facing().issues[:12]
        )
    return ComposeInput(
        subject=scrub(thread.subject or ""),
        latest=latest,
        earlier=earlier,
        attachments=attachments,
        why_no_reply=why_no_reply,
        findings=findings,
    )


def prompt_for(data: ComposeInput) -> str:
    return build(data)


def prompt_hash(prompt: str) -> str:
    return hashlib.sha256(prompt.encode("utf-8")).hexdigest()[:16]


@dataclass(frozen=True, slots=True)
class Composition:
    """What one composer run produced, and what the checks made of it."""

    result: ComposeResult
    grounding: Grounding | None = None
    draft: Draft | None = None
    prompt_sha: str = ""

    @property
    def verdict(self) -> str:
        return str(self.result.output.get("verdict") or "")

    @property
    def sendable(self) -> bool:
        return (
            self.result.ok
            and self.grounding is not None
            and self.grounding.ok
            and self.draft is not None
        )

    @property
    def why_not(self) -> str:
        if not self.result.ok:
            return f"composer failed: {self.result.failed_reason}"
        if self.grounding is not None and not self.grounding.ok:
            return "composed answer failed its checks: " + "; ".join(self.grounding.problems[:4])
        if self.draft is None:
            return "composed answer could not be rendered"
        return ""


def compose(
    runner: ComposeRunner,
    library: Library,
    thread: Thread,
    *,
    staging: EnvironmentProfile,
    production: EnvironmentProfile,
    why_no_reply: str = "",
    result: DiagnosisResult | None = None,
    request_url: str = "",
) -> Composition:
    # The quote check reads the pinned bundle; it proves what the MCP said only
    # when the MCP serves that same version. Refuse rather than check against
    # the wrong text.
    served = runner.mcp_version()
    if library.bundle_version and served != library.bundle_version:
        return Composition(
            ComposeResult(
                failed_reason=(
                    f"eps MCP {served or 'unknown'} is not the pinned docs "
                    f"{library.bundle_version}"
                )
            )
        )
    data = compose_input(thread, library, why_no_reply=why_no_reply, result=result)
    prompt = prompt_for(data)
    ran = runner.run(prompt, SCHEMA)
    sha = prompt_hash(prompt)
    if not ran.ok:
        return Composition(ran, prompt_sha=sha)
    partner_text = "\n".join((data.subject, data.latest, *data.earlier, data.attachments))
    grounding = check(ran.output, library.knowledge, partner_text)
    if not grounding.ok:
        return Composition(ran, grounding, prompt_sha=sha)
    draft = render(
        ran.output,
        grounding,
        library,
        subject=thread.subject or "",
        staging=staging,
        production=production,
        partner_text=partner_text,
        request_url=request_url,
    )
    return Composition(ran, grounding, draft, sha)


# -- the email -------------------------------------------------------------
def render(
    output: dict[str, Any],
    grounding: Grounding,
    library: Library,
    *,
    subject: str,
    staging: EnvironmentProfile,
    production: EnvironmentProfile,
    partner_text: str | None = None,
    request_url: str = "",
) -> Draft | None:
    """The email, or ``None`` when nothing relevant is left to say.

    ``partner_text`` (the mail as the composer read it) turns on the checks in
    `request_notes`: our own notes on the partner's address and path, and the
    relevance filter on general doc quotes. ``None`` renders every point, as
    before 2026-10-12.
    """
    spec = library.specs.get(grounding.endpoint_slug)
    if spec is None:
        return None
    notes: list[str] = []
    mislabelled = False
    if partner_text is not None:
        address = address_note(request_url, partner_text, staging=staging, production=production)
        path = path_note(
            request_url, spec, library.specs.values(), staging=staging, production=production
        )
        mislabelled = bool(address)
        notes = [note for note in (address, path) if note]
    # A mislabelled address leaves it open which environment they mean, so
    # both commands go, whatever environment the mail claimed.
    if grounding.environment == "production" and not mislabelled:
        commands = [("production", _curl(spec, production, library))]
    elif grounding.environment == "staging" and not mislabelled:
        commands = [("UAT (staging)", _curl(spec, staging, library))]
    else:
        commands = [
            ("UAT (staging)", _curl(spec, staging, library)),
            ("production", _curl(spec, production, library)),
        ]

    lines = ["Dear Partner,", "", "Thank you for writing to us.", ""]
    # Every line below is one of our templates around a quote `grounding.check`
    # has already proven is in the docs, word for word. No model sentence.
    points = [
        point_line(library.knowledge.units[str(p.get("ref"))], str(p.get("quote") or ""), spec)
        for p in output.get("points") or ()
        if isinstance(p, dict)
        and str(p.get("ref")) in library.knowledge.units
        and (
            partner_text is None
            or relevant(
                library.knowledge.units[str(p.get("ref"))], str(p.get("quote") or ""), partner_text
            )
        )
    ]
    asks = [ask_text(str(a)) for a in output.get("asks") or ()]
    asks = [ask for ask in asks if ask]
    # Every point dropped as beside the point, and nothing else to say: hold
    # rather than send a greeting and a cURL.
    if partner_text is not None and not (notes or points or asks):
        return None
    for note in notes:
        lines += [note, ""]
    if points:
        if len(points) == 1:
            lines += [points[0], ""]
        else:
            lines += [f"{n}. {text}" for n, text in enumerate(points, 1)]
            lines.append("")
    if asks:
        lines.append("To help us check further, please share:")
        lines += [f"- {ask}" for ask in asks]
        lines.append("")
    name = spec.name or spec.slug
    for label, command in commands:
        lines += [f"Sample request for {name} on {label}:", "", command, ""]
    lines += [
        (
            "Please replace the values in angle brackets with your own. Your developer_key, "
            "secret-key and secret-key-timestamp go in the request headers; there is no "
            "need to email their values."
        ),
        "",
    ]
    # Owner request 2026-10-07: every reply links the exact page for the
    # partner's issue. The endpoint's own page, and the authentication page the
    # sentence above is about -- both from the pinned bundle, never the model.
    if spec.docs_url:
        lines += [f"The full specification for {name} is documented here: {spec.docs_url}", ""]
    if library.auth_docs_url:
        lines += [
            f"How to generate and send these headers is explained here: {library.auth_docs_url}",
            "",
        ]
    lines += [
        "Regards,",
        "Eko Support Team",
    ]
    body = "\n".join(lines)
    reply_subject = subject if subject.lower().startswith("re:") else f"Re: {subject}"
    return Draft(
        subject=reply_subject,
        body=body,
        curls=CurlPair(original="", corrected=commands[0][1]),
        source="composed",
        notes=(f"endpoint {spec.slug}", f"environment {grounding.environment}"),
    )


def point_line(unit: Unit, quote: str, spec: EndpointSpec) -> str:
    """Our fixed lead-in for a kind of doc unit, then the verified quote.

    The quote sits in double quotes so a partner can tell our words from the
    documentation's.
    """
    said = f'"{clean_quote(quote)}"'
    name = spec.name or spec.slug
    if unit.kind == "param":
        return f"For the field {unit.label}, our documentation says: {said}"
    if unit.kind == "error":
        if unit.label:
            return f"When {name} returns status {unit.label}, our documentation says: {said}"
        return f"For this error on {name}, our documentation says: {said}"
    if unit.kind == "response":
        return f"Response type {unit.label} on {name} means: {said}"
    if unit.kind == "faq":
        return f"From our FAQ, \"{clean_quote(unit.label)}\": {said}"
    if unit.kind == "recipe":
        return f"In the {unit.label} flow, our documentation says: {said}"
    if unit.kind == "topic":
        return f"Our documentation says: {said}"
    return f"Our documentation for {name} says: {said}"


def clean_quote(text: str) -> str:
    """The quote as a person reads it: markdown emphasis and code ticks removed."""
    return " ".join(re.sub(r"\*\*|`", "", text).split())


def _curl(
    spec: EndpointSpec,
    profile: EnvironmentProfile,
    library: Library,
) -> str:
    command = build_reference_curl(spec, profile, field_values=library.field_values)
    # Business rule `staging_base_port` (config/business_rules.json): the
    # certificate on :25004 expired on 2026-08-11 and :443 serves the same API,
    # so a UAT command names no port. Deterministic, and not a model's words.
    return command.replace("staging.eko.in:25004", "staging.eko.in")
