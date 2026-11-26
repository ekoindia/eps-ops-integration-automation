"""What a partner thread is about, for the dashboard's topic counts (added 2026-10-07).

Owner request: one place showing which kinds of issue partners raise -- BBPS bill
fetch, AePS, IP whitelisting, live keys -- per period. Nothing stored that: the
documented endpoint and the ops topic were computed for every thread and thrown
away, and a `skipped_*` thread writes no row at all.

This module only names the topic. It is pure -- no mailbox, no store, no clock --
and **nothing here decides a reply**: the category is counted, never read by a
gate. Two levels, a group (``bbps``) and a topic inside it ("Fetch BBPS Bill").

The order is evidence first, words last, and each answer records its ``basis``:

1. ``url``      the partner's URL path resolves to a documented endpoint;
2. ``text``     an endpoint is named outright (slug, response code, path);
3. ``ops``      an account topic from `ops_topic.classify`;
4. ``keyword``  the reviewed list in ``config/issue_keywords.json``, subject first,
                then the partner's own words with quoted replies stripped -- a
                quoted chain is where one thread's topic bleeds into another;
5. ``none``     nothing matched: ``other``.

An endpoint identified from prose only (name or summary match) is deliberately
not trusted: the same rule `diagnosis.context` applies via `NAMED_OUTRIGHT`.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from app.apidocs.identify import NAMED_OUTRIGHT
from app.apidocs.models import EndpointSpec
from app.apidocs.registry import EndpointRegistry
from app.diagnosis.scope import bare_path_of
from app.domain.models import NormalizedRequest, Thread
from app.evidence.quoting import strip_quoted
from app.pipeline.ops_topic import TOPIC_TITLE, OpsRequest, OpsTopic

KEYWORDS_PATH = Path(__file__).resolve().parents[2] / "config" / "issue_keywords.json"

#: Group key -> what the dashboard calls it. Order is the display order when two
#: groups tie, and the only place a group's name lives.
GROUPS: dict[str, str] = {
    "bbps": "BBPS & recharge",
    "aeps": "AePS",
    "dmt": "DMT (money transfer)",
    "verification": "Verification APIs",
    "transactions": "Transactions & refunds",
    "agents": "Agents, services & bank data",
    "payouts": "Payouts & wallet",
    "access": "Access & keys",
    "account": "Account & finance",
    "onboarding": "Onboarding (Phase 1)",
    "other": "Other",
}

#: The bundle's `productId` -> group. A product not listed falls back on the
#: endpoint's `category` below, so a new verification product needs no edit.
_PRODUCT_GROUP: dict[str, str] = {
    "bbps": "bbps",
    "aeps": "aeps",
    "dmt": "dmt",
    "transactions": "transactions",
    "user-management": "agents",
    "bank-info": "agents",
}

_CATEGORY_GROUP: dict[str, str] = {
    "payment": "bbps",
    "bc": "aeps",
    "verification": "verification",
    "util": "agents",
}

_OPS_GROUP: dict[OpsTopic, str] = {
    OpsTopic.IP_WHITELIST: "access",
    OpsTopic.CREDENTIALS: "access",
    OpsTopic.ACTIVATION: "access",
    OpsTopic.LOGIN: "access",
    OpsTopic.FINANCE: "account",
    OpsTopic.ACCOUNT_CHANGE: "account",
    OpsTopic.ONBOARDING_THREAD: "onboarding",
}

#: What an ops topic is called on the dashboard. Shorter than the staff-notice
#: titles in `TOPIC_TITLE`, which are written to be read in an email.
_OPS_TOPIC_LABEL: dict[OpsTopic, str] = {
    OpsTopic.IP_WHITELIST: "IP whitelisting",
    OpsTopic.CREDENTIALS: "Live keys / credentials",
    OpsTopic.ACTIVATION: "Service activation",
    OpsTopic.LOGIN: "Console login",
    OpsTopic.FINANCE: "Statement, ledger, invoice or charges",
    OpsTopic.ACCOUNT_CHANGE: "Account details change",
    OpsTopic.ONBOARDING_THREAD: "Reply on an onboarding mail",
}

APPROVAL_TOPIC = "Credential approval"

_VERSION_PREFIX = re.compile(r"^/[A-Za-z]+/v\d+(?=/)")

#: How much of the partner's own text the keyword pass reads. A long thread is
#: where a second topic hides; the first screenful is what the mail is about.
_BODY_CHARS = 4000


@dataclass(frozen=True, slots=True)
class Category:
    group: str
    topic: str
    #: `url` | `text` | `ops` | `keyword` | `approval` | `none` -- shown on hover,
    #: so a person can see why a thread was counted where it was.
    basis: str
    endpoint_slug: str = ""

    @property
    def group_label(self) -> str:
        return GROUPS.get(self.group, self.group)


OTHER = Category("other", "Not matched", "none")


@dataclass(frozen=True, slots=True)
class _Rule:
    group: str
    topic: str
    pattern: re.Pattern[str]


@lru_cache(maxsize=4)
def load_rules(path: Path = KEYWORDS_PATH) -> tuple[_Rule, ...]:
    """The reviewed keyword list. A missing or broken file means no keyword pass.

    Never an exception: this feeds a dashboard count, and a typo in a JSON file
    must not stop a run that answers partners.
    """
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ()
    rules: list[_Rule] = []
    for entry in raw.get("rules", []):
        try:
            group, topic = str(entry["group"]), str(entry["topic"])
            pattern = re.compile(str(entry["pattern"]), re.IGNORECASE)
        except (KeyError, TypeError, re.error):
            continue
        if group in GROUPS:
            rules.append(_Rule(group, topic, pattern))
    return tuple(rules)


def from_approval() -> Category:
    """An onboarding approval: Phase 1's mail, read by reply3 only to count it."""
    return Category("onboarding", APPROVAL_TOPIC, "approval")


