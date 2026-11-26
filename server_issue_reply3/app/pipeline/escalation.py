"""Telling a person when a partner got no reply (added 2026-10-01).

Until this existed a thread the pipeline would not answer was *visible* -- on
the dashboard's waiting queue, in `runs.log`, in `--health` -- and **nobody was
told**. On the day this was written that was 44 threads, and the ones that
mattered were the ones a person would have answered in two minutes: a DMT
partner chasing two faults that were ours for three days, a production 401
from the 24th, a BBPS screenshot whose path OCR misread by one letter.

This module decides **what** to say and **about which threads**. It sends
nothing, reads no mailbox, no database and no clock: the orchestrator hands it
an outcome and the thread it was decided on, and gets back a `Notice` or
``None``. Two halves:

* `notice_for` -- one thread, one partner message, one issue. ``None`` for
  every outcome a person does not need to hear about (a reply went, a person
  already answered, a dry run), and for a thread that does not read as an API
  ticket, so the marketing mail in the support inbox stays where it is.
* `compose_digest` -- the day's list, grouped by issue.

**Every excerpt is scrubbed** (`scrub`). A partner's mail routinely carries
their developer_key, a signature, a PID block and a customer's Aadhaar number;
`masking.redact` knows only the secrets *we* registered, so it cannot see any
of those, and a notice is forwarded and kept far longer than the run log.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta, timezone
from enum import StrEnum

from app.apidocs.registry import EndpointRegistry
from app.config.masking import redact
from app.diagnosis.models import DiagnosisResult
from app.domain.identity import parse_address
from app.domain.models import Message, Thread
from app.emailing.base import INTERNAL_NOTICE_TAG
from app.evidence.quoting import strip_quoted
from app.observability.runlog import meaning
from app.pipeline import ask_relevance, escalation_facts
from app.pipeline.contact import contact_of
from app.pipeline.recipient import is_unreplyable

logger = logging.getLogger(__name__)


class Issue(StrEnum):
    """Why a partner got no reply, in the words a person acts on."""

    OUR_END = "OUR_END"
    CREDENTIALS_NOT_ISSUED = "CREDENTIALS_NOT_ISSUED"
    PARTNER_OR_ENV_UNKNOWN = "PARTNER_OR_ENV_UNKNOWN"
    ENDPOINT_NOT_FOUND = "ENDPOINT_NOT_FOUND"
    NOTHING_TO_CORRECT = "NOTHING_TO_CORRECT"
    FOLLOW_UP = "FOLLOW_UP"
    POLICY = "POLICY"
    REPLY_HELD = "REPLY_HELD"
    SEND_PROBLEM = "SEND_PROBLEM"
    NOT_UNDERSTOOD = "NOT_UNDERSTOOD"
    INTERNAL_ERROR = "INTERNAL_ERROR"
    OPS_REQUEST = "OPS_REQUEST"
    #: Not a missing reply: the bot changed a partner's Developer Key in ekodb
    #: after a production 401 and told them to retry (owner, 2026-10-07).
    #: Staff hear about every change to live partner data.
    KEY_CHANGED = "KEY_CHANGED"


#: A heading for each issue, as the notice and the digest print it. Easy words:
#: the people who read these are not the people who built the bot (owner,
#: 2026-10-06). The codes and the bot's own wording stay at the bottom of a
#: notice, under "For the tech team".
TITLE: dict[Issue, str] = {
    Issue.OUR_END: "The problem is on our side",
    Issue.CREDENTIALS_NOT_ISSUED: "Partner does not have live keys yet",
    Issue.PARTNER_OR_ENV_UNKNOWN: "Not sure which partner, or test vs live",
    Issue.ENDPOINT_NOT_FOUND: "Could not tell which API they are calling",
    Issue.NOTHING_TO_CORRECT: "Their request looks fine but still fails",
    Issue.FOLLOW_UP: "Partner is asking again",
    Issue.POLICY: "A person needs to decide",
    Issue.REPLY_HELD: "Reply was ready but stopped by a safety check",
    Issue.SEND_PROBLEM: "Our reply may not have reached the partner",
    Issue.NOT_UNDERSTOOD: "The bot could not understand the mail",
    Issue.INTERNAL_ERROR: "The bot hit an error on this mail",
    Issue.OPS_REQUEST: "Partner needs something done on their account",
    Issue.KEY_CHANGED: "We fixed the partner's developer key",
}

#: Why the bot did not reply, in plain words.
WHY: dict[Issue, str] = {
    Issue.OUR_END: (
        "The fault is in our system, not in what the partner sent. The bot does not "
        "reply here, because it would promise a fix that nobody has made yet."
    ),
    Issue.CREDENTIALS_NOT_ISSUED: (
        "The partner is trying the live system, but we have not given them live keys yet."
    ),
    Issue.PARTNER_OR_ENV_UNKNOWN: (
        "The bot could not find which partner account this is, or could not tell if "
        "they are on test (UAT) or live. It does not guess."
    ),
    Issue.ENDPOINT_NOT_FOUND: "The API link in their mail does not match any API in our docs.",
    Issue.NOTHING_TO_CORRECT: (
        "The bot checked their request and found nothing they need to change, "
        "so it had nothing useful to tell them."
    ),
    Issue.FOLLOW_UP: (
        "We already replied once, and their new mail has no new details the bot can check."
    ),
    Issue.POLICY: "This mail falls under a rule where the bot must not reply on its own.",
    Issue.REPLY_HELD: "The bot wrote a reply, but a last safety check stopped it from going.",
    Issue.SEND_PROBLEM: "The bot tried to send a reply, but Gmail did not confirm it went.",
    Issue.NOT_UNDERSTOOD: (
        "The mail has nothing the bot can check, like an API request or an error message."
    ),
    Issue.INTERNAL_ERROR: "Something broke inside the bot while it was working on this mail.",
    Issue.OPS_REQUEST: (
        "The partner is asking us to do something on their account (for example whitelist "
        "an IP, send live keys, activate a service, or send a statement). The API docs do "
        "not cover this, so the bot does not reply."
    ),
    Issue.KEY_CHANGED: (
        "The partner got a 401 error on live. Their developer key in our database was "
        "missing or did not match the one in 3scale, so the bot saved the 3scale key and "
        "told the partner to retry."
    ),
}

#: What the person reading the notice should do next.
ACTION: dict[Issue, str] = {
    Issue.OUR_END: (
        "Tell the tech team. Then write to the partner and tell them we are working on it."
    ),
    Issue.CREDENTIALS_NOT_ISSUED: (
        "Check if their live keys were made. Send them the keys, or send them again."
    ),
    Issue.PARTNER_OR_ENV_UNKNOWN: (
        "Find out which partner this is and if they are on test or live. Then reply yourself."
    ),
    Issue.ENDPOINT_NOT_FOUND: (
        "Look at the API link in their mail or screenshot (the bot may have misread the "
        "screenshot). Then reply yourself."
    ),
    Issue.NOTHING_TO_CORRECT: "Check on our side what went wrong, then reply yourself.",
    Issue.FOLLOW_UP: "They are waiting on an earlier mail. Send them an update.",
    Issue.POLICY: "Decide what to say and reply yourself.",
    Issue.REPLY_HELD: "Read the mail and reply yourself.",
    Issue.SEND_PROBLEM: (
        "Check Gmail's Sent folder. If our reply is not there, send it yourself."
    ),
    Issue.NOT_UNDERSTOOD: "Read the mail and reply yourself.",
    Issue.INTERNAL_ERROR: "Reply yourself, and tell the tech team so they can check the bot.",
    Issue.OPS_REQUEST: (
        "Pass it to the team that handles this request (see 'Detail' below for what they "
        "asked), then reply to the partner."
    ),
    Issue.KEY_CHANGED: (
        "Nothing, unless the partner writes back. If they still get 401, the cause is "
        "something else on our side: tell the tech team."
    ),
}

#: Outcome -> issue. Every code in `runlog.MEANINGS` is either here or in
#: `NOT_ESCALATED`, and `test_escalation.py` fails the build otherwise -- an
#: outcome added tomorrow must not fall through to silence, which is the very
#: thing this module exists to end.
ISSUE_OF: dict[str, Issue] = {
    "refused_our_end": Issue.OUR_END,
    "refused_credentials_not_issued": Issue.CREDENTIALS_NOT_ISSUED,
    "withheld_partner_unresolved": Issue.PARTNER_OR_ENV_UNKNOWN,
    "withheld_multiple_partners": Issue.PARTNER_OR_ENV_UNKNOWN,
    "withheld_unknown_env": Issue.PARTNER_OR_ENV_UNKNOWN,
    "refused_environment_unknown": Issue.PARTNER_OR_ENV_UNKNOWN,
    "withheld_credential_lookup_unavailable": Issue.PARTNER_OR_ENV_UNKNOWN,
    "withheld_endpoint_unplaced": Issue.ENDPOINT_NOT_FOUND,
    "withheld_nothing_to_correct": Issue.NOTHING_TO_CORRECT,
    "withheld_ambiguous_diagnosis": Issue.NOTHING_TO_CORRECT,
    "refused_unexplained_response": Issue.NOTHING_TO_CORRECT,
    "withheld_no_new_evidence": Issue.FOLLOW_UP,
    "withheld_repeat_reply": Issue.FOLLOW_UP,
    "refused_production": Issue.POLICY,
    "refused_foreign_credential": Issue.POLICY,
    "refused_secret_containment": Issue.POLICY,
    "refused_multiple_calls": Issue.POLICY,
    "withheld_secret_containment": Issue.POLICY,
    "withheld_fact_guard": Issue.REPLY_HELD,
    "withheld_composed_ungrounded": Issue.REPLY_HELD,
    "withheld_composed_off_topic": Issue.REPLY_HELD,
    # Not a dry run when SEND_REPLIES is on: the partner gets nothing and, with
    # it listed as silent, nobody was told (rack, 2026-10-10).
    "composed_not_armed": Issue.REPLY_HELD,
    "withheld_reply_validation": Issue.REPLY_HELD,
    "withheld_recipient_unresolved": Issue.REPLY_HELD,
    "withheld_ambiguous_recipient": Issue.REPLY_HELD,
    "withheld_ambiguous_thread": Issue.REPLY_HELD,
    "send_failed": Issue.SEND_PROBLEM,
    "send_result_unknown": Issue.SEND_PROBLEM,
    "withheld_prior_send_ambiguous": Issue.SEND_PROBLEM,
    "withheld_send_attempts_exhausted": Issue.SEND_PROBLEM,
    "information_request_failed": Issue.SEND_PROBLEM,
    "information_request_result_unknown": Issue.SEND_PROBLEM,
    "answer_failed": Issue.SEND_PROBLEM,
    "answer_result_unknown": Issue.SEND_PROBLEM,
    "skipped_not_actionable": Issue.NOT_UNDERSTOOD,
    "skipped_no_request_evidence": Issue.NOT_UNDERSTOOD,
    "skipped_no_documented_answer": Issue.NOT_UNDERSTOOD,
    "information_request_not_armed": Issue.NOT_UNDERSTOOD,
    "answer_not_armed": Issue.NOT_UNDERSTOOD,
    "withheld_internal_error": Issue.INTERNAL_ERROR,
    "skipped_ops_request": Issue.OPS_REQUEST,
}

#: Outcomes nobody needs to be told about, each for a stated reason.
NOT_ESCALATED: frozenset[str] = frozenset(
    {
        # The partner got something from us.
        "sent",
        "drafted",
        "answered_from_docs",
        "answered_from_docs_partial",
        "information_requested",
        "withheld_already_sent",
        "withheld_send_in_progress",
        # A person handled it, or it was never an API ticket.
        "closed_answered_by_person",
        "closed_out_of_scope",
        "skipped_already_answered",
        # Decided before and nothing new since; that decision had its notice.
        "skipped_duplicate",
        "skipped_information_already_requested",
        "skipped_question_already_answered",
        # A dry run: the reply passed every gate and was deliberately not sent.
        "withheld_not_armed",
        "withheld_no_idempotency_store",
        # The thread could not be read at all, so there is no partner message
        # to key a notice on; the run log and pipeline.log carry it.
        "failed",
        # Our own notices, and replies to them.
        "skipped_internal_notice",
        # Phase 1's approvals: it shares the credentials, not us.
        "skipped_approval_mail",
    }
)

#: The one issue whose threads must still prove they are API tickets.
#:
#: Every other issue comes from an outcome the pipeline reached only *after*
#: its own relevance gate and `diagnosable_evidence` -- the thread is a ticket
#: by construction, and a second filter could only drop real ones (the first
#: cut did: a follow-up quoting "error 461 on activate" read as no API call).
#: `NOT_UNDERSTOOD` is the bucket of threads those gates turned away, which is
#: also where the newsletters are, so it alone is filtered.
_FILTERED = frozenset({Issue.NOT_UNDERSTOOD})


#: Starts the detail of a ``sent`` outcome whose reply followed a Developer Key
#: change. ``sent`` itself needs nobody; this one is a change to live partner
#: data, so staff are told.
KEY_FIXED_MARK = "[developer key fixed]"


def _key_changed(outcome: str, detail: str) -> Issue | None:
    if outcome == "sent" and (detail or "").startswith(KEY_FIXED_MARK):
        return Issue.KEY_CHANGED
    return None


def issue_for(outcome: str) -> Issue | None:
    """The issue an outcome belongs to, or ``None`` when nobody needs telling.

    An unlisted ``refused_*`` or ``withheld_*`` -- a drafter refusal code or a
    `SendDecision` added later -- still escalates, under the broadest heading
    for its family, rather than going silent.
    """
    if outcome in NOT_ESCALATED:
        return None
    if outcome in ISSUE_OF:
        return ISSUE_OF[outcome]
    if outcome.startswith("refused_"):
        return Issue.POLICY
    if outcome.startswith("withheld_"):
        return Issue.REPLY_HELD
    return None


_BLOCKED = re.compile(r"reply blocked: ([a-z_]+)")


def _blocked_reason(outcome: str, detail: str) -> Issue | None:
    """The real reason behind an ask that was composed and not sent.

    `information_request_not_armed` is what the run records when the *reply*
    was blocked and the ask that would have followed is switched off; the
    blocked outcome rides in its detail. "Not understood" would be wrong about
    a thread the pipeline understood well enough to know what to ask for.
    """
    if outcome != "information_request_not_armed":
        return None
    match = _BLOCKED.search(detail or "")
    return issue_for(match.group(1)) if match else None


def is_internal_notice(thread: Thread) -> bool:
    """A thread that is one of our notices, or somebody's reply to one."""
    subjects = [thread.subject, *(m.subject for m in thread.messages)]
    return any(INTERNAL_NOTICE_TAG in (subject or "") for subject in subjects)


