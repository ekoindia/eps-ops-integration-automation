"""Reading a Postman screenshot: the URL bar, and the headers grid OCR mangles.

Two defects, both found by measuring real transcriptions in `data/ocr_cache/`
rather than by a test failing.

**The URL bar.** Postman renders it as `POST  <url>  Send`, and
`_HTTP_REQUEST_LINE` anchored the target to end-of-line -- so the **Send button
made the method unreadable on every Postman screenshot**, and `METHOD.MATCH`
told partners "the HTTP method used was not visible in what was shared" about a
picture showing `POST` in the largest text on it.

**The headers grid.** `_HEADER_ROW` wanted `name<space>value` on one line.
Measured: 2 of the 10 real screenshots showing a `KEY VALUE` grid yielded no
header at all. Three transcription shapes account for it -- the row's checkbox
widget, the gap between the columns lost, and the value wrapped onto the next
line -- and each one produced **zero** credentials from a grid that was
perfectly legible to a person.

The guards matter as much as the fixes here: every change makes these patterns
accept *more*, and a header called `secret-key` whose value is the word `is`
would be worse than reading nothing.
"""

from __future__ import annotations

import pytest

from app.domain.enums import EvidenceSource
from app.domain.models import Attachment, Message
from app.evidence.normalizer import normalize_messages

URL = "https://api.eko.in:25002/ekoicici/v3/tools/kyc/pan-advanced"
DEVELOPER_KEY = "becb1c1c2c1c1c1c1c1c1c1c1c1c1c1a"
SECRET_KEY = "sagGSKgal2e41YeB7UGggJZ0fs/srS3Lo3zuM5nxqP0="
TIMESTAMP = "1756700000000"

CREDENTIALS = ("developer_key", "secret_key", "secret_key_timestamp")


def read(text: str):
    """Normalise one OCR'd screenshot, exactly as the pipeline would."""
    message = Message(
        message_id="m1",
        body="",
        attachments=(
            Attachment(
                attachment_id="a1",
                filename="postman.png",
                text=text,
                source=EvidenceSource.ATTACHMENT_OCR,
            ),
        ),
    )
    request, _response = normalize_messages([message])
    return request


def found(request) -> set[str]:
    return {name for name in CREDENTIALS if request.evidence.get(name) is not None}


# -- the URL bar -----------------------------------------------------------
@pytest.mark.parametrize(
    "line",
    [
        f"POST {URL}",
        f"POST {URL} Send",            # the button, which is always there
        f"POST  {URL}   Send",         # column padding OCR preserves
        f"POST {URL} HTTP/1.1",        # a raw request line, unchanged
        f"GET {URL} Send",
    ],
    ids=["bare", "send", "padded-send", "http-version", "get-send"],
)
def test_the_method_survives_the_send_button(line):
    assert read(line + "\n").method in ("POST", "GET")


@pytest.mark.parametrize(
    "line",
    [
        "we POST the form again",              # prose, no target
        f"POST {URL} and it failed badly",     # a sentence continuing past it
        f"the docs are at {URL} if you need",  # a link in prose
    ],
    ids=["prose-verb", "sentence-after-url", "link-in-prose"],
)
def test_prose_is_still_not_a_request_line(line):
    """The bound is **one** short word. A sentence after the URL must stay
    unreadable, or a documentation link in a paragraph becomes a request."""
    assert read(line + "\n").method is None


# -- the headers grid ------------------------------------------------------
def grid(rows: str) -> str:
    return f"POST {URL} Send\nParams Authorization Headers (4) Body\nKEY VALUE\n{rows}"


SHAPES = {
    "clean": (
        f"developer_key           {DEVELOPER_KEY}\n"
        f"secret-key              {SECRET_KEY}\n"
        f"secret-key-timestamp    {TIMESTAMP}\n"
    ),
    "checkbox-widget": (
        f"[x] developer_key       {DEVELOPER_KEY}\n"
        f"[x] secret-key          {SECRET_KEY}\n"
        f"[x] secret-key-timestamp {TIMESTAMP}\n"
    ),
    "gap-lost": (
        f"developer_key{DEVELOPER_KEY}\n"
        f"secret-key{SECRET_KEY}\n"
        f"secret-key-timestamp{TIMESTAMP}\n"
    ),
    "value-wrapped": (
        f"developer_key\n{DEVELOPER_KEY}\n"
        f"secret-key\n{SECRET_KEY}\n"
        f"secret-key-timestamp\n{TIMESTAMP}\n"
    ),
    "mixed": (
        f"[x] developer_key\n{DEVELOPER_KEY}\n"
        f"secret-key{SECRET_KEY}\n"
        f"[x] secret-key-timestamp   {TIMESTAMP}\n"
    ),
}


