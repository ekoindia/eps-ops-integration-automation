from __future__ import annotations

import pytest

from eko_provision.errors import QuarantineError
from eko_provision.gmail.parser import (
    SubjectInfo,
    _inline_csp_code,
    _subject_code_fallback,
    find_label,
    looks_like_approval,
    normalise,
    parse_approval,
    parse_subject,
    parse_whitelist_request,
    strip_html,
    topmost_block,
)
from eko_provision.models import IncomingMessage

SENDER = "onboarding.teamsupport@eko.co.in"

SPEC_BODY = """Dear Team,
I have approved this account for the credentials
Developer details for further processing:
Developer Name:  Ronak Singh Rathore
Developer Mail ID:  ronakrathorek85@gmail.com
Developer Number:  7000019923
Indian IP:  217.50.60.252 , 217.50.61.67
Organization Name: Zentro Fintech
Mail ID for Credential:  ronakrathorek85@gmail.com
Services Integrated With:  BBPS
Programming Language:  php
Eko Code: 41570001
"""

SPEC_SUBJECT = "Re: Request to Activate Account_ZENTRO FINTECH PRIVATE LIMITED_41570001"

# The other real shape: a lettered id under a differently-spelled label, and fewer fields.
SHARVIN_BODY = """Dear Team,
I have approved this account for the credentials
EKO id : C7728001
mail for the credentials: sharvin.parcelpay@gmail.com
Organization Name: Sharvin Gaurav Software (OPC) PVT LTD
"""

SHARVIN_SUBJECT = (
    "Re: Request to Activate Account_SHARVIN GAURAV SOFTWARE (OPC) PVT LTD_C7728001"
)

#: The template onboarding sends as of 2026-08-14, verbatim.  Three changes at once, and each one
#: on its own was fatal: the separator is `-` rather than `:`, `Mail ID for Credential` is now
#: `Email for Credentials`, and `Organization Name` is not sent at all.
BRIGHTPATH_SUBJECT = "Request to Activate Account_BRIGHTPATH ADVISORY SERVICES_24480001"

BRIGHTPATH_BODY = """Hi @sales engineer

I have approved this account for the credentials

Email for Credentials - rakesh@brightpath.in
Eko Code- 24480001
"""


def _msg(subject: str, body: str, sender: str = SENDER) -> IncomingMessage:
    return IncomingMessage(
        message_id="m1",
        thread_id="t1",
        rfc822_message_id="<abc@mail.example.com>",
        from_addr=sender,  # type: ignore[arg-type]
        to=("eps.support@eko.co.in",),
        subject=subject,
        body_text=body,
    )


# -- normalise / html --------------------------------------------------------------------------


def test_normalise_folds_nbsp_and_crlf() -> None:
    assert normalise("a b\r\nc") == "a b\nc"


def test_normalise_folds_zero_width_characters() -> None:
    """These survive a copy-paste out of a rich-text editor and break naive label matching."""
    assert "​" not in normalise("Eko​ Code: 1")


def test_strip_html_recovers_line_structure() -> None:
    html = "<div>Dear Team,</div><div>Eko Code: 41570001</div><style>p{color:red}</style>"
    text = strip_html(html)
    assert "Dear Team," in text
    assert "Eko Code: 41570001" in text
    assert "color:red" not in text


def test_strip_html_handles_br_and_entities() -> None:
    assert "A & B" in strip_html("A &amp; B<br>next")


# -- quoted history ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    "boundary",
    [
        "On Mon, 3 Aug 2026 at 10:00, Someone <a@b.com> wrote:",
        "-----Original Message-----",
        "--------- Forwarded message ---------",
        "________________________________",
        "From: Someone <a@b.com>",
        "> quoted line",
    ],
)
def test_topmost_block_cuts_at_every_boundary(boundary: str) -> None:
    text = f"Eko Code: 41570001\n{boundary}\nEko Code: 99999999\n"
    kept = topmost_block(text)
    assert "41570001" in kept
    assert "99999999" not in kept


def test_reading_the_wrong_occurrence_would_provision_the_wrong_company() -> None:
    """The failure this guard prevents: a reply carrying an earlier partner's labels."""
    text = SHARVIN_BODY + "\nOn earlier date, someone wrote:\n" + SPEC_BODY
    body = topmost_block(text)
    assert find_label(body, "eko_code") == "C7728001"
    assert find_label(body, "credential_email") == "sharvin.parcelpay@gmail.com"


# -- label matching ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    "line",
    [
        "Eko Code: 41570001",
        "eko code:41570001",
        "EKO CODE :  41570001",
        "EKO id : 41570001",
        "  Eko    Code  :  41570001  ",
        "CSP Code: 41570001",
    ],
)
def test_eko_code_alias_and_spacing_tolerance(line: str) -> None:
    assert find_label(line, "eko_code") == "41570001"


@pytest.mark.parametrize(
    "line",
    [
        "Mail ID for Credential: a@b.com",
        "mail for the credentials: a@b.com",
        "MAIL ID FOR CREDENTIALS:a@b.com",
        "Credential Mail ID : a@b.com",
    ],
)
def test_credential_email_alias_tolerance(line: str) -> None:
    assert find_label(line, "credential_email") == "a@b.com"


# -- the 2026-08-14 template: "-" for ":", and no Organization Name ------------------------------


def test_the_current_template_parses() -> None:
    request = parse_approval(_msg(BRIGHTPATH_SUBJECT, BRIGHTPATH_BODY), expected_sender=SENDER)
    assert request is not None
    assert request.csp_code == "24480001"
    assert request.credential_email == "rakesh@brightpath.in"
    assert request.org_name_from_mail == "BRIGHTPATH ADVISORY SERVICES"
    assert request.partner_name_from_subject == "BRIGHTPATH ADVISORY SERVICES"


def test_the_current_template_is_recognised_without_its_opening_sentence() -> None:
    """The structural half has to stand on its own: the opening line has been reworded four times
    already, and it is now the only thing left that says "approval" in prose."""
    body = BRIGHTPATH_BODY.replace("I have approved this account for the credentials\n", "")
    assert looks_like_approval(body)


@pytest.mark.parametrize(
    "line",
    [
        "Eko Code- 24480001",
        "Eko Code - 24480001",
        "Eko Code -- 24480001",
        "Eko Code – 24480001",
        "Eko Code — 24480001",
        "Eko-Code - 24480001",
    ],
)
def test_dash_separator_and_hyphenated_labels(line: str) -> None:
    """A hyphenated label is split at its own hyphen first, so the scan has to keep going to the
    next separator rather than stopping at the first."""
    assert find_label(line, "eko_code") == "24480001"


@pytest.mark.parametrize(
    "line",
    [
        "Email for Credentials - rakesh@brightpath.in",
        "Email for Credential- rakesh@brightpath.in",
        "EMAIL FOR CREDENTIALS  -  rakesh@brightpath.in",
    ],
)
def test_credential_email_dash_separator(line: str) -> None:
    assert find_label(line, "credential_email") == "rakesh@brightpath.in"


def test_a_dash_in_prose_does_not_become_a_label() -> None:
    """What makes admitting "-" safe: the left-hand side must match a field name we already know,
    so the mail's own opening line -- which really does carry a dash -- stays prose."""
    body = "Hi @sales engineer - kindly process this\nEko Code- 24480001\n"
    assert find_label(body, "eko_code") == "24480001"
    assert find_label(body, "org_name") is None
    assert find_label(body, "credential_email") is None


def test_a_dash_inside_a_value_survives() -> None:
    line = "Organization Name: Zentro-Fintech Private Limited"
    assert find_label(line, "org_name") == "Zentro-Fintech Private Limited"


def test_empty_value_reads_as_absent() -> None:
    """'Services Integrated With:' with nothing after it must not become "" masquerading as data."""
    assert find_label("Services Integrated With:   ", "services") is None


def test_missing_label_is_none() -> None:
    assert find_label("nothing here", "org_name") is None


def test_unknown_field_raises() -> None:
    with pytest.raises(KeyError):
        find_label("x", "not_a_field")


def test_first_matching_line_wins() -> None:
    assert find_label("Eko Code: 111111\nEko Code: 222222", "eko_code") == "111111"


# -- subject parsing ---------------------------------------------------------------------------