# -- what a notice carries --------------------------------------------------
@dataclass(frozen=True, slots=True)
class Notice:
    thread_id: str
    #: The partner message this notice is about. With `issue`, the key that
    #: makes it one notice per thread per message per issue.
    trigger_message_id: str
    issue: Issue
    outcome: str
    subject: str
    body: str
    #: Whether our server logs need a look, kept for the dashboard. ``None``
    #: when the case could not be read -- then nothing is recorded, rather
    #: than a "no" nobody decided.
    log_lookup: escalation_facts.LogLookup | None = None


def notice_for(
    outcome: str,
    thread: Thread | None,
    *,
    detail: str = "",
    run_id: str = "",
    diagnosis: DiagnosisResult | None = None,
    environment: str = "",
    partner_label: str = "",
    registry: EndpointRegistry | None = None,
    known_prefixes: tuple[str, ...] = (),
) -> Notice | None:
    """The notice for one thread's outcome, or ``None``.

    ``None`` when the outcome needs nobody, when the thread was never read (no
    partner message to key on), when it has no partner message at all, when it
    does not read as an API ticket, and when the partner's latest message is a
    bare acknowledgement ("thanks, noted") after our reply.

    The rest of the arguments feed the partner's own case -- the exact problem,
    what the bot found, whether to read our logs, and their credentials (see
    `escalation_facts`). Each is optional, and a thread nothing anticipated
    costs those sections, never the notice.
    """
    issue = (
        _key_changed(outcome, detail) or _blocked_reason(outcome, detail) or issue_for(outcome)
    )
    if issue is None or thread is None:
        return None
    if is_internal_notice(thread):
        return None
    latest = _latest_inbound(thread)
    if latest is None or not latest.message_id:
        return None
    if issue in _FILTERED and not ask_relevance.assess(thread.inbound_text()).worth_asking:
        return None
    if issue is Issue.FOLLOW_UP and is_acknowledgement(latest.body):
        return None
    # A bounce of one of our own mails is not a partner waiting for an answer.
    # The first preview on real mail (2026-10-06) would have told four people
    # about a Gmail "inbox full" notice for an Eko broadcast.
    if is_unreplyable(parse_address(latest.sender) or ""):
        return None

    facts: escalation_facts.Facts | None
    try:
        facts = escalation_facts.gather(
            thread,
            issue=str(issue),
            diagnosis=diagnosis,
            environment=environment,
            partner_label=partner_label,
            registry=registry,
            known_prefixes=known_prefixes,
        )
    except Exception:  # the notice matters more than its detail
        logger.exception("could not read the case for thread %s", thread.thread_id)
        facts = None

    subject_line, partner = contact_of(thread)
    partner = partner or "unknown sender"
    topic = _one_line(subject_line or "(no subject)", 90)
    changed = issue is Issue.KEY_CHANGED
    subject = (
        f"{INTERNAL_NOTICE_TAG} {'Key fixed' if changed else 'Not replied'} · "
        f"{TITLE[issue]} · {partner} · {topic}"
    )
    lines = [
        "Hi team,",
        "",
        (
            "We changed this partner's developer key and asked them to retry. "
            "This is for your information."
            if changed
            else "This partner has not got a reply from us. Please take a look."
        ),
        "",
        f"Partner:        {partner}",
    ]
    if facts and facts.partner_account:
        lines.append(f"Their account:  {facts.partner_account}")
    if facts and facts.csp_codes:
        lines.append(f"CSP code(s) in their mail: {', '.join(facts.csp_codes)}")
    lines += [
        f"Subject:        {subject_line or '(no subject)'}",
        f"Open in Gmail:  {_gmail_link(thread.thread_id)}",
        "",
        f"Problem:     {_problem(issue, facts, detail)}",
        f"Type:        {TITLE[issue]}",
        f"{'What happened' if changed else 'Why the bot did not reply'}: {WHY[issue]}",
        f"What to do:  {ACTION[issue]}",
    ]
    if facts:
        lines += _case_lines(facts)
    lines += [
        "",
        f"The partner's last message ({_ist(latest.timestamp)}):",
        "-" * 60,
        excerpt(latest.body),
        "-" * 60,
        "",
        "You get this mail once for each partner message. If the partner writes again",
        "and still gets no reply, you will get a new mail. Customer data (Aadhaar, PID)",
        "and keys in the message above are hidden. Their credentials are shown in full",
        "in their own section, for the log search: please do not forward this mail",
        "outside Eko.",
        "",
        "For the tech team:",
        f"  Bot note: {meaning(outcome)}",
    ]
    if detail:
        lines.append(f"  Detail:   {_one_line(scrub(detail), 400)}")
    if facts and facts.timing:
        lines.append(f"  Timing:   {facts.timing}")
    lines.append(f"  Code:     {outcome}" + (f"   (run {run_id})" if run_id else ""))
    return Notice(
        thread_id=thread.thread_id,
        trigger_message_id=latest.message_id,
        issue=issue,
        outcome=outcome,
        subject=subject,
        body="\n".join(lines),
        log_lookup=facts.lookup if facts else None,
    )


