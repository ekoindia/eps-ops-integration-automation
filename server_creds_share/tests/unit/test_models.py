from __future__ import annotations

from uuid import UUID

import pytest
from pydantic import ValidationError

from eko_provision.errors import QuarantineError
from eko_provision.models import (
    ApprovalRequest,
    CredentialBundle,
    CspRecord,
    DerivedIdentity,
    IncomingMessage,
    ProvisionedAccount,
    ReplyPlan,
    Stage,
)

AUTH_KEY = UUID("11111111-2222-3333-4444-555555555555")


def _approval(message: IncomingMessage, **overrides: object) -> ApprovalRequest:
    payload: dict[str, object] = {
        "csp_code": "41570001",
        "eko_code": "41570001",
        "partner_name_from_subject": "ZENTRO FINTECH PRIVATE LIMITED",
        "org_name_from_mail": "Zentro Fintech",
        "credential_email": "dev@example.com",
        "developer_name": "Ronak Singh Rathore",
        "developer_email": "dev@example.com",
        "developer_phone": "7000019923",
        "indian_ips": ("217.50.60.252", "217.50.61.67"),
        "services": "BBPS",
        "language": "php",
        "message": message,
    }
    payload.update(overrides)
    return ApprovalRequest(**payload)  # type: ignore[arg-type]


# -- Stage --------------------------------------------------------------------------------------


def test_stage_members_are_exactly_the_specified_fifteen() -> None:
    """BLOCKED and PARKED were added for scheduled runs; the rest are the original thirteen.

    Both are terminal, and both exist because an unattended run needs "waiting for a human" to be
    distinguishable from "something is wrong" -- see state.LEGAL.
    """
    assert [s.value for s in Stage] == [
        "NEW",
        "PARSED",
        "DB_RESOLVED",
        "ACCOUNT_CREATED",
        "ACCOUNT_REUSED",
        "APP_ACCEPTED",
        "WHITELISTED",
        "KEY_HARVESTED",
        "CREDS_SENT",
        "COMPLETED",
        "IGNORED",
        "QUARANTINED",
        "FAILED",
        "BLOCKED",
        "PARKED",
    ]


def test_stage_is_a_string_enum() -> None:
    assert Stage.PARSED == "PARSED"


# -- frozen / extra=forbid ----------------------------------------------------------------------


def test_models_are_frozen(csp_record: CspRecord) -> None:
    with pytest.raises(ValidationError):
        csp_record.cell = "0000000000"  # type: ignore[misc]


def test_unknown_field_is_rejected() -> None:
    """A silently-accepted misspelling is how a credential ends up empty in a rendered email."""
    with pytest.raises(ValidationError):
        CspRecord(
            display_name="A B",
            service_provider="1",
            cell="2",
            typo_field="x",  # type: ignore[call-arg]
        )


# -- ApprovalRequest ----------------------------------------------------------------------------


def test_valid_approval_parses(message: IncomingMessage) -> None:
    req = _approval(message)
    assert req.csp_code == "41570001"
    assert len(req.indian_ips) == 2


@pytest.mark.parametrize("good", ["41570001", "C7728001", "AB1234"])
def test_csp_code_accepts_both_real_formats(message: IncomingMessage, good: str) -> None:
    """41570001 comes from a subject token; C7728001 from an 'EKO id :' body label. A
    digits-only rule would quarantine every lettered account."""
    assert _approval(message, csp_code=good, eko_code=good).csp_code == good


@pytest.mark.parametrize("bad", ["415-70001", "", "  ", "ABCDEFG", "12", "C 7728001"])
def test_csp_code_rejects_junk(message: IncomingMessage, bad: str) -> None:
    with pytest.raises(ValidationError):
        _approval(message, csp_code=bad, eko_code=bad)


def test_csp_code_whitespace_is_stripped(message: IncomingMessage) -> None:
    assert _approval(message, csp_code=" 41570001 ").csp_code == "41570001"


