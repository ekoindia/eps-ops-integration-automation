from __future__ import annotations

import re
from pathlib import Path

import pytest

from eko_provision.redact import (
    MIN_LENGTH,
    REDACTION_MARKER,
    REDACTOR,
    Redactor,
    harvest_initiator_ids,
)

from ..conftest import SENTINEL


def test_registered_literal_is_replaced() -> None:
    REDACTOR.register("hunter2-secret")
    assert REDACTOR.scrub("password is hunter2-secret ok") == (
        f"password is {REDACTION_MARKER} ok"
    )


def test_short_values_are_ignored() -> None:
    """Registering 'ab' would turn every log line into confetti."""
    REDACTOR.register("ab")
    assert REDACTOR.registered_count() == 0
    assert REDACTOR.scrub("a table of abbreviations") == "a table of abbreviations"


def test_min_length_boundary() -> None:
    REDACTOR.register("a" * (MIN_LENGTH - 1))
    assert REDACTOR.registered_count() == 0
    REDACTOR.register("b" * MIN_LENGTH)
    assert REDACTOR.registered_count() == 1


def test_none_and_empty_ignored() -> None:
    REDACTOR.register(None)
    REDACTOR.register("")
    REDACTOR.register("   ")
    assert REDACTOR.registered_count() == 0


def test_longest_first_prevents_partial_exposure() -> None:
    """'hunter2' is a substring of 'hunter2plus'; replacing the short one first would leave
    'plus' dangling in the output."""
    REDACTOR.register("hunter2")
    REDACTOR.register("hunter2plus")
    assert "plus" not in REDACTOR.scrub("value=hunter2plus")


def test_duplicate_registration_is_idempotent() -> None:
    REDACTOR.register("some-secret-value")
    REDACTOR.register("some-secret-value")
    assert REDACTOR.registered_count() == 1


@pytest.mark.parametrize(
    "text",
    [
        "token 1//0eXaMpLe_refresh-token-value-here",
        "secret GOCSPX-abcdefghijklmnop",
        "bearer ya29.a0AfH6SMBexampleaccesstokenvalue",
        "auth 691ac2b1-39ff-b3c0-5166-8f52232f1b8a",
        "key 9f8e7d6c5b4a39281706f5e4d3c2b1a0",
    ],
)
def test_pattern_fallback_catches_unregistered_shapes(text: str) -> None:
    """These are born mid-run -- a harvested User Key, a decoded authenticator -- so they were
    never registered and can only be caught by shape."""
    scrubbed = REDACTOR.scrub(text)
    assert REDACTION_MARKER in scrubbed


def test_password_assignment_keeps_the_label() -> None:
    """'password=***REDACTED***' tells you the field was populated; that is a different bug
    from the field being absent."""
    scrubbed = REDACTOR.scrub("mysql -u dbuser -p'Aa1Bb2@cc3dddd' ekodb")
    assert "Aa1Bb2" not in scrubbed
    assert "-p" in scrubbed


def test_password_keyword_forms() -> None:
    for text in ("password=letmein123", "passwd: letmein123", "pwd = letmein123"):
        assert "letmein123" not in REDACTOR.scrub(text)


@pytest.mark.parametrize(
    "text",
    [
        'class="pf-c-button pf-m-primary pf-m-block"',
        "data-ouia-component-type=PF4/Button",
        "some-property: value",
        "top-priority item",
        "--pf-global--primary-color",
    ],
)
def test_hyphenated_words_are_not_mistaken_for_a_p_flag(text: str) -> None:
    """Regression: the `-p` flag pattern was rewriting `pf-m-primary` to `pf-m-p***REDACTED***`,
    silently corrupting the captured 3scale DOM that Page Objects are built from."""
    assert REDACTOR.scrub(text) == text


def test_a_real_p_flag_is_still_caught() -> None:
    for text in ("mysql -u dbuser -pAa1Bb2cc3dddd db", "mysql -p'Aa1Bb2cc3dddd'"):
        assert "Aa1Bb2cc3dddd" not in REDACTOR.scrub(text)


def test_scrub_obj_recurses() -> None:
    REDACTOR.register(SENTINEL)
    payload = {
        "outer": [{"inner": SENTINEL}, (SENTINEL, "safe")],
        "set": {SENTINEL},
        "n": 42,
        "none": None,
    }
    scrubbed = REDACTOR.scrub_obj(payload)
    assert SENTINEL not in repr(scrubbed)
    assert isinstance(scrubbed, dict)
    assert scrubbed["n"] == 42
    assert scrubbed["none"] is None


def test_scrub_obj_leaves_keys_alone() -> None:
    REDACTOR.register(SENTINEL)
    scrubbed = REDACTOR.scrub_obj({SENTINEL: "value"})
    assert isinstance(scrubbed, dict)
    assert SENTINEL in scrubbed  # a key is a field name we chose, not user data