def _problem(issue: Issue, facts: escalation_facts.Facts | None, detail: str) -> str:
    """The one-line problem. For an account request, what they asked for."""
    if issue is Issue.OPS_REQUEST and detail:
        return _one_line(detail.split(" (matched", 1)[0], 120)
    if issue is Issue.KEY_CHANGED:
        return _one_line(detail.removeprefix(KEY_FIXED_MARK).strip(), 200)
    return facts.problem if facts and facts.problem else TITLE[issue]


def _case_lines(facts: escalation_facts.Facts) -> list[str]:
    """What the bot found, the log check, and the partner's credentials."""
    lines: list[str] = []
    if facts.findings:
        lines += ["", "What the bot found in their request:"]
        lines += [f"  - {finding}" for finding in facts.findings]
    lines.append("")
    if facts.check_logs:
        lines.append(f"Check our server logs: YES -- {facts.logs_reason}")
        if facts.search_by:
            lines.append("  Search by:")
            lines += [f"    - {key}" for key in facts.search_by]
    else:
        lines.append(f"Check our server logs: not needed -- {facts.logs_reason}")
    lines.append("")
    if facts.credentials:
        lines.append("Their credentials (taken from all their mails in this thread):")
        width = max(len(c.label) for c in facts.credentials) + 1
        for cred in facts.credentials:
            notes = []
            if cred.verdict:
                notes.append(f"bot says: {cred.verdict}")
            if cred.from_screenshot:
                notes.append("read from a screenshot, may be misread")
            tail = f"   ({'; '.join(notes)})" if notes else ""
            lines.append(f"  {(cred.label + ':').ljust(width)} {cred.value}{tail}")
    else:
        lines.append("Their credentials: none found in their mails.")
    return lines


