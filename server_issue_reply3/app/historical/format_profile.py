"""Learn the *shape* of our replies from sent mail. Nothing else.

No reply body is retained and none is ever shown to a model. Past reply content
can be stale, and as an LLM "example" it is the likeliest route by which a dead
fact re-enters a live reply. Structure carries no such risk.

    The documentation decides what we say. Our sent mail decides only how we say it.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from dataclasses import asdict, dataclass
from itertools import pairwise
from pathlib import Path
from typing import Any

from app.domain.models import Message
from app.evidence.quoting import strip_quoted

_NUMBERED = re.compile(r"^\s*\d+\.\s+\S", re.MULTILINE)
_BULLETED = re.compile(r"^\s*[-*•]\s+\S", re.MULTILINE)
_SIGN_OFF_WORDS = ("regards", "thanks", "best", "sincerely", "cheers")


@dataclass(frozen=True, slots=True)
class FormatProfile:
    greeting: str = ""
    sign_off: str = ""
    issue_style: str = "numbered"          # numbered | bulleted | prose
    includes_corrected_request: bool = True
    typical_issue_lines: int = 3
    sample_size: int = 0

    def to_json_obj(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def default(cls) -> FormatProfile:
        return cls(greeting="Dear Partner,", sign_off="Regards,\nEko Support Team")

    def save(self, path: Path | str) -> None:
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(self.to_json_obj(), indent=2), encoding="utf-8")

    @classmethod
    def load(cls, path: Path | str) -> FormatProfile | None:
        target = Path(path)
        if not target.exists():
            return None
        try:
            return cls(**json.loads(target.read_text(encoding="utf-8")))
        except (OSError, json.JSONDecodeError, TypeError):
            return None  # a bad profile falls back to the template, never fails a run


def derive(messages: list[Message]) -> FormatProfile:
    """Build a profile from our own outbound replies."""
    outbound = [m for m in messages if m.outbound and m.body.strip()]
    if not outbound:
        return FormatProfile.default()

    greetings: Counter[str] = Counter()
    sign_offs: Counter[str] = Counter()
    styles: Counter[str] = Counter()
    corrected = 0
    item_lines: list[int] = []

    for message in outbound:
        body = strip_quoted(message.body)
        lines = [line.rstrip() for line in body.splitlines()]
        greeting = _first_nonempty(lines)
        if greeting and len(greeting) < 60:
            greetings[greeting] += 1

        sign_off = _sign_off(lines)
        if sign_off:
            sign_offs[sign_off] += 1

        if _NUMBERED.search(body):
            styles["numbered"] += 1
            item_lines.append(_mean_item_length(body))
        elif _BULLETED.search(body):
            styles["bulleted"] += 1
        else:
            styles["prose"] += 1

        if "curl " in body.lower():
            corrected += 1

    return FormatProfile(
        greeting=_most_common(greetings, "Dear Partner,"),
        sign_off=_most_common(sign_offs, "Regards,\nEko Support Team"),
        # The most frequent shape, not the most recent: one engineer's unusual
        # reply should not redefine the house style.
        issue_style=_most_common(styles, "numbered"),
        includes_corrected_request=corrected * 2 >= len(outbound),
        typical_issue_lines=round(sum(item_lines) / len(item_lines)) if item_lines else 3,
        sample_size=len(outbound),
    )


def _first_nonempty(lines: list[str]) -> str:
    return next((line.strip() for line in lines if line.strip()), "")


def _sign_off(lines: list[str]) -> str:
    for index in range(len(lines) - 1, -1, -1):
        stripped = lines[index].strip()
        if not stripped:
            continue
        if any(stripped.lower().startswith(word) for word in _SIGN_OFF_WORDS):
            tail = [line.strip() for line in lines[index : index + 2] if line.strip()]
            return "\n".join(tail)
    return ""


def _mean_item_length(body: str) -> int:
    starts = [m.start() for m in _NUMBERED.finditer(body)]
    if len(starts) < 2:
        return 3
    spans = [body[a:b] for a, b in pairwise(starts)]
    return max(1, round(sum(len(s.strip().splitlines()) for s in spans) / len(spans)))


def _most_common(counter: Counter[str], fallback: str) -> str:
    return counter.most_common(1)[0][0] if counter else fallback