def test_parse_spec_subject() -> None:
    info = parse_subject(SPEC_SUBJECT)
    assert info.csp_code == "41570001"
    assert info.partner_name == "ZENTRO FINTECH PRIVATE LIMITED"


def test_parse_lettered_code_subject() -> None:
    info = parse_subject(SHARVIN_SUBJECT)
    assert info.csp_code == "C7728001"
    assert info.partner_name == "SHARVIN GAURAV SOFTWARE (OPC) PVT LTD"


def test_parse_subject_without_a_code() -> None:
    info = parse_subject("Re: Request to Activate Account_SOME PARTNER LTD")
    assert info.csp_code is None
    assert info.partner_name == "SOME PARTNER LTD"


def test_parse_subject_with_no_underscores() -> None:
    info = parse_subject("Re: something unrelated")
    assert info.csp_code is None
    assert info.partner_name is None


# -- approval detection ------------------------------------------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        "I have approved this account for the credentials",
        "i have approved the account for the credential",
        "Developer details for further processing:",
    ],
)
def test_approval_markers(text: str) -> None:
    assert looks_like_approval(text) is True


def test_non_approval_text() -> None:
    assert looks_like_approval("Please find the report attached.") is False


# -- end to end --------------------------------------------------------------------------------


def test_parses_the_spec_example() -> None:
    req = parse_approval(_msg(SPEC_SUBJECT, SPEC_BODY), expected_sender=SENDER)
    assert req is not None
    assert req.csp_code == "41570001"
    assert req.credential_email == "ronakrathorek85@gmail.com"
    assert req.org_name_from_mail == "Zentro Fintech"
    assert req.partner_name_from_subject == "ZENTRO FINTECH PRIVATE LIMITED"
    assert req.developer_name == "Ronak Singh Rathore"
    assert req.developer_phone == "7000019923"
    assert [str(ip) for ip in req.indian_ips] == ["217.50.60.252", "217.50.61.67"]
    assert req.services == "BBPS"
    assert req.language == "php"


def test_parses_the_lettered_code_example() -> None:
    """Fewer fields, a lettered id, a different label spelling -- all still actionable."""
    req = parse_approval(_msg(SHARVIN_SUBJECT, SHARVIN_BODY), expected_sender=SENDER)
    assert req is not None
    assert req.csp_code == "C7728001"
    assert req.credential_email == "sharvin.parcelpay@gmail.com"
    assert req.org_name_from_mail == "Sharvin Gaurav Software (OPC) PVT LTD"
    assert req.partner_name_from_subject == "SHARVIN GAURAV SOFTWARE (OPC) PVT LTD"
    assert req.indian_ips == ()
    assert req.developer_name == ""


def test_prose_in_the_ip_field_is_discarded_not_fatal() -> None:
    """CSP 41730001's real body: an operator typed a question into the Indian IP field.

    Before this was handled, the ``IPvAnyAddress`` validation failure took down the whole
    ``ApprovalRequest`` and the mail was dropped as IGNORED -- no state row, no alert, no retry,
    for an otherwise complete and approved request.
    """
    body = SPEC_BODY.replace(
        "Indian IP:  217.50.60.252 , 217.50.61.67", "Indian IP: *(Whats this ??)*"
    )
    req = parse_approval(_msg(SPEC_SUBJECT, body), expected_sender=SENDER)
    assert req is not None
    assert req.csp_code == "41570001"
    assert req.indian_ips == ()
    # Everything else must survive: the point is that one bad field does not lose the request.
    assert req.credential_email == "ronakrathorek85@gmail.com"
    assert req.org_name_from_mail == "Zentro Fintech"


def test_valid_ips_survive_alongside_prose() -> None:
    """A mixed field keeps the addresses and drops only the junk."""
    body = SPEC_BODY.replace(
        "Indian IP:  217.50.60.252 , 217.50.61.67",
        "Indian IP: 217.50.60.252, dunno?, 217.50.61.67",
    )
    req = parse_approval(_msg(SPEC_SUBJECT, body), expected_sender=SENDER)
    assert req is not None
    assert [str(ip) for ip in req.indian_ips] == ["217.50.60.252", "217.50.61.67"]


# -- developer mail id with several addresses ---------------------------------------------------
#: CSP 42200001's real body (Vertisoft Technologies): two developers on one onboarding, so both the
#: mail-id and the phone field carry two comma-separated values.  The credential recipient is a
#: single unambiguous address, which is the whole reason losing this request was wrong.
VERTISOFT_BODY = """Hi @sales engineer
I have approved this account for the credentials.
Developer Name: Rohit kumar, Deepak Keekla
Developer Mail ID: rohitkumarmehta6@gmail.com,deepakkhanna6@gmail.com
Developer Number: 9000056442,8000066920
Indian IP: 66.50.60.63
Organization Name: Vertisoft Technologies
Mail ID for Credential: vertisofttechnologies@gmail.com
Services Integrated With: AEPS
Programming Language: PHP
Eko Code: 42200001
"""

VERTISOFT_SUBJECT = "Re: Request to Activate Account_VERTISOFT TECHNOLOGIES_42200001"


def test_two_developer_addresses_keep_the_request() -> None:
    """CSP 42200001's real body: two developer addresses in one field.

    ``EmailStr`` rejected the pair and model validation is all-or-nothing, so this took down the
    whole ``ApprovalRequest`` -- the mail read as IGNORED with no state row and no alert, for an
    approved request whose credential recipient was never ambiguous.
    """
    req = parse_approval(_msg(VERTISOFT_SUBJECT, VERTISOFT_BODY), expected_sender=SENDER)
    assert req is not None
    assert req.csp_code == "42200001"
    # The field that used to lose the request keeps the first address.
    assert req.developer_email == "rohitkumarmehta6@gmail.com"
    # Everything the pipeline actually depends on survives intact.
    assert req.credential_email == "vertisofttechnologies@gmail.com"
    assert req.org_name_from_mail == "Vertisoft Technologies"
    assert [str(ip) for ip in req.indian_ips] == ["66.50.60.63"]


def test_single_malformed_developer_address_is_still_fatal() -> None:
    """Only the comma split is forgiving.

    A lone unparseable address is a genuine "this mail is not what we think it is" signal, and the
    multi-address fix must not quietly weaken it into a warning.
    """
    body = VERTISOFT_BODY.replace(
        "Developer Mail ID: rohitkumarmehta6@gmail.com,deepakkhanna6@gmail.com",
        "Developer Mail ID: not-an-address",
    )
    assert parse_approval(_msg(VERTISOFT_SUBJECT, body), expected_sender=SENDER) is None


def test_html_only_body_is_parsed() -> None:
    html = (
        "<div>Dear Team,</div><div>I have approved this account for the credentials</div>"
        "<div>EKO id : C7728001</div>"
        "<div>mail for the credentials: sharvin.parcelpay@gmail.com</div>"
        "<div>Organization Name: Sharvin Gaurav Software (OPC) PVT LTD</div>"
    )
    msg = IncomingMessage(
        message_id="m",
        thread_id="t",
        rfc822_message_id="<a@b>",
        from_addr=SENDER,  # type: ignore[arg-type]
        subject=SHARVIN_SUBJECT,
        body_text="",
        to=(),
    )
    req = parse_approval(msg, expected_sender=SENDER, body_html=html)
    assert req is not None
    assert req.csp_code == "C7728001"


def test_forwarded_mail_uses_only_the_topmost_block() -> None:
    body = SHARVIN_BODY + "\n-----Original Message-----\n" + SPEC_BODY
    req = parse_approval(_msg(SHARVIN_SUBJECT, body), expected_sender=SENDER)
    assert req is not None
    assert req.csp_code == "C7728001"
    assert req.credential_email == "sharvin.parcelpay@gmail.com"


# -- the ignore paths: drift must never crash --------------------------------------------------


def test_wrong_sender_is_ignored() -> None:
    assert parse_approval(_msg(SPEC_SUBJECT, SPEC_BODY, "someone@else.com"), expected_sender=SENDER) is None


def test_sender_comparison_is_case_insensitive() -> None:
    msg = _msg(SPEC_SUBJECT, SPEC_BODY, "Onboarding.TeamSupport@EKO.co.in")
    assert parse_approval(msg, expected_sender=SENDER) is not None