# -- the daily digest -------------------------------------------------------
@dataclass(frozen=True, slots=True)
class DigestRow:
    thread_id: str
    outcome: str
    partner: str
    subject: str
    #: When the partner started waiting, as an ISO string. Display only.
    since: str


def compose_digest(
    rows: Sequence[DigestRow], *, day: str, asked_today: int = 0
) -> tuple[str, str] | None:
    """``(subject, body)`` for the day's list, or ``None`` when nobody is waiting."""
    grouped: dict[Issue, list[DigestRow]] = {}
    for row in rows:
        issue = issue_for(row.outcome)
        if issue is not None:
            grouped.setdefault(issue, []).append(row)
    total = sum(len(items) for items in grouped.values())
    if total == 0:
        return None

    subject = f"{INTERNAL_NOTICE_TAG} Daily: {total} partner mail(s) still not answered · {day}"
    lines = [
        "Hi team,",
        "",
        f"{total} partner mail(s) are still waiting for a reply from us.",
        "They are grouped by problem below. You already got a separate mail for each one.",
        "",
    ]
    for issue in Issue:
        items = grouped.get(issue)
        if not items:
            continue
        lines.append(f"== {TITLE[issue]} ({len(items)})")
        lines.append(f"   What to do: {ACTION[issue]}")
        for row in sorted(items, key=lambda r: r.since):
            lines.append(
                f" - {row.partner or 'unknown sender'} · "
                f"{_one_line(row.subject or '(no subject)', 70)} · "
                f"waiting since {_ist(row.since)}"
            )
            lines.append(f"   Open in Gmail: {_gmail_link(row.thread_id)}")
        lines.append("")
    if asked_today:
        lines.append(
            f"Also today: the bot asked {asked_today} partner(s) to send missing details."
        )
    return subject, "\n".join(lines)