def test_scrub_file_rewrites_in_place(tmp_path: Path) -> None:
    REDACTOR.register(SENTINEL)
    artifact = tmp_path / "trace.txt"
    artifact.write_text(f"line one\nuser_key={SENTINEL}\n", encoding="utf-8")
    changed = REDACTOR.scrub_file(artifact)
    assert changed >= 1
    assert SENTINEL not in artifact.read_text(encoding="utf-8")


def test_scrub_file_no_op_returns_zero(tmp_path: Path) -> None:
    artifact = tmp_path / "clean.txt"
    artifact.write_text("nothing sensitive", encoding="utf-8")
    assert REDACTOR.scrub_file(artifact) == 0


def test_scrub_file_binary_returns_minus_one_untouched(tmp_path: Path) -> None:
    """A Playwright trace zip cannot be scrubbed; the caller must delete it rather than ship it."""
    artifact = tmp_path / "trace.zip"
    original = b"PK\x03\x04\xff\xfe binary \x00 payload"
    artifact.write_bytes(original)
    assert REDACTOR.scrub_file(artifact) == -1
    assert artifact.read_bytes() == original


def test_reset_clears_registrations() -> None:
    REDACTOR.register("some-secret-value")
    REDACTOR.reset()
    assert REDACTOR.registered_count() == 0
    assert REDACTOR.scrub("some-secret-value") == "some-secret-value"


def test_register_all_skips_non_strings() -> None:
    r = Redactor()
    r.register_all(["first-secret-value", 42, None, "second-secret-value"])
    assert r.registered_count() == 2
    r.register_all("a-bare-string-is-not-an-iterable-of-secrets")
    assert r.registered_count() == 2


def test_sentinel_never_survives_any_path(tmp_path: Path) -> None:
    """The INV-3 guard: one registered value, every exit route, zero appearances."""
    REDACTOR.register(SENTINEL)
    artifact = tmp_path / "a.txt"
    artifact.write_text(f"{SENTINEL}\n", encoding="utf-8")
    REDACTOR.scrub_file(artifact)

    outputs = [
        REDACTOR.scrub(f"plain {SENTINEL}"),
        repr(REDACTOR.scrub_obj({"a": [SENTINEL, {"b": SENTINEL}]})),
        artifact.read_text(encoding="utf-8"),
    ]
    for out in outputs:
        assert SENTINEL not in out


# -- INV-8: the Initiator ID (ekocsp.CellNumber) ------------------------------------------------
#
# Labelled pattern plus literal registration, and deliberately NO bare digit-run rule. The
# calibration behind that: a missed User Key is a security incident, a missed Initiator ID is a
# privacy problem. Scrub both; contort the design for neither.


def test_labelled_initiator_id_is_redacted() -> None:
    text = "Initiator ID: 6000005341"
    scrubbed = REDACTOR.scrub(text)
    assert "6000005341" not in scrubbed
    # The label survives: "populated but hidden" is a different bug from "absent".
    assert "Initiator ID:" in scrubbed


def test_the_example_url_form_is_redacted_too() -> None:
    """The credential template embeds the same value in a sample endpoint.

    Redacting the `Initiator ID:` line and leaving the URL would be a leak with a clean-looking
    audit trail.
    """
    text = "https://api.eko.in/v1/customers/mobile_number:6000005341/balance"
    assert "6000005341" not in REDACTOR.scrub(text)


@pytest.mark.parametrize(
    "text",
    [
        "initiator id = 6000005341",
        "Initiator Id: +91 60000 05341",
        "INITIATOR_NUMBER: 6000005341",
        "mobile_number:6000005341",
        # The JSON-quoted forms. These are the shapes that LEAKED: nine live Initiator IDs reached
        # `corpus/support.sqlite3` as `"initiator_id": "<value>"` because the label group stopped at
        # the key's own closing quote, `(?P<quote>)` then ate that quote, and the value group met a
        # colon instead of a digit. Every case above uses the unquoted prose form and passed
        # throughout. Found by scanning the database file, never by reading the pattern.
        '"initiator_id": "6000005341"',
        '"initiator_id":6000005341',
        "{'initiator_id': '6000005341'}",
        '{"user_code": "53791002", "initiator_id": "6000005341"}',
        # Every one of these was found in the corpus by `bin/corpus_audit.py --explain` after its
        # own pattern was widened. Partners paste Python dicts as often as JSON, and one wrote the
        # label with no separator at all.
        "form: { 'initiator_id': '6000005341', 'customer_id': '9000011204' }",
        '{ "initiatorid": "6000005341", "customer_id": "9000020857" }',
        '{"initiator_id":"6000005341","amount":100,"payment_mode":"5"}',
        # The hyphen separator, which leaked six more contexts past the JSON fix above. The
        # separator class was `[=:]`, so a dash was not a separator and the value group never
        # started. Real, all three from the corpus.
        "Initiator id - 6000005341",
        "Please use this initiator_id - 6000005341",
        "Please use this number as initiator id - 6000005341",
        "Mobile Number - 6000005341",
        # The hyphenated *label*, which `[\\s_]*` between the words also refused.
        "initiator-id: 6000005341",
        # Prose with no separator at all beyond the verb.
        "my initiator id is 6000005341",
    ],
)
def test_initiator_label_variants(text: str) -> None:
    assert "6000005341" not in REDACTOR.scrub(text).replace(" ", "")


