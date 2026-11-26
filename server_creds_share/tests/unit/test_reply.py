from __future__ import annotations

import pytest
from pydantic import ValidationError

from eko_provision.gmail.reply import (
    build_recipients,
    build_references,
    build_reply_plan,
    normalise_subject,
    quote_original,
)
from eko_provision.models import IncomingMessage

SELF = "eps.support@eko.co.in"

# Mirrors the spec 4.7 example exactly.
ORIGINAL = IncomingMessage(
    message_id="m1",
    thread_id="t1",
    rfc822_message_id="<CAF123@mail.gmail.com>",
    references="<older1@mail.gmail.com> <older2@mail.gmail.com>",
    date_header="Mon, 3 Aug 2026 at 10:00",
    from_addr="eps.support@eko.co.in",  # type: ignore[arg-type]
    from_display="Sales Engineer",
    to=("onboarding.teamsupport@eko.co.in",),  # type: ignore[arg-type]
    cc=(  # type: ignore[arg-type]
        "priya.mehta@eko.co.in",
        "neha.rani@eko.co.in",
        "info@corveltransportservices.com",
    ),
    subject="Re: Request to Activate Account_RAMANA SURESH BABU_41520001",
    body_text="Dear Team,\nI have approved this account for the credentials\n",
)


# -- subject -----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "subject",
    [
        "Request to Activate Account_X_1",
        "Re: Request to Activate Account_X_1",
        "RE: Re: Request to Activate Account_X_1",
        "Fwd: Re: Request to Activate Account_X_1",
        "re:re:re: Request to Activate Account_X_1",
        "  Re:   Request to Activate Account_X_1",
    ],
)
def test_exactly_one_re_prefix(subject: str) -> None:
    """Stacked markers are the visible symptom of a bot replying to itself."""
    assert normalise_subject(subject) == "Re: Request to Activate Account_X_1"


def test_empty_subject_is_handled() -> None:
    assert normalise_subject("") == "Re:"
    assert normalise_subject("Re:") == "Re:"


def test_re_inside_the_subject_is_not_stripped() -> None:
    assert normalise_subject("Report: Re-activation request") == "Re: Report: Re-activation request"


# -- recipients --------------------------------------------------------------------------------


def test_sender_moves_into_to() -> None:
    original = ORIGINAL.model_copy(update={"from_addr": "someone@partner.com"})
    to, _ = build_recipients(original, SELF)
    assert "someone@partner.com" in to


def test_original_to_is_preserved() -> None:
    to, _ = build_recipients(ORIGINAL, SELF)
    assert "onboarding.teamsupport@eko.co.in" in to


def test_cc_is_preserved() -> None:
    _, cc = build_recipients(ORIGINAL, SELF)
    assert set(cc) == {
        "priya.mehta@eko.co.in",
        "neha.rani@eko.co.in",
        "info@corveltransportservices.com",
    }


def test_self_is_removed_from_both_lists() -> None:
    """Left in, the draft mails us -- and on a thread with an auto-responder that loops."""
    original = ORIGINAL.model_copy(
        update={"to": ("onboarding.teamsupport@eko.co.in", SELF), "cc": (SELF, "x@y.com")}
    )
    to, cc = build_recipients(original, SELF)
    assert SELF not in to
    assert SELF not in cc


def test_self_removal_is_case_insensitive() -> None:
    original = ORIGINAL.model_copy(update={"to": ("Eps.Support@EKO.co.in",), "cc": ()})
    to, _ = build_recipients(original, SELF)
    assert to == ()


def test_duplicates_collapse_across_to_and_cc() -> None:
    """Being in both lists is how a recipient gets two copies."""
    original = ORIGINAL.model_copy(
        update={"from_addr": "a@b.com", "to": ("a@b.com", "c@d.com"), "cc": ("A@B.COM", "c@d.com")}
    )
    to, cc = build_recipients(original, SELF)
    assert to == ("a@b.com", "c@d.com")
    assert cc == ()


def test_display_names_do_not_defeat_dedupe() -> None:
    original = ORIGINAL.model_copy(
        update={"from_addr": "priya.mehta@eko.co.in", "to": (), "cc": ("priya.mehta@eko.co.in",)}
    )
    to, cc = build_recipients(original, SELF)
    assert to == ("priya.mehta@eko.co.in",)
    assert cc == ()


def test_order_is_stable_sender_first() -> None:
    original = ORIGINAL.model_copy(update={"from_addr": "z@z.com", "to": ("a@a.com", "b@b.com")})
    to, _ = build_recipients(original, SELF)
    assert to == ("z@z.com", "a@a.com", "b@b.com")


# -- threading ---------------------------------------------------------------------------------


def test_references_extends_the_chain() -> None:
    """Replacing rather than extending fragments long threads in non-Gmail clients."""
    refs = build_references(ORIGINAL).split()
    assert refs == [
        "<older1@mail.gmail.com>",
        "<older2@mail.gmail.com>",
        "<CAF123@mail.gmail.com>",
    ]


def test_references_from_an_empty_chain() -> None:
    original = ORIGINAL.model_copy(update={"references": None})
    assert build_references(original) == "<CAF123@mail.gmail.com>"