# -- text helpers -----------------------------------------------------------
_ACK = re.compile(
    r"^\s*(?:hi|hello|dear)?[\s,.!a-z]*?"
    r"(?:thanks?|thank\s+you|thx|ok(?:ay)?|noted|received|got\s+it|sure|done|great)"
    r"(?:[\s,.!]*(?:team|sir|ma'?am|a\s+lot|so\s+much|very\s+much|for\s+the\s+update))*"
    r"[\s,.!]*$",
    re.IGNORECASE,
)
_NOT_JUST_THANKS = re.compile(
    r"\?|error|fail|issue|problem|not\s+work|still|pending|update|status|urgent",
    re.IGNORECASE,
)


def is_acknowledgement(body: str) -> bool:
    """A bare "thanks" or "noted", with nothing asked and nothing reported.

    Deliberately narrow. Missing a real follow-up costs a partner their answer;
    one extra notice costs a person a glance.
    """
    text = _own_words(body)
    first = " ".join(text.split())
    # A sign-off is not content: "Thanks, noted.\n\nRegards, Asha" is still thanks.
    first = re.split(r"\b(?:regards|best|warm|sincerely|--)\b", first, flags=re.IGNORECASE)[0]
    if not first or len(first) > 120 or _NOT_JUST_THANKS.search(first):
        return False
    return _ACK.match(first) is not None


