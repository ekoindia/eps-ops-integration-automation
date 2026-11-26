"""A startup readiness check.

Answers "would a run work right now?" without processing anything. Every check
degrades to a reported problem rather than an exception, so one missing piece
does not hide the others.
"""

from __future__ import annotations

import json
import shutil
from dataclasses import dataclass
from pathlib import Path

from app.apidocs.registry import EndpointRegistry
from app.config.settings import Settings
from app.domain.errors import DocumentationError


@dataclass(frozen=True, slots=True)
class Check:
    name: str
    ok: bool
    detail: str


def run(settings: Settings) -> list[Check]:
    checks: list[Check] = [
        Check("staging credentials", all(
            not settings.staging_credentials[name].is_empty
            for name in settings.staging_credentials
        ), "all six configured"),
    ]

    # Bound before the `try`: the aliases check below reads it, and a bundle
    # that failed to load made `--health` and `/health` die on an
    # UnboundLocalError instead of reporting the snapshot FAIL -- the one time
    # the answer mattered most.
    registry: EndpointRegistry | None = None
    try:
        registry = EndpointRegistry.load(settings.bundle_path)
        checks.append(
            Check("documentation snapshot", True,
                  f"{len(registry)} endpoints, version {registry.docs_version}")
        )
    except (DocumentationError, OSError) as exc:
        checks.append(Check("documentation snapshot", False, str(exc)))
    else:
        # An unreviewed table means the shape checks are silently off, and
        # nothing else in the system would say so. Never a failure -- the
        # engine degrades to saying less -- but always visible.
        table = registry.field_expectations
        checks.append(
            Check(
                "field expectations",
                True,
                f"{len(table)} reviewed"
                + (" (none — shape checks are off)" if not len(table) else ""),
            )
        )
    checks.append(
        Check("production endpoint", True, settings.production_profile().base_url())
    )
    # Both are optional, so neither can fail the check -- what matters is that
    # the operator can see which one is in play, because it decides whether a
    # production credential gets a verdict or an honest "could not verify".
    db = settings.partner_db
    if db.configured:
        # Deliberately no connection attempt. `--health` is run to answer "is
        # this box configured?", and opening two SSH hops to answer it would
        # make a routine check slow, and make a transient network blip look like
        # a misconfiguration. Reachability is proven by a real run, which
        # degrades honestly when it fails.
        checks.append(
            Check(
                "partner store",
                True,
                f"{db.database} at {db.host}:{db.port} via "
                f"{db.jump.host + ' → ' if db.jump is not None else ''}{db.bastion.host} → "
                f"{db.internal.host} (not contacted)",
            )
        )
    else:
        store = settings.partner_store_path
        partners = _partner_count(store)
        checks.append(
            Check(
                "partner store",
                True,
                f"{partners} partner(s) in {store}"
                if partners is not None
                else f"{store} absent — production credentials cannot be verified",
            )
        )
    ledger = settings.provisioning_db_path
    checks.append(
        Check(
            "provisioning ledger",
            True,
            f"{ledger} (read-only, fingerprints only)"
            if ledger and ledger.exists()
            else "not configured — developer keys cannot be verified by fingerprint",
        )
    )
    checks.append(
        Check("groq ocr", bool(settings.groq_api_key) and bool(settings.groq_model),
              settings.groq_model or "not configured — OCR disabled")
    )
    checks.append(
        Check("gmail token", settings.gmail_token_path.exists(),
              str(settings.gmail_token_path))
    )
    checks.append(_llm_provider(settings))
    checks.append(_composer(settings))
    # Never a failure in either direction: not armed is the correct state on a
    # laptop and armed is the correct state on a box that answers partners. What
    # matters is that `--health` says which one this is, out loud -- "would a
    # run work right now?" has a different answer depending on it, and the
    # question a person actually asks before touching this service is *can this
    # thing mail somebody?*
    checks.append(
        Check(
            "sending",
            True,
            "ARMED — an authorised reply is delivered to the partner"
            if settings.send_replies
            else "not armed — every gate runs, nothing is delivered (SEND_REPLIES=0)",
        )
    )
    # Same reason the reviewed-expectation count is printed: an entry is inert
    # until `reviewed: true`, so a table that loaded nothing disables the feature
    # silently. Never a failure -- no aliases is how this behaved before the file
    # existed, and a retired path simply resolves to nothing again.
    if registry is None:
        checks.append(
            Check("retired path aliases", False, "not loaded — the documentation snapshot failed")
        )
    else:
        aliases = registry.path_aliases
        checks.append(
            Check(
                "retired path aliases",
                True,
                f"{len(aliases)} reviewed"
                + (f", {len(aliases.absent)} path(s) recorded absent" if aliases.absent else ""),
            )
        )

    # The other two send paths. `SEND_REPLIES` alone arms neither -- both call
    # sites read `send_replies and <their own flag>` -- so reporting either flag
    # on its own would tell somebody their box writes to partners when it does
    # not. The conjunction is what is printed, and the reason it is shut is
    # named, because "not armed" has two causes needing two different actions.
    #
    # Reported at all because `--health` answers *can this thing mail somebody?*
    # and for a while it answered only for the first of three paths.
    checks.append(
        _secondary_send(
            "information requests",
            armed=settings.send_replies and settings.send_information_requests,
            own_flag=settings.send_information_requests,
            variable="SEND_INFORMATION_REQUESTS",
            armed_detail="a short 'here is what we need' mail is delivered",
            shut_detail="asks are composed and recorded, nothing is delivered",
        )
    )
    checks.append(
        _secondary_send(
            "documentation answers",
            armed=settings.send_replies and settings.send_doc_answers,
            own_flag=settings.send_doc_answers,
            variable="SEND_DOC_ANSWERS",
            armed_detail="a documented answer is delivered to the partner",
            shut_detail="questions are resolved and recorded, nothing is delivered",
        )
    )
    # The fourth path, to our own staff rather than a partner -- see
    # `app/pipeline/escalation.py`. Same conjunction, same reason, and the
    # recipients are named because "armed" says nothing about who hears.
    checks.append(
        _secondary_send(
            "staff notices",
            armed=settings.send_replies and settings.send_escalations,
            own_flag=settings.send_escalations,
            variable="SEND_ESCALATIONS",
            armed_detail=(
                "a partner who gets no reply is reported to "
                + (", ".join(settings.escalation_recipients) or "NOBODY (ESCALATION_RECIPIENTS empty)")
            ),
            shut_detail="notices are composed and logged, nothing is delivered",
        )
    )
    # The holding reply (2026-10-07): a partner unanswered for a day is told
    # we have their email. Same conjunction as every other secondary send.
    checks.append(
        _secondary_send(
            "holding replies",
            armed=settings.send_replies and settings.send_holding_replies,
            own_flag=settings.send_holding_replies,
            variable="SEND_HOLDING_REPLIES",
            armed_detail=(
                "a partner with no answer after "
                f"{settings.holding_after_hours}h (and under {settings.holding_max_age_hours}h) "
                "is told we have their email, once per thread"
            ),
            shut_detail="holding replies are composed and listed, nothing is delivered",
        )
    )
    checks.append(_developer_key_sync(settings))
    checks.append(_api_testing(settings))
    checks.extend(_send_backlog(settings))
    checks.extend(_withheld_backlog(settings))
    return checks