def test_csp_code_is_upper_cased_so_the_cross_check_survives_casing(
    message: IncomingMessage,
) -> None:
    """Subject and body may disagree on case; that must not read as a mismatch."""
    req = _approval(message, csp_code="c7728001", eko_code="C7728001")
    assert req.csp_code == "C7728001"


def test_subject_body_mismatch_quarantines(message: IncomingMessage) -> None:
    """INV-4: two different codes means we do not know which partner this is."""
    with pytest.raises(QuarantineError, match="CSP code mismatch"):
        _approval(message, csp_code="41570001", eko_code="41520001")


def test_empty_ip_list_is_allowed(message: IncomingMessage) -> None:
    """Real approval mail does not always carry 'Indian IP'. Requiring it would quarantine an
    otherwise actionable request; the WHITELIST stage simply has nothing to do."""
    assert _approval(message, indian_ips=()).indian_ips == ()


def test_malformed_ip_rejected(message: IncomingMessage) -> None:
    with pytest.raises(ValidationError):
        _approval(message, indian_ips=("217.50.60.999",))


def test_bad_email_rejected(message: IncomingMessage) -> None:
    with pytest.raises(ValidationError):
        _approval(message, credential_email="not-an-email")


# -- DerivedIdentity ---------------------------------------------------------------------------
#
# Identity comes from the approval MAIL; the DB supplies only what the mail does not carry
# (Initiator ID and the Authenticator Key). See docs/PLAN.md D9.


def _record(display_name: str = "ZENTRO FINTECH PRIVATE LIMITED (41570001)",
            cell: str = "9990001111") -> CspRecord:
    return CspRecord(display_name=display_name, service_provider="51744", cell=cell)


def test_username_and_org_name_come_from_the_mail() -> None:
    identity = DerivedIdentity.from_sources(
        _record(),
        AUTH_KEY,
        partner_name="ZENTRO FINTECH PRIVATE LIMITED",
        org_name="Zentro Fintech Private Limited",
    )
    assert identity.username == "ZENTRO.FINTECH"
    assert identity.org_name == "Zentro Fintech Private Limited"


def test_initiator_id_and_authenticator_come_from_the_db() -> None:
    """Neither value appears in the approval mail, which is why DB_LOOKUP still runs."""
    identity = DerivedIdentity.from_sources(
        _record(cell="9000082281"), AUTH_KEY, partner_name="A B", org_name="Org"
    )
    assert identity.initiator_id == "9000082281"
    assert identity.authenticator_key == AUTH_KEY


@pytest.mark.parametrize(
    ("partner_name", "expected"),
    [
        ("ZENTRO FINTECH PRIVATE LIMITED", "ZENTRO.FINTECH"),
        ("SHARVIN GAURAV SOFTWARE (OPC) PVT LTD", "SHARVIN.GAURAV"),
        ("RAMANA SURESH BABU", "RAMANA.SURESH"),
        ("M/S ABC TRADERS", "MS.ABC"),
        ("  leading   and   inner   spaces ", "leading.and"),
        ("Mixed Case Works", "Mixed.Case"),
        ("A1 B2 C3", "A1.B2"),
    ],
)
def test_username_derivation_cases(partner_name: str, expected: str) -> None:
    identity = DerivedIdentity.from_sources(
        _record(), AUTH_KEY, partner_name=partner_name, org_name="Org"
    )
    assert identity.username == expected


def test_real_mismatch_is_a_warning_not_a_quarantine() -> None:
    """CSPCode 41520001: the subject names the proprietor (RAMANA SURESH BABU), DisplayName the
    trading name (CORVEL SERVICES). A hard gate would quarantine a healthy request."""
    identity = DerivedIdentity.from_sources(
        _record(display_name="CORVEL SERVICES"),
        AUTH_KEY,
        partner_name="RAMANA SURESH BABU",
        org_name="Corvel Services",
    )
    assert identity.username == "RAMANA.SURESH"


