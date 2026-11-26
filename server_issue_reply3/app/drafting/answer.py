"""A reply that **answers a documented question**, assembled, never generated.

The sibling of `information.py`, and deliberately built to the same shape: one
catalogue of partner-facing sentences, one fixed render order, no model
anywhere on the path. Where that module's safety argument is *it states no
findings*, this one's is narrower and has to be:

    Every sentence is a projection of a hash-pinned document, and the
    documentation is named beside each one. Nothing is generated, so there is
    nothing to hallucinate.

That argument only holds while no LLM touches this module.
`tests/unit/test_import_boundary.py` holds it to that.

**Why this is not a `Draft`.** `Draft` requires a `CurlPair`, and its body is
assembled by iterating `result.issues`; with no findings `templates.render`
emits "we could not identify the problem", which is the precise opposite of an
answer. The fact guard compares a reply against an ordered list of numbered
corrections and rejects prose. None of that is wrong -- it is right for a
diagnosis -- so a documentation answer is a different object taking a different
route, exactly as an information request already is.

**What is always said.** A partial answer names what it could not settle.
Most real tickets are mixed: one live thread asks about twenty things, of which
roughly fifteen are documented and five need a person. Answering the fifteen and
staying silent on the five would read as though the silence were an answer.
"""

from __future__ import annotations

from dataclasses import dataclass

from app.drafting.templates import GREETING, SIGN_OFF
from app.pipeline.question import Fact, QuestionKind, Refusal, Resolution, Unanswered

#: Every partner-facing sentence in this module lives here and nowhere else,
#: the same rule `information._CATALOGUE` follows. A sentence assembled at a
#: call site is a sentence no reviewer can find.
_OPENING = "Thank you for writing in. Taking your questions in order:"

_HEADINGS: dict[QuestionKind, str] = {
    QuestionKind.ENDPOINT_CONTRACT: "The endpoint",
    QuestionKind.AUTH_HEADERS: "Request headers",
    QuestionKind.ENVIRONMENT_BASE_URL: "Base URL",
    QuestionKind.RESPONSE_CODE: "The response code you reported",
    QuestionKind.FIELD_ACCEPTED_VALUE: "Accepted values",
}

#: The order answers appear in, whatever order the questions were asked in.
#: Fixed so two runs over one thread produce the same mail.
_ORDER: tuple[QuestionKind, ...] = (
    QuestionKind.ENVIRONMENT_BASE_URL,
    QuestionKind.ENDPOINT_CONTRACT,
    QuestionKind.AUTH_HEADERS,
    QuestionKind.FIELD_ACCEPTED_VALUE,
    QuestionKind.RESPONSE_CODE,
)

#: What each refusal tells the partner. Never the internal reason.
#:
#: `UNDOCUMENTED_CODE` is the sharpest of the four. The honest sentence is "our
#: published documentation does not define it", because that is exactly what is
#: true -- and it commits us to finding out rather than guessing at a number our
#: own platform returned.
_REFUSAL_TEXT: dict[Refusal, str] = {
    Refusal.UNDOCUMENTED_CODE: (
        "the response code you reported is not defined in our published "
        "documentation, so we are confirming its meaning internally rather "
        "than guessing at it"
    ),
    Refusal.EXAMPLE_IS_NOT_AN_ENUM: (
        "the documentation gives an example for this field rather than the full "
        "list of values it accepts, so we are confirming the accepted values "
        "internally"
    ),
    Refusal.NOT_A_DOCUMENTATION_FACT: (
        "this is about your specific account rather than about the API, so a "
        "member of our team is checking it"
    ),
    Refusal.ENDPOINT_AMBIGUOUS: (
        "the thread names more than one API call and we did not want to answer "
        "about the wrong one"
    ),
}

_CURL_LEAD = (
    "A complete request for this endpoint, with every documented required "
    "field. Replace the values in angle brackets with your own:"
)

#: When the thread never established production, the command is built on the
#: staging profile -- so it says so. Unlabelled, a production partner ran a
#: staging-host command with production keys and got a 403 from our own example.
_CURL_LEAD_UAT = (
    "A complete request for this endpoint on our staging (UAT) environment, with "
    "every documented required field. On production the host, port and path "
    "prefix differ. Replace the values in angle brackets with your own:"
)

_UNANSWERED_LEAD = "We have not answered the following from the documentation:"

