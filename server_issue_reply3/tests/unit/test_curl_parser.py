"""cURL parsing. Regexes get these wrong quietly, which is why it uses shlex."""

from __future__ import annotations

import pytest

from app.evidence.curl_parser import find_curl_blocks, parse_curl

MULTILINE = """curl --location 'https://staging.eko.in:25004/ekoapi/v3/tools/kyc/pan-advanced' \\
--header 'developer_key: abc123' \\
--header 'Content-Type: application/json' \\
--data '{
  "initiator_id": "9000000000",
  "user_code": "20810200"
}'"""


def test_multiline_curl_with_json_body():
    parsed = parse_curl(MULTILINE)
    assert parsed.url.endswith("/tools/kyc/pan-advanced")
    assert parsed.method == "POST"  # curl implies POST when a body is present
    assert parsed.headers["developer_key"] == "abc123"
    assert parsed.body["user_code"] == "20810200"
    assert parsed.body_is_json


def test_explicit_method_wins_over_the_implied_one():
    assert parse_curl(f"curl -X GET {MULTILINE.split(chr(39))[1]!r}").method == "GET"
    assert parse_curl("curl --request PUT 'https://x.example/y'").method == "PUT"


def test_double_quoted_body_with_embedded_quotes():
    command = (
        'curl -X POST "https://staging.eko.in:25004/ekoapi/v3/x" '
        '-H "Content-Type: application/json" '
        '--data "{\\"name\\": \\"O\'Brien\\"}"'
    )
    parsed = parse_curl(command)
    assert parsed.body["name"] == "O'Brien"


def test_header_values_containing_colons_are_kept_whole():
    parsed = parse_curl("curl 'https://x.example/y' -H 'secret-key: aa:bb::cc='")
    assert parsed.headers["secret-key"] == "aa:bb::cc="


def test_flags_with_values_are_not_mistaken_for_the_url():
    parsed = parse_curl("curl -u user:pass -m 30 --location 'https://x.example/y'")
    assert parsed.url == "https://x.example/y"


def test_valueless_flags_are_skipped():
    parsed = parse_curl("curl -k -s --location --compressed 'https://x.example/y'")
    assert parsed.url == "https://x.example/y"


def test_form_encoded_body():
    parsed = parse_curl("curl 'https://x.example/y' -d 'user_code=20810200&pan=ABCDE1234F'")
    assert parsed.body == {"user_code": "20810200", "pan": "ABCDE1234F"}
    assert not parsed.body_is_json


def test_finds_a_curl_embedded_in_prose_and_stops_at_the_prose():
    text = f"Hi team, this fails:\n\n{MULTILINE}\n\nPlease advise.\nThanks"
    blocks = find_curl_blocks(text)
    assert len(blocks) == 1
    assert "Please advise" not in blocks[0]
    assert parse_curl(blocks[0]).body["user_code"] == "20810200"


def test_finds_several_commands():
    text = f"first:\n{MULTILINE}\n\nsecond:\ncurl 'https://x.example/z'\n"
    assert len(find_curl_blocks(text)) == 2


def test_non_curl_text_yields_nothing():
    assert find_curl_blocks("no commands here at all") == []
    assert parse_curl("this is not a curl command") is None
    assert parse_curl("") is None


def test_unbalanced_quotes_do_not_raise():
    assert parse_curl("curl 'https://x.example/y") is None


def test_a_capitalised_curl_does_not_crash_the_finder():
    """The finder matches IGNORECASE, so it must not re-search for lowercase.

    Insomnia and Postman label the panel "cURL", so an OCR'd screenshot carries
    that spelling. ``text.index("curl", ...)`` then raised ValueError out of
    find_curl_blocks, through the extractor and the normaliser, and killed the
    entire run -- on a live thread, not a test one.
    """
    for spelling in ("cURL", "CURL", "Curl", "curl"):
        text = f"{spelling} -X POST https://api.eko.in:25002/ekoicici/v3/tools/kyc/pan-comprehensive"
        blocks = find_curl_blocks(text)
        assert len(blocks) == 1, spelling
        parsed = parse_curl(blocks[0])
        assert parsed is not None and parsed.method == "POST", spelling


def test_a_bare_curl_label_yields_no_request():
    """A screenshot's "cURL" heading on its own line is a label, not a command."""
    assert parse_curl(find_curl_blocks("cURL")[0]) is None


@pytest.mark.parametrize(
    "prose",
    ["Curl request is below:", "curl for the pan api is attached", "Curl command we use:"],
)
def test_a_sentence_beginning_with_curl_is_not_a_command(prose):
    """"Curl request is below:" parsed with `url='request'` at the top
    precision and set the real command underneath aside."""
    assert parse_curl(prose) is None