def categorise(
    thread: Thread,
    request: NormalizedRequest | None,
    ops: OpsRequest | None,
    registry: EndpointRegistry | None,
    *,
    rules: tuple[_Rule, ...] | None = None,
) -> Category:
    """The thread's group and topic, from the strongest signal it carries."""
    if request is not None and registry is not None:
        spec, basis = _endpoint(request, registry)
        if spec is not None:
            return _from_spec(spec, basis)
    if ops is not None:
        label = _OPS_TOPIC_LABEL.get(ops.topic, TOPIC_TITLE[ops.topic])
        return Category(_OPS_GROUP[ops.topic], label, "ops")
    return from_words(thread, rules=rules)


def from_words(thread: Thread, *, rules: tuple[_Rule, ...] | None = None) -> Category:
    """The keyword pass alone: subject first, then the partner's own words."""
    active = load_rules() if rules is None else rules
    subject = thread.subject or ""
    for text in (subject, _partner_text(thread)):
        if not text:
            continue
        for rule in active:
            if rule.pattern.search(text):
                return Category(rule.group, rule.topic, "keyword")
    return OTHER


def _endpoint(
    request: NormalizedRequest, registry: EndpointRegistry
) -> tuple[EndpointSpec | None, str]:
    """The same lookup order the staff notice uses (`escalation_facts._call`)."""
    path = _path(request)
    if path:
        spec = registry.lookup(_VERSION_PREFIX.sub("", path), request.method)
        if spec is not None:
            return spec, "url"
    if (
        request.identified_endpoint_path
        and request.identified_endpoint_basis in NAMED_OUTRIGHT
    ):
        spec = registry.lookup(request.identified_endpoint_path, request.method)
        if spec is not None:
            return spec, "text"
    return None, ""


def endpoint_group(spec: EndpointSpec) -> str:
    """The topic group a documented endpoint belongs to (`GROUPS` key)."""
    return _PRODUCT_GROUP.get(spec.product_id) or _CATEGORY_GROUP.get(spec.category, "other")


def _from_spec(spec: EndpointSpec, basis: str) -> Category:
    return Category(endpoint_group(spec), spec.name, basis, endpoint_slug=spec.slug)


def _path(request: NormalizedRequest) -> str:
    parsed = request.parsed_url()
    if parsed and parsed.path:
        return parsed.path
    return bare_path_of(request.url or "", lower=False) if request.url else ""


def _partner_text(thread: Thread) -> str:
    parts: list[str] = []
    for message in thread.messages:
        if message.outbound or message.is_draft:
            continue
        parts.append(strip_quoted(message.body or ""))
    return "\n".join(parts)[:_BODY_CHARS]