def test_unusable_display_name_no_longer_blocks() -> None:
    """CSPCode 27728001 holds DisplayName '9000094737' -- a bare phone number. Now that the mail
    is authoritative, that is not a problem."""
    identity = DerivedIdentity.from_sources(
        _record(display_name="9000094737"),
        AUTH_KEY,
        partner_name="SOME PARTNER LTD",
        org_name="Some Partner Ltd",
    )
    assert identity.username == "SOME.PARTNER"


def test_single_word_partner_name_quarantines() -> None:
    with pytest.raises(QuarantineError, match="fewer than two"):
        DerivedIdentity.from_sources(
            _record(), AUTH_KEY, partner_name="Zentro", org_name="Zentro"
        )


# -- The per-CSP single-token exception (2026-09-04) --------------------------------------------
#
# CSPCode 43260001: the subject and DisplayName both read "Ramanuaj". Owner decision is that this
# one partner gets a one-token username rather than staying quarantined. The rule itself does not
# move: the exception is opt-in per CSP code, and everything below asserts that.


def test_single_token_allowed_when_the_exception_is_on() -> None:
    """The real 43260001 shape: one word in the mail, the same word in DisplayName."""
    identity = DerivedIdentity.from_sources(
        _record(display_name="Ramanuaj"),
        AUTH_KEY,
        partner_name="Ramanuaj",
        org_name="Ramanuaj",
        allow_single_token=True,
    )
    assert identity.username == "Ramanuaj"
    assert identity.org_name == "Ramanuaj"


def test_the_exception_is_off_by_default() -> None:
    """Same inputs, no flag: the two-token rule still quarantines. This is the whole point of
    making it an allowlist rather than a global loosening."""
    with pytest.raises(QuarantineError, match="fewer than two"):
        DerivedIdentity.from_sources(
            _record(display_name="Ramanuaj"),
            AUTH_KEY,
            partner_name="Ramanuaj",
            org_name="Ramanuaj",
        )


def test_the_exception_does_not_truncate_a_normal_two_token_name() -> None:
    """Turning it on for a code whose name is healthy must change nothing about that name."""
    identity = DerivedIdentity.from_sources(
        _record(),
        AUTH_KEY,
        partner_name="ZENTRO FINTECH PRIVATE LIMITED",
        org_name="Org",
        allow_single_token=True,
    )
    assert identity.username == "ZENTRO.FINTECH"


def test_the_exception_still_rejects_an_empty_name() -> None:
    """One token is the new floor, not zero: a blank subject and a blank DisplayName still has
    nothing to build a username from."""
    with pytest.raises(QuarantineError, match="neither the approval mail nor"):
        DerivedIdentity.from_sources(
            _record(display_name="   "),
            AUTH_KEY,
            partner_name="   ",
            org_name="Org",
            allow_single_token=True,
        )


def test_the_exception_still_rejects_a_punctuation_only_name() -> None:
    """A single token that strips to nothing is not a username, exception or not."""
    with pytest.raises(QuarantineError, match="empty username part"):
        DerivedIdentity.from_sources(
            _record(), AUTH_KEY, partner_name="---", org_name="Org", allow_single_token=True
        )


def test_punctuation_only_partner_name_quarantines() -> None:
    with pytest.raises(QuarantineError, match="empty username part"):
        DerivedIdentity.from_sources(
            _record(), AUTH_KEY, partner_name="--- ABC", org_name="Org"
        )


def test_empty_cell_number_quarantines() -> None:
    with pytest.raises(QuarantineError, match="Initiator ID"):
        DerivedIdentity.from_sources(
            _record(cell="  "), AUTH_KEY, partner_name="A B", org_name="Org"
        )


# -- The DB as the last source of a name (2026-08-14) -------------------------------------------
#
# The sender's template dropped `Organization Name`, and a two-token subject cannot yield a partner
# name without loosening the CSP-24190001 boilerplate guard. `ekocsp.DisplayName` is the third
# source -- the same row the Initiator ID and Authenticator Key already come from.