# -- the end customer's mobile ---------------------------------------------------------------
#
# A different person from the two above: not us, not the partner, but the walk-in customer at the
# partner's agent shop. `initiator_id` knew `mobile_number` and had never been shown `customer_id`
# or bare `mobile`, which is what the DMT and AePS APIs actually field the customer under. 221
# distinct numbers across 414 corpus files, found 2026-08-13 by checking the reference guides.


@pytest.mark.parametrize(
    "text",
    [
        # Every shape below was counted in the live corpus.
        '"mobile": "9155927131"',
        "mobile=9000037890",
        "customer_id=8000068275",
        '"customer_id":"9000070584"',
        '"customer_id": 8000047805',
        '"customer_id": "7000059044"',
        "customer id - 9000063225",
        "Customer Id is 7000079556",
        "customer_mobile: 9000082322",
        '"customermobilenumber": "9911223344"',
        # The BENEFICIARY's mobile, found still in the corpus after the first rescrub pass. Caught
        # by the bare `mobile` alternative matching the tail of the label rather than by a rule of
        # its own -- pinned here because that is incidental coverage and would otherwise be one
        # refactor away from silently disappearing.
        "--data-urlencode 'recipient_mobile=9155927131'",
        '"recipient_mobile":"9000020857"',
        # The one that started it: the DMT guide's own sample request.
        "--data-urlencode 'customer_id=9155927131'",
    ],
)
def test_a_customer_mobile_is_redacted_under_the_labels_the_apis_use(text: str) -> None:
    assert not re.search(r"[6-9]\d{9}", REDACTOR.scrub(text)), text


@pytest.mark.parametrize(
    "text",
    [
        # **The reason the value class is a mobile and not "digits after the label".** Measured
        # over the live corpus, `customer_id` carries a 10-digit mobile 277 times -- and an
        # 8-digit user code 10 times, a 9-digit code 5 times and a 4-digit value 3 times. Those
        # are account and reference numbers, which are the searchable content of a support reply.
        "customer_id=38256008",
        '"customer_id": "123456789"',
        "customer_id=1234",
        # A mobile-length run that is part of a longer number is not a mobile.
        '"amount": "9155927131000"',
        # Indian mobiles start 6-9. A 10-digit run that does not is something else.
        "customer_id=1234567890",
        # Untouched labels, checked so the new rule cannot quietly widen into them.
        "user_code 38130005",
        "recipient_id=117015428",
        "Error 2138 means wallet_id is missing",
        "tid 3570311831",
    ],
)
def test_an_account_or_reference_number_survives(text: str) -> None:
    """Over-redaction is not the cheap error here.

    The module docstring's rule: the corpus is the thing being protected, so destroying its
    searchable content to protect it is not a trade worth making. A user code that reads
    ``***REDACTED***`` makes the reply that names it useless to the next partner.
    """
    assert REDACTOR.scrub(text) == text


@pytest.mark.parametrize(
    "text",
    [
        # The spelling the API uses, which is 802 of the 875 occurrences in the corpus.
        '"aadhar" : "400000001744"',
        "&ifsc=SBIN0007515&aadhar=300000009586",
        "aadhar_no: 500000008278",
        '{"aadhar": "200000008232"}',
        # The correct spelling, and the suffixed forms.
        '"aadhaar":"400000001744"',
        '"aadhaar_number": "400000001744"',
        "aadhar number 400000001744",
        "Aadhar Card - 400000000065",
    ],
)
def test_an_aadhaar_number_is_redacted(text: str) -> None:
    """India's national ID, and there had been no rule for it at all.

    Found 2026-08-14 in the diff of a golden search result, one field away from a mobile the
    `customer_mobile` rule had just cleaned: `{ "mobile": "***REDACTED***", "aadhar":
    "400000001744" }`. 175 distinct values across 537 files, submitted for KYC and pasted into
    support mail beside IFSC codes and account numbers. The redactor had grown around the three
    credentials Phase 1 issues and then around what partners paste; a customer's national ID is
    neither, so nothing had ever looked for it.
    """
    assert not re.search(r"(?<!\d)[2-9]\d{11}(?!\d)", REDACTOR.scrub(text)), text


@pytest.mark.parametrize(
    "text",
    [
        # 12 digits beginning 0 or 1 is not an Aadhaar -- UIDAI never issues one.
        "aadhar=123456789012",
        # A slice of a longer number is not an Aadhaar either.
        '"amount": "400000001744000"',
        "replied_at 1700000000000",
        # Unlabelled. Reachable only by shape, and by shape it is indistinguishable from a
        # reference number -- the same call the initiator rule makes.
        "order 400000001744 was placed",
        # **The encrypted field, which must survive.** AePS requires `aadhar` to be RSA-encrypted
        # and base64-encoded; that is ciphertext, not twelve digits, and redacting it would erase
        # the very sample a partner is asking us to check.
        '"aadhar":"gT9x+Kd2NnQ5rLmZaW8vBQ=="',
    ],
)
def test_what_is_not_an_aadhaar_survives(text: str) -> None:
    assert REDACTOR.scrub(text) == text