def test_non_approval_structure_is_ignored() -> None:
    body = "Dear Team,\nPlease find the monthly report attached.\n"
    assert parse_approval(_msg(SPEC_SUBJECT, body), expected_sender=SENDER) is None


def test_missing_credential_email_is_ignored() -> None:
    body = SHARVIN_BODY.replace("mail for the credentials: sharvin.parcelpay@gmail.com\n", "")
    assert parse_approval(_msg(SHARVIN_SUBJECT, body), expected_sender=SENDER) is None


def test_missing_org_name_falls_back_to_the_subject() -> None:
    """2026-08-14: the sender's template dropped ``Organization Name`` entirely.

    Nothing downstream stopped needing it -- ``DerivedIdentity.from_sources`` quarantines an empty
    org name because 3scale's Organization/Group Name field has to be filled -- so refusing the
    mail would have dropped every approval sent in the new template.
    """
    body = SHARVIN_BODY.replace(
        "Organization Name: Sharvin Gaurav Software (OPC) PVT LTD\n", ""
    )
    request = parse_approval(_msg(SHARVIN_SUBJECT, body), expected_sender=SENDER)
    assert request is not None
    assert request.org_name_from_mail == "SHARVIN GAURAV SOFTWARE (OPC) PVT LTD"


def test_the_org_name_label_still_wins_over_the_subject() -> None:
    """The subject is a fallback, not a replacement: where both name the partner they genuinely
    disagree (CSP 41520001's subject names the proprietor, not the trading name)."""
    request = parse_approval(_msg(SHARVIN_SUBJECT, SHARVIN_BODY), expected_sender=SENDER)
    assert request is not None
    assert request.org_name_from_mail == "Sharvin Gaurav Software (OPC) PVT LTD"