#: The label before a documentation link. Declared rather than inlined for the
#: same reason every other sentence here is: `test_the_catalogue_is_the_whole_
#: partner_facing_surface` reads the AST and refuses prose built inside an
#: f-string, because a sentence assembled at a call site is one no reviewer can
#: find by reading the catalogue.
_REFERENCE_LABEL = "Reference"

_CLOSE_COMPLETE = "If anything above does not match what you are seeing, tell us and we will look again."
_CLOSE_PARTIAL = "We will come back to you on the points above that need checking."

#: Said whenever a reply carries a command, for the reason `information.py`
#: states it on every ask: a message showing a `<your developer_key>` slot
#: reads as an invitation to send us the real one.
_SECRECY_NOTE = (
    "Please do not send your developer_key, secret-key, access key or any "
    "generated signature by email. If any of those are needed, tell us and we "
    "will arrange a secure channel for them."
)


@dataclass(frozen=True, slots=True)
class DocumentationAnswer:
    """One reply answering documented questions. Empty is a valid outcome."""

    facts: tuple[Fact, ...] = ()
    unanswered: tuple[Unanswered, ...] = ()
    subject: str = ""
    body: str = ""
    curl: str = ""
    declined: str = ""

    @property
    def applies(self) -> bool:
        """True only when there is something documented to say.

        An answer with no facts is not a short answer, it is not an answer --
        and a mail whose only content is "a person will look at this" is the
        information request's job, not this one's.
        """
        return bool(self.facts) and bool(self.body)

    @property
    def partial(self) -> bool:
        return bool(self.facts) and bool(self.unanswered)


def _fact_lines(facts: tuple[Fact, ...]) -> list[str]:
    lines: list[str] = []
    seen_urls: set[str] = set()
    for kind in _ORDER:
        of_kind = [f for f in facts if f.kind is kind]
        if not of_kind:
            continue
        lines.extend(["", f"{_HEADINGS[kind]}:"])
        for fact in of_kind:
            lines.append(
                f"  {fact.subject}: {fact.statement}"
                if fact.subject
                else f"  {fact.statement}"
            )
        for fact in of_kind:
            # One link per page, under the group it belongs to. A reply
            # repeating one URL under six facts reads as filler.
            if fact.docs_url and fact.docs_url not in seen_urls:
                seen_urls.add(fact.docs_url)
                lines.append(f"  {_REFERENCE_LABEL}: {fact.docs_url}")
    return lines


def _unanswered_lines(unanswered: tuple[Unanswered, ...]) -> list[str]:
    if not unanswered:
        return []
    # Deduplicated on the **sentence**, not on the item. The resolver already
    # caps how many excerpts it carries per reason, but three different
    # excerpts of "is this enabled for our account?" still render as three
    # identical sentences -- which is how a reply stops being read. The
    # partner needs to know a thing is outstanding, once.
    said: list[str] = []
    for item in unanswered:
        sentence = _REFUSAL_TEXT[item.refusal]
        if sentence not in said:
            said.append(sentence)
    lines = ["", _UNANSWERED_LEAD, ""]
    lines.extend(f"{number}. {sentence}." for number, sentence in enumerate(said, 1))
    return lines


def build_answer(
    resolution: Resolution, *, subject: str = "", curl: str = "", uat_example: bool = False
) -> DocumentationAnswer:
    """Compose the reply, or decline with a reason.

    Pure and deterministic: the same resolution produces the same bytes, which
    is what makes a dry run a meaningful review of what would be sent.
    """
    if not resolution.answerable:
        return DocumentationAnswer(
            unanswered=resolution.unanswered,
            declined=(
                "nothing in this thread resolved to a documented fact"
                if not resolution.facts
                else "only generic facts resolved, with no endpoint to anchor them"
            ),
        )

    parts: list[str] = [GREETING, "", _OPENING]
    parts.extend(_fact_lines(resolution.facts))

    if curl:
        parts.extend(["", _CURL_LEAD_UAT if uat_example else _CURL_LEAD, "", curl])

    parts.extend(_unanswered_lines(resolution.unanswered))

    parts.extend(
        ["", _CLOSE_PARTIAL if resolution.unanswered else _CLOSE_COMPLETE]
    )
    if curl:
        parts.extend(["", _SECRECY_NOTE])
    parts.extend(["", SIGN_OFF])

    body = "\n".join(parts).strip() + "\n"
    return DocumentationAnswer(
        facts=resolution.facts,
        unanswered=resolution.unanswered,
        subject=subject,
        body=body,
        curl=curl,
    )