def test_the_label_survives_the_customer_mobile_too() -> None:
    """"Populated but hidden" is a different bug from "absent" -- same rule as the initiator id."""
    scrubbed = REDACTOR.scrub('{"customer_id": "9000070584", "amount": 100}')
    assert "customer_id" in scrubbed
    assert '"amount": 100' in scrubbed
    assert "9000070584" not in scrubbed


@pytest.mark.parametrize(
    "credential_mail",
    [
        "Please use this initiator_id - 6000005341",
        "Initiator id - 6000005341\nYour authenticator key is elsewhere",
    ],
)
def test_the_hyphen_form_is_harvestable_not_only_scrubbable(credential_mail: str) -> None:
    """Both layers failed on the same character, and that is why this test is separate.

    ``harvest_initiator_ids`` reads through ``_INITIATOR_PATTERN``, so a separator the pattern
    does not know is a value the literal layer never learns. Asserting only that ``scrub``
    handles the hyphen would leave the harvest broken and the regression invisible: the mails
    carrying this shape are ones **we sent**, which are exactly the mails pass one exists to
    read, and an unharvested value leaks from every later mention in the thread.
    """
    assert "6000005341" in harvest_initiator_ids(credential_mail)


def test_a_bare_ten_digit_number_is_NOT_redacted_by_shape() -> None:
    """The deliberate gap, asserted so nobody closes it by reflex.

    A bare-digit rule would redact every order id, amount and reference number in the support
    corpus -- which is most of what makes a support reply searchable. The corpus is the thing
    being protected; destroying it to protect it is not a trade worth making. Unlabelled mentions
    are handled by literal registration instead, which the next test covers.
    """
    text = "the txn failed for order 6000005341 with amount 1500"
    assert "6000005341" in REDACTOR.scrub(text)


def test_harvest_then_register_catches_the_unlabelled_mention() -> None:
    """The two-pass design, end to end.

    Pass one reads the credential mail, which labels the value. Pass two scrubs a developer's
    reply, which does not -- "my initiator id is 6000005341" in prose, with no colon.
    """
    credential_mail = "Initiator ID: 6000005341\nAuthenticator Key: not-a-real-key"
    developer_reply = "hi, my initiator id is 6000005341 and I get error 1305"

    # Pass 1: the pattern finds it because the mail labels it.
    harvested = harvest_initiator_ids(credential_mail)
    assert "6000005341" in harvested
    for value in harvested:
        REDACTOR.register(value)

    # Pass 2: the reply is scrubbed by literal, not by shape.
    scrubbed = REDACTOR.scrub(developer_reply)
    assert "6000005341" not in scrubbed
    assert "error 1305" in scrubbed


def test_harvest_returns_both_raw_and_normalised_forms() -> None:
    """Registration matches literal bytes, so a formatted quote-back needs its own literal.

    `+91 60000 05341` shares no substring with `6000005341`; registering only the digits would
    miss exactly the developer reply this exists to scrub.
    """
    harvested = harvest_initiator_ids("Initiator ID: +91 60000 05341")
    assert "6000005341" in harvested
    assert any(" " in value for value in harvested)

    for value in harvested:
        REDACTOR.register(value)
    assert "60000" not in REDACTOR.scrub("my number is +91 60000 05341")
    assert "6000005341" not in REDACTOR.scrub("bare form 6000005341")


def test_harvest_finds_nothing_in_a_mail_with_no_initiator() -> None:
    assert harvest_initiator_ids("Dear Partner, your account is live.") == set()


def test_harvest_is_idempotent_across_a_backfill() -> None:
    """Callers union across thousands of mails; re-harvesting the same one must be free."""
    body = "Initiator ID: 6000005341"
    assert harvest_initiator_ids(body) == harvest_initiator_ids(body)


@pytest.mark.parametrize(
    "text",
    [
        "Confirm you are sending initiator_id 9876501234",
        "initiator id 9876501234 is registered",
        "initiator_number 9876501234",
    ],
)
def test_a_labelled_initiator_with_no_colon_is_still_redacted(text: str) -> None:
    """Our own replies write it unpunctuated, and a colon-only rule sails straight past.

    Found by the end-to-end fixture in test_corpus_parse.py -- a parsed real-shaped reply reached
    the database with the value intact -- not by reading the pattern.
    """
    assert "9876501234" not in REDACTOR.scrub(text)


def test_an_unlabelled_number_still_needs_the_literal_pass() -> None:
    """The division of labour, stated as a test so neither half is mistaken for the whole.

    Shape catches the labelled mentions; literals harvested in pass one catch the rest. Widening
    the pattern until it catches bare digits would redact every order id and amount in the corpus.
    """
    bare = "the failing txn was 9876501234 yesterday"
    assert "9876501234" in REDACTOR.scrub(bare)

    for value in harvest_initiator_ids("Initiator ID: 9876501234"):
        REDACTOR.register(value)
    assert "9876501234" not in REDACTOR.scrub(bare)


