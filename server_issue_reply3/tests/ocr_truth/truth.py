"""The ground-truth harness: a transcription beside what it should have said.

Modelled on `tests/golden/` -- file per case, an intent asserted independently
of the snapshot, and regeneration behind an environment variable that refuses to
run in CI -- but measuring a different thing.

**The target is decision accuracy, not transcription accuracy.** 100%
transcription is unreachable and is not the goal: the errors are lookalike
glyphs (``I``/``l``, ``O``/``0``, ``S``/``5``) and the information is not in the
pixels -- two screenshots of the *same* request gave signing secrets differing
in five characters, so at most one can be right and nothing in the image says
which. What is reachable is that a misread never changes what we tell a
partner: repair what comes from a closed set, abstain on what cannot be
verified, never accuse anyone on the strength of a bad read.

So each case carries two texts -- ``truth``, hand-typed from the screenshot, and
``read``, what OCR actually returned -- and the assertion is that **diagnosing
the read produces the same findings as diagnosing the truth**, allowing only one
kind of difference: a credential may soften from a verdict to an abstention.
Character error rate is reported alongside, because it is worth watching, but it
is deliberately not what passes or fails.

Adding a case, from a real screenshot:

    python scripts/ocr_truth.py shot.png --name a_mangled_prefix
    # then hand-type the `truth` field in the case file it wrote

`scripts/ocr_truth.py` is the only part that needs an image or a network, and no
test invokes it. The committed cases hold text only -- no image, no partner
address, no real credential -- so the suite stays offline and the repository
stays free of partner data.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from app.diagnosis.context import build_context
from app.diagnosis.engine import diagnose
from app.diagnosis.registry import production_registry
from app.domain.enums import Confidence, EvidenceSource
from app.domain.models import Attachment, Message
from app.evidence.normalizer import normalize_messages
from app.evidence.repair import known_api_names

CASE_DIR = Path(__file__).parent / "cases"

#: The vocabulary the orchestrator supplies. Written out rather than imported
#: from the settings so a case's expectations cannot move with a `.env` edit.
PREFIXES = known_api_names("/ekoapi/v3", "/ekoicici/v3")


@dataclass(frozen=True, slots=True)
class TruthCase:
    name: str
    #: What the screenshot actually says, hand-typed by a person.
    truth: str
    #: What the OCR provider returned for it.
    read: str
    #: Credentials the read is expected to soften to an abstention. Declared
    #: rather than inferred: this is the case's *intent*, and inferring it from
    #: the run would make the harness agree with whatever the code does.
    expect_abstentions: tuple[str, ...] = ()
    #: Rule ids this misread is **known** to change the decision on, and which
    #: nothing here can currently fix. A declared limit, not an exemption: it
    #: is asserted to still fire, so the day one is fixed this case fails and
    #: says so rather than quietly passing. That is the only way a harness
    #: records "we measured this and cannot do better yet" without the record
    #: rotting into an ignore-list.
    known_limits: tuple[str, ...] = ()
    notes: str = ""

    @classmethod
    def load(cls, path: Path) -> TruthCase:
        payload: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
        return cls(
            name=payload.get("name", path.stem),
            truth=payload["truth"],
            read=payload["read"],
            expect_abstentions=tuple(payload.get("expect_abstentions", ())),
            known_limits=tuple(payload.get("known_limits", ())),
            notes=payload.get("notes", ""),
        )


def cases() -> list[TruthCase]:
    return [TruthCase.load(path) for path in sorted(CASE_DIR.glob("*.json"))]


def character_error_rate(truth: str, read: str) -> float:
    """Edit distance between the two, over the length of the truth.

    Unbounded, unlike `app.evidence.repair.distance`, which exits early at 3
    because it only ever answers "is this within a small threshold?". A rate is
    a different question and needs the whole answer.
    """
    if not truth:
        return 0.0 if not read else 1.0
    previous = list(range(len(read) + 1))
    for i, tch in enumerate(truth, start=1):
        current = [i]
        for j, rch in enumerate(read, start=1):
            current.append(
                min(
                    previous[j] + 1,
                    current[j - 1] + 1,
                    previous[j - 1] + (tch != rch),
                )
            )
        previous = current
    return previous[-1] / len(truth)


def findings(text: str, registry, profile, partner, now) -> dict[str, str]:
    """``rule_id -> confidence`` for one transcription, through the real path.

    The screenshot is wrapped as an `ATTACHMENT_OCR` attachment on a synthetic
    one-message thread and normalised with the vocabulary the orchestrator
    supplies, so provenance is real: `Evidence.ocr_only` is true exactly where
    it would be on a live ticket, which is the whole reason a hand-built
    `NormalizedRequest` cannot be used here.
    """
    messages = [
        Message(
            message_id="m1",
            body="",
            attachments=(
                Attachment(
                    attachment_id="a1",
                    filename="postman.png",
                    text=text,
                    source=EvidenceSource.ATTACHMENT_OCR,
                ),
            ),
        )
    ]
    request, response = normalize_messages(messages, registry.endpoints(), PREFIXES)
    context = build_context(
        request=request,
        profile=profile,
        registry=registry,
        response=response,
        partner=partner,
        now=now,
    )
    result = diagnose(context, production_registry())
    return {issue.rule_id: str(issue.confidence) for issue in result.issues}


#: Confidence, ordered, so "less confident than" is a comparison rather than a
#: chain of `if`s.
_STRENGTH = {
    str(Confidence.UNCONFIRMED): 0,
    str(Confidence.LIKELY): 1,
    str(Confidence.CONFIRMED): 2,
}


def rule_for(canonical: str) -> str:
    return f"AUTH.{canonical.upper()}"


@dataclass(frozen=True, slots=True)
class DecisionDiff:
    """How the read's decisions differ from the truth's, sorted into kinds.

    ``abstentions`` is the permitted difference and every other field is a
    failure. They are separated rather than counted because they fail for
    different reasons: an ``extra`` rule is a partner told about a fault that
    is not there, a ``missing`` one is a fault we stopped reporting, and a
    ``hardened`` one is a verdict stated *more* firmly on worse evidence --
    which is the exact shape G3 was.
    """

    extra: tuple[str, ...] = ()
    missing: tuple[str, ...] = ()
    hardened: tuple[str, ...] = ()
    abstentions: tuple[str, ...] = ()

    @property
    def clean(self) -> bool:
        return not (self.extra or self.missing or self.hardened)


def decision_diff(
    truth_findings: dict[str, str],
    read_findings: dict[str, str],
    expect_abstentions: tuple[str, ...] = (),
    known_limits: tuple[str, ...] = (),
) -> DecisionDiff:
    """Compare two runs' findings, allowing only declared abstentions.

    An abstention takes two shapes and both have to be permitted. Where the
    truth reports nothing -- the credential was correct -- the read *gains* an
    UNCONFIRMED finding saying it could not be checked. Where the truth reports
    a fault, the read reports the same rule **less** confidently. Anything else
    is a decision the misread changed.
    """
    allowed = {rule_for(name) for name in expect_abstentions}
    limits = set(known_limits)
    extra, abstained = [], []
    for rule_id, confidence in read_findings.items():
        if rule_id in truth_findings or rule_id in limits:
            continue
        if rule_id in allowed and _STRENGTH.get(confidence, 0) == 0:
            abstained.append(rule_id)
        else:
            extra.append(rule_id)

    missing, hardened = [], []
    for rule_id, confidence in truth_findings.items():
        if rule_id in limits:
            continue
        if rule_id not in read_findings:
            missing.append(rule_id)
            continue
        read_strength = _STRENGTH.get(read_findings[rule_id], 0)
        truth_strength = _STRENGTH.get(confidence, 0)
        if read_strength > truth_strength:
            hardened.append(rule_id)
        elif read_strength < truth_strength:
            if rule_id in allowed:
                abstained.append(rule_id)
            else:
                # A softened non-credential finding is still a changed
                # decision. Reported as `extra` would be wrong -- it is the
                # loss of a verdict, so it belongs with `missing`.
                missing.append(rule_id)

    return DecisionDiff(
        extra=tuple(sorted(extra)),
        missing=tuple(sorted(missing)),
        hardened=tuple(sorted(hardened)),
        abstentions=tuple(sorted(abstained)),
    )
