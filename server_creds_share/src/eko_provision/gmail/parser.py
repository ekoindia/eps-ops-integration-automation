"""PARSE: turn an approval mail into an ``ApprovalRequest``.

Three problems this module exists to solve, none of which is "read a well-formed document".

**Label drift.**  The same field has appeared as ``Eko Code:``, ``EKO id :``, and
``Mail ID for Credential:`` versus ``mail for the credentials:`` versus ``Email for Credentials -``.
Whoever types the next approval mail will invent another spelling.  So every field is looked up
through an alias list, case-insensitively, tolerant of the whitespace and non-breaking spaces that
survive a copy-paste out of a rich-text editor.

Drift is not confined to the label text, and assuming it was cost a template change.  On
2026-08-14 the sender moved to ``Email for Credentials - rakesh@brightpath.in`` / ``Eko Code-
24480001`` and dropped ``Organization Name`` altogether: a new *separator*, and a field that simply
stopped being sent.  So the separator is an alias list of its own (``_SEPARATORS``), and every
field the mail can stop carrying needs a fallback or must be optional -- ``org_name`` now comes from
the subject when the body omits it.

**Quoted history.**  Approvals arrive as replies and forwards, so the same labels appear several
times with *different values* -- one per partner in the thread.  Reading the wrong occurrence
provisions the wrong company.  Everything below the first quote boundary is therefore discarded
before a single label is matched.

**Structural drift must not crash.**  A mail from the right sender that is not an approval is a
normal event, not an error: ``parse_approval`` returns ``None`` and the caller logs at INFO.
Only genuine ambiguity -- two sources naming different CSP codes -- raises.

That last point has a sharp edge worth naming.  There are two reasons ``parse_approval`` returns
``None``, and they are not equally benign:

* the mail is **not an approval** (wrong sender, no approval marker) -- ordinary, logged at INFO;
* the mail **says** it is an approval but a required field is missing -- logged at **WARNING**,
  because that is a real request being dropped.  Almost always a label spelled a way
  ``LABEL_ALIASES`` does not yet know, or a quote boundary that cut above the labels.  Logging
  that at INFO alongside the ordinary case is how a partner waits a week for credentials nobody
  realises were never drafted.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from html.parser import HTMLParser
from ipaddress import ip_address
from typing import Final

from ..errors import QuarantineError
from ..logging_setup import get_logger
from ..models import ApprovalRequest, IncomingMessage, WhitelistRequest

log = get_logger(__name__)

#: Every field, with every spelling seen in the wild.  Compared case-insensitively after
#: whitespace collapsing, so "EKO id :" and "eko code:" both hit the same entry.
#:
#: **Write every alias with spaces, never hyphens or underscores.**  ``_label_key`` folds ``-`` and
#: ``_`` in the mail to a space before comparing, so an alias spelled ``eko-code`` can never match
#: anything -- one used to sit here doing nothing.  ``eko code`` covers ``Eko-Code`` already.
LABEL_ALIASES: Final[dict[str, tuple[str, ...]]] = {
    "eko_code": ("eko code", "eko id", "ekoid", "csp code", "cspcode"),
    "credential_email": (
        "mail id for credential",
        "mail id for credentials",
        "mail for the credentials",
        "mail for credentials",
        "credential mail id",
        "email for credential",
        # 2026-08-14: the sender's current template. Plural, and separated by "-" not ":".
        "email for credentials",
        "email for the credentials",
    ),
    "org_name": ("organization name", "organisation name", "org name", "company name"),
    "developer_name": ("developer name", "dev name"),
    "developer_email": ("developer mail id", "developer email", "developer mail"),
    "developer_phone": ("developer number", "developer phone", "developer mobile"),
    "indian_ips": ("indian ip", "indian ips", "indian ip address", "ip address", "whitelist ip"),
    "services": ("services integrated with", "services", "service integrated with"),
    "language": ("programming language", "language"),
}

#: Where quoted history begins.  Anything from the first match onward is discarded.
_QUOTE_BOUNDARIES: Final = (
    re.compile(r"^\s*On .{0,200}\bwrote:\s*$", re.M),
    re.compile(r"^\s*-{2,}\s*Original Message\s*-{2,}\s*$", re.M | re.I),
    re.compile(r"^\s*-{2,}\s*Forwarded message\s*-{2,}\s*$", re.M | re.I),
    re.compile(r"^\s*_{10,}\s*$", re.M),
    re.compile(r"^\s*From:\s.+$", re.M),
    re.compile(r"^\s*>", re.M),
)

#: A structural marker that this really is an approval, not some other mail from the same sender.
_APPROVAL_MARKERS: Final = (
    re.compile(r"approved\s+th(is|e)\s+account", re.I),
    re.compile(r"approved\s+for\s+the\s+credential", re.I),
    re.compile(r"developer\s+details\s+for\s+further\s+processing", re.I),
)

#: Subject shape: "... Account_<PARTNER NAME>_<CODE>". The code is the trailing token; the
#: partner name is the one before it. Confirmed against two real subjects:
#:   Re: Request to Activate Account_ZENTRO FINTECH PRIVATE LIMITED_41570001
#:   Re: Request to Activate Account_RAMANA SURESH BABU_41520001
_SUBJECT_CODE = re.compile(r"^(?=.*\d)[A-Za-z0-9]{4,}$")

_NBSP_AND_FRIENDS: Final = dict.fromkeys(map(ord, "   ​﻿"), " ")


@dataclass(frozen=True)
class SubjectInfo:
    """What the subject line yields."""

    csp_code: str | None
    partner_name: str | None


class _TextExtractor(HTMLParser):
    """Minimal HTML-to-text.

    Stdlib rather than a dependency: the job is only to recover line structure from the
    ``<div>``/``<br>``/``<p>`` soup Gmail produces, and a full HTML-to-text library would bring
    a parsing surface we do not need on a path that handles untrusted input.
    """

    _BREAK_ON: Final = frozenset({"br", "p", "div", "tr", "li", "h1", "h2", "h3", "h4"})

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._parts: list[str] = []
        self._skip_depth = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in {"style", "script"}:
            self._skip_depth += 1
        elif tag in self._BREAK_ON:
            self._parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in {"style", "script"} and self._skip_depth:
            self._skip_depth -= 1
        elif tag in self._BREAK_ON:
            self._parts.append("\n")

    def handle_data(self, data: str) -> None:
        if not self._skip_depth:
            self._parts.append(data)

    def text(self) -> str:
        joined = "".join(self._parts)
        # Collapse the runs of blank lines the div soup leaves behind, but keep single breaks --
        # label/value pairs depend on line structure.
        return re.sub(r"\n{3,}", "\n\n", joined)


def strip_html(html: str) -> str:
    """Recover plain text from an HTML-only body."""
    extractor = _TextExtractor()
    extractor.feed(html)
    extractor.close()
    return extractor.text()


def message_text(body_text: str, body_html: str | None) -> str:
    """The body to parse: the plain-text part, unless it is empty or has lost its line breaks.

    Every label is read line by line, so a plain-text part flattened onto one line hides the whole
    form.  The approvals onboarding sends from Zoho CRM arrive exactly like that -- CSP 60150001 on
    2026-10-26: ``Hi @sales engineer,  I have approved this account for the credentials Email for
    Credentials -pranav@lumen.com Eko Code-60150001Thanks &amp; Regards,...`` as a single line,
    while the HTML part kept every field in its own ``<p>``.  Each one was refused as
    ``no_credential_email`` and twelve approvals waited in the 7-day window with nobody told.

    A single line is the signal, not a missing label: a genuine form always spans several lines,
    and preferring the HTML only when the text part *cannot* carry one leaves every mail that
    already parsed reading the same text it always did.
    """
    raw = body_text or ""
    if body_html and "\n" not in raw.strip():
        return strip_html(body_html)
    return raw


def normalise(text: str) -> str:
    """Fold the invisible characters that survive a copy-paste out of a rich-text editor."""
    return text.translate(_NBSP_AND_FRIENDS).replace("\r\n", "\n").replace("\r", "\n")


def topmost_block(text: str) -> str:
    """Discard quoted history.

    An approval that arrives as a reply carries the labels of every earlier partner in the
    thread.  Taking the earliest quote boundary means we read only what the approver just wrote.
    """
    cut = len(text)
    for pattern in _QUOTE_BOUNDARIES:
        match = pattern.search(text)
        if match is not None:
            cut = min(cut, match.start())
    return text[:cut].rstrip()


def looks_like_approval(text: str) -> bool:
    """Is this an approval, by prose marker *or* by carrying the whole approval form?

    The prose half drifts.  Every approval is typed by hand and the opening line has now arrived
    as ``I have approved this account…``, ``Developer details for further processing:``,
    ``Kindly find details for further processing:`` (CSP 39070001) and ``Please find the following
    details`` (CSP 35989001).  Chasing each new phrasing means a complete, approved request is
    dropped as ``structure_mismatch`` every time somebody opens with a sentence nobody predicted --
    and unlike ``unparsed``, that outcome raises no flag and never retries, so the mail is lost in
    silence.

    ``_has_approval_form`` is the structural half, and it is the one that drifts least: a mail
    carrying an ``Eko Code`` *and* a credential address in its topmost block **is** the approval
    form, whatever sentence introduces it.  Quoted history is already stripped before this runs, so
    an unrelated reply that merely quotes an old approval cannot satisfy it.

    Replayed over 30 days of real sender mail (40 messages) this admits exactly two beyond the
    prose markers -- 35989001 and 39070001, both genuine approvals -- and still refuses every
    non-approval, including ``Re: 401 Unauthorized Error on PAN and RC Verification API``.
    """
    if any(marker.search(text) for marker in _APPROVAL_MARKERS):
        return True
    return _has_approval_form(text)


#: The labels that together *are* the approval form.  ``org_name`` was a third member until
#: 2026-08-14, when the sender dropped ``Organization Name`` from the template entirely -- keeping
#: it here would have made the structural half unsatisfiable by the very mail it exists to catch.
#:
#: The pair that remains is still a form and not a topic: the credential address alone appears in
#: ordinary correspondence and a code alone appears in status chatter, but a mail naming *which
#: partner* and *where to send their credentials*, from the approval sender, above the quote
#: boundary, is an approval.  They are also the two fields with no substitute -- a mail missing
#: either could not be acted on anyway.
_APPROVAL_FORM_LABELS: Final = ("eko_code", "credential_email")


def _has_approval_form(text: str) -> bool:
    """True when every label of the approval form is present with a value."""
    return all(find_label(text, field) is not None for field in _APPROVAL_FORM_LABELS)


#: What can separate a label from its value.  ``:`` was the only one until 2026-08-14, when the
#: sender's template changed to ``Email for Credentials - rakesh@brightpath.in`` and
#: ``Eko Code- 24480001``.  The dashes are all three a mail client may produce: a typed hyphen, and
#: the en/em dashes autocorrect substitutes for it.
_SEPARATORS: Final = ":-–—"

#: Leading punctuation to peel off a value.  ``Eko Code -- 24480001`` splits at the first dash and
#: leaves the second one welded to the front of the id.
_VALUE_LEAD_PUNCT: Final = ":-–— "


def _label_key(label: str) -> str:
    """Normalise a candidate label to the form ``LABEL_ALIASES`` is written in.

    ``-`` and ``_`` fold to a space rather than being deleted, so ``Eko-Code`` and ``Mail_ID for
    Credential`` reach the same alias as the spaced spelling.  Deleting them instead produced
    ``ekocode``, which matched nothing -- and that is not hypothetical now that ``-`` is also a
    *separator*: a hyphenated label is split at its own hyphen first, and the only thing that
    rescues it is the next separator over yielding a key that still matches.
    """
    folded = re.sub(r"[-_]", " ", label.lower())
    return re.sub(r"\s+", " ", re.sub(r"[^a-z ]", "", folded)).strip()


def find_label(text: str, field: str) -> str | None:
    """Return the value following any alias of ``field``, or ``None``.

    Matching is per line and tolerant of ``:`` versus ` : `, of ``-`` in place of ``:``, of
    repeated inner spaces, and of case.  The value is everything after the separator up to end of
    line; a label with an empty value reads as absent, which is what the caller wants --
    ``Services Integrated With:`` with nothing after it should not become the string ``""``
    masquerading as data.

    **Every separator in the line is tried, left to right, and the first split whose left-hand
    side matches an alias wins.**  Not the first separator: a dash is punctuation as often as it
    is a separator, so ``Hi @sales engineer - please share the Eko Code: 41570001`` must not read
    ``Hi @sales engineer`` as a label and give up.  Requiring the *label* to match before
    accepting a split is what makes admitting ``-`` safe -- a line only becomes data if its
    left-hand side is a field name we already know.

    ``*`` is stripped from both ends because the approval mail is composed in a rich-text editor
    and its plain-text rendering marks bold with asterisks -- ``Organization Name: *Bharath Treks
    & Tales / Tastico*`` is emphasis, not punctuation the partner chose.  That matters beyond
    tidiness: ``org_name`` is written verbatim into the 3scale Organization/Group Name field, so a
    surviving marker is baked into a real account that INV-2 forbids re-creating.  An asterisk is
    never part of an organisation name, an address or an IP, so this discards no real data.
    """
    aliases = LABEL_ALIASES.get(field, ())
    if not aliases:
        raise KeyError(f"unknown label field {field!r}")

    for line in normalise(text).splitlines():
        collapsed = re.sub(r"\s+", " ", line).strip()
        for index, char in enumerate(collapsed):
            if char not in _SEPARATORS:
                continue
            if _label_key(collapsed[:index]) not in aliases:
                continue
            value = collapsed[index + 1 :].lstrip(_VALUE_LEAD_PUNCT)
            cleaned = value.strip().strip(",;*").strip()
            return cleaned or None
    return None


def parse_subject(subject: str) -> SubjectInfo:
    """Pull the CSP code and the partner name out of the subject line.

    Shape is ``… Account_<PARTNER NAME>_<CODE>``: the code is the trailing underscore token, the
    partner name the token before it.  Both are optional -- a subject that carries neither is
    not an error here, because the body may still supply the code.

    **A partner name needs three tokens, not two.**  The leading token is always the subject's own
    boilerplate (``Re: Request to Activate Account``), so it occupies the "token before the code"
    position whenever onboarding omits the name.  CSP 24190001 arrived as
    ``Re: Request to activate account_24190001`` and the boilerplate was read as the partner name,
    which ``_username_parts`` would have reduced to the 3scale username ``Re.Request`` -- created
    for real, against a live tenant, and unrepeatable under INV-2 once the code is burnt.
    Returning ``None`` instead lets ``parse_approval`` fall back to ``Organization Name``, which is
    what the mail actually names the partner.

    **The rule is the token count, never the wording.**  Commit e80405d (2026-08-25, a reply2
    scaffold commit that recorded no owner decision) replaced it with a literal check -- read the
    leading token as the name unless it contains ``request to activate account`` -- which let the
    incident straight back in for every subject worded any other way: ``Re: Request to Activate
    Acount_24190001`` (a typo), ``Re: Activation Request_24190001`` and ``Fwd: Request for
    credentials_24190001`` all became partner names, outranked ``DisplayName``, and would each have
    become a real 3scale username built from the subject's own boilerplate.  Boilerplate
    cannot be recognised by listing its spellings; a two-token subject names no partner, and the
    real name for one (``Re: MERIDIAN … LIMITED_41930001``) comes from ``ekocsp.DisplayName``.
    """
    tokens = [t.strip() for t in normalise(subject).split("_")]
    tokens = [t for t in tokens if t]
    if len(tokens) < 2:
        return SubjectInfo(csp_code=None, partner_name=None)

    trailing = tokens[-1]
    if _SUBJECT_CODE.match(trailing):
        code = trailing.upper()
        partner = tokens[-2] if len(tokens) >= 3 else None
    else:
        # No code in the trailing position: the last token is likely the partner name itself.
        code = None
        partner = trailing
    return SubjectInfo(csp_code=code, partner_name=partner or None)


#: A CSP code in a subject that does **not** use the ``Account_<NAME>_<CODE>`` shape.
#:
#: Deliberately much stricter than ``_SUBJECT_CODE``, which only has to sanity-check a token the
#: underscore layout already identified as the code.  This pattern has no layout to lean on, so it
#: carries the whole burden of deciding that a number in a subject line *is* a CSP id -- and the
#: consequence of being wrong is a live 3scale account and a real credential mail.  Three limits do
#: that work:
#:
#: - **Trailing only.**  The id ends the subject.  ``Re: Invoice 12345 for August`` has a number in
#:   the middle and is not a code; every real subject puts the id last.
#: - **Exactly eight characters.**  Every CSP code seen in production is eight -- ``43770001``,
#:   ``41570001``, the lettered ``C7728001``.  ``_SUBJECT_CODE`` allows four or more, which here
#:   would promote a bare year or a short ticket number.  A future seven-character id would be
#:   missed and logged ``no_csp_code``: visible, retried, and harmless, which is the failure
#:   direction to prefer on this path.
#: - **At least one digit**, so a trailing eight-letter word is not an id.
#:
#: The separator set is the one ``_SEPARATORS`` already documents for labels -- colon, hyphen, and
#: the dashes autocorrect substitutes -- plus whitespace and start-of-string.
_SUBJECT_CODE_FALLBACK: Final = re.compile(
    r"(?:\A|[\s:_\-\u2013\u2014])(?=[A-Za-z0-9]*\d)([A-Za-z0-9]{8})\s*\Z"
)


def _subject_code_fallback(subject: str) -> str | None:
    """The CSP code from a subject that does not follow the underscore shape, or ``None``.

    CSP 43770001 arrived as ``Re: Activate: 43770001`` with **no** ``Eko Code`` label anywhere in
    the body, so the subject was the only source in the mail and ``parse_subject`` -- which splits
    on ``_`` -- could not see it.  It logged ``no_csp_code`` every fifteen minutes from 2026-08-18
    while a complete, approved request went unprovisioned.  CSP 38670001 was the same week's other
    casualty and needed ``_inline_csp_code`` instead; between them the two fallbacks cover a code
    that reaches us in the subject or in a wrapped body, which is every shape seen so far.

    **This returns a code and never a partner name, and it is not part of ``parse_subject``.**
    Widening the separators ``parse_subject`` *splits* on was the tempting fix and is the one that
    reintroduces the CSP 24190001 incident: the subject's own boilerplate slides into the "token
    before the code" position and becomes the partner name, which ``_username_parts`` reduced to
    the 3scale username ``Re.Request`` -- created for real, against a live tenant, and unrepeatable
    once INV-2 has burnt the code.  Living outside ``parse_subject`` means that function's contract
    is untouched and the guard cannot be reached from here at all.

    ``parse_approval`` consults this **after** both body sources, so it is purely additive: it can
    only turn a ``no_csp_code`` skip into a request, never change a code that already parsed.

    A wrong id is caught downstream rather than acted on: ``MysqlClient.resolve_csp`` raises
    ``QuarantineError`` when ``ekocsp`` has no row for the code, so the worst case is a quarantined
    mail asking for a human, not a credential mail to a stranger.

    **The known false positive is an eight-digit date**: ``Re: payment of 20260821`` reads as the
    code ``20260821``.  Left in rather than patterned out, because every real code so far also ends
    in ``001`` and encoding *that* would be fitting the rule to a 22-mail sample -- the first
    partner numbered ``...002`` would then go unprovisioned silently.  Two things already have to
    hold before this pattern is even consulted: the mail is from the approval sender, and
    ``looks_like_approval`` passed on its topmost block.  A dated subject that clears both, and
    names a code ``ekocsp`` also happens to hold, is the only way through -- and that is a
    quarantine, not a send.
    """
    match = _SUBJECT_CODE_FALLBACK.search(normalise(subject))
    return match.group(1).upper() if match else None


def _note(sink: list[str] | None, reason: str) -> None:
    """Record why this mail was refused, for a caller that has to store the answer.

    The reasons already went to the log at each ``return None`` below, which was enough while a
    human read the log.  The intake ledger has to persist them, and reconstructing a reason from a
    log line means either parsing formatted text or installing a handler to eavesdrop on this
    module -- both of which break the moment a message is reworded.  An explicit sink costs one
    line per refusal and cannot drift out of sync with what actually happened.
    """
    if sink is not None:
        sink.append(reason)


def parse_approval(
    message: IncomingMessage,
    *,
    expected_sender: str,
    body_html: str | None = None,
    reasons: list[str] | None = None,
) -> ApprovalRequest | None:
    """Parse ``message`` into an ``ApprovalRequest``, or return ``None`` if it is not one.

    Returns ``None`` (caller logs at INFO) when the sender is wrong, the structure does not look
    like an approval, or a required field is absent.  Raises ``QuarantineError`` only for genuine
    ambiguity: two sources naming different CSP codes.

    ``reasons``, when given, is appended to with a stable machine-readable slug for whichever
    refusal fired.  It stays optional so every existing caller and test is unaffected; the pipeline
    passes one so the intake ledger can say *why* a mail was unreadable rather than only that it
    was.  Slugs are part of this function's contract -- ``cli status`` and the ledger both key off
    them, so renaming one is a breaking change, not a tidy-up.
    """
    if message.from_addr.lower() != expected_sender.lower():
        log.info(
            "ignoring message from an unexpected sender",
            extra={"event": "ignored", "reason": "sender_mismatch"},
        )
        _note(reasons, "sender_mismatch")
        return None

    body = topmost_block(normalise(message_text(message.body_text, body_html)))

    if not looks_like_approval(body):
        log.info(
            "message from the approval sender does not match the approval structure",
            extra={"event": "ignored", "reason": "structure_mismatch"},
        )
        _note(reasons, "structure_mismatch")
        return None

    subject_info = parse_subject(message.subject)
    # ``find_label`` first, the inline scan behind it.  The label *is* the form and it recovers a
    # code written as prose ("Eko Code: user code 40790001"); the inline scan is what survives the
    # form arriving **line-wrapped**.  CSP 38670001 is the case: the sender's client rendered
    # ``Email for Credentials - yashjoshi29@gmail.com <yashjoshi29@gmail.com>Eko`` / ``Code-
    # 38670001``, welding ``Eko`` to the end of one line and starting the next with ``Code-``, so
    # no single line carried the label and ``find_label`` -- which reads line by line -- saw
    # nothing.  The subject was ``Re: YASH ARVIND JOSHI - YASH ARVIND JOSHI-38670001``, hyphens
    # where ``parse_subject`` needs underscores, so there was no third source either and a real
    # approval sat unparsed for two days.  ``parse_whitelist_request`` has read the inline shape
    # since it was written; only this path was missing it.
    body_code_raw = _parse_csp_code(find_label(body, "eko_code")) or _inline_csp_code(body)
    body_code = body_code_raw.upper() if body_code_raw else None

    # Last, and deliberately last: a subject that does not use the underscore shape.  This ranks
    # below both body sources on purpose.  ``subject_info.csp_code`` outranks the body because the
    # underscore layout identifies its token unambiguously; ``_subject_code_fallback`` has no
    # layout behind it, so letting it outrank a labelled ``Eko Code`` would mean a subject ending
    # in an eight-digit date could override the correct id -- and because the two would then
    # disagree, the mail would quarantine on the cross-check rather than provision.  Running it
    # only when nothing else found a code makes it purely additive: it can rescue CSP 43770001,
    # and it cannot change the outcome of any mail that already parsed.
    csp_code = subject_info.csp_code or body_code or _subject_code_fallback(message.subject)
    if not csp_code:
        # WARNING, not INFO: the body carried an approval marker, so this mail was MEANT to
        # provision someone. A silent skip loses a real request -- most likely a label spelled a
        # way LABEL_ALIASES does not know, or a quote boundary that cut too early.
        log.warning(
            "approval mail carries no CSP/Eko id in the subject or the body -- skipped",
            extra={"event": "skipped_incomplete", "reason": "no_csp_code"},
        )
        _note(reasons, "no_csp_code")
        return None

    # The other source, kept only for the cross-check. Equal values are collapsed to None so a
    # single code echoed in both places is not mistaken for two independent confirmations.
    other_code = body_code if subject_info.csp_code else None
    if other_code == csp_code:
        other_code = None

    credential_email = find_label(body, "credential_email")
    if not credential_email:
        log.warning(
            "approval mail carries no credential address -- skipped, nothing to address the "
            "draft to",
            extra={"event": "skipped_incomplete", "reason": "no_credential_email"},
        )
        _note(reasons, "no_credential_email")
        return None

    credential_email = _parse_credential_email(credential_email)
    if credential_email is None:
        # Deliberately fatal, and deliberately *before* the model: pydantic would refuse this too,
        # but as an opaque "value is not a valid email address" that reads like any other drift.
        # This one needs a human to say which address gets the keys.
        #
        # This was the one refusal in this function that logged nothing at all -- it returned in
        # silence and the mail vanished. Found while wiring the ledger.
        log.warning(
            "approval mail's credential address is unreadable -- skipped",
            extra={"event": "skipped_incomplete", "reason": "credential_email_unreadable"},
        )
        _note(reasons, "credential_email_unreadable")
        return None

    # Three sources, most specific first; an empty result is not fatal here.  ``ekocsp.DisplayName``
    # is the last resort and it lives behind the DB_LOOKUP stage, which PARSE cannot reach -- so
    # "no name in the mail" is carried forward as an empty string rather than refused, and
    # ``DerivedIdentity.from_sources`` fills it.  See ``_org_name_from_subject``.
    org_name = find_label(body, "org_name") or _org_name_from_subject(subject_info) or ""
    if not org_name:
        log.info(
            "approval mail names no organisation in the body or the subject -- deferring to "
            "ekocsp.DisplayName at DB_LOOKUP",
            extra={"event": "org_name_deferred_to_db", "csp_code": csp_code},
        )

    partner_name = subject_info.partner_name or org_name

    try:
        return ApprovalRequest(
            csp_code=csp_code,
            eko_code=other_code,
            partner_name_from_subject=partner_name,
            org_name_from_mail=org_name,
            credential_email=credential_email,
            developer_name=find_label(body, "developer_name") or "",
            developer_email=_parse_developer_email(find_label(body, "developer_email")),
            developer_phone=find_label(body, "developer_phone") or "",
            # pydantic coerces the strings to IP objects; mypy only sees the declared type.
            indian_ips=_parse_ips(find_label(body, "indian_ips")),  # type: ignore[arg-type]
            services=find_label(body, "services") or "",
            language=find_label(body, "language") or "",
            message=message,
        )
    except QuarantineError:
        raise
    except ValueError as e:
        # A malformed address or IP is drift, not ambiguity: log and skip rather than crash the
        # whole poll cycle over one bad mail.
        log.warning(
            "approval mail failed validation -- skipped",
            extra={
                "event": "skipped_incomplete",
                "reason": "validation_failed",
                "detail": str(e)[:400],
            },
        )
        _note(reasons, "validation_failed")
        return None


#: The intent marker for a whitelist request, and the only thing that opens this path.
#:
#: Required in every case, labelled field or not. Without it, a mail that merely *contains* an IP --
#: a pasted error, a callback URL, a server address in a support thread -- would be read as a
#: request to grant that IP access to the API. This is what separates "this mail mentions an
#: address" from "somebody is asking us to allow it", and it is the whole safety argument for a
#: path that writes to a live access control unattended.
#:
#: **Matched against the subject as well as the body.** These arrive titled *"Regarding IP
#: whitelisting"* or *"Regarding whitelisting of IP address at Eko"* with the address alone in the
#: body, so a body-only check would refuse the exact shape this parser was written for. Subject and
#: body are searched as one string; either carrying the marker is enough.
#:
#: **No subject is fixed and none is assumed.** The three alternatives, in widening order of risk:
#:
#: 1. ``whitelist`` in every spelling seen -- ``white list``, ``white-listing``, ``whitelisted``.
#:    This covers every real subject so far.
#: 2. ``allowlist``, the same word in modern spelling. Free: it is a synonym, so it carries no risk
#:    the first alternative does not.
#: 3. A verb **adjacent to the word IP** -- *"please add our IP"*, *"IP registration request"*.
#:    Adjacency is doing the work: an unanchored ``add`` would match *"please add the following
#:    details"* in any mail. This is the only alternative that admits phrasings nobody has sent
#:    yet, and it is bounded by the other three requirements (internal sender, a CSP code, an
#:    address that parses) plus the fact that re-adding an IP already present is a no-op.
#:
#: A mail matching none of them is refused and lands in the intake ledger for a human. That is the
#: designed outcome, not a shortfall: silence costs one manual whitelist, a wrong fire grants API
#: access to an address nobody vetted.
_WHITELIST_INTENT: Final = re.compile(
    r"\b(?:white|allow)[\s_-]?list(?:s|ed|ing)?\b"
    r"|\b(?:add|register|enable|permit|allow|configure)\w*\s+"
    r"(?:the\s+|our\s+|this\s+|below\s+|following\s+|new\s+|these\s+){0,2}ips?\b"
    r"|\bips?\s+(?:address\w*\s+)?(?:addition|registration|whitelist\w*)\b",
    re.IGNORECASE,
)

#: An IPv4 literal anywhere in the text.
#:
#: **The guards are ``(?<![\\d.])`` and ``(?![\\d.])``, not ``\\b``, and the difference was a real
#: wrong address.** A word boundary sits between a digit and a dot, so ``\\b…\\b`` happily matches
#: ``1.2.3.4`` *inside* ``1.2.3.4.5`` -- and this feeds a live API allowlist, so the failure is not
#: a dropped request but a filter granting access to an address nobody asked for. Excluding a
#: neighbouring dot is what makes the match the whole token.
#:
#: Shape only past that: ``ip_address`` does the validating, so ``999.1.1.1`` is caught there
#: rather than by a cleverer pattern here.
_BARE_IPV4: Final = re.compile(r"(?<![\d.])\d{1,3}(?:\.\d{1,3}){3}(?![\d.])")

#: A CSP code written **inside a sentence** rather than as a form field.
#:
#: ``find_label`` reads the approval form: a label at the start of a line, then a separator. A
#: follow-up is typed by hand and does not follow that layout -- *"kindly whitelist 103.50.60.10 for
#: Eko Code 41930001"* is the real shape, and every test written against the form's layout missed
#: it. Same lesson the corpus modules record: *the tidy notation was described and real mail is not
#: tidy.*
#:
#: **The label words are still required**, exactly as ``docs.find_codes_in`` requires them: a bare
#: 8-digit run in a support mail is far more often an amount, a transaction id or a phone number
#: than a CSP code, and this decides whose allowlist gets written to.
_INLINE_CSP_CODE: Final = re.compile(
    r"\b(?:eko|csp)[\s_-]*(?:code|id)\b\s*[:\-–—]?\s*([A-Za-z0-9]{4,})",
    re.IGNORECASE,
)


def parse_whitelist_request(
    message: IncomingMessage,
    *,
    expected_sender: str,
    body_html: str | None = None,
    reasons: list[str] | None = None,
) -> WhitelistRequest | None:
    """A follow-up mail asking for an IP to be added to an account that is already live.

    **The case this exists for.** A partner has no IP ready at onboarding, so the approval mail
    carries no ``Indian IP`` line and the account goes live with no Referrer Filters. Weeks later
    they send one. Until now that mail reached nothing: :func:`parse_approval` refuses it for
    ``no_credential_email``, and even had it parsed, ``_process_parsed`` returns
    ``ALREADY_PROCESSED`` because the CSP row is ``COMPLETED``. Both refusals are correct; they just
    leave the work to a human.

    **This is a separate function, not a relaxation of** :func:`parse_approval`, **and the two must
    never both claim a mail.** The disambiguator is the credential address: a mail carrying one *is*
    the approval form (see ``_APPROVAL_FORM_LABELS``) and is refused here outright. That check runs
    on the topmost block, so a follow-up that quotes the original approval underneath is still read
    as a whitelist request -- which is exactly the shape these arrive in.

    Four requirements, all of them:

    1. the sender is the approval sender -- the same trust as an approval mail, and the reason this
       may act without a human reading it first;
    2. the word *whitelist* appears, **in the subject or the body** (:data:`_WHITELIST_INTENT`).
       The real ones are titled *"Regarding IP whitelisting"* and say almost nothing else;
    3. a CSP code, from the subject or the body;
    4. at least one address that parses.

    IPs come from the ``Indian IP`` label when there is one and from a scan of the topmost block
    when there is not, because a hand-typed follow-up usually just writes the address into a
    sentence. The scan is only reachable behind requirement 2.
    """
    if message.from_addr.lower() != expected_sender.lower():
        _note(reasons, "sender_mismatch")
        return None

    body = topmost_block(normalise(message_text(message.body_text, body_html)))

    if find_label(body, "credential_email") is not None:
        # An approval mail. `parse_approval` owns it, and letting both parsers fire on one message
        # would run a partner through two different paths -- one of which creates 3scale accounts.
        _note(reasons, "is_an_approval_mail")
        return None

    # Subject *and* body: the real ones are titled "Regarding IP whitelisting" and carry nothing in
    # the body but the address, so a body-only check would refuse the shape this exists for.
    if not _WHITELIST_INTENT.search(f"{message.subject}\n{body}"):
        _note(reasons, "not_a_whitelist_request")
        return None

    subject_info = parse_subject(message.subject)
    # Three sources, most structured first. The inline scan is last and exists because these mails
    # are typed by hand and mostly do not use the form's layout at all.
    body_code = _parse_csp_code(find_label(body, "eko_code")) or _inline_csp_code(body)
    body_code = body_code.upper() if body_code else None
    if subject_info.csp_code and body_code and subject_info.csp_code != body_code:
        # The same cross-check `ApprovalRequest._codes_agree` makes, and for a sharper reason here.
        # These arrive as replies on an OLD thread -- often the partner's approval thread, or worse,
        # somebody else's -- so the subject carries whatever code that thread started with while
        # the body names the partner actually asking. Subject-wins used to settle it silently and
        # add the IP to the wrong partner's live allowlist. Refused rather than quarantined: there
        # is no state row to park (whitelisting has none), and the intake ledger records the slug
        # for a human, which is what a quarantine would have asked for anyway.
        log.warning(
            "whitelist request names two different CSP codes -- refusing to guess whose "
            "allowlist this is",
            extra={
                "event": "skipped_incomplete",
                "reason": "csp_code_mismatch",
                "subject_code": subject_info.csp_code,
                "body_code": body_code,
            },
        )
        _note(reasons, "csp_code_mismatch")
        return None
    csp_code = subject_info.csp_code or body_code
    if not csp_code:
        # WARNING like the approval equivalent: the mail asked for something specific and we cannot
        # tell whose account it is about. That is a lost request, not noise.
        log.warning(
            "whitelist request names no CSP/Eko id in the subject or the body -- skipped",
            extra={"event": "skipped_incomplete", "reason": "no_csp_code"},
        )
        _note(reasons, "no_csp_code")
        return None

    ips = _parse_ips(find_label(body, "indian_ips")) or _ips_in_text(body)
    if not ips:
        log.warning(
            "whitelist request carries no readable IP address -- skipped",
            extra={
                "event": "skipped_incomplete",
                "reason": "no_ip",
                "csp_code": csp_code,
            },
        )
        _note(reasons, "no_ip")
        return None

    try:
        return WhitelistRequest(
            csp_code=csp_code,
            ips=ips,  # type: ignore[arg-type]
            message=message,
        )
    except ValueError as e:
        log.warning(
            "whitelist request failed validation -- skipped",
            extra={
                "event": "skipped_incomplete",
                "reason": "validation_failed",
                "detail": str(e)[:400],
            },
        )
        _note(reasons, "validation_failed")
        return None


def _inline_csp_code(text: str) -> str | None:
    r"""A CSP code named inside a sentence, or ``None``.

    Only ever a fallback behind ``find_label``, and it runs through ``_parse_csp_code`` so the same
    shape rule applies to both routes -- an alphanumeric id with at least one digit, which is what
    keeps ``Eko Code: TBD`` out.

    Both parsers use it.  ``parse_whitelist_request`` always has, for the hand-typed follow-up with
    no form at all; ``parse_approval`` gained it for CSP 38670001, where the form *was* present but
    line-wrapped across the label.  ``[\s_-]*`` between the two label words is what carries that
    case: ``\s`` matches the newline, so ``...>Eko\nCode- 38670001`` reads as ``Eko Code``.
    """
    for match in _INLINE_CSP_CODE.finditer(text):
        code = _parse_csp_code(match.group(1))
        if code:
            return code
    return None


def _ips_in_text(text: str) -> tuple[str, ...]:
    """Every IPv4 literal in the text, de-duplicated, order preserved.

    The fallback for a hand-typed follow-up -- *"Please whitelist 103.50.60.10 for Eko code
    41930001"* -- which has no label to read. Only reachable once
    :data:`_WHITELIST_INTENT` has matched, which is what stops it harvesting addresses out of a
    pasted stack trace.

    Shape-matched then validated, so ``999.1.1.1`` and a version string like ``1.2.3.4.5`` are
    rejected here rather than reaching 3scale.
    """
    seen: list[str] = []
    for token in _BARE_IPV4.findall(text):
        try:
            ip_address(token)
        except ValueError:
            continue
        if token not in seen:
            seen.append(token)
    return tuple(seen)


def _org_name_from_subject(subject_info: SubjectInfo) -> str | None:
    """The partner name out of the subject, used when the body names no organisation.

    ``Organization Name`` was a required field until 2026-08-14, when the sender's template
    dropped it: the approval now carries only a credential address and an ``Eko Code``.  Nothing
    downstream stopped needing the value -- 3scale's Organization/Group Name field has to be
    filled -- so every mail in the new template would have been refused as ``no_org_name`` at the
    last step before provisioning.

    The subject is the *middle* of three sources, and not a guess: its shape is
    ``… Account_<PARTNER NAME>_<CODE>`` and the middle token is what the onboarding team types as
    the partner.  ``parse_subject`` refuses to read the subject's own boilerplate as a name when
    the token is missing (CSP 24190001), so this returns ``None`` rather than
    ``Re: Request to Activate Account``.

    Returning ``None`` is no longer the end of the road, and that is the point.  A two-token
    subject -- ``Re: MERIDIAN CERTIFICATION SERVICES PRIVATE LIMITED_41930001``, real, 2026-08-14 --
    holds the name in the position the 24190001 guard cannot trust, so this yields nothing and
    ``DerivedIdentity.from_sources`` falls through to ``ekocsp.DisplayName``, which for that code
    reads ``MERIDIAN CERTIFICATION SERVICES PRIVATE LIMITED`` exactly.  Loosening the guard to read
    that subject was the alternative and it is the worse one: it would trade a name the DB already
    holds for a rule that has to distinguish a company from boilerplate by shape alone.

    The label still wins where it is present.  Where it is not, the fallback is logged, because
    "the mail named the organisation", "we took the subject's word for it" and "the DB named it"
    are different facts about an account that INV-2 forbids re-creating.
    """
    if not subject_info.partner_name:
        return None
    log.info(
        "approval mail carries no Organization Name -- using the partner name from the subject",
        extra={
            "event": "org_name_from_subject",
            "org_name": subject_info.partner_name,
        },
    )
    return subject_info.partner_name


def _parse_developer_email(value: str | None) -> str | None:
    """Keep the first address when ``Developer Mail ID`` lists several, and log the rest.

    Same failure as ``_parse_ips``, on a different field.  CSP 42200001 (Vertisoft Technologies)
    arrived with two developers -- ``rohitkumarmehta6@gmail.com,deepakkhanna6@gmail.com`` -- which
    is not drift but a normal shape: one onboarding, two people integrating.  ``EmailStr`` rejected
    the pair, and because model validation is all-or-nothing that took down the *whole*
    ``ApprovalRequest``.  The mail read as ``IGNORED: not an approval mail`` with no state row and
    no alert, and an hourly cron would have repeated that eleven times a day forever.

    Losing the request over this field is the part that makes no sense: ``developer_email`` is
    optional on the model and read by nothing downstream -- not the credential draft, not the
    reply-all, not the whitelist.  The credential recipient comes from ``Mail ID for Credential``
    (decision D9), which for 42200001 was a single unambiguous address.  So a second developer must
    not be able to block a complete, approved request.

    Only the *separator* is forgiving.  A single malformed address stays fatal, because that is a
    genuine "this mail is not what we think it is" signal and nothing here is trying to weaken it.

    The comma split this used to do was too narrow to hold that line.  CSP 24190001 arrived as
    ``Developer Mail ID:* jai.kiranm@gmail.com <jai.kiranm@gmail.com>`` -- a leading emphasis
    mark and one address hyperlinked by the sender's mail client, so no comma anywhere.  The whole
    string went to ``EmailStr``, which refused it on the space before the ``@``, and an approved
    request with an unambiguous credential recipient was dropped as unparseable.  It now reads
    address-shaped tokens via ``_addresses_in``, the same way the credential field always has.
    """
    if not value:
        return None
    addresses = _addresses_in(value)
    if not addresses:
        # No address-shaped token at all: hand the raw value to the model so a genuinely malformed
        # single address still fails validation, exactly as before.
        return value
    if len(addresses) > 1:
        log.warning(
            "developer mail id lists several addresses -- keeping the first",
            extra={
                "event": "developer_email_multiple",
                "kept": addresses[0],
                "dropped": addresses[1:],
            },
        )
    return addresses[0]


#: A CSP/Eko id as it appears inside the body label: alphanumeric, at least one digit.  Same shape
#: as ``_SUBJECT_CODE``, applied to body text.  See ``_parse_csp_code``.
_BODY_CODE: Final = re.compile(r"\b(?=[A-Za-z0-9]*\d)[A-Za-z0-9]{4,}\b")

#: Words that appear *around* the code in a hand-typed ``Eko Code`` field and are never the code
#: itself.  Checked against the whole matched token, so a real code is never touched.
_CODE_PROSE: Final = frozenset({"user", "code", "eko", "csp", "id", "the", "is", "no", "number"})


def _parse_csp_code(value: str | None) -> str | None:
    """Recover the code from an ``Eko Code`` field that also carries prose.

    Third instance of the bug class ``_parse_ips`` and ``_parse_developer_email`` were written for:
    the field is typed by hand, and the onboarding team writes around it.  CSP 40790001 (Tavora
    Technologies) arrived as ``Eko Code: user code  40790001`` and its subject was ``Re: signed
    pdf`` -- no trailing ``_<CODE>`` token to fall back on -- so the literal string
    ``USER CODE 40790001`` reached the model, failed the CSP-id validator, and took the *whole*
    ``ApprovalRequest`` down.  A complete, approved request was dropped hourly with no state row.

    The rule is deliberately narrow: pull out the code-shaped tokens and keep one only if exactly
    one survives.  **Two different code-shaped tokens return the value untouched**, so validation
    still fails and the mail is skipped -- guessing which of two ids to provision is precisely the
    ambiguity INV-2 exists to prevent, and it would burn a real CSP code on the wrong partner.
    """
    if not value:
        return None
    tokens: list[str] = _BODY_CODE.findall(value)
    candidates = [token for token in tokens if token.lower() not in _CODE_PROSE]
    if len(set(c.upper() for c in candidates)) != 1:
        return value  # nothing recoverable, or genuinely ambiguous: let validation refuse it
    code = candidates[0]
    if code != value.strip():
        log.warning(
            "eko code field carried prose around the id -- kept the id",
            extra={"event": "csp_code_prose_discarded", "kept": code, "raw": value[:120]},
        )
    return code


#: An address list written as prose rather than a comma list -- "a@x.com or b@y.com", "a@x / b@y".
#: Only used to tell "two addresses" from "one malformed address" when reporting.
_EMAIL_IN_TEXT: Final = re.compile(r"[^\s,;/|]+@[^\s,;/|]+\.[A-Za-z]{2,}")

#: Punctuation that wraps an address but is never part of one.  Angle brackets are the load-bearing
#: entry: a rich-text mail client renders a hyperlinked address as ``addr <addr>``, so the raw text
#: names the same person twice and the second copy arrives with a ``<`` welded to its front.
#: The others are the bullets and emphasis marks the onboarding team types around a field value.
_ADDRESS_EDGE_PUNCT: Final = "<>()[]{}\"'*"


def _addresses_in(value: str) -> list[str]:
    """Every distinct address in a free-text field, in the order they were typed.

    Shared by ``_parse_credential_email`` and ``_parse_developer_email`` so both fields read a
    hand-typed address list by exactly the same rule.  They diverged before: the credential field
    already scanned for address-shaped tokens while the developer field only split on commas, so
    ``Developer Mail ID:* a@x.com <a@x.com>`` -- one developer, written once and hyperlinked --
    reached ``EmailStr`` intact and took down the whole ``ApprovalRequest`` (CSP 24190001).

    Stripping ``_ADDRESS_EDGE_PUNCT`` before de-duplicating is what makes ``addr <addr>`` collapse
    to one address rather than two.  Without it the pair survived as ``a@x.com`` and ``<a@x.com``,
    which the credential field then reported as a *dropped* recipient -- a false entry in the very
    ``event=credential_email_multiple`` log that exists to audit who was not written to.
    """
    stripped = (token.strip(_ADDRESS_EDGE_PUNCT) for token in _EMAIL_IN_TEXT.findall(value))
    return list(dict.fromkeys(token for token in stripped if token))


def _parse_credential_email(value: str) -> str | None:
    """The address to send live credentials to.  Keeps the **first** when several are listed.

    ``Mail ID for Credential`` decides who receives live production credentials (decision D9).
    This field was fatal on multiple addresses between 2026-08-07 and 2026-08-08 -- the request was
    skipped and a human asked which address to use.  **The owner reversed that on 2026-08-08:** when
    the field reads ``a@x.com or b@y.com``, take one and carry on.  So this now mirrors
    ``_parse_developer_email``: first wins, the rest are logged.

    "First" means first *in the order the onboarding team typed them*, not sorted -- when somebody
    writes ``primary@x.com or backup@y.com`` the leading address is the one they meant, and an
    alphabetical sort would silently prefer ``backup``.

    What this costs, recorded because it is no longer visible in the log as a refusal: with
    ``ALLOW_EMAIL_SEND=1`` the pipeline now mails a partner's live API credentials to an address
    picked by position, unattended, with nobody reading the mail first.  A dropped-address WARNING
    is the only trace.  Grep ``event=credential_email_multiple`` to audit who was *not* written to.

    Two cases are not multiplicity at all:

    - **the same address written twice** (``a@x.com or a@x.com``) names one recipient, so it
      collapses to that address without a WARNING -- nothing was dropped.
    - **no address-shaped token at all** returns the value untouched, so a single malformed address
      still fails validation exactly as before.  Nothing here weakens that signal.
    """
    ordered = _addresses_in(value)
    if len(ordered) > 1:
        log.warning(
            "credential address field names several addresses -- keeping the first, per the "
            "owner's 2026-08-08 decision",
            extra={
                "event": "credential_email_multiple",
                "kept": ordered[0],
                "dropped": ordered[1:],
            },
        )
        return ordered[0]
    if len(ordered) == 1 and ordered[0] != value.strip():
        log.info(
            "credential address field carried extra text -- kept the single address",
            extra={"event": "credential_email_collapsed", "kept": ordered[0]},
        )
        return ordered[0]
    return value


#: A token that is plainly an attempt at an address: only the characters an IPv4/IPv6 address (or a
#: CIDR range) can contain, **and** at least one digit **and** a ``.`` or ``:``.  Used to tell a
#: *typo'd* address (kept, so validation still fails) from prose (discarded).  See ``_parse_ips``.
#:
#: The digit-and-separator requirement arrived with whitespace splitting.  While the field was split
#: on commas alone, prose reached this test as one long phrase and failed it on its first space.
#: Split into words, English is full of tokens made only of hex letters -- ``a``, ``add``, ``be``,
#: ``face``, ``dead`` -- and every one of them would have been "kept as a typo", failing validation
#: and dropping a complete approval over ``Indian IP: 103.1.1.1 (will add a second)``.
_ADDRESS_SHAPED: Final = re.compile(r"(?=[^\d]*\d)(?=[^.:]*[.:])[0-9a-fA-F.:/]+")

#: Separators between addresses in a hand-typed ``Indian IP`` field.
#:
#: Commas alone until 2026-09-24, and every other way people write a list was discarded as prose:
#: ``103.1.1.1 / 103.2.2.2``, ``103.1.1.1 103.2.2.2``, ``103.1.1.1 and 103.2.2.2`` and
#: ``103.1.1.1; 103.2.2.2`` all came back as *no IPs*, and the partner was provisioned with no
#: Referrer Filters and only a WARNING to say so.
#:
#: **A ``/`` is a separator only when it is not the ``/24`` of a CIDR range.**  ``103.1.1.0/24``
#: split on the slash would whitelist the single address ``103.1.1.0`` and discard ``24`` as prose
#: -- silently granting less than was asked, in a field this service writes to a live allowlist.
#: Kept whole instead, it is address-shaped and not an address, so validation refuses the request
#: and a human decides, which is the rule for a typo'd address too.
_IP_SEPARATORS: Final = re.compile(r"(?:[,;\s]|/(?!\d{1,2}(?![\d.])))+|\band\b", re.IGNORECASE)

#: Punctuation typed around a value in the field and never part of an address.  One trailing ``.``
#: is removed separately, for the sentence that ends on an address -- ``Indian IP: 103.1.1.1.`` --
#: where the stop is the typist's and not a fifth octet.  Only one: ``1.2.3.4..`` stays a typo.
_IP_EDGE_PUNCT: Final = "()[]{}<>\"'*"


def _parse_ips(value: str | None) -> tuple[str, ...]:
    """Split a hand-typed IP list, discarding tokens that are not addresses.

    The field is filled by hand and the onboarding team sometimes writes prose into it.  CSP
    41730001 arrived with ``Indian IP: *(Whats this ??)*`` -- an operator asking what the field
    meant.  Because the model validates ``indian_ips`` as ``IPvAnyAddress``, one such token failed
    validation for the *whole* ``ApprovalRequest``, and the mail was dropped as ``IGNORED``: no
    state row, no alert, no retry.  A complete, approved request disappeared silently.

    So a non-address token is discarded rather than fatal.  It is logged at WARNING with the
    discarded text, because "no IPs in the mail" and "the IP field held something we threw away"
    must not look the same in the log -- the second means nobody has yet decided whether this
    partner needs Referrer Filters, and the run will provision without them.

    Separated by anything in ``_IP_SEPARATORS`` -- commas, semicolons, whitespace, ``and``, and a
    ``/`` that is not a CIDR suffix -- because only the comma was ever honoured and a list written
    any other way lost every address in it.

    **Only for a field that is nothing but addresses.**  Where the wider split finds prose too, the
    field is read by the comma rule exactly as before.  ``103.50.61.94 (uat) prod ip we will share
    later`` (CSP 43770001) would otherwise have whitelisted the UAT address alone -- and a Referrer
    Filter *restricts* the key, so the partner's production traffic would have been locked to an
    address the same line says is not production.  Unfiltered, with the WARNING below, is what that
    mail always produced; whether such a field should stop for a person is an owner decision.
    """
    if not value:
        return ()
    kept, discarded = _classify_ips(_IP_SEPARATORS.split(value))
    if discarded:
        kept, discarded = _classify_ips(value.split(","))
    if discarded:
        log.warning(
            "discarded unparseable entries from the Indian IP field",
            extra={"event": "ip_field_discarded", "discarded": discarded, "kept": len(kept)},
        )
    return tuple(kept)


def _classify_ips(parts: list[str]) -> tuple[list[str], list[str]]:
    """``(kept, discarded)`` for the pieces of one IP field."""
    tokens: list[str] = []
    for part in parts:
        token = part.strip().strip(_IP_EDGE_PUNCT).removesuffix(".").strip(_IP_EDGE_PUNCT)
        if token:
            tokens.append(token)
    kept: list[str] = []
    discarded: list[str] = []
    for token in tokens:
        try:
            ip_address(token)
        except ValueError:
            # Only prose is discarded.  An address-shaped token that fails to parse -- say
            # ``999.999.999.999`` -- is a typo in something somebody *meant* as a whitelist entry,
            # and dropping it would provision a partner without the filter they asked for.  It is
            # kept, so the model's validation still fails and the request is not silently
            # half-honoured.  A test pins ``999.999.999.999`` to the fatal path for this reason.
            if _ADDRESS_SHAPED.fullmatch(token):
                kept.append(token)
            else:
                discarded.append(token)
        else:
            kept.append(token)
    return kept, discarded