@pytest.mark.parametrize(
    "command",
    [
        "curl https://x.example/y",
        "curl -k https://x.example/y",
        "curl POST https://x.example/y",
        "curl staging.eko.in:25004/ekoapi/v3/x",
        "curl '{{base_url}}/tools/kyc/pan'",
    ],
)
def test_a_real_first_argument_still_opens_a_command(command):
    assert parse_curl(command) is not None


class TestAttachedFlagValues:
    """`-XPUT`, `-H'name: v'`, `-d'…'` and `-G`, all of which curl accepts.

    Dropped, `-XPUT` fell to the valueless-flag branch, the body implied POST,
    and `METHOD.MATCH` told a partner who used PUT to use PUT -- CONFIRMED.
    """

    def test_an_attached_method(self):
        assert parse_curl("curl -XPUT https://x.example/y -d a=1").method == "PUT"

    def test_an_equals_method(self):
        assert parse_curl("curl --request=PATCH https://x.example/y").method == "PATCH"

    def test_an_attached_header(self):
        parsed = parse_curl("curl -H'developer_key: abc' https://x.example/y")
        assert parsed.headers == {"developer_key": "abc"}

    def test_attached_data(self):
        parsed = parse_curl("""curl https://x.example/y -d'{"a": 1}'""")
        assert parsed.body == {"a": 1}
        assert parsed.method == "POST"

    @pytest.mark.parametrize("flag", ["-G", "--get"])
    def test_get_moves_the_data_into_the_query(self, flag):
        parsed = parse_curl(
            f"curl {flag} 'https://x.example/bill?a=1' --data-urlencode 'name=Ravi Kumar' -d b=2"
        )
        assert parsed.method == "GET"
        assert parsed.url == "https://x.example/bill?a=1&name=Ravi%20Kumar&b=2"
        assert parsed.raw_body is None
        assert parsed.body == {}

    def test_an_explicit_method_beside_get_is_kept(self):
        assert parse_curl("curl -G -X DELETE https://x.example/y -d a=1").method == "DELETE"

    def test_a_long_flag_is_not_split(self):
        """`--data-raw` is not `-d` with `ata-raw` attached."""
        assert parse_curl("curl https://x.example/y --data-raw a=1").body == {"a": "1"}


# ----------------------------------------------------- the Guide's own shape
GUIDE_SHAPE = """curl --location 'https://api.eko.in:25002/ekoicici/v3/user/collection/aeps-fingpay/kyc/otp' \\
--header 'Content-Type: application/x-www-form-urlencoded' \\
--header 'developer_key: abc123' \\
--data-urlencode 'initiator_id=7042769383' \\
--data-urlencode 'user_code=37659001' \\
--data-urlencode 'aadhar=Zm9vYmFyYmF6' \\
--data-urlencode 'latlong=28.400000,77.000000'"""


class TestDataUrlencode:
    """`--data-urlencode` is the flag **every** form-encoded sample in
    `docs/API_Integration_Guide.txt` uses -- all of AePS eKYC, the three AePS
    transactions, every DMT endpoint and BBPS Pay Bill.

    It was not in the data-flag set, so it fell through to the "valueless flag"
    branch and each field was skipped. A partner copying Eko's own production
    guide therefore sent a command whose entire body was invisible: every
    documented field reported as missing, and `initiator_id`/`user_code`
    reported as absent credentials while sitting in the command we were
    answering.
    """

    def test_every_field_is_read(self):
        parsed = parse_curl(GUIDE_SHAPE)
        assert parsed.body == {
            "initiator_id": "7042769383",
            "user_code": "37659001",
            "aadhar": "Zm9vYmFyYmF6",
            "latlong": "28.400000,77.000000",
        }

    def test_a_body_still_implies_post(self):
        assert parse_curl(GUIDE_SHAPE).method == "POST"

    def test_the_url_is_not_displaced_by_a_field_token(self):
        """The skipped flag left `initiator_id=...` as a bare positional, so on
        a command with no `--location` URL it became the URL."""
        parsed = parse_curl(GUIDE_SHAPE)
        assert parsed.url.endswith("/user/collection/aeps-fingpay/kyc/otp")

    def test_repeated_data_flags_accumulate_rather_than_overwrite(self):
        """They used to overwrite, so even a recognised flag would have kept
        only the last field. curl concatenates; so do we."""
        parsed = parse_curl(
            "curl 'https://api.eko.in/x' -d 'a=1' -d 'b=2' --data-urlencode 'c=3'"
        )
        assert parsed.body == {"a": "1", "b": "2", "c": "3"}
        assert parsed.raw_body == "a=1&b=2&c=3"

    def test_one_json_chunk_is_still_parsed_as_json(self):
        parsed = parse_curl("""curl 'https://api.eko.in/x' --data '{"a": 1}'""")
        assert parsed.body == {"a": 1}
        assert parsed.body_is_json

    def test_a_field_value_containing_an_ampersand_is_kept_whole(self):
        """Each `--data-urlencode` is one field, so values are taken as written
        rather than re-split. A PID block is exactly the value that breaks a
        naive re-split of the joined string."""
        parsed = parse_curl(
            "curl 'https://api.eko.in/x' "
            "--data-urlencode 'piddata=<Pid a=\"1&2\"/>' --data-urlencode 'bank_code=HDFC'"
        )
        assert parsed.body["piddata"] == '<Pid a="1&2"/>'
        assert parsed.body["bank_code"] == "HDFC"


