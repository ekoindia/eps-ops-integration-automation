"""The environment the partner *says* they are on, read from their own words.

Every other environment signal is a fact about the request: a host, a port, a
credential that matches a fixed constant. This is the one signal that is a
statement about it -- "we are integrating in your Sandbox/UAT environment" --
and it exists because most tickets carry no usable URL at all.
`app.diagnosis.scope` records why that matters: `refused_environment_unknown`
was the largest outcome in the operator log, and on a real UAT ticket the reply
went out *asking* which environment the request was against, under a subject
line beginning "UAT Blocked".

**A statement is the weakest rung and it is deliberately last.** Anything the
request itself proves outranks it, because a wrong verdict here is not
symmetric: classifying a production ticket as staging hands the partner UAT
credentials as the correct values. For the same reason a verdict reached this
way does not unlock credential sharing -- see
:attr:`~app.diagnosis.context.DiagnosisContext.may_share_secrets`.

Two rules keep it honest, and between them they are the whole design:

* **an environment named in a plan is not a statement about this request.**
  "so we can unblock this and move towards production" names production, and a
  reader who took it at face value would classify a UAT ticket as production.
  So each mention is judged in its immediate neighbourhood, and one sitting
  next to a word of intent -- *move*, *towards*, *before*, *once*, *go live* --
  is discarded. Judging by sentence instead was tried first and is worse: "we
  tested in UAT before going to production" is one sentence and its UAT half is
  a plain statement of fact;
* **two environments surviving that filter means we do not know.** Not
  "production wins" and not "the first one wins". A thread that genuinely
  describes both is a thread where a person has to read it, and `UNKNOWN` is
  what the pipeline already handles well.

The text this reads is the partner's typed words -- subject lines, bodies,
attachments that are not screenshots. OCR is excluded on purpose: a console
screenshot's "UAT Base URL" panel is a *URL*, and the rungs above this one read
it properly, with the host and the port they need.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

#: What the partner may be saying. The strings are the `EnvironmentProfile`
#: names, so a caller can compare a statement to a profile without a mapping.
STAGING = "staging"
PRODUCTION = "production"

#: Whole words only, so "prod" does not match *product* and "uat" does not
#: match a base64 fragment. Kept short: every entry has to be a word a partner
#: uses to mean *the environment*, and nothing looser.
#:
#: Bare `live` is **not** in this table, and that is the interesting omission --
#: "our live app", "a live issue", "live agent" are all ordinary support English
#: and none of them says production. It is read only in the shapes where it
#: does name the environment -- see `_live_means_production`. `go live` is
#: caught, but as a word of *intent* below, which is where it belongs.
_WORDS: tuple[tuple[str, str], ...] = (
    ("uat", STAGING),
    ("sandbox", STAGING),
    ("staging", STAGING),
    ("production", PRODUCTION),
    ("prod", PRODUCTION),
)

#: Words that turn a mention into a plan. Within `_WINDOW` words of a mention,
#: any of these discards it.
#:
#: Both directions are searched, because both shapes occur: "move towards
#: production" puts the intent first, "production launch is next month" puts it
#: after.
_INTENT = frozenset(
    {
        # motion towards
        "move", "moves", "moved", "moving", "towards", "toward", "migrate",
        "migrating", "migration", "shift", "shifting", "promote", "promoting",
        "switch", "switching", "onto", "into",
        # going live. `go`/`going` rather than `live`, and that is the
        # distinction: "we are going to production" is a plan, while "we are
        # live on production" is a statement of fact about a running
        # integration -- and treating bare `live` as intent discarded the
        # second along with the first.
        "go", "goes", "going", "golive", "launch", "launching", "launched",
        "rollout",
        # sequencing
        "before", "after", "once", "then", "next", "later", "eventually",
        "finally", "soon", "upcoming",
        # intention
        "plan", "plans", "planning", "planned", "prepare", "preparing",
        "want", "wants", "wanted", "hope", "hoping", "intend", "intending",
        "ready",
    }
)

#: Intent that only reaches the word right next to it. "UAT integration help &
#: production activation" is a UAT ticket asking for production (rack,
#: 2026-10-06), but "activation" sits four words from "UAT" too, and the wide
#: window threw both away.
_ADJACENT_INTENT = frozenset({"activation"})

#: The nouns after which `live` names the environment: "live environment",
#: "live API", "live credentials". Narrow on purpose -- each one is a thing
#: that only production has a live version of.
_LIVE_NOUNS = frozenset(
    {
        "environment", "env", "server", "servers", "api", "apis", "url", "urls",
        "credential", "credentials", "creds", "key", "keys", "mode", "account",
        "setup", "transaction", "transactions", "base",
        # the product, in a subject: "LIVE BBPS payment failing"
        "bbps", "aeps", "dmt", "payment", "payments",
    }
)

#: The words before `live` that make it a place: "on live", "in live",
#: "at live".
_LIVE_PLACES = frozenset({"on", "in", "at"})

#: How far either side of a mention to look for a word of intent. Four is the
#: reach of the phrases this is built for -- "so we can unblock this and move
#: towards production" puts *move* two words before *production*, and "we are
#: planning to go to production next week" three.
_WINDOW = 4

_WORD_RE = re.compile(r"[a-z0-9]+")


@dataclass(frozen=True, slots=True)
class EnvironmentStatement:
    """One environment the partner stated, with the words that said so."""

    #: ``STAGING`` or ``PRODUCTION``: an `EnvironmentProfile` name.
    environment: str
    #: The word that carried it, for the operator log. Never a whole sentence:
    #: this reaches a log line and a verdict's ``signal``.
    word: str
    #: The partner's own line, so the verdict can be audited against what they
    #: actually wrote.
    excerpt: str


def stated_environment(text: str) -> EnvironmentStatement | None:
    """The environment this text states, or ``None`` if it states none clearly.

    ``None`` covers three different situations on purpose, because the caller
    treats them identically and each is honestly "we do not know from the
    words": nothing named, only named inside a plan, or both named.
    """
    found = _stated(text)
    if len(found) != 1:
        return None
    return next(iter(found.values()))


def stated_environment_in(texts: list[str]) -> EnvironmentStatement | None:
    """The environment the partner's **latest** statement names.

    ``texts`` is one entry per partner message, oldest first, each already
    stripped of quoted history. Read newest first: the message that names
    exactly one environment settles it, one naming both means we do not know
    (an older message cannot outrank the partner's latest word), and one
    naming neither defers to the message before it.

    Why per message and not the whole thread at once: a partner who wrote
    "UAT works" in September and "production is failing" in October is on
    production now, and reading both together called it unknown.
    """
    for text in reversed(texts):
        found = _stated(text)
        if len(found) == 1:
            return next(iter(found.values()))
        if len(found) > 1:
            return None
    return None


def _stated(text: str) -> dict[str, EnvironmentStatement]:
    """Every environment this text names outside a plan, first mention each."""
    if not text:
        return {}
    words = _WORD_RE.findall(text.lower())
    found: dict[str, EnvironmentStatement] = {}
    for position, word in enumerate(words):
        environment = _ENVIRONMENT_OF.get(word)
        if environment is None and word == "live" and _live_means_production(words, position):
            environment = PRODUCTION
        if environment is None or _is_a_plan(words, position):
            continue
        # First surviving mention of each environment. A later one says nothing
        # new, and the excerpt should be where the partner first told us.
        found.setdefault(
            environment, EnvironmentStatement(environment, word, _excerpt(text, word))
        )
    return found


def _live_means_production(words: list[str], position: int) -> bool:
    """Whether this `live` names the environment rather than describing a thing.

    "live API", "live credentials", "LIVE BBPS", "on live", "in live": yes.
    "our live app", "a live issue": no. A trailing tag such as "(AEPS LIVE)" is
    still not read -- nothing after it says what is live.
    """
    after = words[position + 1] if position + 1 < len(words) else ""
    before = words[position - 1] if position > 0 else ""
    if after in _LIVE_NOUNS:
        return True
    return before in _LIVE_PLACES and after not in {"app", "issue", "agent", "chat", "demo"}


_ENVIRONMENT_OF = dict(_WORDS)


def _is_a_plan(words: list[str], position: int) -> bool:
    """Whether this mention sits inside a statement of intent rather than fact."""
    start = max(0, position - _WINDOW)
    end = min(len(words), position + _WINDOW + 1)
    if any(words[index] in _INTENT for index in range(start, end) if index != position):
        return True
    return any(
        0 <= index < len(words) and words[index] in _ADJACENT_INTENT
        for index in (position - 1, position + 1)
    )


def _excerpt(text: str, word: str) -> str:
    """The partner's own line carrying this word, trimmed for a log."""
    pattern = re.compile(rf"\b{re.escape(word)}\b", re.IGNORECASE)
    for line in text.splitlines():
        if pattern.search(line):
            return line.strip()[:160]
    return ""