def _developer_key_sync(settings: Settings) -> Check:
    """The production-401 key sync. Off is fine; on with no tool is a failure.

    `write` is reported with the conjunction, like every send: it writes only
    on a run that may send, so `SEND_REPLIES=0` makes it a dry run.
    """
    mode = settings.developer_key_sync
    if mode == "off":
        return Check("developer key sync", True, "off (DEVELOPER_KEY_SYNC=off)")
    tool = settings.developer_key_sync_tool
    if tool is None or not tool.exists():
        return Check(
            "developer key sync", False, f"{mode}, but DEVELOPER_KEY_SYNC_TOOL {tool} is missing"
        )
    if mode == "write" and settings.send_replies:
        detail = "write: a production 401 saves or replaces the partner's key, then they are told to retry"
    elif mode == "write":
        detail = "write configured, but SEND_REPLIES=0 makes every run a dry run"
    else:
        detail = "check: dry run, records what it would change"
    return Check("developer key sync", True, f"{detail} ({tool})")


def _llm_provider(settings: Settings) -> Check:
    """The rewrite step. A missing CLI is a failure, not a silent template.

    Until 2026-10-07 this only printed the setting, while every rack run fell
    back to the template because `claude` is not on the rack's PATH.
    """
    detail = f"{settings.llm_provider} ({settings.claude_model}/{settings.claude_effort})"
    if settings.llm_provider != "claude_code":
        return Check("llm provider", True, detail)
    command = settings.compose.command
    if not shutil.which(command):
        return Check("llm provider", False, f"{detail}: CLI {command} not found")
    config_dir = settings.compose.config_dir
    if config_dir and not Path(config_dir).is_dir():
        return Check("llm provider", False, f"{detail}: CLAUDE_CONFIG_DIR {config_dir} missing")
    return Check("llm provider", True, f"{detail}, {command}")