def test_no_org_name_and_no_partner_in_the_subject_defers_to_the_db(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Neither source names the partner, and that is no longer fatal at PARSE.

    ``parse_subject`` still refuses to read the subject's own boilerplate as a partner name -- the
    CSP 24190001 guard -- so both name fields come out empty.  PARSE carries that forward instead
    of refusing, because ``ekocsp.DisplayName`` is the third source and it lives behind DB_LOOKUP,
    a stage the parser cannot reach.  Inventing ``Re.Request`` as a username is still the incident;
    this asserts we neither invent it nor drop the request.
    """
    caplog.set_level("INFO", logger="eko_provision")
    body = SHARVIN_BODY.replace(
        "Organization Name: Sharvin Gaurav Software (OPC) PVT LTD\n", ""
    )
    subject = "Re: Request to Activate Account_C7728001"

    request = parse_approval(_msg(subject, body), expected_sender=SENDER)

    assert request is not None
    assert request.csp_code == "C7728001"
    assert request.org_name_from_mail == ""
    assert request.partner_name_from_subject == ""
    assert any(
        getattr(r, "event", None) == "org_name_deferred_to_db" for r in caplog.records
    )


def test_no_code_anywhere_is_ignored() -> None:
    body = SHARVIN_BODY.replace("EKO id : C7728001\n", "")
    subject = "Re: Request to Activate Account"
    assert parse_approval(_msg(subject, body), expected_sender=SENDER) is None


def test_malformed_credential_email_is_ignored_not_crashed() -> None:
    body = SHARVIN_BODY.replace("sharvin.parcelpay@gmail.com", "not-an-email")
    assert parse_approval(_msg(SHARVIN_SUBJECT, body), expected_sender=SENDER) is None


def test_malformed_ip_is_ignored_not_crashed() -> None:
    body = SPEC_BODY.replace("217.50.60.252", "999.999.999.999")
    assert parse_approval(_msg(SPEC_SUBJECT, body), expected_sender=SENDER) is None


def test_body_only_code_still_parses() -> None:
    """No code in the subject; the body label supplies it."""
    req = parse_approval(
        _msg("Re: Request to Activate Account", SHARVIN_BODY), expected_sender=SENDER
    )
    assert req is not None
    assert req.csp_code == "C7728001"
    # falls back to the org name for the username source when the subject offers nothing
    assert req.partner_name_from_subject == "Sharvin Gaurav Software (OPC) PVT LTD"


# -- INV-4: the one case that raises rather than ignores ---------------------------------------


def test_subject_and_body_code_mismatch_quarantines() -> None:
    body = SPEC_BODY.replace("Eko Code: 41570001", "Eko Code: 41520001")
    with pytest.raises(QuarantineError, match="CSP code mismatch"):
        parse_approval(_msg(SPEC_SUBJECT, body), expected_sender=SENDER)


def test_matching_codes_in_both_places_do_not_quarantine() -> None:
    req = parse_approval(_msg(SPEC_SUBJECT, SPEC_BODY), expected_sender=SENDER)
    assert req is not None
    assert req.eko_code is None  # collapsed: one code echoed twice is not two confirmations


def test_code_casing_difference_is_not_a_mismatch() -> None:
    body = SHARVIN_BODY.replace("C7728001", "c7728001")
    req = parse_approval(_msg(SHARVIN_SUBJECT, body), expected_sender=SENDER)
    assert req is not None
    assert req.csp_code == "C7728001"


# -- the two kinds of None are logged differently -----------------------------------------------


def test_non_approval_is_logged_at_info(caplog: pytest.LogCaptureFixture) -> None:
    """Ordinary: mail from the right sender that simply is not an approval."""
    caplog.set_level("INFO", logger="eko_provision")
    body = "Dear Team,\nPlease find the monthly report attached.\n"
    assert parse_approval(_msg(SPEC_SUBJECT, body), expected_sender=SENDER) is None
    assert {r.levelname for r in caplog.records} == {"INFO"}


@pytest.mark.parametrize(
    ("subject", "removal", "reason"),
    [
        (
            SPEC_SUBJECT,
            "Mail ID for Credential:  ronakrathorek85@gmail.com\n",
            "no_credential_email",
        ),
        # A missing organisation name is deliberately absent from this list. It stopped being an
        # incomplete-approval refusal on 2026-08-14: with `Organization Name` gone from the
        # sender's template, PARSE defers to `ekocsp.DisplayName` rather than dropping the mail.
        # See `test_no_org_name_and_no_partner_in_the_subject_defers_to_the_db`.
    ],
)
def test_an_incomplete_approval_is_logged_at_warning(
    caplog: pytest.LogCaptureFixture, subject: str, removal: str, reason: str
) -> None:
    """The mail SAID it was an approval, so a dropped field is a real request going missing --
    almost always an unknown label spelling. At INFO it would vanish into the noise."""
    caplog.set_level("INFO", logger="eko_provision")
    body = SPEC_BODY.replace(removal, "")
    assert parse_approval(_msg(subject, body), expected_sender=SENDER) is None
    warnings = [r for r in caplog.records if r.levelname == "WARNING"]
    assert warnings, "an incomplete approval must not be logged at INFO"
    assert getattr(warnings[0], "reason", None) == reason


# -- prose in hand-typed fields: the 40790001 shape ----------------------------------------------

#: CSP 40790001 (Tavora Technologies) exactly as it arrived on 2026-08-07. Two things make it hard:
#: the subject carries no trailing `_<CODE>` token, so the body is the only source of the id; and
#: the `Eko Code` field was typed as prose. It had been skipped hourly since it arrived.
TAVORA_SUBJECT = "Re: signed pdf"

TAVORA_BODY = """Kindly share the developer details for further processing:
Developer Name: Jeevan Rao
Developer Mail ID: jeevanrao.ch@gmail.com
Developer Number: 6000070275
Indian IP:   165.50.60.199
Organization Name: Tavora Technologies
Mail ID for Credential: jeevanrao.ch@gmail.com
Services Integrated With: MongoDB, Razorpay
Programming Language: Node.js (TypeScript)
Eko Code: user code  40790001
"""


def test_prose_around_the_eko_code_still_yields_the_code() -> None:
    """``Eko Code: user code  40790001`` must not take down a complete, approved request.

    Third instance of the bug class `_parse_ips` and `_parse_developer_email` exist for. The
    subject is "Re: signed pdf", so there is no `_<CODE>` fallback -- the body is the only source.
    """
    request = parse_approval(_msg(TAVORA_SUBJECT, TAVORA_BODY), expected_sender=SENDER)

    assert request is not None, "a real approved request was dropped over prose in one field"
    assert request.csp_code == "40790001"
    assert request.org_name_from_mail == "Tavora Technologies"


def test_two_different_codes_in_the_eko_code_field_are_not_guessed_between() -> None:
    """Recovering a code from prose must not become guessing between two ids.

    Provisioning the wrong CSP code burns it irreversibly and INV-2 forbids a second attempt, so
    ambiguity stays fatal -- the value is returned untouched and the model refuses it.
    """
    body = TAVORA_BODY.replace("user code  40790001", "user code 40790001 or 33100001")

    assert parse_approval(_msg(TAVORA_SUBJECT, body), expected_sender=SENDER) is None


def test_a_credential_field_naming_two_addresses_keeps_the_first() -> None:
    """Owner's decision, 2026-08-08: on "a@x.com or b@y.com", take one and carry on.

    This asserted the opposite for one day -- the field was fatal and a human was asked which
    address to use. The reversal means the pipeline now mails live production credentials to an
    address chosen by position, unattended. `event=credential_email_multiple` is the only trace of
    who was not written to.
    """
    body = TAVORA_BODY.replace(
        "Mail ID for Credential: jeevanrao.ch@gmail.com",
        "Mail ID for Credential: jeevanrao.ch@gmail.com or tavoraofficial@gmail.com",
    )

    request = parse_approval(_msg(TAVORA_SUBJECT, body), expected_sender=SENDER)

    assert request is not None
    assert str(request.credential_email) == "jeevanrao.ch@gmail.com"


def test_the_first_credential_address_wins_by_position_not_alphabetically() -> None:
    """"First" is what the onboarding team typed first, not what sorts first.

    `primary@` / `backup@` is the case that matters: an alphabetical tie-break would silently
    prefer the backup address and mail live credentials to the wrong person.
    """
    body = TAVORA_BODY.replace(
        "Mail ID for Credential: jeevanrao.ch@gmail.com",
        "Mail ID for Credential: primary@tavora.com or backup@tavora.com",
    )

    request = parse_approval(_msg(TAVORA_SUBJECT, body), expected_sender=SENDER)

    assert request is not None
    assert str(request.credential_email) == "primary@tavora.com"


def test_the_same_address_written_twice_is_not_ambiguous() -> None:
    """One address repeated is not two addresses -- refusing it would drop a healthy request."""
    body = TAVORA_BODY.replace(
        "Mail ID for Credential: jeevanrao.ch@gmail.com",
        "Mail ID for Credential: jeevanrao.ch@gmail.com or jeevanrao.ch@gmail.com",
    )

    request = parse_approval(_msg(TAVORA_SUBJECT, body), expected_sender=SENDER)
    assert request is not None
    assert str(request.credential_email) == "jeevanrao.ch@gmail.com"


def test_a_clean_eko_code_is_untouched() -> None:
    """The sanitiser must be inert on every mail that was already working."""
    request = parse_approval(_msg(SPEC_SUBJECT, SPEC_BODY), expected_sender=SENDER)
    assert request is not None
    assert request.csp_code == "41570001"


# -- the 24190001 shape: a hyperlinked address, and a subject with no partner-name slot ----------

#: CSP 24190001 exactly as it arrived on 2026-08-10 at 11:59 IST. Two independent defects in one
#: mail, both of which had to be fixed before it could be provisioned:
#:
#: * every address is written twice -- ``addr <addr>`` -- because the sender's client hyperlinked
#:   it, and the field opens with a ``*`` emphasis mark and carries no comma at all;
#: * the subject omits the partner name, so the boilerplate sits where the name belongs.
#:
#: ``Eko Code:`` is also empty here, with the id on its own line below, so the subject is the only
#: source of the code -- the mirror image of the 40790001 shape above.
BHARATH_SUBJECT = "Re: Request to activate account_24190001"

BHARATH_BODY = """Hi @sales engineer <eps.support@eko.co.in>

I have approved this account for the credentials.

Here are the details for further processing:

Developer Name: *Jai Kiran M / Siva Kumaran*

Developer Mail ID:* jai.kiranm@gmail.com <jai.kiranm@gmail.com>

Indian IP: *N?A*

Organization Name: *Bharath Treks & Tales / Tastico*

Mail ID for Credential:* jai.kiranm@gmail.com <jai.kiranm@gmail.com>*

Services Integrated With:  *Tastico*

Eko Code:

*24190001*
"""


def test_a_hyperlinked_developer_address_keeps_the_request() -> None:
    """CSP 24190001's real field: one developer, written twice because the client linked it.

    ``* jai.kiranm@gmail.com <jai.kiranm@gmail.com>`` has no comma, so the old comma split
    passed the whole string to ``EmailStr``, which refused it on the space before the ``@``. Model
    validation is all-or-nothing, so a complete approved request was dropped as unparseable and sat
    in the intake ledger needing a human.
    """
    request = parse_approval(_msg(BHARATH_SUBJECT, BHARATH_BODY), expected_sender=SENDER)

    assert request is not None, "a real approved request was dropped over a hyperlinked address"
    assert request.csp_code == "24190001"
    assert request.developer_email == "jai.kiranm@gmail.com"
    assert str(request.credential_email) == "jai.kiranm@gmail.com"


def test_an_address_and_its_hyperlink_copy_are_one_recipient(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """``addr <addr>`` names one person, so nothing was dropped and nothing may say otherwise.

    Before the edge-punctuation strip these de-duplicated as ``a@x.com`` and ``<a@x.com`` -- two
    distinct strings -- so the credential field logged a *dropped* recipient that never existed.
    `event=credential_email_multiple` is the audit trail for who was not written to, and a false
    entry in it is worse than no entry at all.
    """
    with caplog.at_level("WARNING"):
        request = parse_approval(_msg(BHARATH_SUBJECT, BHARATH_BODY), expected_sender=SENDER)

    assert request is not None
    assert not [r for r in caplog.records if getattr(r, "event", "") == "credential_email_multiple"]


def test_several_hyperlinked_developer_addresses_keep_the_first() -> None:
    """The full 24190001 field: three developers, each hyperlinked, separated by ``/``.

    Keeping the first mirrors the credential field. The de-duplication must not collapse three
    genuinely different people into one, nor count each ``<addr>`` copy as a fourth.
    """
    body = BHARATH_BODY.replace(
        "Developer Mail ID:* jai.kiranm@gmail.com <jai.kiranm@gmail.com>",
        "Developer Mail ID:* jai.kiranm@gmail.com <jai.kiranm@gmail.com>"
        " / **sivakumaran.v@gmail.com <sivakumaran.v@gmail.com>"
        " /  jaikiranm@tastico.com <jaikiranm@tastico.com>*",
    )

    request = parse_approval(_msg(BHARATH_SUBJECT, body), expected_sender=SENDER)

    assert request is not None
    assert request.developer_email == "jai.kiranm@gmail.com"


def test_a_subject_without_a_partner_name_slot_yields_no_partner_name() -> None:
    """``Account_<CODE>`` has two tokens, not three -- so there is no name to read.

    The leading token is the subject's own boilerplate. Reading it as the partner name gave the
    3scale username ``Re.Request``, which would have been created for real against the live tenant
    and is unrepeatable once INV-2 burns the code.
    """
    info = parse_subject(BHARATH_SUBJECT)
    assert info.csp_code == "24190001"
    assert info.partner_name is None


def test_a_nameless_subject_falls_back_to_the_organisation_name() -> None:
    """With no name in the subject, ``Organization Name`` is what the mail calls the partner."""
    request = parse_approval(_msg(BHARATH_SUBJECT, BHARATH_BODY), expected_sender=SENDER)

    assert request is not None
    assert request.partner_name_from_subject == request.org_name_from_mail


def test_a_subject_with_a_partner_name_slot_is_untouched() -> None:
    """The three-token rule must stay inert on every subject that was already working."""
    info = parse_subject("Re: Request to Activate Account_ORVANE ENTERPRISES LIMITED_42540001")
    assert info.csp_code == "42540001"
    assert info.partner_name == "ORVANE ENTERPRISES LIMITED"


def test_rich_text_emphasis_is_not_part_of_the_organisation_name() -> None:
    """``*Bharath Treks & Tales / Tastico*`` is bold markup, not the partner's name.

    ``org_name`` goes verbatim into the 3scale Organization/Group Name field, so a surviving ``*``
    is permanent -- INV-2 forbids re-creating the account to correct it.
    """
    request = parse_approval(_msg(BHARATH_SUBJECT, BHARATH_BODY), expected_sender=SENDER)

    assert request is not None
    assert request.org_name_from_mail == "Bharath Treks & Tales / Tastico"


# -- the 43770001 shape: the code was only ever in the subject, behind a colon -------------------

#: CSP 43770001 exactly as it arrived on 2026-08-18, unparsed until 2026-08-21. The body is a
#: complete approval form -- developer block, ``Organization Name``, ``Mail ID for Credential`` --
#: with one field simply not typed: there is no ``Eko Code`` line anywhere. The subject was the
#: only source in the mail, and ``parse_subject`` splits on ``_`` while this subject uses ``:``.
#:
#: ``_inline_csp_code`` cannot save this one the way it saved 38670001: the label words never
#: appear in the body, so there is nothing for it to anchor on.
ACTIVATE_SUBJECT = "Re: Activate: 43770001"

ACTIVATE_BODY = """Hi @sales engineer <sales.engineer@eko.co.in>

I have approved this account for the credentials.

Developer Name: Nikhil Rao

Developer Mail ID: nikhil@globalbazaar.com

Developer Number: 9000084448

Indian IP: 103.50.61.94 (uat) prod ip we will share later

Organization Name: Global Bazaar Sales Services Ltd

Mail ID for Credential: devops@globalbazaar.com

Services Integrated With:

Programming Language: php, javascript
"""


def test_a_colon_separated_subject_code_is_read() -> None:
    """The whole point: ``Re: Activate: 43770001`` must yield a request."""
    request = parse_approval(_msg(ACTIVATE_SUBJECT, ACTIVATE_BODY), expected_sender=SENDER)

    assert request is not None
    assert request.csp_code == "43770001"
    assert request.credential_email == "devops@globalbazaar.com"
    # The name comes from the body, which is exactly why the fallback need not claim one.
    assert request.org_name_from_mail == "Global Bazaar Sales Services Ltd"


def test_the_inline_body_fallback_cannot_rescue_this_shape() -> None:
    """Pins *why* the subject fallback is needed and not redundant with ``_inline_csp_code``.

    The body has no ``Eko Code`` words at all, so the inline scan has nothing to anchor on. If this
    ever starts passing, the two fallbacks have begun to overlap and one of them can be retired --
    which is a decision to make deliberately, not to discover.
    """
    body = topmost_block(normalise(ACTIVATE_BODY))

    assert find_label(body, "eko_code") is None
    assert _inline_csp_code(body) is None


def test_the_subject_fallback_is_not_part_of_parse_subject() -> None:
    """The 24190001 guard must stay unreachable from the fallback path.

    Widening the separators ``parse_subject`` *splits* on is the fix that reintroduces that
    incident: boilerplate slides into the name slot and ``_username_parts`` turns it into a 3scale
    username like ``Re.Request``, created for real and unrepeatable under INV-2. So the fallback
    lives outside ``parse_subject`` and yields a code and nothing else -- ``parse_subject`` itself
    still sees no code and no name in this subject.
    """
    assert parse_subject(ACTIVATE_SUBJECT) == SubjectInfo(csp_code=None, partner_name=None)
    assert _subject_code_fallback(ACTIVATE_SUBJECT) == "43770001"

    # Even with a name-shaped token in front of the code, only the code comes back.
    assert _subject_code_fallback("Re: Something_PARTNER NAME - 43770001") == "43770001"


def test_the_subject_fallback_never_overrides_a_body_code() -> None:
    """It is the last source consulted, so it cannot change a mail that already parsed.

    If it outranked the body label, a subject ending in an eight-digit date would replace the real
    id -- and the two sources disagreeing sends the mail to quarantine on the cross-check instead
    of provisioning it. Purely additive is the whole safety argument for widening this at all.
    """
    body = SPEC_BODY  # carries "Eko Code: 41570001"
    request = parse_approval(_msg("Re: approved on 20260821", body), expected_sender=SENDER)

    assert request is not None
    assert request.csp_code == "41570001"


def test_the_underscore_shape_is_untouched_by_the_fallback() -> None:
    """Regression: the fallback must not disturb the layout the primary path already reads."""
    spec = parse_subject(SPEC_SUBJECT)
    assert spec.csp_code == "41570001"
    assert spec.partner_name == "ZENTRO FINTECH PRIVATE LIMITED"

    # The 24190001 shape still yields its code and still refuses to name a partner.
    assert parse_subject(BHARATH_SUBJECT) == SubjectInfo(csp_code="24190001", partner_name=None)

    # A subject whose trailing token is a name, not a code, is unchanged.
    assert parse_subject("Re: Request to Activate Account_SOME PARTNER LTD") == SubjectInfo(
        csp_code=None, partner_name="SOME PARTNER LTD"
    )


@pytest.mark.parametrize(
    "subject",
    [
        "Re: 401 Unauthorized Error on PAN and RC Verification API",  # trailing word, no digit
        "Re: Invoice 12345 for August",  # number, but not trailing and too short
        "Re: signed pdf",  # the 40790001 subject: nothing code-shaped at all
        "Re: Activate: 4377",  # four chars: enough for _SUBJECT_CODE, not for the fallback
        "Re: Activate: 437700012",  # nine chars
    ],
)
def test_the_subject_fallback_refuses_everything_else(subject: str) -> None:
    """Eight trailing alphanumerics with a digit, or nothing. This path creates live accounts."""
    assert _subject_code_fallback(subject) is None


def test_an_eight_digit_date_is_the_known_false_positive() -> None:
    """Documents the one shape that gets through, and that quarantine is what stops it.

    Asserted rather than fixed on purpose: every real code so far ends in ``001``, and encoding
    that would fit the rule to a 22-mail sample and silently drop the first ``...002`` partner.
    ``MysqlClient.resolve_csp`` raises ``QuarantineError`` for a code ``ekocsp`` does not hold, so
    the outcome is a mail parked for a human -- never credentials to a stranger. If this assertion
    is ever deliberately changed, the reasoning above is what needs revisiting.
    """
    assert _subject_code_fallback("Re: payment of 20260821") == "20260821"


# -- the 38670001 shape: the form arrived line-wrapped across its own label ----------------------

#: CSP 38670001 exactly as it arrived on 2026-08-19 at 12:45 IST, and it sat unparsed until
#: 2026-08-21.  The sender's client hyperlinked the credential address, which doubled it in the
#: plain-text part, pushed the line past the wrap column, and split ``Eko Code`` across the break:
#: ``Eko`` welded to the end of one line, ``Code- 38670001`` opening the next.  ``find_label``
#: reads line by line, so no line carried the label and the code was invisible to it.
#:
#: The subject was the reason nothing caught it: ``parse_subject`` splits on ``_`` and this subject
#: separates with ``-``, so the usual trailing-token fallback yielded nothing either.  Two blind
#: sources, and a real approval logged ``no_csp_code`` every fifteen minutes for two days.
WRAPPED_SUBJECT = "Re: YASH ARVIND JOSHI - YASH ARVIND JOSHI-38670001"

#: The same mail under a subject carrying nothing code-shaped. Needed to isolate the *body* path:
#: ``WRAPPED_SUBJECT`` ends in ``-38670001``, which ``_subject_code_fallback`` reads by itself, so a
#: test using it cannot show whether the body fallback did any work.
WRAPPED_SUBJECT_NO_CODE = "Re: approval for the credentials"

WRAPPED_BODY = """Hi @sales engineer <sales.engineer@eko.co.in>,

I have approved this account for the credentials.

Email for Credentials - yashjoshi29@gmail.com  <yashjoshi29@gmail.com>Eko
Code- 38670001 <yashjoshi29@gmail.com>
* Thanks & Regards,*

Reena Yadav
*Operation Executive*

On Wed, Aug 19, 2026 at 12:41 PM Onboarding Teamsupport <
onboarding.teamsupport@eko.co.in> wrote:
> some quoted history naming 99999999
"""


def test_a_line_wrapped_eko_code_is_still_read() -> None:
    """The whole point: this mail must produce a request, not a ``no_csp_code`` skip."""
    request = parse_approval(_msg(WRAPPED_SUBJECT, WRAPPED_BODY), expected_sender=SENDER)

    assert request is not None
    assert request.csp_code == "38670001"
    # The same wrap welded ``Eko`` onto the credential value; ``_addresses_in`` strips it, and the
    # doubled hyperlink collapses to one recipient rather than reporting a dropped address.
    assert request.credential_email == "yashjoshi29@gmail.com"


def test_the_wrapped_label_is_genuinely_invisible_to_find_label() -> None:
    """Why the inline fallback has to exist -- pin it so nobody removes it as redundant.

    If ``find_label`` ever learns to read across a line break this assertion fails, which is the
    right time to reconsider the fallback rather than the wrong time to have deleted it.
    """
    body = topmost_block(normalise(WRAPPED_BODY))

    assert find_label(body, "eko_code") is None
    assert parse_subject(WRAPPED_SUBJECT).csp_code is None


def test_the_wrapped_code_comes_from_above_the_quote_only() -> None:
    """The fallback runs on the topmost block, so quoted history cannot supply a code.

    ``WRAPPED_BODY`` carries ``99999999`` under the quote marker. Reading a code from there would
    provision whoever an old thread happened to mention -- and under INV-2 a burnt code cannot be
    re-run against the right partner.
    """
    quoted_only = WRAPPED_BODY.replace("Code- 38670001", "Code- ")
    request = parse_approval(_msg(WRAPPED_SUBJECT_NO_CODE, quoted_only), expected_sender=SENDER)

    assert request is None


def test_the_fallback_still_requires_the_label_words() -> None:
    """A bare id with no ``Eko Code`` words nearby is not a code.

    An 8-digit run in a mail is far more often an amount, a phone number or a transaction id, and
    this path creates a live 3scale account and mails real credentials out.
    """
    bare = WRAPPED_BODY.replace(
        "<yashjoshi29@gmail.com>Eko\nCode- 38670001", "<yashjoshi29@gmail.com>\n38670001"
    )
    request = parse_approval(_msg(WRAPPED_SUBJECT_NO_CODE, bare), expected_sender=SENDER)

    assert request is None


# -- the approval form as a structural marker: the 35989001 / 39070001 shape ---------------------

#: CSP 35989001 exactly as it arrived on 2026-08-10 at 12:06 IST. A complete, approved request that
#: opens with prose no marker knew: "Please find the following details". Its credential field also
#: names two genuinely *different* addresses -- not one address hyperlinked twice -- so first-wins
#: sends live credentials to one of them and never to the other.
HARI_SUBJECT = "Re: Request to Activate Account_HARI HARI KESHAV REDDY_35989001"

HARI_BODY = """Hi @sales engineer <eps.support@eko.co.in>

Please find the following details

Developer Name: IVAN & Sushanth ( HELIX INFOTECH,Mangalore,Karnataka.)

Developer Mail ID: ivan@helixinfotech.com ; sushil@helixinfotech.com

Developer Number: 8000095560 ; 8000009119

Indian IP: 103.50.63.38

Organization Name: HARI COMMUNICATIONS

Mail ID for Credential: haricommunications@gmail.com /
support@paywave.biz

Services Integrated With: AePS

Programming Language: c# Dot Net

Eko Code: 35989001
"""


def test_the_approval_form_is_an_approval_whatever_prose_introduces_it() -> None:
    """"Please find the following details" matches no marker, but the form is unmistakable.

    ``structure_mismatch`` is the silent outcome -- no needs-human flag, no retry -- so a complete
    approved request opening with an unforeseen sentence was lost with no trace but a log line.
    """
    request = parse_approval(_msg(HARI_SUBJECT, HARI_BODY), expected_sender=SENDER)

    assert request is not None, "a complete approval was dropped over its opening sentence"
    assert request.csp_code == "35989001"
    assert request.org_name_from_mail == "HARI COMMUNICATIONS"
    assert request.partner_name_from_subject == "HARI HARI KESHAV REDDY"


def test_the_39070001_prose_variant_is_also_an_approval() -> None:
    """``Kindly find details for further processing`` misses the marker by the word "developer"."""
    body = HARI_BODY.replace(
        "Please find the following details",
        "Kindly find details for further processing:",
    )

    assert parse_approval(_msg(HARI_SUBJECT, body), expected_sender=SENDER) is not None


def test_semicolon_separated_developer_addresses_keep_the_first() -> None:
    """35989001 separates two real developers with ``;``, not a comma."""
    request = parse_approval(_msg(HARI_SUBJECT, HARI_BODY), expected_sender=SENDER)

    assert request is not None
    assert request.developer_email == "ivan@helixinfotech.com"


def test_two_different_credential_addresses_still_take_the_first() -> None:
    """Settled 2026-08-08 and re-confirmed 2026-08-09: first wins, the rest are logged.

    Unlike ``addr <addr>``, these are two genuinely different mailboxes -- live production
    credentials reach ``haricommunications@gmail.com`` and ``support@paywave.biz`` gets nothing.
    """
    request = parse_approval(_msg(HARI_SUBJECT, HARI_BODY), expected_sender=SENDER)

    assert request is not None
    assert str(request.credential_email) == "haricommunications@gmail.com"


def test_a_partial_form_is_not_an_approval() -> None:
    """All three labels, or it is not the form. Two of them is ordinary correspondence."""
    body = HARI_BODY.replace("Mail ID for Credential: haricommunications@gmail.com /\n", "")

    assert parse_approval(_msg(HARI_SUBJECT, body), expected_sender=SENDER) is None


def test_unrelated_mail_from_the_sender_is_still_ignored() -> None:
    """The real non-approval this gate exists for -- a support thread, no form, no marker."""
    body = "Hi team,\n\nWe are getting a 401 on the PAN verification API. Please advise.\n"

    assert parse_approval(_msg("Re: 401 Unauthorized Error", body), expected_sender=SENDER) is None


def test_a_quoted_approval_does_not_make_a_reply_an_approval() -> None:
    """Quoted history is stripped first, so the form below a quote boundary cannot trigger this."""
    body = "Any update on this one?\n\nOn Mon, 10 Aug 2026, Onboarding wrote:\n" + HARI_BODY

    assert parse_approval(_msg(HARI_SUBJECT, body), expected_sender=SENDER) is None


# -- the standalone whitelist request ------------------------------------------------------------
#
# A partner with no IP ready at onboarding sends one weeks later. Until this existed the mail
# reached nothing: `parse_approval` refuses it for `no_credential_email` -- correctly, it is not an
# approval -- and the CSP row is already COMPLETED.

WHITELIST_SUBJECT = "Regarding IP whitelisting"
WHITELIST_BODY = """Dear Team,
Please whitelist the below IP for this partner.
Eko Code: 41930001
Indian IP: 103.50.60.10
"""


def test_a_whitelist_request_is_recognised() -> None:
    request = parse_whitelist_request(
        _msg(WHITELIST_SUBJECT, WHITELIST_BODY), expected_sender=SENDER
    )
    assert request is not None
    assert request.csp_code == "41930001"
    assert [str(ip) for ip in request.ips] == ["103.50.60.10"]


@pytest.mark.parametrize(
    "subject",
    [
        # Every real subject seen so far. No subject is fixed and none is assumed -- the marker is
        # matched anywhere in subject or body.
        "Regarding IP whitelisting",
        "Regarding whitelisting of IP address at Eko",
        "Whitelist request",
        "Re: IP White listing",
        "Request for IP white-listing",
        "Fwd: Regarding whitelisting of IP address at Eko",
        "IP got whitelisted?",
        # The modern spelling, a free synonym.
        "IP allowlisting request",
        # Phrasings that never use the word at all. The verb must sit next to "IP" -- an
        # unanchored `add` would match "please add the following details" in any mail.
        "Regarding IP addition",
        "Please add our IP",
        "IP registration request",
        "Kindly register the IP",
        "Enable these IPs please",
        "Add the below IP",
    ],
)
def test_the_subject_may_be_phrased_any_of_the_ways_it_arrives(subject: str) -> None:
    """Partners and the onboarding team do not use one subject line, and nothing here assumes one."""
    body = "Dear Team,\nEko Code: 41930001\nIP: 103.50.60.10\n"
    request = parse_whitelist_request(_msg(subject, body), expected_sender=SENDER)
    assert request is not None, subject
    assert request.csp_code == "41930001"


@pytest.mark.parametrize(
    ("subject", "body"),
    [
        # An IP in a support mail is not a request to allow it. This is the guard that stops a
        # pasted server address or callback host becoming an access grant.
        ("API failing", "Eko Code: 41930001\nOur server 103.50.60.10 gets 403 from your API"),
        ("Callback not received", "Eko Code: 41930001\nWe listen on 103.50.60.10 port 8080"),
        # The near miss the adjacency rule exists for: an `add` with no IP beside it.
        ("Please add the following details", "Eko Code: 41930001\nour host is 103.50.60.10"),
        ("Onboarding status", "Eko Code: 41930001\nthe portal at 103.50.60.10 is slow"),
    ],
)
def test_a_mail_that_merely_mentions_an_address_is_refused(subject: str, body: str) -> None:
    """Silence costs one manual whitelist. A wrong fire grants API access to an unvetted address."""
    reasons: list[str] = []
    assert (
        parse_whitelist_request(_msg(subject, body), expected_sender=SENDER, reasons=reasons)
        is None
    )
    assert reasons == ["not_a_whitelist_request"]


def test_the_intent_word_may_be_in_the_subject_alone() -> None:
    """The real ones are titled *"Regarding IP whitelisting"* and the body just carries the address.

    A body-only check would refuse the exact shape this parser was written for.
    """
    body = "Dear Team,\nEko Code: 41930001\nPlease add 103.50.60.10 from our side.\n"
    request = parse_whitelist_request(
        _msg("Regarding IP whitelisting", body), expected_sender=SENDER
    )
    assert request is not None
    assert [str(ip) for ip in request.ips] == ["103.50.60.10"]


def test_an_unlabelled_address_in_a_sentence_is_found() -> None:
    """Hand-typed follow-ups do not use the approval form's labels."""
    body = "Hi, kindly whitelist 103.50.60.10 and 45.50.60.3 for Eko Code 41930001. Thanks"
    request = parse_whitelist_request(_msg("Re: activation", body), expected_sender=SENDER)
    assert request is not None
    assert [str(ip) for ip in request.ips] == ["103.50.60.10", "45.50.60.3"]


# -- the two parsers must never both claim one mail ----------------------------------------------


def test_an_approval_mail_is_refused_by_the_whitelist_parser() -> None:
    """**The test that matters most in this file.**

    ``SPEC_BODY`` carries ``Indian IP`` *and* the word would-be intent markers could match, and it
    is an approval. A mail claimed by both parsers would run one partner down two paths, and one of
    them creates 3scale accounts. The credential address is the disambiguator: carrying one *is*
    the approval form, so this parser refuses outright.
    """
    reasons: list[str] = []
    assert (
        parse_whitelist_request(
            _msg(SPEC_SUBJECT, SPEC_BODY), expected_sender=SENDER, reasons=reasons
        )
        is None
    )
    assert reasons == ["is_an_approval_mail"]


def test_a_whitelist_request_is_refused_by_the_approval_parser() -> None:
    """The other direction. It has no credential address, so there is nobody to send keys to."""
    reasons: list[str] = []
    assert (
        parse_approval(
            _msg(WHITELIST_SUBJECT, WHITELIST_BODY), expected_sender=SENDER, reasons=reasons
        )
        is None
    )
    assert "no_credential_email" in reasons or "structure_mismatch" in reasons


def test_a_follow_up_quoting_the_original_approval_is_still_a_whitelist_request() -> None:
    """Which is the shape these actually arrive in — a reply on the onboarding thread.

    The quoted approval below the boundary carries a credential address. Reading it would hand the
    mail to the approval parser and re-run a completed partner. ``topmost_block`` is what stops it,
    and this pins that the disambiguation runs above the boundary.
    """
    body = (
        "Please whitelist 103.50.60.10 for Eko Code: 41930001\n"
        "\n"
        "On Tue, 12 Aug 2026 at 10:00, Onboarding <x@eko.co.in> wrote:\n"
        "> I have approved this account for the credentials\n"
        "> Mail ID for Credential: someone@partner.com\n"
        "> Eko Code: 41930001\n"
    )
    request = parse_whitelist_request(_msg("Re: activation", body), expected_sender=SENDER)
    assert request is not None
    assert request.csp_code == "41930001"


# -- what it refuses -------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("subject", "body", "reason"),
    [
        # No intent word. An IP in a support mail is not a request to allow it — this is the guard
        # that stops a pasted server address or callback URL becoming an access grant.
        (
            "API failing",
            "Eko Code: 41930001\nWe are calling from 103.50.60.10 and getting 403.",
            "not_a_whitelist_request",
        ),
        # Intent, but nobody to apply it to.
        ("Regarding IP whitelisting", "Please whitelist 103.50.60.10", "no_csp_code"),
        # Intent and a partner, but no address.
        (
            "Regarding IP whitelisting",
            "Eko Code: 41930001\nPlease whitelist the IP we discussed.",
            "no_ip",
        ),
    ],
)
def test_a_mail_missing_any_requirement_is_refused(subject: str, body: str, reason: str) -> None:
    reasons: list[str] = []
    assert (
        parse_whitelist_request(_msg(subject, body), expected_sender=SENDER, reasons=reasons)
        is None
    )
    assert reasons == [reason]