def test_empty_org_name_falls_back_to_the_display_name() -> None:
    identity = DerivedIdentity.from_sources(
        _record(display_name="MERIDIAN CERTIFICATION SERVICES PRIVATE LIMITED"),
        AUTH_KEY,
        partner_name="A B",
        org_name="   ",
    )
    assert identity.org_name == "MERIDIAN CERTIFICATION SERVICES PRIVATE LIMITED"


def test_the_display_name_fallback_drops_the_bracketed_code() -> None:
    """``org_name`` is a duplicate-search term (INV-2) and is documented to hold the plain name.
    Searching for ``NAME (41570001)`` would miss an account a human created under ``NAME``."""
    identity = DerivedIdentity.from_sources(
        _record(),  # DisplayName is "ZENTRO FINTECH PRIVATE LIMITED (41570001)"
        AUTH_KEY,
        partner_name="A B",
        org_name="",
        csp_code="41570001",
    )
    assert identity.org_name == "ZENTRO FINTECH PRIVATE LIMITED"


def test_a_bracketed_suffix_that_is_not_this_code_is_kept() -> None:
    """Only the exact code is stripped. A mismatch is a fact worth carrying into the search."""
    identity = DerivedIdentity.from_sources(
        _record(display_name="ACME (INDIA)"),
        AUTH_KEY,
        partner_name="A B",
        org_name="",
        csp_code="41570001",
    )
    assert identity.org_name == "ACME (INDIA)"


def test_no_partner_name_anywhere_in_the_mail_uses_the_display_name() -> None:
    """The real 2026-08-14 case: `Re: MERIDIAN ... _41930001` is two tokens, so `parse_subject`
    yields no partner name and the body carries none either. Both names come from the DB."""
    identity = DerivedIdentity.from_sources(
        _record(display_name="MERIDIAN CERTIFICATION SERVICES PRIVATE LIMITED"),
        AUTH_KEY,
        partner_name="",
        org_name="",
        csp_code="41930001",
    )
    assert identity.username == "MERIDIAN.CERTIFICATION"
    assert identity.org_name == "MERIDIAN CERTIFICATION SERVICES PRIVATE LIMITED"


def test_silent_mail_and_unusable_display_name_quarantines() -> None:
    """CSPCode 27728001's DisplayName is the bare phone number '9000094737'. While the mail names
    the partner that is survivable; with the mail silent too there is nothing left to derive."""
    with pytest.raises(QuarantineError, match="yields a 3scale username"):
        DerivedIdentity.from_sources(
            _record(display_name="9000094737"),
            AUTH_KEY,
            partner_name="",
            org_name="",
        )


# -- CredentialBundle: the fixture-leakage guard ------------------------------------------------


def test_valid_bundle_builds() -> None:
    bundle = CredentialBundle(
        user_key="9f8e7d6c5b4a39281706f5e4d3c2b1a0",  # type: ignore[arg-type]
        initiator_id="9990001111",
        authenticator_key="11111111-2222-3333-4444-555555555555",  # type: ignore[arg-type]
    )
    assert bundle.user_key.get_secret_value().startswith("9f8e")


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("user_key", "NjkxYWMyYjEtMzlmZi1iM2MwLTUxNjYtOGY1MjIzMmYxYjhh"),
        ("authenticator_key", "691ac2b1-39ff-b3c0-5166-8f52232f1b8a"),
        ("initiator_id", "6000005341"),
    ],
)
def test_spec_sample_values_are_refused(field: str, value: str) -> None:
    """A sample value here means a fixture leaked into a live path (spec 4.5 pre-flight)."""
    payload: dict[str, str] = {
        "user_key": "9f8e7d6c5b4a39281706f5e4d3c2b1a0",
        "initiator_id": "9990001111",
        "authenticator_key": "11111111-2222-3333-4444-555555555555",
    }
    payload[field] = value
    with pytest.raises(QuarantineError, match="sample value"):
        CredentialBundle(**payload)  # type: ignore[arg-type]