def test_references_does_not_duplicate_an_already_present_id() -> None:
    original = ORIGINAL.model_copy(update={"references": "<CAF123@mail.gmail.com>"})
    assert build_references(original) == "<CAF123@mail.gmail.com>"


# -- quoting -----------------------------------------------------------------------------------


def test_quote_uses_the_rfc_header_and_display_name() -> None:
    quoted = quote_original(ORIGINAL)
    assert quoted.startswith("On Mon, 3 Aug 2026 at 10:00, Sales Engineer <eps.support@eko.co.in> wrote:")
    assert "> Dear Team," in quoted


def test_quote_without_a_date_header() -> None:
    original = ORIGINAL.model_copy(update={"date_header": None})
    assert quote_original(original).startswith("Sales Engineer <eps.support@eko.co.in> wrote:")


def test_blank_lines_are_quoted_as_bare_markers() -> None:
    original = ORIGINAL.model_copy(update={"body_text": "one\n\ntwo"})
    assert "> one\n>\n> two" in quote_original(original)


# -- the quote is one level deep, never the whole thread -----------------------------------------

#: A reply as it really arrives: the sender's own text, then the turn they answered, then the turn
#: before that. Every mail in a live thread looks like this, which is why quoting ``body_text``
#: whole meant every reply we sent carried the entire history. CSP 43770001's went out at nesting
#: depth seven, 330 lines, three copies of the partner's disclaimer.
NESTED_BODY = """I have approved this account for the credentials.

Eko Code- 43770001

On Thu, Aug 13, 2026 at 4:26 PM Nikhil Rao <nikhil@globalbazaar.com> wrote:

> Developer Name: Nikhil Rao
> secret_key: 12ePTZolsOAaZbXd7qaA+7hUIJT+TjbUXbVwOREAJV8=
>
> > Dear Partner,
> > I am waiting for your response.
> >
> > *****************
> > Disclaimer
> > *****************
> > The contents of this e-mail are confidential.
"""


def test_the_quote_stops_at_the_first_boundary() -> None:
    """Only what this sender typed. The thread behind them is already in the recipients' clients."""
    quoted = quote_original(ORIGINAL.model_copy(update={"body_text": NESTED_BODY}))

    assert "> I have approved this account for the credentials." in quoted
    assert "> Eko Code- 43770001" in quoted
    # Nothing from the turns underneath, at any depth.
    assert "Nikhil Rao" not in quoted
    assert "Disclaimer" not in quoted
    assert ">>" not in quoted.replace("> >", "")


def test_the_quote_does_not_copy_secrets_forward() -> None:
    """The reason this is more than a cosmetic fix.

    Reply-all recipient lists grow as a thread goes on. Re-quoting the whole history means a key
    pasted eight turns ago is re-sent to everyone added since, every time -- a disclosure we get
    nothing for. ``credentials`` mail is addressed deliberately; a quote block is not.
    """
    quoted = quote_original(ORIGINAL.model_copy(update={"body_text": NESTED_BODY}))

    assert "secret_key" not in quoted
    assert "12ePTZolsOAaZbXd7qaA" not in quoted


def test_a_body_that_is_only_quoted_history_yields_no_quote() -> None:
    """Then we send our sentence alone rather than an attribution line with nothing under it.

    Threading rides on ``In-Reply-To``/``References``, so the conversation is not lost.
    """
    only_history = "On Thu, Aug 13, 2026 at 4:26 PM Someone <a@b.com> wrote:\n> earlier text\n"
    original = ORIGINAL.model_copy(update={"body_text": only_history})

    assert quote_original(original) == ""


def test_no_quote_means_the_reply_body_stands_alone() -> None:
    """``build_reply_message`` must not leave a dangling blank block when the quote is empty."""
    from eko_provision.gmail.drafts import build_reply_message

    original = ORIGINAL.model_copy(
        update={"body_text": "On Thu, Aug 13, 2026 at 4:26 PM A <a@b.com> wrote:\n> gone\n"}
    )
    plan = build_reply_plan(original, SELF)
    message = build_reply_message(plan, "Hi Team,\nCredentials have been shared.", SELF)

    assert message.get_content().strip() == "Hi Team,\nCredentials have been shared."


# -- the whole plan ----------------------------------------------------------------------------


def test_plan_threads_correctly() -> None:
    plan = build_reply_plan(ORIGINAL, SELF)
    assert plan.thread_id == "t1"
    assert plan.in_reply_to == "<CAF123@mail.gmail.com>"
    assert plan.references.endswith("<CAF123@mail.gmail.com>")
    assert plan.subject == "Re: Request to Activate Account_RAMANA SURESH BABU_41520001"


def test_plan_uses_a_supplied_body() -> None:
    plan = build_reply_plan(ORIGINAL, SELF, body="Hi Team,\n\nCredentials have been shared.\n")
    assert plan.quoted_body.startswith("Hi Team,")


def test_plan_with_no_remaining_recipients_is_rejected() -> None:
    """A reply addressed to nobody is a bug, not a draft -- ReplyPlan refuses to build."""
    original = ORIGINAL.model_copy(update={"from_addr": SELF, "to": (), "cc": ()})
    with pytest.raises(ValidationError):
        build_reply_plan(original, SELF)