def test_a_whitelist_request_from_anyone_else_is_refused() -> None:
    """The sender check is the whole basis for acting without a human reading it first."""
    reasons: list[str] = []
    assert (
        parse_whitelist_request(
            _msg(WHITELIST_SUBJECT, WHITELIST_BODY, sender="partner@example.com"),
            expected_sender=SENDER,
            reasons=reasons,
        )
        is None
    )
    assert reasons == ["sender_mismatch"]


@pytest.mark.parametrize("token", ["999.1.1.1", "1.2.3.4.5", "300.300.300.300"])
def test_an_address_shaped_token_that_is_not_an_address_never_reaches_3scale(token: str) -> None:
    """Validated, not just shape-matched. A typo must not become a Referrer Filter."""
    body = f"Eko Code: 41930001\nPlease whitelist {token}"
    reasons: list[str] = []
    assert (
        parse_whitelist_request(
            _msg("Regarding IP whitelisting", body), expected_sender=SENDER, reasons=reasons
        )
        is None
    )
    assert reasons == ["no_ip"]


# -- the 24190001 guard is a token count, never a list of spellings --------------------------------
#
# Commit e80405d swapped `len(tokens) >= 3` for "unless the leading token says `request to activate
# account`", and every other wording of the same boilerplate became a partner name -- one that
# outranks DisplayName and is typed into a live 3scale account as its username.