class TestPostmanShape:
    """A real thread wrote its request as `postman request POST '<url>'` with
    `--header` and `--body` parts underneath.

    It did not parse at all, so the request object was built from OCR of the
    attached screenshots instead -- which were a *different*, successful call.
    The drafted reply carried the wrong HTTP method, a foreign endpoint and a
    stranger's `pan_number`.
    """

    COMMAND = """postman request POST ' https://api.eko.in:25002/ekoicici/v3/customer/payment/dmt-fino/sender/9155927131 ' \\
--header 'developer_key: abc123' \\
--header 'Content-Type: application/json' \\
--body '{"initiator_id": "9962981729", "name": "Rahul", "dob": "1991-07-01"}'"""

    def test_the_block_is_found(self):
        assert len(find_curl_blocks(self.COMMAND)) == 1

    def test_url_method_headers_and_body_all_read(self):
        parsed = parse_curl(self.COMMAND)
        assert parsed.url.endswith("/dmt-fino/sender/9155927131")
        assert parsed.method == "POST"
        assert parsed.headers["developer_key"] == "abc123"
        assert parsed.body["name"] == "Rahul"

    def test_the_padded_url_is_stripped(self):
        assert " " not in parse_curl(self.COMMAND).url

    def test_the_word_request_is_optional(self):
        parsed = parse_curl("postman GET 'https://api.eko.in/x'")
        assert parsed.method == "GET"
        assert parsed.url == "https://api.eko.in/x"

    def test_a_bare_verb_is_a_method_not_a_url_for_curl_too(self):
        """It used to be taken as the URL, which then made the real URL a
        second positional and dropped it entirely."""
        parsed = parse_curl("curl POST 'https://api.eko.in/x' --header 'a: b'")
        assert parsed.method == "POST"
        assert parsed.url == "https://api.eko.in/x"

    def test_prose_beginning_with_postman_is_not_a_command(self):
        assert parse_curl("postman collection is attached") is None


class TestProseIsNotACommand:
    """Found in review. The `postman` gate was
    `tokens[0].upper() in _HTTP_VERBS or any(t.startswith("-") for t in tokens)`,
    and `any(...)` scanned the whole line -- so a **bare hyphen** satisfied it.

    That is worse than it sounds: `_from_curl` emits at `P_STRUCTURED`, the top
    precision, so a prose line sitting above a genuine cURL in the same body
    won the `url` field outright and every URL rule answered about a URL nobody
    sent. A command announces itself in its first word; prose does not.
    """

    @pytest.mark.parametrize(
        "text",
        [
            "Postman collection - attached for reference",
            "Postman - I have attached the screenshots",
            "postman collection is attached",
            "Postman request - see below",
            "Postman screenshots — 3 of them",
        ],
    )
    def test_prose_yields_no_request(self, text):
        assert parse_curl(text) is None

    def test_a_real_command_still_parses(self):
        assert parse_curl("postman request POST 'https://api.eko.in/x' --header 'a: b'") is not None
        assert parse_curl("postman GET 'https://api.eko.in/x'") is not None