@pytest.mark.parametrize("field", ["user_key", "initiator_id", "authenticator_key"])
def test_empty_credential_is_refused(field: str) -> None:
    payload: dict[str, str] = {
        "user_key": "9f8e7d6c5b4a39281706f5e4d3c2b1a0",
        "initiator_id": "9990001111",
        "authenticator_key": "11111111-2222-3333-4444-555555555555",
    }
    payload[field] = "  "
    with pytest.raises(QuarantineError, match="empty"):
        CredentialBundle(**payload)  # type: ignore[arg-type]


def test_secrets_do_not_render_in_repr() -> None:
    bundle = CredentialBundle(
        user_key="9f8e7d6c5b4a39281706f5e4d3c2b1a0",  # type: ignore[arg-type]
        initiator_id="9990001111",
        authenticator_key="11111111-2222-3333-4444-555555555555",  # type: ignore[arg-type]
    )
    assert "9f8e7d6c" not in repr(bundle)


# -- remaining models ---------------------------------------------------------------------------


def test_provisioned_account_records_which_path_was_taken() -> None:
    """'created' is the INV-2 audit trail."""
    assert ProvisionedAccount(
        account_id="a", application_id="b", created=False, password_fingerprint="deadbeef"
    ).created is False


def test_reply_plan_needs_a_recipient() -> None:
    with pytest.raises(ValidationError):
        ReplyPlan(
            to=(),
            cc=(),
            subject="Re: x",
            thread_id="t",
            in_reply_to="<a@b>",
            references="<a@b>",
            quoted_body="",
        )


def test_incoming_message_defaults_are_empty_tuples() -> None:
    msg = IncomingMessage(
        message_id="m",
        thread_id="t",
        rfc822_message_id="<a@b>",
        from_addr="a@b.com",
        subject="s",
        body_text="body",
    )
    assert msg.to == () and msg.cc == ()
    assert msg.references is None


# -- the 3scale Organization/Group Name ----------------------------------------------------------


def test_account_org_name_appends_the_csp_code_in_brackets() -> None:
    """What the portal's "Organization/Group Name" field must receive.

    Matches the convention Eko's own ekocsp.DisplayName already uses, so a pipeline-created account
    is named the same way as one created by hand — and since find_existing searches the CSP code
    FIRST, an account named this way stays findable by code even if the org name is later edited.
    """
    from eko_provision.models import account_org_name

    assert (
        account_org_name("QUILLON SERVICES PRIVATE LIMITED", "41750001")
        == "QUILLON SERVICES PRIVATE LIMITED (41750001)"
    )


def test_account_org_name_is_idempotent() -> None:
    """A name that already carries the code must not become "NAME (X) (X)".

    Not hypothetical: the DB's DisplayName carries the code, so an operator copying from there into
    the approval mail's Organization Name is an obvious way for it to arrive pre-suffixed.
    """
    from eko_provision.models import account_org_name

    already = "ZENTRO FINTECH PRIVATE LIMITED (41570001)"
    assert account_org_name(already, "41570001") == already


def test_account_org_name_trims_before_appending() -> None:
    from eko_provision.models import account_org_name

    assert account_org_name("  Vertisoft Technologies  ", "42200001") == (
        "Vertisoft Technologies (42200001)"
    )


def test_account_org_name_appends_a_different_code_even_if_another_is_present() -> None:
    """Only the code we are provisioning counts as already-present.

    A name carrying some *other* partner's code is drift worth surfacing in the portal, not a
    reason to skip our own suffix.
    """
    from eko_provision.models import account_org_name

    assert account_org_name("SOME ORG (99999999)", "41750001") == "SOME ORG (99999999) (41750001)"