@pytest.mark.parametrize(
    "subject",
    [
        "Re: Request to Activate Acount_24190001",
        "Re: Activation Request_24190001",
        "Fwd: Request for credentials_24190001",
        "Re: Request to activate account_24190001",
        "Re: MERIDIAN CERTIFICATION SERVICES PRIVATE LIMITED_41930001",
    ],
)
def test_a_two_token_subject_never_names_a_partner(subject: str) -> None:
    assert parse_subject(subject).partner_name is None


@pytest.mark.parametrize(
    "subject",
    [
        "Re: Request to Activate Acount_24190001",
        "Re: Activation Request_24190001",
        "Fwd: Request for credentials_24190001",
    ],
)
def test_boilerplate_cannot_reach_the_username_through_the_mail(subject: str) -> None:
    """End to end through the model: nothing from the subject may become the name, so an empty
    one is carried forward and ``DerivedIdentity.from_sources`` takes ``DisplayName``."""
    body = BRIGHTPATH_BODY.replace("24480001", "24190001")
    request = parse_approval(_msg(subject, body), expected_sender=SENDER)

    assert request is not None
    assert request.csp_code == "24190001"
    assert request.partner_name_from_subject == ""
    assert request.org_name_from_mail == ""


# -- a whitelist request must name one partner ---------------------------------------------------