class TestAMethodlessPostmanTranscription:
    """D1, from a live thread. `postman request '<url>'` with no verb -- how a UI
    transcription of a GET arrives -- returned `None` outright, because the
    strictness gate wanted an HTTP verb or a flag as the first token.

    Two of the seven commands in one attachment were lost this way, both GETs.
    The cost compounds: the *response* to a dropped request survives as a loose
    JSON block and merges into whichever call did parse, so a balance-API error
    was reported against the activate endpoint.
    """

    BALANCE = (
        "postman request "
        "'https://api.eko.in:25002/ekoicici/v1/customers/mobile_number:9876543210/balance' \\\n"
        "--header 'developer_key: devkey123'"
    )

    def test_it_parses(self):
        parsed = parse_curl(self.BALANCE)
        assert parsed is not None
        assert parsed.url.endswith("/balance")
        assert parsed.headers["developer_key"] == "devkey123"

    def test_the_method_stays_unstated(self):
        """A UI transcription has no documented default to appeal to, unlike
        `curl`. Guessing POST here would tell a partner to change the one thing
        that was right."""
        assert parse_curl(self.BALANCE).method is None

    def test_a_padded_url_is_still_a_url(self):
        """Partners quote with padding: `' https://x '`. The URL branch already
        strips it, so the gate has to as well."""
        assert parse_curl("postman request ' https://api.eko.in/x '") is not None

    @pytest.mark.parametrize(
        "text",
        [
            "Postman collection is attached for reference",
            "Postman collection - attached for reference",
            "Postman collection v2.1 attached",
            "Postman request - see below",
        ],
    )
    def test_the_prose_hole_stays_shut(self, text):
        """The whole reason the gate exists. A scheme is required rather than
        merely a dot, so `v2.1` is not read as a URL."""
        assert parse_curl(text) is None


def test_an_ampersand_inside_a_repeated_data_flag_still_separates_fields():
    """Found in review. `--data-urlencode` and `-d` share one flag bucket, but
    `&` is a field separator for `-d` and data for `--data-urlencode`.

    Splitting every chunk on its first `=` alone lost a field and corrupted its
    neighbour: `-d 'initiator_id=99&user_code=123'` became
    `{"initiator_id": "99&user_code=123"}`, so `user_code` was reported as an
    absent credential and `initiator_id` as a value the partner never sent.
    """
    parsed = parse_curl(
        "curl 'https://api.eko.in/x' -d 'initiator_id=99&user_code=123' -d 'amount=100'"
    )
    assert parsed.body == {"initiator_id": "99", "user_code": "123", "amount": "100"}


def test_an_ampersand_inside_a_urlencoded_field_is_data_not_a_separator():
    """The other direction, and why the flag has to travel with its value: a
    PID block legitimately contains `&`."""
    parsed = parse_curl(
        "curl 'https://api.eko.in/x' "
        "--data-urlencode 'piddata=<Pid a=\"1&2\"/>' --data-urlencode 'bank_code=HDFC'"
    )
    assert parsed.body == {"piddata": '<Pid a="1&2"/>', "bank_code": "HDFC"}


class TestABodylessCurlIsAGet:
    """`curl` with no `-X` and no body sends GET. The parser knew the other half
    of that rule -- a body implies POST -- and left this one as `None`.

    It cost two faults in one production reply. `METHOD.MATCH` reported "the
    HTTP method used was not visible in what was shared" about a command that
    states it perfectly well, and the corrected cURL, which defaults an unknown
    method to POST, was written `--request POST` directly under our own
    numbered instruction to use GET. Every BBPS read is a GET written this way.
    """

    def test_no_flag_and_no_body_is_get(self):
        parsed = parse_curl("curl --location 'https://api.eko.in/ekoicici/v3/x?a=1'")
        assert parsed.method == "GET"

    def test_headers_alone_do_not_make_it_a_post(self):
        command = (
            "curl --location 'https://api.eko.in/ekoicici/v3/x' \\\n"
            "--header 'developer_key: abc123'"
        )
        assert parse_curl(command).method == "GET"

    def test_a_body_still_implies_post(self):
        assert parse_curl(MULTILINE).method == "POST"

    def test_an_explicit_method_still_wins(self):
        assert parse_curl("curl -X DELETE 'https://api.eko.in/x'").method == "DELETE"

    def test_postman_is_left_alone(self):
        """A transcription of a UI, not a command with a documented default.
        Guessing GET there would state a method nobody wrote down."""
        parsed = parse_curl("postman request --header 'developer_key: abc123'")
        assert parsed is not None
        assert parsed.method is None