@pytest.mark.parametrize("shape", sorted(SHAPES), ids=sorted(SHAPES))
def test_every_grid_shape_yields_all_three_credentials(shape):
    assert found(read(grid(SHAPES[shape]))) == set(CREDENTIALS)


def test_the_longest_known_name_is_not_split_into_a_shorter_one():
    """The bug in the first cut of this fix, kept as its own test.

    The no-gap pattern backtracked into a shorter known name:
    `secret-key-timestamp` read as `secret-key` with the value `-timestamp`.
    That failed `_HEADER_VALUE` **and** consumed the line, so the wrapped-value
    reading behind it never ran and the row produced nothing.
    """
    request = read(grid(f"secret-key-timestamp\n{TIMESTAMP}\n"))
    assert request.evidence.get("secret_key_timestamp") is not None
    assert request.evidence.get("secret_key") is None


# -- the guards ------------------------------------------------------------
@pytest.mark.parametrize(
    "row",
    [
        "developer_key is wrong",        # prose about the header
        "secret-key missing",
        "developer_key required",        # a documentation table
        "secret-key string",
        "secret-key-timestamp",          # a bare name, nothing under it
        "developer_key\nplease send it", # a name, then a sentence
    ],
    ids=["is-wrong", "missing", "required", "string", "bare-name", "name-then-prose"],
)
def test_no_guard_case_becomes_a_credential(row):
    """Each of these would be a header whose value is an English word.

    Worse than reading nothing: it puts a garbage credential into the evidence
    index, and every verdict downstream is then about a value nobody sent.
    """
    assert found(read(grid(row + "\n"))) == set()


def test_a_wrapped_value_never_reaches_past_the_next_line():
    """One line of lookahead, never more. A value two lines down belongs to a
    different row, and reaching for it would attribute one field's value to
    another field."""
    request = read(grid(f"developer_key\n\n{DEVELOPER_KEY}\n"))
    assert request.evidence.get("developer_key") is None


# -- a grid whose values were whited out in the middle ----------------------
#: Topaz's production PAN Lite 401 (thread 1a10bf88de37a153), as Groq read
#: it, with the visible key fragments swapped for test values. The partner
#: covered the middle of each value with a white box; OCR left a gap and, on
#: the timestamp, a stray glyph from the box's edge. Every credential row was
#: dropped, and the bot refused the ticket five times as "production 401 = ours".
REDACTED_GRID = """POST
https://api.eko.in:25002/ekoicici/v3/tools/kyc/pan-lite
Send
Headers 9 hidden
Key Value Description Bulk Edit Presets
✓ developer_key a1b2c3d4 e5f6a7b8c9d0e1f2a
✓ secret-key ecFdAa5 z6l4HjnEcpNHP7Nbu
✓ secret-key-timestamp 1775e 15166
✓ Content-Type application/json
401 Unauthorized 47 ms 177 B
1 Unauthorized"""


def test_a_whited_out_timestamp_keeps_its_visible_digits():
    request = read(REDACTED_GRID)
    # The stray `e` at the box's edge is dropped, never read as a digit.
    assert request.header("secret-key-timestamp") == "1775****15166"


def test_whited_out_keys_are_declared_never_judged():
    """Sent, not shown: OCR garbles a key's visible runs, and a masked key is
    judged character by character -- a misread would become "your key is wrong"."""
    request = read(REDACTED_GRID)
    assert request.header("developer_key") is None
    assert request.header("secret-key") is None
    declared = {name.lower().replace("_", "-") for name in request.declared_headers}
    assert {"developer-key", "secret-key"} <= declared


def test_typed_text_is_not_read_as_a_redaction():
    """A gap inside a credential is a redaction only in a picture; typed
    redactions use `*`, and the body scanners own typed text."""
    message = Message(
        message_id="m1", body="secret-key-timestamp 1775 15166\n", sender="p@example.com"
    )
    request, _response = normalize_messages([message])
    assert request.header("secret-key-timestamp") != "1775****15166"


@pytest.mark.parametrize(
    "line",
    [
        "secret-key string required",          # a documentation table
        "developer_key is missing",            # prose
        "secret-key-timestamp 1775 15166 ms",  # three tokens
    ],
)
def test_a_two_word_row_is_not_a_redaction(line):
    assert found(read(line + "\n")) == set()