def _whitelist_msg(subject: str, body: str) -> IncomingMessage:
    return _msg(subject, body)


def test_a_whitelist_request_whose_subject_and_body_disagree_is_refused() -> None:
    """A follow-up on an old thread carries that thread's code in the subject. Subject-wins added
    the IP to the wrong partner's live allowlist."""
    reasons: list[str] = []
    request = parse_whitelist_request(
        _whitelist_msg(
            "Re: Request to Activate Account_ACME LTD_41930001",
            "Please whitelist 103.50.60.10 for Eko Code 42000001\n",
        ),
        expected_sender=SENDER,
        reasons=reasons,
    )
    assert request is None
    assert reasons == ["csp_code_mismatch"]


@pytest.mark.parametrize(
    ("subject", "body"),
    [
        # agreeing sources, including a casing difference on a lettered code
        ("Re: IP whitelisting_c7728001", "Eko Code: C7728001\nIndian IP: 103.50.60.10\n"),
        # one source only, either way round
        ("Re: IP whitelisting_41930001", "Indian IP: 103.50.60.10\n"),
        ("Regarding IP whitelisting", "kindly whitelist 103.50.60.10 for Eko Code 41930001"),
    ],
)
def test_a_whitelist_request_with_one_partner_still_parses(subject: str, body: str) -> None:
    request = parse_whitelist_request(_whitelist_msg(subject, body), expected_sender=SENDER)
    assert request is not None
    assert [str(ip) for ip in request.ips] == ["103.50.60.10"]


