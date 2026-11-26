"""The fact guard.

A prompt instruction is not a control. The LLM is told not to change technical
values; this checks that it did not, and discards its output if it did.

That inversion is the whole point. Without a guard, "the LLM never changes a
fact" is a hope. With it, a changed fact cannot reach the reviewer -- the worst
case degrades to the deterministic draft, which was already correct.

**Five gaps were closed in one pass, and each was a way for a rewrite to pass
the guard while being wrong.** They are recorded here because every one of them
reads as a detail and none of them is:

1. an empty rewrite ``return``ed before the other checks ran, so a draft that
   was both empty *and* carried a never-disclosable value reported only that it
   was empty. The rejection was right; the violation list a reviewer reads was
   short by one, and that list is the only record of what happened;
2. the numbered items were compared by **count**, so a rewrite that reordered
   them passed. The order is the diagnosis's own priority order -- confidence,
   then category -- and swapping "your port is wrong" ahead of "your Aadhaar is
   not encrypted" changes what the partner does first;
3. the URL check ran one direction only. An introduced URL was caught; a
   **deleted** one was clean, so a rewrite could quietly drop the documentation
   link or -- worse -- the corrected endpoint;
4. ``explanation`` and ``solution`` were not compared at all. Only
   ``expected_value`` and ``provided_value`` were, so every fact stated in the
   prose -- "operator 190", "twelve digits", "status: 97" -- could be reworded
   into a different number;
5. ``FORBIDDEN`` was a lowercase substring list, so ``base64 (`` and ``SHA-256``
   passed while ``base64(`` and ``sha256`` were caught. The terms are patterns
   now, tolerant of the separators a model puts inside a formula -- and
   deliberately **not** tolerant enough to match ``Base64-encoded``, which is
   how the documentation describes a field and has to stay sayable.

**Two more on 2026-09-22, both reproduced against the real drafter.** Every
check above asked only whether a baseline value *still appears somewhere*:

6. nothing looked at what the model **added** -- "set your port to 25010 and
   whitelist IP 10.0.0.9" passed, because the URL check is the only one that ran
   in both directions. `_no_new_facts` is its mirror for numbers and
   identifiers;
7. nothing bound a value to its **role**. Swapping `Provided: GET` and `Please
   use: POST` left both strings present and passed, telling the partner to
   switch to the method they were told was wrong. `_markers_match` holds each
   item's `Provided:` / `Please use:` lines to that item, verbatim.

**One more on 2026-09-24:** the corrected cURL itself was never compared.
Every value check reads the *findings*, and the command is not a finding -- so
a rewrite that turned `--request POST` back into GET, dropped the Content-Type
line or renamed `name` to `full_name` passed clean, handing the partner a
"corrected" command that fails. `_commands_match` holds every command in the
baseline to the rewrite byte-for-byte, and rejects any command the baseline
does not carry -- the same treatment `prerequisite_command` already had.

**Still open: a negation.** "On reflection none of the above is a problem"
states no value and moves none, so no value check can see it. The fix is
structural -- the model rewrites only the connective prose and the numbered
block is spliced back byte-for-byte -- and it is an owner decision, because it
changes what a rewrite may do. Until it lands, `LLM_PROVIDER=none` is the only
configuration in which "a changed fact cannot reach the partner" fully holds.
`test_llm_and_guard.py` pins the gap as a strict xfail.
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field

from app.diagnosis.models import DiagnosisResult
from app.drafting.templates import (
    NOT_EXECUTED_NOTE,
    PROBE_RECEIVED,
    PROBE_SENT,
    PROBE_SENT_BELOW,
)

#: Never allowed in a partner-facing reply, whoever wrote it.
#:
#: The signing formula is on this list by owner instruction: partners cannot act
#: on a base64/HMAC derivation, so replies state literal values instead.
#:
#: Patterns rather than substrings, because a model writing a formula chooses
#: its own separators -- `SHA-256`, `HMAC_SHA256`, `base64 (`. Each pattern
#: tolerates `-`, `_` and spaces **between** its parts and nothing else, which
#: is what keeps `Base64-encoded` -- the published description of the AePS
#: `aadhar` field, and a sentence a reply has to be able to write -- out of
#: scope. `base64` alone is not forbidden; `base64(`, the function call in a
#: formula, is.
FORBIDDEN: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("hmac", re.compile(r"hmac", re.IGNORECASE)),
    ("sha256", re.compile(r"sha[-_ ]*256", re.IGNORECASE)),
    ("base64(", re.compile(r"base[-_ ]*64\s*\(", re.IGNORECASE)),
)

#: I5. Sentences about **this deployment's** configuration. The drafter strips
#: the finding from what a model sees (`DiagnosisResult.partner_facing`); this
#: keeps a model from rebuilding the sentence out of anything similar left over.
#: Its own list rather than a `FORBIDDEN` entry: that list is the signing
#: formula, and its test plugs each label into a sentence.
OPERATOR_PHRASES: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"no\s+expected\s+[\w -]{1,40}?\s+is\s+configured"
        r"|not\s+configured\s+(?:for|on|in)\s+(?:staging|production|uat)",
        re.IGNORECASE,
    ),
)

_URL = re.compile(r"https?://[^\s'\"<>)\]]+")

#: A numbered correction, and the heading that follows it. The heading is a
#: field name or a label this codebase chose -- a literal either way, and not
#: the model's to restyle.
_NUMBERED_ITEM = re.compile(r"^\s*(\d+)\.\s+(\S.*?)\s*$", re.MULTILINE)

#: A fact inside prose: a run of two or more digits, or a token carrying both
#: letters and digits (`SBIN0007515`, `ABCDE1234F`, `v3`). One digit alone is
#: excluded -- "a" and "1" appear in any sentence and would make every rewrite
#: a violation.
_PROSE_FACT = re.compile(r"\b(?=[\w.-]*\d)[\w.-]*\d[\w.-]*\b")

#: Words that happen to satisfy `_PROSE_FACT` and carry no fact. `base64` is
#: here because it is a media description, not a value.
_NOT_A_FACT = frozenset({"base64", "base64-encoded", "sha256", "utf-8", "rfc2822", "pkcs#1"})

#: The two lines of a numbered correction that carry its values. Their *labels*
#: say which value is which, so they are the binding a swap breaks.
_MARKER_LINE = re.compile(r"^\s*(Provided|Please use):[ \t]*(.*?)\s*$", re.MULTILINE)


@dataclass(frozen=True, slots=True)
class GuardVerdict:
    ok: bool
    violations: tuple[str, ...] = field(default_factory=tuple)

    @property
    def summary(self) -> str:
        return "; ".join(self.violations) if self.violations else "clean"


def contains_forbidden_value(text: str, forbidden: tuple[str, ...]) -> tuple[str, ...]:
    """Which never-disclosable values appear in ``text``.

    Separate from :func:`check` because it applies to **every** draft, not only
    a rewritten one. The deterministic template is the fallback when the guard
    rejects an LLM rewrite, so a containment rule that only inspected the
    rewrite would leave the fallback unchecked -- and the fallback is what
    actually gets sent.

    The values themselves are never named in the violation text. A guard message
    reporting "the draft contains 30deeff9-..." would print the secret into a
    log line, which is the disclosure it exists to prevent.
    """
    found: list[str] = []
    for index, value in enumerate(forbidden):
        if value and value in text:
            found.append(f"the draft contains a value that must never be disclosed (#{index})")
    return tuple(found)


def check(
    candidate: str,
    baseline: str,
    result: DiagnosisResult,
    forbidden_values: tuple[str, ...] = (),
) -> GuardVerdict:
    """Compare a rewritten draft against the diagnosis and the baseline draft."""
    violations: list[str] = list(contains_forbidden_value(candidate, forbidden_values))

    for term, pattern in FORBIDDEN:
        if pattern.search(candidate):
            violations.append(f"contains forbidden term {term!r}")
    for pattern in OPERATOR_PHRASES:
        if pattern.search(candidate):
            violations.append("states our own configuration to the partner")

    if not candidate.strip():
        # Rejected, and the checks above still reported. Returning here first
        # discarded a containment violation a reviewer needs to see: "empty" is
        # why it was rejected, not the whole of what was wrong with it.
        violations.append("rewritten draft is empty")
        return GuardVerdict(False, tuple(violations))

    # A prerequisite command is a thing the partner will copy and run. A model
    # that "tidies" a URL or a header out of it produces a command that fails,
    # which is worse than not offering one.
    for issue in result.issues:
        command = issue.prerequisite_command
        if command and command in baseline and command not in candidate:
            violations.append(f"{issue.rule_id} prerequisite command was altered or dropped")

    # Every technical value the diagnosis asserts must survive verbatim.
    for issue in result.issues:
        for label, value in (("expected", issue.expected_value), ("provided", issue.provided_value)):
            if not value or value not in baseline:
                continue
            if value not in candidate:
                violations.append(
                    f"{issue.rule_id} {label} value {_short(value)} was altered or dropped"
                )

    violations.extend(_prose_facts_survive(candidate, baseline, result))
    violations.extend(_no_new_facts(candidate, baseline))
    violations.extend(_items_match(candidate, baseline))
    violations.extend(_markers_match(candidate, baseline))
    violations.extend(_urls_match(candidate, baseline))
    violations.extend(_commands_match(candidate, baseline))
    violations.extend(_probe_statements_match(candidate, baseline, result))
    return GuardVerdict(not violations, tuple(violations))


#: The first line of a shell command we print: `curl` followed by a flag or a
#: quoted URL. Not bare `curl` -- a rewrapped sentence can start a line with the
#: word, and a false match here withholds the whole reply.
_COMMAND_START = re.compile(r"^[ \t]*curl\s+(?:-|'|\"|https?://)")


def _commands_match(candidate: str, baseline: str) -> list[str]:
    """Every command the baseline prints survives verbatim, and none is added.

    A command is something the partner copies and runs, so rewording one is
    never the model's job: a changed method, a dropped header or a renamed
    field each produce a command that fails, and none of them moves a value
    any other check here reads. Compared as a multiset, so a command printed
    twice cannot be kept once.
    """
    ours, theirs = Counter(_commands_in(baseline)), Counter(_commands_in(candidate))
    violations = [
        f"a cURL command was altered or dropped: {_short(command.splitlines()[0])}"
        for command in sorted((ours - theirs).elements())
    ]
    violations += [
        f"the rewrite contains a cURL command the diagnosis did not produce: "
        f"{_short(command.splitlines()[0])}"
        for command in sorted((theirs - ours).elements())
    ]
    return violations


def _commands_in(text: str) -> list[str]:
    """Each shell command in ``text``, from its `curl` line to its last line.

    A command ends on a line with no trailing backslash **and** balanced
    quotes -- a `--data '{` body runs over several lines that end in neither.
    """
    lines = text.split("\n")
    commands: list[str] = []
    index = 0
    while index < len(lines):
        if _COMMAND_START.match(lines[index]):
            block = [lines[index]]
            while index + 1 < len(lines) and (
                block[-1].rstrip().endswith("\\") or not _quotes_closed("\n".join(block))
            ):
                index += 1
                block.append(lines[index])
            commands.append("\n".join(block).strip())
        index += 1
    return commands


def _quotes_closed(text: str) -> bool:
    """Whether ``text`` ends outside any shell quote. `'\\''` is the escape
    `builder._quote` writes, so a backslash outside single quotes escapes."""
    single = double = False
    escaped = False
    for char in text:
        if escaped:
            escaped = False
        elif char == "\\" and not single:
            escaped = True
        elif char == "'" and not double:
            single = not single
        elif char == '"' and not single:
            double = not double
    return not single and not double


#: A sentence claiming the API was called. Checked on the rewrite only when it
#: says so *more often* than the baseline did -- the template's own
#: `PROBE_SENT` is the one legitimate instance, and it is counted on both sides.
_EXECUTION_CLAIM = re.compile(
    r"\b(?:we|we've|we'd|i|i've|our\s+team|the\s+team|our\s+engineers?|support)\b"
    # Up to four words between the subject and the verb -- "have", "have
    # successfully", "just", "also went ahead and" -- as long as none is a
    # negation, so "we have not run this" is never counted as a claim.
    r"(?:\s+(?!not\b|never\b|n't\b)[\w'-]+){0,4}?"
    # Verbs that only ever mean "we made the call". `sent` only with its
    # object, and `tried`/`hit` not at all: "we have sent below" and "we tried
    # to identify" are ordinary rewrites, and a guard rejection withholds the
    # whole reply.
    r"\s+(?:tested|executed|ran|run|called|invoked|reproduced|replayed|fired|triggered|"
    r"sent\s+(?:it|this|the|your)\s+(?:\w+\s+)?(?:request|call|curl|command)|"
    r"verified\s+(?:it|this|the\s+(?:request|call|api))\s+(?:on|against|in))\b",
    re.IGNORECASE,
)


def _probe_statements_match(
    candidate: str, baseline: str, result: DiagnosisResult
) -> list[str]:
    """What the reply says about our own API call survives, and nothing is added.

    * the response block, the sentence introducing it, and the "not run"
      sentence are each kept verbatim wherever the baseline carries them. A
      model that paraphrases a JSON response has changed evidence;
    * the rewrite may not claim a call more times than the baseline does. The
      baseline says "we sent" only when a call was actually made, so a rewrite
      saying "we tested this" on any other reply is stating a fact nobody
      established -- the one this whole feature exists to keep honest.
    """
    violations: list[str] = []
    probe = result.probe
    kept = [NOT_EXECUTED_NOTE]
    if probe is not None and probe.shows_response:
        date = probe.executed_at[:10]
        kept.extend(
            [
                probe.response,
                probe.curl,
                PROBE_RECEIVED,
                PROBE_SENT.format(environment=probe.environment, date=date),
                PROBE_SENT_BELOW.format(environment=probe.environment, date=date),
            ]
        )
    for text in kept:
        if text and text in baseline and text not in candidate:
            violations.append("the statement of what our own API call did was altered or dropped")
    if len(_EXECUTION_CLAIM.findall(candidate)) > len(_EXECUTION_CLAIM.findall(baseline)):
        violations.append("the rewrite claims an API call the diagnosis did not make")
    return violations


def _prose_facts_survive(
    candidate: str, baseline: str, result: DiagnosisResult
) -> list[str]:
    """Facts stated in ``explanation`` / ``solution`` must survive the rewrite.

    Neither field was compared at all, so only `expected_value` and
    `provided_value` were protected -- and the most actionable sentences the
    engine produces live in the prose. "the documentation requires it for
    operator 190" could become operator 90, or 1900, and nothing would notice.

    Compared **fact by fact, not verbatim**: rewording is the model's job and
    forbidding it would make the guard reject every rewrite. What may not change
    is a number or an identifier -- and only one that actually reached the
    baseline, so a value the environment-independent view stripped is not
    demanded back.
    """
    violations: list[str] = []
    seen: set[str] = set()
    for issue in result.issues:
        for text in (issue.explanation, issue.solution):
            for fact in _facts_in(text or ""):
                if fact in seen or fact not in baseline:
                    continue
                seen.add(fact)
                if fact not in candidate:
                    violations.append(
                        f"{issue.rule_id} states {_short(fact)}, which the draft dropped "
                        "or changed"
                    )
    return violations


def _no_new_facts(candidate: str, baseline: str) -> list[str]:
    """The mirror of `_prose_facts_survive`: no number or identifier the baseline
    does not already carry.

    Compared as **tokens**, not substrings -- `2500` is a substring of `25004`
    and is still a different port. Trailing sentence punctuation is ignored so
    "port 25004." is the fact already stated, and a lone digit is ignored for
    the reason `_PROSE_FACT` gives: "step 1" is not a fact.
    """
    known = {_bare(fact) for fact in _facts_in(baseline)}
    violations: list[str] = []
    for fact in _facts_in(candidate):
        bare = _bare(fact)
        if len(bare) < 2 or bare in known:
            continue
        known.add(bare)  # report each once
        violations.append(f"introduced {_short(bare)}, which the diagnosis does not state")
    return violations


def _bare(fact: str) -> str:
    return fact.strip(".-_")


def _markers_match(candidate: str, baseline: str) -> list[str]:
    """Each numbered item keeps its own `Provided:` and `Please use:` lines.

    Presence alone passed a swap: both values still appeared, so a partner told
    to stop using GET could be told to use it. The label on the line is what
    says which value is which, so the lines are compared per item, in order.
    Only when the items line up -- `_items_match` already reports it when they
    do not, and pairing mismatched blocks would report noise on top.
    """
    ours, theirs = _item_blocks(baseline), _item_blocks(candidate)
    if [h for h, _ in ours] != [h for h, _ in theirs]:
        return []
    violations: list[str] = []
    for (heading, expected), (_, got) in zip(ours, theirs, strict=True):
        if _MARKER_LINE.findall(expected) != _MARKER_LINE.findall(got):
            violations.append(
                f"correction {_short(heading)}: its Provided/Please use lines were changed or moved"
            )
    return violations


def _item_blocks(text: str) -> list[tuple[str, str]]:
    """(heading, block) per numbered item; a block runs to the next item."""
    items = list(_NUMBERED_ITEM.finditer(text))
    return [
        (item.group(2), text[item.start() : items[i + 1].start() if i + 1 < len(items) else len(text)])
        for i, item in enumerate(items)
    ]


def _facts_in(text: str) -> list[str]:
    return [
        match.group(0)
        for match in _PROSE_FACT.finditer(text)
        if match.group(0).lower() not in _NOT_A_FACT
    ]


def _items_match(candidate: str, baseline: str) -> list[str]:
    """The numbered corrections, in the diagnosis's own order.

    A count comparison passes a reordered list, and the order is not cosmetic:
    the engine sorts by confidence and then by category, so item 1 is the thing
    most certainly wrong. A model that promotes a `LIKELY` guess above a
    `CONFIRMED` fault changes what the partner does first.
    """
    baseline_items = [heading for _, heading in _NUMBERED_ITEM.findall(baseline)]
    candidate_items = [heading for _, heading in _NUMBERED_ITEM.findall(candidate)]
    if len(baseline_items) != len(candidate_items):
        changed = (
            f"issue count changed: {len(baseline_items)} in the diagnosis, "
            f"{len(candidate_items)} in the draft"
        )
        return [changed]
    kept = [heading for heading in candidate_items if heading in set(baseline_items)]
    missing = [heading for heading in baseline_items if heading not in set(candidate_items)]
    if missing:
        return [f"correction heading {_short(missing[0])} was dropped or renamed"]
    if kept != baseline_items:
        return ["the numbered corrections were reordered"]
    return []


def _urls_match(candidate: str, baseline: str) -> list[str]:
    """Both directions. One was checked and the other was not.

    An introduced URL was caught from the start -- a model inventing a
    documentation link is the obvious hazard. A **deleted** one was clean, so a
    rewrite could drop the corrected endpoint out of the reply, or the
    documentation page the finding rests on, and pass.
    """
    known = set(_URL.findall(baseline))
    present = set(_URL.findall(candidate))
    violations = [
        f"introduced a URL that is not in the diagnosis: {_short(url)}"
        for url in sorted(present - known)
    ]
    violations += [
        f"dropped a URL the diagnosis states: {_short(url)}"
        for url in sorted(known - present)
    ]
    return violations


def _short(value: str, limit: int = 40) -> str:
    return value if len(value) <= limit else f"{value[:limit]}…"