def excerpt(body: str, limit: int = 1500) -> str:
    """The partner's own words from one message, scrubbed and cut to ``limit``."""
    text = scrub(_own_words(body)).strip()
    if len(text) > limit:
        text = text[:limit].rstrip() + "\n[... cut; open the thread for the rest]"
    return text or "(empty message — the content may be in an attachment)"


def _own_words(body: str) -> str:
    """The message without its quoted history.

    Falls back to the whole body when stripping leaves nothing: `strip_quoted`
    drops everything under a "Forwarded message" header, and a notice saying
    "(empty)" about a forwarded ticket would hide the one thing worth reading.
    """
    stripped = strip_quoted(body or "")
    return stripped if stripped.strip() else (body or "")


def _keep_tail(value: str) -> str:
    return f"****{value[-4:]}" if len(value) > 8 else "****"


#: Patterns for secrets a partner pastes. **No `\b` anywhere**: `_` is a word
#: character, so a `\b`-anchored key pattern skips a key that abuts an
#: underscore -- the exact leak `server_creds_share`'s redactor shipped once.
#: Boundaries are spelled as "not another character of the same class".
_PID_BLOCK = re.compile(r"<PidData.*?</PidData\s*>", re.IGNORECASE | re.DOTALL)
_LABELLED = re.compile(
    r"(?i)((?:developer|secret|auth(?:enticator)?|access|api|user)[-_ ]?key"
    r"|secret[-_ ]?key[-_ ]?timestamp|password|passwd|otp|pin)"
    r"(\s*[\"']?\s*[:=]\s*[\"']?\s*)"
    r"([^\s\"',;&]{4,})"
)
_HEX32 = re.compile(r"(?<![0-9A-Fa-f])[0-9A-Fa-f]{32,}(?![0-9A-Fa-f])")
_BASE64 = re.compile(r"(?<![A-Za-z0-9+/=])[A-Za-z0-9+/]{40,}={0,2}(?![A-Za-z0-9+/=])")
_AADHAAR = re.compile(r"(?<!\d)\d{4}[ -]?\d{4}[ -]?\d{4}(?!\d)")