def _composer(settings: Settings) -> Check:
    """Claude + the eps MCP. Off is fine; on and broken is a failure.

    On, it must find the CLI, the MCP config, and an MCP package whose version
    is the bot's own docs version -- the checks read the bot's copy, so a
    different MCP version would reject correct answers and pass stale ones.
    """
    compose = settings.compose
    if not compose.enabled:
        return Check("composer", True, "off (COMPOSE_ANSWERS=0)")
    problems: list[str] = []
    if not (shutil.which(compose.command) or Path(compose.command).is_file()):
        problems.append(f"CLI {compose.command} not found")
    mcp_version = ""
    try:
        config = json.loads(Path(compose.mcp_config).read_text(encoding="utf-8"))
        server = config["mcpServers"]["eps"]
        entry = Path(next(a for a in server.get("args", ()) if a.endswith(".js")))
        package = json.loads((entry.parent.parent / "package.json").read_text(encoding="utf-8"))
        mcp_version = str(package.get("version", ""))
    except (OSError, ValueError, KeyError, StopIteration) as exc:
        problems.append(f"MCP config {compose.mcp_config or '(unset)'} unreadable: {exc}")
    if mcp_version and mcp_version != settings.bundle_version:
        problems.append(f"MCP {mcp_version} is not the docs version {settings.bundle_version}")
    armed = settings.send_replies and compose.send
    detail = (
        f"{compose.model}/{compose.effort}, eps MCP {mcp_version or '?'}, "
        f"{compose.max_per_run} per run, sending {'ARMED' if armed else 'not armed'}"
    )
    if problems:
        return Check("composer", False, "; ".join(problems))
    return Check("composer", True, detail)


def _api_testing(settings: Settings) -> Check:
    """Whether this box calls the EPS API itself, and what the policy permits.

    A failure only when the policy file will not load -- a run would then stop
    at startup, and `--health` is where that should be found first.
    """
    from app.execution.policy import PolicyError, load

    try:
        counts = load().counts()
    except (PolicyError, OSError) as exc:
        return Check("API testing", False, f"config/execution_policy.json will not load: {exc}")
    policy = (
        f"policy: {counts['entries']} endpoints, {counts['free']} FREE, "
        f"{counts['charged']} CHARGED, {counts['reviewed']} reviewed, "
        f"{counts['executable']} callable"
    )
    if not settings.execute_free_apis:
        state = "off (EXECUTE_FREE_APIS=0) — no call is made"
    elif settings.execute_free_apis_production:
        state = "ARMED — staging and production"
    else:
        state = "ARMED — staging only (EXECUTE_FREE_APIS_PRODUCTION=0)"
    return Check("API testing", True, f"{state}; {policy}")


def _secondary_send(
    name: str,
    *,
    armed: bool,
    own_flag: bool,
    variable: str,
    armed_detail: str,
    shut_detail: str,
) -> Check:
    """One of the two send paths that `SEND_REPLIES` gates but does not arm.

    Never a failure. Shut is the correct state on a laptop and on any box whose
    operator has not agreed to that particular act; what matters is that it is
    said out loud, and that the *reason* distinguishes "this path is off" from
    "every path is off".
    """
    if armed:
        return Check(name, True, f"ARMED — {armed_detail}")
    if own_flag:
        return Check(name, True, f"not armed — {variable}=1 but SEND_REPLIES=0 holds it shut")
    return Check(name, True, f"not armed — {shut_detail} ({variable}=0)")