# -- the Indian IP field is split the ways people actually write a list ------------------------


@pytest.mark.parametrize(
    "field",
    [
        "103.1.1.1 / 103.2.2.2",
        "103.1.1.1/103.2.2.2",
        "103.1.1.1 103.2.2.2",
        "103.1.1.1 and 103.2.2.2",
        "103.1.1.1 AND 103.2.2.2",
        "103.1.1.1; 103.2.2.2",
        "103.1.1.1,103.2.2.2",
        "(103.1.1.1), 103.2.2.2.",
    ],
)
def test_every_list_separator_keeps_every_address(field: str) -> None:
    """Commas were the only separator, so each of these was discarded whole as prose and the
    partner provisioned with no Referrer Filters."""
    body = SPEC_BODY.replace("Indian IP:  217.50.60.252 , 217.50.61.67", f"Indian IP: {field}")
    request = parse_approval(_msg(SPEC_SUBJECT, body), expected_sender=SENDER)
    assert request is not None
    assert [str(ip) for ip in request.indian_ips] == ["103.1.1.1", "103.2.2.2"]


@pytest.mark.parametrize(
    "field",
    [
        "999.999.999.999 / 103.2.2.2",
        "103.2.2.2 and 103.2.2",
        # A CIDR range is not split into an address and a stray `24`: that would grant less than
        # was asked, silently. Kept whole, it fails validation and a human decides.
        "103.1.1.0/24",
        "103.1.1.0/24, 103.2.2.2",
    ],
)
def test_a_typo_or_a_range_in_a_list_still_fails_loudly(field: str) -> None:
    body = SPEC_BODY.replace("Indian IP:  217.50.60.252 , 217.50.61.67", f"Indian IP: {field}")
    reasons: list[str] = []
    assert parse_approval(_msg(SPEC_SUBJECT, body), expected_sender=SENDER, reasons=reasons) is None
    assert reasons == ["validation_failed"]


@pytest.mark.parametrize(
    "field",
    [
        "*(Whats this ??)*",
        "*N?A*",
        "N/A",
        "will add a second one later",
        "a bad dead face",  # every word hex-only: none may be "kept as a typo"
    ],
)
def test_split_prose_is_still_discarded_not_fatal(field: str) -> None:
    """Splitting on spaces must not turn English into address-shaped typos -- `a`, `add`, `bad`,
    `dead` and `face` are all hex-only, and each one kept would drop a complete approval."""
    body = SPEC_BODY.replace("Indian IP:  217.50.60.252 , 217.50.61.67", f"Indian IP: {field}")
    request = parse_approval(_msg(SPEC_SUBJECT, body), expected_sender=SENDER)
    assert request is not None
    assert request.indian_ips == ()


def test_an_address_typed_beside_a_note_is_read_as_before() -> None:
    """CSP 43770001's field says the address is UAT and production's comes later. Whitelisting it
    alone would lock the production key to a UAT address, so a field mixing addresses and prose
    keeps the comma rule's reading -- discarded, as it always was. Pinned because a live run's
    Referrer Filters depend on it."""
    request = parse_approval(_msg(ACTIVATE_SUBJECT, ACTIVATE_BODY), expected_sender=SENDER)
    assert request is not None
    assert request.indian_ips == ()


def test_a_comma_list_beside_a_note_keeps_its_addresses() -> None:
    """The fallback is the old comma rule, not "nothing": an address in its own comma slot stays."""
    from eko_provision.gmail.parser import _parse_ips

    assert [str(ip) for ip in _parse_ips("103.1.1.1, see the note below")] == ["103.1.1.1"]


# -- the 60150001 shape: Zoho CRM flattens the plain-text part onto one line ---------------------

#: CSP 60150001 as it arrived on 2026-10-26 from Zoho CRM.  The plain-text part is one line, so
#: no line *starts* with a label and the form is invisible to ``find_label``; the HTML part keeps
#: every field in its own ``<p>``.  Twelve approvals sat as ``no_credential_email`` in this shape.
ZOHO_SUBJECT = "PRANAV KUMAR_60150001"

ZOHO_TEXT = (
    "Hi @sales engineer,  I have approved this account for the credentials Email for Credentials "
    "-pranav@lumen.com Eko Code-60150001Thanks &amp; Regards,Onboarding Support\r\n"
)

ZOHO_HTML = (
    "<html><head><style>body{margin: 0px;}</style></head><body>"
    '<p style="padding: 0px; margin: 0px"><span>Hi&nbsp;</span>'
    '<a href="mailto:sales.engineer@eko.co.in">@sales engineer</a><span>,</span>'
    "<span>&nbsp;</span></p>"
    '<p style="padding: 0px; margin: 0px"><br style="padding: 0px; margin: 0px">\r\n'
    "I have approved this account for the credentials</p>"
    '<p style="padding: 0px; margin: 0px"><br style="padding: 0px; margin: 0px">\r\n'
    "Email for Credentials -pranav@lumen.com</p>"
    '<p style="padding: 0px; margin: 0px">\r\nEko Code-60150001</p>'
    '<p style="padding: 0px; margin: 0px"><br></p>'
    "<p><span><strong>Thanks & Regards,</strong></span></p>"
    "<p><span>Onboarding Support</span><br></p></body></html>"
)


def test_a_flattened_zoho_approval_is_read_from_its_html() -> None:
    request = parse_approval(
        _msg(ZOHO_SUBJECT, ZOHO_TEXT), expected_sender=SENDER, body_html=ZOHO_HTML
    )

    assert request is not None
    assert request.csp_code == "60150001"
    assert request.credential_email == "pranav@lumen.com"


def test_the_flattened_text_alone_still_hides_the_form() -> None:
    """Why the HTML is needed -- if this ever parses, the fallback can be reconsidered."""
    reasons: list[str] = []
    request = parse_approval(_msg(ZOHO_SUBJECT, ZOHO_TEXT), expected_sender=SENDER, reasons=reasons)

    assert request is None
    assert reasons == ["no_credential_email"]


def test_a_multi_line_text_part_is_preferred_over_the_html() -> None:
    """A text part that kept its line breaks is read exactly as before; the HTML is not consulted."""
    request = parse_approval(
        _msg(BRIGHTPATH_SUBJECT, BRIGHTPATH_BODY),
        expected_sender=SENDER,
        body_html="<p>Email for Credentials - someone.else@example.com</p><p>Eko Code- 99990001</p>",
    )

    assert request is not None
    assert request.csp_code == "24480001"
    assert request.credential_email == "rakesh@brightpath.in"


def test_a_flattened_zoho_approval_is_not_a_whitelist_request() -> None:
    reasons: list[str] = []
    result = parse_whitelist_request(
        _msg(ZOHO_SUBJECT, ZOHO_TEXT), expected_sender=SENDER, body_html=ZOHO_HTML, reasons=reasons
    )

    assert result is None
    assert reasons == ["is_an_approval_mail"]