class TestAMultipartBodyIsRead:
    """E1. `-F`/`--form` sat in `_IGNORED_WITH_VALUE` -- the bucket for a value
    that must be consumed so it is not mistaken for the URL. Right for
    `--cacert`; for `--form` the value was eaten and nothing kept it.

    `--form` **is** the body on the one endpoint the bundle documents as
    multipart. Fed a partner's real AePS activation command, fourteen documented
    fields reported missing and `initiator_id` reported as an absent credential
    while sitting in the `--form` part of the command we were answering --
    verbatim the `--data-urlencode` failure this parser already records, one flag
    over. It also left `PAYLOAD.LOOKUP_ID` blind to the `state_id` and
    `PAYLOAD.AADHAAR_ENCRYPTION` blind to the `aadhar`.
    """

    COMMAND = (
        "curl --location --request PUT "
        "'https://api.eko.in:25002/ekoicici/v3/admin/network/agent/20810200"
        "/aeps-fingpay/activate' \\\n"
        "--header 'developer_key: devkey123' \\\n"
        "--form 'form-data={\"initiator_id\":\"9876543210\",\"user_code\":\"20810200\","
        "\"modelname\":\"MANTRA\",\"aadhar\":\"234567890123\"};type=application/json' \\\n"
        "--form 'pan_card=@/home/x/pan.png' \\\n"
        "--form 'aadhar_front=@/home/x/front.png'"
    )

    def test_the_json_part_is_flattened_into_the_body(self):
        """Merged, not nested. A rule asking for `initiator_id` has to find
        `initiator_id`, and `PAYLOAD.REQUIRED_FIELD` reads the body's own keys."""
        body = parse_curl(self.COMMAND).body
        assert body["initiator_id"] == "9876543210"
        assert body["user_code"] == "20810200"
        assert body["modelname"] == "MANTRA"
        assert "form-data" not in body

    def test_the_aadhaar_is_visible_to_its_rule(self):
        assert parse_curl(self.COMMAND).body["aadhar"] == "234567890123"

    def test_a_file_part_reads_as_present(self):
        """Its content is not ours to invent; what the documentation requires is
        that the part exists."""
        body = parse_curl(self.COMMAND).body
        assert body["pan_card"] == "@/home/x/pan.png"
        assert body["aadhar_front"] == "@/home/x/front.png"

    def test_the_per_part_content_type_is_not_data(self):
        """`;type=application/json` is curl's own per-part header."""
        assert "type" not in parse_curl(self.COMMAND).body

    def test_no_raw_body_is_invented(self):
        """The parts are not one serialised document. Joining them with `&`
        would hand `_render_body` a `--data` string to print under "the request
        as the partner sent it" -- a body they never sent."""
        assert parse_curl(self.COMMAND).raw_body is None

    def test_the_stated_method_wins(self):
        assert parse_curl(self.COMMAND).method == "PUT"

    def test_a_form_command_with_no_method_is_a_post(self):
        """curl's own behaviour for `-F`."""
        parsed = parse_curl(
            "curl 'https://api.eko.in/x' --form 'a=1'"
        )
        assert parsed.method == "POST"



# A production ticket (2026-10-12): the closing quote of the URL arrived as
# `%27`, so the quote never closed and the next header ran into the URL. The
# host stopped reading as production and the partner was asked for the URL
# they had sent. Double-spaced, as an HTML mail renders it.
_ENCODED_QUOTE_MAIL = (
    "API -1 : Service Activation\n\n\n"
    "curl --location ' https://api.eko.in:25002/ekoicici/v3/tools/catalog/service-codes"
    "?initiator_id=9000000001&client_ref_id=2026010100123452189%27  \\\n\n"
    "--header 'developer_key: 0123456789abcdef0123456789abcdef' \\\n\n"
    "--header 'secret-key-timestamp: 1791797616206' \\\n\n"
    "--header 'content-type: application/json' \\\n\n"
    "--data ''\n\n"
    "Response :  204 No Content\n"
)


def test_a_percent_encoded_closing_quote_closes_the_url():
    blocks = find_curl_blocks(_ENCODED_QUOTE_MAIL)
    assert len(blocks) == 1
    parsed = parse_curl(blocks[0])
    assert parsed is not None
    assert parsed.url == (
        "https://api.eko.in:25002/ekoicici/v3/tools/catalog/service-codes"
        "?initiator_id=9000000001&client_ref_id=2026010100123452189"
    )
    assert parsed.headers["developer_key"] == "0123456789abcdef0123456789abcdef"
    assert parsed.headers["content-type"] == "application/json"


@pytest.mark.parametrize(
    "line",
    [
        # Closed normally: a `%27` inside the URL is data, not a quote.
        "curl 'https://api.eko.in:25002/x?q=%27' \\",
        # The encoded quote does not match the opening one.
        "curl \"https://api.eko.in:25002/x%27 \\",
        # Something follows the URL on the line, so it is not the shape.
        "curl 'https://api.eko.in:25002/x%27 --header 'a: b'",
    ],
)
def test_only_a_whole_line_of_the_encoded_quote_shape_is_repaired(line):
    from app.evidence.curl_parser import _close_encoded_quote

    assert _close_encoded_quote(line) == line