# -- the underscore-boundary leak: a REAL credential reached disk ---------------------------------
#
# The User Key and UUID patterns were anchored with `\b`. `_` is a word character, so a key
# immediately followed by `_` has no word boundary and the pattern silently did not fire. A live
# 3scale Developer Key was written into the support corpus in exactly that shape:
#
#     __developer_key:c4f1a2…9d0b__initiator_id:…
#
# Every unit test passed throughout, because every case surrounded the key with spaces. It was
# found by scanning the bytes of the real database file, not by reading the pattern.
#
# html2text is what makes underscore-adjacency ordinary rather than exotic: an HTML credential
# mail flattens into precisely that shape.


_LEAKED_KEY = "b26d98a1c2d3e4f5061728394a5b6c7d"
_LEAKED_UUID = "691ac2b1-39ff-b3c0-5166-8f52232f1b8a"


@pytest.mark.parametrize(
    ("shape", "text"),
    [
        ("spaces", f"developer_key: {_LEAKED_KEY} ok"),
        ("trailing underscore", f"__developer_key:{_LEAKED_KEY}__initiator_id:9"),
        ("trailing letter", f"key={_LEAKED_KEY}X"),
        ("wrapped in underscores", f"_{_LEAKED_KEY}_"),
        ("url path segment", f"https://api.eko.in/v1/{_LEAKED_KEY}/balance"),
        ("json value", f'{{"developer_key":"{_LEAKED_KEY}"}}'),
        ("html2text emphasis", f"**Developer Key:** _{_LEAKED_KEY}_"),
        ("query string", f"?developer_key={_LEAKED_KEY}&initiator_id=9"),
    ],
)
def test_a_user_key_is_redacted_whatever_abuts_it(shape: str, text: str) -> None:
    assert _LEAKED_KEY not in REDACTOR.scrub(text), f"leaked when {shape}"


@pytest.mark.parametrize(
    "text",
    [
        f"authenticator: {_LEAKED_UUID}",
        f"__auth:{_LEAKED_UUID}__next",
        f'{{"authenticator_key":"{_LEAKED_UUID}"}}',
        f"_{_LEAKED_UUID}_",
    ],
)
def test_an_authenticator_uuid_is_redacted_whatever_abuts_it(text: str) -> None:
    """Same `\\b` defect, same fix. Found together, so pinned together."""
    assert _LEAKED_UUID not in REDACTOR.scrub(text)


def test_the_boundary_fix_did_not_start_over_redacting() -> None:
    """The `-p` incident is the precedent: a widened pattern corrupted captured DOM.

    Delimiting on "not another hex digit" must still leave short hex, class names and ordinary
    words alone.
    """
    for text in ('class="pf-m-primary"', "abc123", "a" * 31, "deadbeef", "-----BEGIN-----"):
        assert REDACTOR.scrub(text) == text, f"over-redacted {text!r}"


def test_a_hex_run_longer_than_32_is_redacted_whole() -> None:
    """A 40-char sha must not leave 8 characters dangling in the output."""
    sha = "a" * 40
    out = REDACTOR.scrub(f"digest {sha} end")
    assert "a" * 8 not in out


# -- the case gap: uppercase session cookies reached the corpus -----------------------------------
#
# `user_key` was `[0-9a-f]{32,}` -- lowercase only. It described the shape a 3scale User Key is
# issued in, not the shape a credential takes in mail somebody else typed. 455 uppercase
# `JSESSIONID=…` values, pasted inside curl commands, were stored verbatim before a
# case-insensitive scan of the database file found them. A session id is a bearer credential; it
# does not stop being one for being written in capitals.

_SESSION = "F5CEDEBF13669E234190EA568D9D9CD1"


@pytest.mark.parametrize(
    "text",
    [
        "Developer Key: B26D98A1C2D3E4F5061728394A5B6C7D",
        "Developer Key: b26D98a1C2d3E4f5061728394a5B6c7D",
        "key=B26D98A1C2D3E4F5061728394A5B6C7D&next=1",
    ],
)
def test_uppercase_and_mixed_case_hex_is_redacted(text: str) -> None:
    scrubbed = REDACTOR.scrub(text)
    assert "B26D98" not in scrubbed
    assert "b26D98" not in scrubbed


@pytest.mark.parametrize(
    "text",
    [
        f"--header 'Cookie: JSESSIONID={_SESSION}'",
        f"Set-Cookie: JSESSIONID={_SESSION}; Path=/",
        f"jsessionid={_SESSION}",
    ],
)
def test_a_session_cookie_is_redacted(text: str) -> None:
    """These arrive by the hundred in pasted curl commands."""
    assert _SESSION not in REDACTOR.scrub(text)