def _send_backlog(settings: Settings) -> list[Check]:
    """Sends that nothing automatic will touch again.

    The one health check here that **can** fail, and it is the cost of claiming
    a send before making it: an ambiguous result, a row a crashed process left
    `IN_PROGRESS`, or one the provider refused. Each is one partner not being
    answered -- so if this is not reported, a crash silently retires a thread
    and the first anyone hears of it is the partner asking again. A refused
    reply with a retry left is named as such: the next run re-attempts it,
    but the usual cause (a token without `gmail.send`) fails that one too.
    Asks and documentation answers are counted under their own `kind`.

    Degrades to a reported problem rather than raising, like everything else
    here: a health check that crashes on a missing database is worse than one
    that says the database is missing.
    """
    from app.storage.state import KIND_REPLY, MAX_SEND_ATTEMPTS, SendState, StateStore

    if not settings.db_path.exists():
        return [Check("send backlog", True, "no state database yet — nothing has been sent")]
    try:
        stuck = StateStore(settings.db_path).sends_needing_a_human()
    except Exception as exc:  # noqa: BLE001 - a health check reports, never raises
        return [Check("send backlog", False, f"could not be read: {exc}")]
    if not stuck:
        return [Check("send backlog", True, "clear — no send needs a human")]
    counts: dict[str, int] = {}
    for record in stuck:
        label = str(record.status)
        if record.kind != KIND_REPLY:
            label = f"{label} {record.kind}"
        elif record.status is SendState.FAILED and record.attempts < MAX_SEND_ATTEMPTS:
            label = f"{label} (retry pending)"
        counts[label] = counts.get(label, 0) + 1
    summary = ", ".join(f"{count} {status}" for status, count in sorted(counts.items()))
    return [
        Check(
            "send backlog",
            False,
            f"{len(stuck)} send(s) need a human ({summary}); threads: "
            + ", ".join(sorted({r.thread_id for r in stuck})[:10]),
        )
    ]


def _withheld_backlog(settings: Settings) -> list[Check]:
    """Threads the partner got nothing on, waiting on a person.

    The companion to `_send_backlog`, for the failure one layer earlier: that
    one reports a send that started and did not finish, this one a send that
    was correctly never made. Both are one partner not being answered, and
    neither resolves itself -- but a withheld thread had no report at all,
    which is how `1a08124d817a0f4a` waited four days in plain sight of ~97
    runs that each recorded `skipped_duplicate` and said nothing.

    Reported as a **warning that passes**: unlike a stuck send, a withheld
    thread is often a correct and permanent decision -- `our_end` above all --
    so failing the readiness check on one would make `--health` red on a
    healthy system and train a reader to ignore it.
    """
    from app.storage.state import StateStore

    if not settings.db_path.exists():
        return []
    try:
        waiting = StateStore(settings.db_path).withholds_needing_a_human()
    except Exception as exc:  # noqa: BLE001 - a health check reports, never raises
        return [Check("withheld backlog", False, f"could not be read: {exc}")]
    if not waiting:
        return [Check("withheld backlog", True, "clear — no thread is waiting on a person")]
    counts: dict[str, int] = {}
    for record in waiting:
        counts[record.outcome] = counts.get(record.outcome, 0) + 1
    summary = ", ".join(f"{count} {outcome}" for outcome, count in sorted(counts.items()))
    oldest = min(record.processed_at for record in waiting)
    return [
        Check(
            "withheld backlog",
            True,
            f"{len(waiting)} thread(s) got no reply and need a person "
            f"({summary}); oldest {oldest[:16]}; threads: "
            + ", ".join(sorted({r.thread_id for r in waiting})[:10]),
        )
    ]


def _partner_count(path) -> int | None:
    """How many partners the store holds, or ``None`` if there is no store.

    Deliberately does not construct the repository: a malformed store raises on
    load, and a health check that crashes on the thing it is reporting is worse
    than one that says "unreadable".
    """
    import json

    if not path or not path.exists():
        return None
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return len(raw) if isinstance(raw, list) else None


def summarise(checks: list[Check]) -> str:
    lines = [f"  [{'ok ' if c.ok else 'FAIL'}] {c.name:<24} {c.detail}" for c in checks]
    return "\n".join(lines)