def scrub(text: str) -> str:
    """``text`` with every secret-looking value masked to its last four characters."""
    text = redact(text or "")
    text = _PID_BLOCK.sub("[PID block removed]", text)
    text = _LABELLED.sub(lambda m: m.group(1) + m.group(2) + _keep_tail(m.group(3)), text)
    text = _HEX32.sub(lambda m: _keep_tail(m.group(0)), text)
    text = _BASE64.sub(lambda m: m.group(0) if _inside_url(m) else _keep_tail(m.group(0)), text)
    return _AADHAAR.sub(lambda m: _keep_tail(m.group(0).replace(" ", "").replace("-", "")), text)


def _inside_url(match: re.Match[str]) -> bool:
    """A long run of path characters inside a link is the path, not a key.

    `/` is a base64 character, so `25002/ekoicici/v3/admin/network/agent/...`
    is base64-shaped and the partner's URL came back as `https://api.eko.in:****`.
    A key never travels inside a URL here, so the token holding `://` is left.
    """
    text = match.string
    start = max(text.rfind(c, 0, match.start()) for c in " \t\n'\"<(") + 1
    return "://" in text[start : match.start()]


def _latest_inbound(thread: Thread) -> Message | None:
    return next(
        (m for m in reversed(thread.messages) if not m.outbound and not m.is_draft), None
    )


_IST = timezone(timedelta(hours=5, minutes=30))


def _ist(stamp: str | None) -> str:
    """An ISO timestamp as "06 Oct 2026, 11:09 IST"; anything unreadable as given."""
    if not stamp:
        return "time unknown"
    try:
        moment = datetime.fromisoformat(stamp)
    except ValueError:
        return stamp
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return moment.astimezone(_IST).strftime("%d %b %Y, %H:%M IST")


def _gmail_link(thread_id: str) -> str:
    return f"https://mail.google.com/mail/u/0/#all/{thread_id}"


def _one_line(text: str, limit: int) -> str:
    flat = " ".join((text or "").split())
    return flat if len(flat) <= limit else flat[: limit - 1].rstrip() + "…"