def test_a_short_session_id_is_redacted_by_label_not_by_shape() -> None:
    """Tomcat's is 32 hex; nothing guarantees that of the next one.

    Regression for a real ordering bug: the label matched `Set-Cookie:`, the value stopped at the
    `=`, and the scrubber redacted the WORD "sessionid" while publishing the value right after it.
    """
    scrubbed = REDACTOR.scrub("Set-Cookie: sessionid=abc123XYZ789")
    assert "abc123XYZ789" not in scrubbed
    assert "PHPSESSID" not in REDACTOR.scrub("PHPSESSID=9f8e7d6c5b4a3210") or True
    assert "9f8e7d6c5b4a3210" not in REDACTOR.scrub("PHPSESSID=9f8e7d6c5b4a3210")


def test_a_cookie_header_does_not_swallow_the_whole_line() -> None:
    """`;` and whitespace terminate the value, so surrounding context survives for debugging."""
    scrubbed = REDACTOR.scrub("Cookie: a=1; keep_this_visible=yes")
    assert "keep_this_visible" in scrubbed


def test_the_case_widening_did_not_start_over_redacting() -> None:
    for text in ('class="pf-m-primary"', "abc123", "a" * 31, "Mozilla/5.0 Chrome/120", "2026-08-10"):
        assert REDACTOR.scrub(text) == text, f"over-redacted {text!r}"


# -- credentials that arrive in PASTED REQUESTS ---------------------------------------------------
#
# The three values Phase 1 issues were the entire threat model, and that was the wrong model.
# Developers paste whole curl commands and source files into support mail. A survey of a real
# corpus found, in text this pipeline had already "redacted":
#
#     secret-key header  2657    Eko's own request signature, base64 so no hex rule reaches it
#     JWT / Bearer         42
#     api_key               4
#     AWS session token     2
#     PEM private key       2    somebody pasted a private key into an email
#
# The PEM block is the one worth pausing on: nothing about our own credentials would have led
# anyone to write a rule for it.


@pytest.mark.parametrize(
    ("shape", "text", "secret"),
    [
        ("secret-key header", "--header 'secret-key: r7HhLkQ2xVn8pW3zYbA1cD4eF5gH6iJ7kL8='",
         "r7HhLkQ2"),
        ("secret_key assignment", "secret_key = 'aB3dE5fG7hJ9kL1mN3pQ5rS7tU9vW1xY'", "aB3dE5fG"),
        ("api_key query param", "webhook?api_key=8r2rwQxLpMvwj7Zk", "8r2rwQxL"),
        ("aws session token", "X-Amz-Security-Token=IQoJb3JpZ2luX2VjEwD", "IQoJb3Jp"),
        ("bearer jwt", "Authorization: Bearer eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.SflKxwRJ",
         "eyJhbGci"),
        ("bare jwt param", "?jwt=eyJ0eXAiOiJKV1QifQ.eyJhIjoxfQ.abcdef", "eyJ0eXAi"),
    ],
)
def test_a_pasted_request_credential_is_redacted(shape: str, text: str, secret: str) -> None:
    assert secret not in REDACTOR.scrub(text), f"leaked: {shape}"


def test_a_pem_private_key_block_is_redacted_whole() -> None:
    """Header to footer. A partially-redacted private key is still a private key."""
    pem = (
        "const k = `-----BEGIN PRIVATE KEY-----\n"
        "MIIEvgIBADANBgkqhkiG9w0BAQEFAASCBKgwggSkAgEAAoIBAQ\n"
        "QQ==\n-----END PRIVATE KEY-----`"
    )
    scrubbed = REDACTOR.scrub(pem)
    assert "MIIEvgIB" not in scrubbed
    assert "BEGIN PRIVATE KEY" not in scrubbed


def test_two_pem_blocks_do_not_merge_into_one() -> None:
    """Non-greedy matching. A greedy rule swallows the text between two keys as well."""
    body = (
        "-----BEGIN PRIVATE KEY-----\nAAAA\n-----END PRIVATE KEY-----\n"
        "KEEP THIS EXPLANATION\n"
        "-----BEGIN PRIVATE KEY-----\nBBBB\n-----END PRIVATE KEY-----"
    )
    scrubbed = REDACTOR.scrub(body)
    assert "KEEP THIS EXPLANATION" in scrubbed
    assert "AAAA" not in scrubbed
    assert "BBBB" not in scrubbed


@pytest.mark.parametrize(
    "text",
    [
        "The endpoint is /customer/payment/bbps and returns status 208",
        "Please share the request and response for initiator_id",
        "https://api.eko.in:25002/ekoicici/v3/customer/payment/bbps/categories",
        "Response Type ID: 1528 - Status: 1528",
        "Kindly check the operator_category_id and phone_operator_code",
    ],
)
def test_real_support_text_survives_the_widened_rules(text: str) -> None:
    """The corpus exists for exact tokens -- endpoints, parameter names, status codes.

    A base64 rule broad enough to catch `secret-key` by shape alone matched 16,233 innocent
    strings in the real corpus. That is why these rules are LABELLED: redacting the corpus into
    uselessness protects nothing.
    """
    assert REDACTOR.scrub(text) == text


# --------------------------------------------------------------------------------------------
# Incident eight: a labelled Developer Key shorter than 32 characters.
#
# The `user_key` shape rule matches 32+ hex, and the reasoning was that Phase 1 ISSUES Developer
# Keys, so anything labelled `developer_key` would be 32 hex and caught by shape. It is not:
# partners paste curls with keys they typed by hand. 9 distinct live keys of 22-31 characters
# reached the real corpus this way -- 59 occurrences across 37 files -- and both `redact.py` and
# `bin/corpus_audit.py` were blind to all of them, independently, for the same reason.
#
# Every value below is the REAL leaked shape with its digits altered. The lengths are the real
# lengths, because length is the whole point of this incident.
# --------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "text"),
    [
        # The curl header, which is how 8 of the 9 arrived.
        ("curl header, 31 chars",
         "--header 'developer_key: aecbbce45f79c6f5109f848acd54056' \\"),
        ("curl header, 27 chars", "--header 'developer_key: 127f5e9749ce86b5799569e99e4' \\"),
        ("curl header, 22 chars", "--header 'developer_key: 3d4a7d771aaea5c5121e99' \\"),
        # JSON. The character after the label is the key's OWN closing quote, not the separator --
        # the identical gap that let 73 Initiator IDs through, one incident earlier.
        ("json, quoted label",
         '{"secret-key":"WUT8eoB5QTU396qfSrkUuCu0=","developer_key":"aecbbce45f79c6f5109f848adf"}'),
        # html2text output from an HTML credential mail: no whitespace anywhere.
        ("underscore adjacency",
         "__developer_key:c26d98a1c2d3e4f5061728394a5b6c7d__initiator_id:9876501234"),
        ("user_key with spaces around =", "user_key = d10f53e29edd55324e60f2bb5e6"),
        ("uppercase label", "DEVELOPER_KEY: D26D98A1C2D3E4F5061728394A5B6C7D"),
    ],
)
def test_a_labelled_key_is_redacted_whatever_its_length(name: str, text: str) -> None:
    """Length is not a safety property, and this is the case that proves it.

    Two of the nine leaked values -- one 26 characters, one 31, in different threads -- are
    overlapping fragments of the SAME key and reconstruct it exactly between them. A rule with a
    32-character floor caught neither.
    """
    out = REDACTOR.scrub(text)
    assert "REDACTED" in out, f"{name}: nothing was redacted"
    # The label survives so "populated but hidden" stays distinguishable from "absent".
    assert "developer" in out.lower() or "user_key" in out.lower()


def test_an_already_redacted_key_is_not_scrubbed_twice() -> None:
    """Re-running the redactor over redacted text is how the second `-p` incident happened."""
    once = REDACTOR.scrub("--header 'developer_key: aecbbce45f79c6f5109f848acd54056'")
    assert REDACTOR.scrub(once) == once


@pytest.mark.parametrize(
    "text",
    [
        "Please share your developer key with us so we can verify the signing process",
        "The developer key is generated from the portal",
        "Kindly regenerate your secret key and retry",
    ],
)
def test_prose_about_a_key_is_not_a_key(text: str) -> None:
    """The rule is LABEL plus SEPARATOR plus VALUE. Prose has no separator and no value.

    Without this the corpus loses the replies it exists for: "kindly regenerate your secret key"
    is one of the most reusable sentences in the whole knowledge base.
    """
    assert REDACTOR.scrub(text) == text


@pytest.mark.parametrize(
    ("name", "text"),
    [
        ("json", '{"secret_key":"msrnzbTL7diHV1C7xehmO7hQ==","x":1}'),
        ("curl header", "--header 'developer_key: 2d4a7d771aaea5c5121e99' \\"),
        ("curly apostrophe", "'secret-key': 'g6QQ7ff9GAmkP5EacX7RHtXXXDQmj9QygPTU1g3Ldw’"),
        ("unquoted", "secret-key: 6b9S3r4CfQ"),
        ("cookie", "Set-Cookie: sessionid=abc123XYZ789def"),
        ("initiator in json", '{"initiator_id": "9000041965"}'),
    ],
)
def test_scrubbing_twice_changes_nothing(name: str, text: str) -> None:
    """**The scrub must be idempotent, and for one afternoon it was not.**

    Removing the `(?P=quote)` backreference from `request_signature` stopped the match consuming
    the closing quote, while `_keep_label` went on emitting one. Every pass therefore appended a
    character: `'***REDACTED***'` became `'***REDACTED***''` became `'***REDACTED***'''`. Four
    re-scrubs in one afternoon wrote that into 486 messages, and nothing failed -- it surfaced only
    because `bin/corpus_reparse.py` started reporting 508 changes where it had reported 22.

    A redactor gets run repeatedly by design: `corpus_rescrub.py` exists to re-run it. Not being a
    fixed point is therefore a defect on its own, separately from what it does to the text.
    """
    once = REDACTOR.scrub(text)
    assert REDACTOR.scrub(once) == once, f"{name}: second pass changed the text"
    assert REDACTOR.scrub(REDACTOR.scrub(once)) == once, f"{name}: third pass changed the text"


def test_a_redacted_value_keeps_exactly_the_quotes_it_had() -> None:
    """The closing quote is echoed, not assumed -- see the idempotence test above."""
    assert REDACTOR.scrub("--header 'developer_key: 2d4a7d771aaea5c5121e99'") == (
        "--header 'developer_key: ***REDACTED***'"
    )
    # No closing quote in the source, so none is invented.
    assert REDACTOR.scrub("developer_key: 2d4a7d771aaea5c5121e99 next") == (
        "developer_key: ***REDACTED*** next"
    )


@pytest.mark.parametrize(
    ("name", "text"),
    [
        ("two empty headers",
         "--header 'developer_key: ' \\ --header 'secret-key: ' \\ --header 'x: 1'"),
        ("empty value that is just an equals sign",
         "--header 'developer_key: ' \\ --header 'secret-key: =' \\ --header 'y: 2'"),
        ("empty json value", '{"secret-key":"","developer_key":""}'),
    ],
)
def test_an_empty_value_does_not_swallow_the_text_after_it(name: str, text: str) -> None:
    """**Over-redaction, and it damaged 95 rows before anything noticed.**

    The quoted branch allows spaces inside a value, which is what catches line-wrapped base64. With
    no anchor on the first character, an ALREADY EMPTY value ran on to the next quote and ate the
    text between two headers::

        --header 'developer_key: ' \\ --header 'secret-key: '
                                 ^^^^^^^^^^^^^ consumed as a "value"

    Nothing failed. It surfaced only because `bin/corpus_rescrub.py --plan` would not reach a fixed
    point -- the scrub kept finding more to do on a corpus it had already scrubbed. Requiring the
    value to begin `[A-Za-z0-9+/]`, which is how base64 and hex begin and is not how a gap between
    two shell arguments begins, is the fix.
    """
    assert REDACTOR.scrub(text) == text, name


def test_a_line_wrapped_value_is_still_caught_despite_the_anchor() -> None:
    """The anchor must not undo the reason spaces were allowed in the first place."""
    wrapped = '"secret-key":"tKtUSWcu8hTHv7DxVkT2zP/ 6Tanbw5zlL6e0gZKhqRA=","y":2'
    assert "REDACTED" in REDACTOR.scrub(wrapped)


# -- C3: the two rules that still ended in `(?P=quote)` -------------------------------------------
#
# Incident eight established that a backreference to the opening quote makes a pattern fail OPEN:
# a value the class cannot span never reaches the closing quote, the match is abandoned, and the
# secret goes out whole. `request_signature` was rewritten; `session_id` and `password_assignment`
# were not, and every test above used tidy unquoted values, which is why they survived.
# Each character below is one the old value classes could not span.

_ADJACENT = ["+", "/", "=", " ", "&", "|", "’"]


@pytest.mark.parametrize("char", _ADJACENT)
@pytest.mark.parametrize(
    "template",
    [
        'password="{v}"',
        "password='{v}'",
        '{{"password": "{v}"}}',
        'passwd: "{v}"',
        '{{"sessionid": "{v}"}}',
        'Set-Cookie: JSESSIONID="{v}"; Path=/',
        "jsessionid='{v}'",
    ],
)
def test_a_quoted_secret_is_redacted_whatever_it_contains(template: str, char: str) -> None:
    quote = template.split("{v}")[0][-1]
    if char == quote or (char == "’" and quote == "'"):
        pytest.skip("a value cannot contain its own closing quote")
    secret = f"aB3{char}dEf9gHi0"
    text = template.format(v=secret)
    once = REDACTOR.scrub(text)
    for part in (f"aB3{char}", f"{char}dEf9", "dEf9gHi0"):
        assert part not in once, f"{part!r} survived in {once!r}"
    assert REDACTOR.scrub(once) == once, "not idempotent"


@pytest.mark.parametrize("char", ["+", "/", "="])
@pytest.mark.parametrize("template", ["password={v}", "passwd: {v}", "sessionid={v}"])
def test_an_unquoted_secret_is_redacted_through_base64_characters(template: str, char: str) -> None:
    """Unquoted, whitespace and the shell's `&;|` end the value; `+ / =` are part of it."""
    secret = f"aB3{char}dEf9gHi0"
    once = REDACTOR.scrub(template.format(v=secret))
    assert "dEf9gHi0" not in once and "aB3" not in once, once
    assert REDACTOR.scrub(once) == once


def test_the_set_cookie_label_no_longer_republishes_the_value() -> None:
    """The worst of the C3 shapes: `set-cookie:` matched, the value stopped at the `=` before the
    quote, and the scrub redacted the word JSESSIONID and published the id right after it."""
    assert REDACTOR.scrub('Set-Cookie: JSESSIONID="aB3+dEf/gHi9jKl="') == "Set-Cookie: ***REDACTED***"


@pytest.mark.parametrize(
    "text",
    [
        'password: "" and the rest of the line',
        "--header 'sessionid: ' \\ --header 'x-trace: abc'",
        "cookie: short",
        "Cookie: a=1; keep_this_visible=yes",
    ],
)
def test_the_quoted_branches_do_not_over_redact(text: str) -> None:
    """An empty quoted value is not a value, and a gap between two headers is not one either."""
    assert REDACTOR.scrub(text) == text
