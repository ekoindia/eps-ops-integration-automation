"""Turning a real message thread into one normalised request."""

from __future__ import annotations

import pytest

from app.domain.enums import EvidenceSource
from app.domain.models import Attachment, Message, Thread
from app.evidence.normalizer import normalize, normalize_messages

CURL = """curl --location --request GET 'https://staging.eko.in/ekoapi/v3/tools/kyc/pan-advanced' \\
--header 'developer_key: devkey123' \\
--data '{"initiator_id": "9000000000", "user_code": "12345678", "pan": "ABCDE1234F"}'"""


def thread_of(*bodies: str, attachments=()) -> Thread:
    messages = tuple(
        Message(message_id=f"m{i + 1}", body=body, attachments=attachments if i == 0 else ())
        for i, body in enumerate(bodies)
    )
    return Thread(thread_id="t", messages=messages)


def test_extracts_a_curl_from_an_email_body():
    request, response = normalize(thread_of(f"Hi team,\n\n{CURL}\n\nPlease help."))
    assert request.url.endswith("/tools/kyc/pan-advanced")
    assert request.method == "GET"
    assert request.header("developer_key") == "devkey123"
    assert request.body_field("user_code") == "12345678"
    assert response is None


def test_evidence_carries_provenance():
    request, _ = normalize(thread_of(CURL))
    evidence = request.evidence.get("user_code")
    assert evidence.ref.message_id == "m1"
    assert evidence.ref.source is EvidenceSource.EMAIL_BODY
    assert "curl" in evidence.ref.excerpt


def test_labelled_prose_is_understood_without_a_curl():
    """A partner who describes the request in words is otherwise invisible, and
    the reply ends up asking for details they already gave."""
    request, response = normalize(
        thread_of(
            "Hello,\n"
            "*URL:* https://staging.eko.in/ekoapi/v3/tools/kyc/pan-advanced\n"
            "*HTTP Method:* GET\n"
            "user_code: 12345678\n"
            "developer_key: devkey123\n"
            "Response code: 403\n"
        )
    )
    assert request.url.endswith("/tools/kyc/pan-advanced")
    assert request.method == "GET"
    assert request.body_field("user_code") == "12345678"
    assert request.header("developer_key") == "devkey123"
    assert response.http_status == 403


def test_a_raw_http_request_block_is_understood():
    request, _ = normalize(
        thread_of(
            "POST /ekoapi/v3/tools/kyc/pan-advanced HTTP/1.1\n"
            "Host: staging.eko.in:25004\n"
            "developer_key: devkey123\n"
            "Content-Type: application/json\n"
        )
    )
    assert request.method == "POST"
    assert request.url == "https://staging.eko.in:25004/ekoapi/v3/tools/kyc/pan-advanced"
    assert request.header("content-type") == "application/json"


def test_a_pasted_json_response_is_read_as_a_response():
    _, response = normalize(
        thread_of('We got this back:\n{"status": 463, "message": "User not found"}')
    )
    assert response.body_field("status") == 463
    assert response.error_message == "User not found"


def test_evidence_fuses_across_messages():
    """A URL in one message and credentials in another are one request."""
    request, response = normalize(
        thread_of(
            "URL: https://staging.eko.in/ekoapi/v3/tools/kyc/pan-advanced",
            "Sorry, forgot to add — user_code: 12345678 and we get 404",
        )
    )
    assert request.url.endswith("/tools/kyc/pan-advanced")
    assert request.body_field("user_code") == "12345678"
    assert response.http_status == 404


def test_a_later_message_corrects_an_earlier_one_without_flagging_a_conflict():
    request, _ = normalize(
        thread_of("user_code: 11111111", "Correction — user_code: 12345678")
    )
    assert request.body_field("user_code") == "12345678"
    assert not request.evidence.is_ambiguous("user_code")


def test_contradiction_inside_one_message_is_flagged_ambiguous():
    request, _ = normalize(thread_of("user_code: 11111111\nuser_code: 12345678"))
    assert request.evidence.is_ambiguous("user_code")


def test_ocr_disagreeing_with_body_text_is_flagged_ambiguous():
    """OCR reads 0 as O. Anything derived from a disagreement must not be
    reported as CONFIRMED."""
    shot = Attachment(
        attachment_id="a1",
        filename="screenshot.png",
        text="user_code: 1234S678",
        source=EvidenceSource.ATTACHMENT_OCR,
    )
    request, _ = normalize(thread_of("user_code: 12345678", attachments=(shot,)))
    assert request.body_field("user_code") == "12345678"  # body text beats OCR
    assert request.evidence.is_ambiguous("user_code")


def test_our_own_replies_are_not_treated_as_partner_evidence():
    thread = Thread(
        thread_id="t",
        messages=(
            Message(message_id="m1", body="URL: https://staging.eko.in/ekoapi/v3/tools/kyc/pan-advanced"),
            Message(
                message_id="m2",
                body="Please use the staging user code 20810200",
                outbound=True,
            ),
        ),
    )
    request, _ = normalize(thread)
    assert request.body_field("user_code") is None


def test_a_structured_curl_beats_a_typed_line_in_the_same_message():
    request, _ = normalize(thread_of(f"URL: https://wrong.example.com/x\n\n{CURL}"))
    assert request.url.endswith("/tools/kyc/pan-advanced")


def test_extraction_is_reproducible():
    thread = thread_of(f"Hi\n{CURL}\nWe get 404")
    first, _ = normalize(thread)
    second, _ = normalize(thread)
    assert first == second


def test_an_empty_thread_yields_an_empty_request():
    request, response = normalize(Thread(thread_id="t", messages=()))
    assert request.url is None and request.method is None
    assert response is None


class TestJsonBodyIsNotAnHttpStatus:
    """`{"status": 461}` is Eko's transaction code, not the HTTP status.

    The bare-number fallback in `_STATUS_ANYWHERE` accepts any 100-599 at the
    end of a line, and every production transaction code (461, 319, 1297, 346)
    plus most staging ones (302, 303, 342, 347, 463) land in that range. Reading
    one as the HTTP status tells a partner "the API returned HTTP 461" when the
    call returned 200 and failed inside the body -- a confident, specific,
    provably wrong sentence, on the commonest shape of production ticket.
    """

    RESPONSE = '''Here is the response we get:

{
  "response_status_id": 1,
  "data": { "reason": "Authentication Failed. Invalid Biometric data." },
  "response_type_id": -1,
  "message": "Failed!Please try after some time",
  "status": 461
}
'''

    def test_a_transaction_code_in_a_body_is_not_the_http_status(self):
        _request, response = normalize_messages([Message(message_id="m1", body=self.RESPONSE)])
        assert response is not None
        assert response.http_status is None
        # ...but it is still read, by name, as what it actually is.
        assert response.body_field("status") == 461

    def test_a_reported_http_status_in_prose_still_reads(self):
        """The fix must not cost the case the pattern exists for."""
        for text in (
            "The response we get is 404 Not Found.",
            "HTTP Status 403 - Forbidden",
            "Response:\n403\n<html>",
        ):
            _request, response = normalize_messages([Message(message_id="m1", body=text)])
            assert response is not None, text
            assert response.http_status in (403, 404), text

    def test_a_labelled_http_status_inside_json_still_reads(self):
        """`"http_status": 403` names itself, so the label path still takes it."""
        _request, response = normalize_messages(
            [Message(message_id="m1", body='{"http_status": 403, "message": "Forbidden"}')]
        )
        assert response is not None
        assert response.http_status == 403


class TestAQueryValueIsNotAnHttpStatus:
    """The third instance of the same misread, from a real thread.

    A partner pasted a BBPS Fetch Bill request as a bare rooted path. Its
    `phone_operator_code` is `164`, the value ended the line, and
    `_STATUS_ANYWHERE`'s `\\s*$` lookahead took it -- so the drafted reply
    discussed "the HTTP 164 you received" on a call that had returned 200.

    The two suppressions already in place did not cover it: the number is not
    after a quoted key and not inside a balanced object literal. It is on the
    right-hand side of somebody else's key, which is now its own test.
    """

    REQUEST = (
        "Request: GET /ekoicici/v1/customer/payment/bbps/bill"
        "?initiator_id=9962981729&phone_operator_code=164\n"
        "Please check why this fails."
    )

    def test_a_three_digit_query_value_is_not_read_as_a_status(self):
        request, response = normalize_messages([Message(message_id="m1", body=self.REQUEST)])
        assert request.url is not None and "bbps/bill" in request.url
        assert response is None or response.http_status is None

    def test_the_query_value_is_still_read_as_the_field_it_is(self):
        """Suppressing the misread must not cost the value itself -- the
        partner's own `initiator_id` was invisible for the same reason once."""
        request, _response = normalize_messages([Message(message_id="m1", body=self.REQUEST)])
        assert request.body_field("phone_operator_code") == "164"
        assert request.body_field("initiator_id") == "9962981729"

    def test_a_status_that_names_itself_still_reads_after_an_equals(self):
        """`status=403` is a real report. The pattern's own `status\\s*[:=]?`
        prefix consumes that `=`, so the match starts at `status` and the
        assignment test never sees it -- which is what keeps this working."""
        _request, response = normalize_messages(
            [Message(message_id="m1", body="the call failed with status=403\n")]
        )
        assert response is not None
        assert response.http_status == 403

    def test_a_numeric_path_segment_is_not_a_status(self):
        _request, response = normalize_messages(
            [
                Message(
                    message_id="m1",
                    body="We call https://api.eko.in:25002/ekoicici/v3/customer/payment/refund/404\n",
                )
            ]
        )
        assert response is None or response.http_status is None


class TestHeadersAsAJsonObject:
    """A server that logs its own outgoing call prints the header map as JSON.

    Reported from the *Regarding error in Biometric EKYC* thread: the partner
    pasted their console log, the whole object was dropped because it is neither
    a cURL nor a raw HTTP block, and the reply asked them to send the three
    headers that were sitting in the message we were replying to.
    """

    LOG = '''4|Rajesh  | --- EKO API REQUEST ---
4|Rajesh  | [Eko Request Headers]:
{"developer_key":"ffffffffffffffffffffffffffffffff","secret-key":"d3JvbmdzaWduYXR1cmU=","secret-key-timestamp":"1788282800444"}
4|Rajesh  | [Eko HTTP PUT] Target URL:
https://api.eko.in:25002/ekoicici/v3/tools/kyc/pan-advanced
'''

    def test_a_logged_header_map_is_read(self):
        request, _ = normalize_messages([Message(message_id="m1", body=self.LOG)])
        assert request.header("developer_key") == "ffffffffffffffffffffffffffffffff"
        assert request.header("secret-key") == "d3JvbmdzaWduYXR1cmU="
        assert request.header("secret-key-timestamp") == "1788282800444"

    def test_the_headers_carry_provenance(self):
        request, _ = normalize_messages([Message(message_id="m1", body=self.LOG)])
        evidence = request.evidence.get("developer_key")
        assert evidence.ref.message_id == "m1"
        assert "developer_key" in evidence.ref.excerpt

    def test_a_request_body_is_still_a_body(self):
        """The header branch is last, so a body carrying a key stays a body."""
        request, _ = normalize_messages(
            [
                Message(
                    message_id="m1",
                    body='{"initiator_id": "9000000000", "developer_key": "abc123"}',
                )
            ]
        )
        assert request.body_field("initiator_id") == "9000000000"
        assert request.header("developer_key") is None

    def test_a_response_body_is_still_a_response(self):
        _request, response = normalize_messages(
            [
                Message(
                    message_id="m1",
                    body='{"status": 461, "message": "Failed!Please try after some time"}',
                )
            ]
        )
        assert response is not None
        assert response.body_field("status") == 461

    def test_an_unknown_key_beside_a_header_is_not_invented_as_one(self):
        """Only recognised headers are taken; a client's own bookkeeping is not."""
        request, _ = normalize_messages(
            [
                Message(
                    message_id="m1",
                    body='{"developer_key": "abc123", "x_trace_id": "T-1", "retry": 2}',
                )
            ]
        )
        assert request.header("developer_key") == "abc123"
        assert request.header("x_trace_id") is None
        assert request.header("retry") is None

    def test_a_lone_content_type_object_is_not_a_header_map(self):
        """A documentation fragment is as likely as a request. Only a credential
        header makes the object a header map."""
        request, _ = normalize_messages(
            [Message(message_id="m1", body='{"Content-Type": "application/json"}')]
        )
        assert request.header("Content-Type") is None


class TestAConsoleObjectDump:
    """What a partner tailing their own Node server pastes.

    `util.inspect` writes unquoted keys, single-quoted strings and trailing
    commas, PM2 puts `4|Rajesh  | ` in front of every line, and none of it is
    JSON. The whole payload was dropped, so a reply listed twelve fields as
    "missing from the request body" — every one of them visible in the message
    being answered.
    """

    LOG = """4|Rajesh  | [activateUserService] Payload: {
4|Rajesh  |   client_ref_id: 'ACT1788282800442944',
4|Rajesh  |   user_code: '36855003',
4|Rajesh  |   initiator_id: '8000007607',
4|Rajesh  |   latlong: '26.100000000000,78.1000000000000',
4|Rajesh  |   address_as_per_proof: {
4|Rajesh  |     line: 'Annapurna Enclave Morar Gwalior',
4|Rajesh  |     city: 'Gwalior'
4|Rajesh  |   },
4|Rajesh  |   modelname: 'MANTRA'
4|Rajesh  | }
4|Rajesh  | [Eko HTTP PUT] Target URL:
https://api.eko.in:25002/ekoicici/v3/admin/network/agent/36855003/aeps-fingpay/activate
4|Rajesh  | [Eko HTTP PUT Response Status]: 200 OK
4|Rajesh  | [Eko HTTP Response Success]: {
4|Rajesh  |   response_status_id: 1,
4|Rajesh  |   response_type_id: 461,
4|Rajesh  |   message: 'Failed!Please try after some time',
4|Rajesh  |   status: 461
4|Rajesh  | }
"""

    def normalised(self):
        return normalize_messages([Message(message_id="m1", body=self.LOG)])

    def test_the_payload_fields_are_read(self):
        request, _ = self.normalised()
        assert request.body_field("client_ref_id") == "ACT1788282800442944"
        assert request.body_field("user_code") == "36855003"
        assert request.body_field("modelname") == "MANTRA"

    def test_a_value_containing_a_comma_survives(self):
        """`latlong` is one value, not two fields."""
        request, _ = self.normalised()
        assert request.body_field("latlong") == "26.100000000000,78.1000000000000"

    def test_a_nested_object_keeps_its_contents(self):
        """An emptied `{}` would hand back a corrected command that drops a
        field the partner filled in."""
        request, _ = self.normalised()
        assert request.body_field("address_as_per_proof") == {
            "line": "Annapurna Enclave Morar Gwalior",
            "city": "Gwalior",
        }

    def test_the_method_is_read_from_the_client_log(self):
        request, _ = self.normalised()
        assert request.method == "PUT"

    def test_the_transaction_code_is_not_reported_as_an_http_status(self):
        """`status: 461` unquoted sits inside an object literal. The call
        returned 200; saying "the HTTP 461 you reported" is false."""
        _request, response = self.normalised()
        assert response is not None
        assert response.http_status != 461
        assert response.body_field("status") == 461

    def test_a_valid_json_block_is_still_read_by_json(self):
        """The loose reader only sees what `json` could not, so it can never
        displace a real parse."""
        request, _ = normalize_messages(
            [
                Message(
                    message_id="m1",
                    body='{"initiator_id": "9000000000", "user_code": "12345678"}',
                )
            ]
        )
        assert request.body_field("user_code") == "12345678"

    def test_prose_beside_a_dump_still_reports_its_status(self):
        """Only text *inside* the braces is a field. `Response: 403` is not."""
        _request, response = normalize_messages(
            [Message(message_id="m1", body="Response: 403 Forbidden\n{ status: 461 }")]
        )
        assert response is not None
        assert response.http_status == 403

    def test_a_bare_verb_in_a_sentence_is_not_a_method(self):
        """"we put the value in the header" must not become `PUT`."""
        request, _ = normalize_messages(
            [Message(message_id="m1", body="we put the developer key in the header")]
        )
        assert request.method is None


class TestALabelledRequestLineWithoutAVersion:
    """The shape a partner's own bug notes use, which parsed as nothing.

    From live thread ``1a05c7c63de1155f`` (APEX TRADING COMPANY, 2026-09-02).
    The mail stated its endpoint plainly::

        Request: GET /ekoicici/v1/customer/payment/bbps/bill?initiator_id=...

    ``_HTTP_REQUEST_LINE`` required a line to *start* with the method and to
    *end* with ``HTTP/1.1``, so the label defeated the anchor and the absent
    version defeated the tail. No URL and no method were extracted, the
    ``/ekoicici/`` production marker never reached the classifier, and the whole
    ticket refused with ``environment_unknown`` -- nine findings discarded.
    """

    LINE = (
        "Request: GET /ekoicici/v1/customer/payment/bbps/bill"
        "?initiator_id=6000030224&phone_operator_code=164"
    )

    def test_the_labelled_versionless_line_is_read(self):
        request, _ = normalize(thread_of(self.LINE))
        assert request.method == "GET"
        assert request.url.startswith("/ekoicici/v1/customer/payment/bbps/bill")

    def test_a_bare_path_with_no_label_or_version_is_read(self):
        request, _ = normalize(thread_of("GET /ekoicici/v1/customer/payment/bbps/bill"))
        assert request.method == "GET"
        assert request.url == "/ekoicici/v1/customer/payment/bbps/bill"

    def test_the_classic_proxy_log_shape_still_works(self):
        """The form the pattern was originally written for must not regress."""
        request, _ = normalize(
            thread_of(
                "POST /ekoapi/v3/tools/kyc/pan-advanced HTTP/1.1\nHost: staging.eko.in:25004\n"
            )
        )
        assert request.method == "POST"
        assert request.url == "https://staging.eko.in:25004/ekoapi/v3/tools/kyc/pan-advanced"

    def test_the_real_wrapped_bullet_shape_is_read(self):
        """Exactly what the live mail produced, and what still refused after the
        first fix: a bullet, a label, and the target on the NEXT line because
        the HTML ``<code>`` span wrapped there."""
        request, _ = normalize(
            thread_of(
                "   - Request: GET\n"
                "   /ekoicici/v1/customer/payment/bbps/bill"
                "?initiator_id=6000030224&phone_operator_code=164\n"
                '   - Response: {"response_status_id": 1, "status": 97}\n'
            )
        )
        assert request.method == "GET"
        assert request.url.startswith("/ekoicici/v1/customer/payment/bbps/bill")

    def test_a_verb_and_the_next_lines_prose_is_not_a_request(self):
        """The guard that makes crossing a newline safe."""
        request, _ = normalize(thread_of("we decided to POST\nthe form again"))
        assert not request.url
        assert not request.method

    def test_prose_is_not_mistaken_for_a_request_line(self):
        """The guard that makes dropping ``HTTP/1.1`` safe.

        Without requiring the target to be a path or a URL, an ordinary English
        sentence becomes a method plus a URL -- and a guessed method tells a
        partner to change the one thing that was right.
        """
        for prose in (
            "DELETE user",
            "POST request failed",
            "GET the bill",
            "we PUT the value in the header",
        ):
            request, _ = normalize(thread_of(prose))
            assert not request.url, prose
            assert not request.method, prose


class TestQueryStringParametersAreRequestFields:
    """Every BBPS read is a GET whose parameters live in the query string.

    Nothing parsed them, so on live thread ``1a05c7c63de1155f`` the partner's
    own ``initiator_id`` was invisible: the resolver could not identify them and
    the draft asked for an identifier sitting in the URL they had pasted.
    """

    URL = (
        "/ekoicici/v1/customer/payment/bbps/bill"
        "?initiator_id=6000030224&phone_operator_code=164&utility_acc_no=116616T008000155"
    )

    def test_each_parameter_becomes_a_body_field(self):
        request, _ = normalize(thread_of(f"Request: GET {self.URL}"))
        assert request.body_field("initiator_id") == "6000030224"
        assert request.body_field("phone_operator_code") == "164"
        assert request.body_field("utility_acc_no") == "116616T008000155"

    def test_the_prose_scan_no_longer_supplies_the_whole_query_string(self):
        """`_LABEL_ANYWHERE` reads `initiator_id=…&phone_operator_code=…` as one
        `(\\S+)` run. Structured query parsing must outrank it, or we tell the
        partner their initiator ID is wrong while quoting the entire URL."""
        request, _ = normalize(thread_of(f"Request: GET {self.URL}"))
        assert "&" not in str(request.body_field("initiator_id"))

    def test_a_curl_url_query_string_is_read_too(self):
        request, _ = normalize(
            thread_of(f"curl --location --request GET 'https://api.eko.in{self.URL}'")
        )
        assert request.body_field("initiator_id") == "6000030224"


class TestAResponseLineIsNotACurlHeader:
    """The bulleted mail shape put the response straight after the request line.

    Header collection ran on until a blank line and took
    `- Response: {"response_status_id": 1, …}` as three request headers, which
    then appeared in the corrected cURL as `--header '- Response: {…'`.
    """

    BODY = (
        "   - Request: GET\n"
        "   /ekoicici/v1/customer/payment/bbps/bill?initiator_id=6000030224\n"
        '   - Response: {"response_status_id": 1, "invalid_params":\n'
        '   {"confirmation_mobile_no": "Please provide the value"}, "status": 97}\n'
    )

    def test_no_response_line_becomes_a_header(self):
        request, _ = normalize(thread_of(self.BODY))
        assert [n for n in request.header_names() if "response" in n.lower()] == []

    def test_the_request_itself_still_reads(self):
        request, _ = normalize(thread_of(self.BODY))
        assert request.method == "GET"
        assert request.body_field("initiator_id") == "6000030224"

    def test_real_headers_after_a_request_line_are_still_collected(self):
        request, _ = normalize(
            thread_of(
                "POST /ekoapi/v3/tools/kyc/pan-advanced HTTP/1.1\n"
                "Host: staging.eko.in:25004\n"
                "developer_key: devkey123\n"
                "Content-Type: application/json\n"
            )
        )
        assert request.header("developer_key") == "devkey123"
        assert request.header("content-type") == "application/json"


class TestEvidenceIsKeyedByCall:
    """From a live thread. The partner pasted a DMT onboard-sender request as
    `postman request POST '<url>' ... --body '{...}'` and attached screenshots
    of a *different*, successful `fetch-pan` call.

    The paste did not parse, so per-field fusion took the method, the endpoint
    and the body fields from the screenshots -- and the drafted reply carried
    `--request GET`, a foreign endpoint, a stranger's `pan_number`, a false
    "Content-Type was not present" finding, and listed the timestamp as both
    verified and unverifiable.

    Two failures compounded: the parser was narrower than what partners paste
    (fixed in `curl_parser`), and screenshot evidence was fused into the same
    request object as text evidence with no check that both described the same
    call. This covers the second.
    """

    TEXT = """Hi team, this call is failing:

postman request POST ' https://api.eko.in:25002/ekoicici/v3/customer/payment/dmt-fino/sender/9155927131 ' \\
--header 'developer_key: devkey123' \\
--header 'Content-Type: application/json' \\
--body '{"initiator_id": "9962981729", "name": "Rahul", "dob": "1991-07-01"}'
"""

    SCREENSHOT = """curl --location --request GET 'https://api.eko.in:25002/ekoicici/v3/tools/kyc/fetch-pan' \\
--header 'developer_key: someoneelse' \\
--data '{"initiator_id": "8888888888", "pan_number": "GGTPB7880Q", "source": "API"}'"""

    def _thread(self):
        ocr = Attachment(
            attachment_id="a1",
            filename="screenshot.png",
            text=self.SCREENSHOT,
            source=EvidenceSource.ATTACHMENT_OCR,
        )
        return [Message(message_id="m1", body=self.TEXT, attachments=(ocr,))]

    def test_the_pasted_request_wins_not_the_screenshot(self):
        request, _response = normalize_messages(self._thread())
        assert request.method == "POST"
        assert request.url.endswith("/dmt-fino/sender/9155927131")

    def test_no_field_from_the_other_call_reaches_the_request(self):
        request, _response = normalize_messages(self._thread())
        assert request.body_field("pan_number") is None
        assert request.body_field("source") is None
        assert request.body_field("name") == "Rahul"
        assert request.header("developer_key") == "devkey123"

    def test_setting_it_aside_is_recorded_rather_than_silent(self):
        request, _response = normalize_messages(self._thread())
        assert len(request.set_aside_calls) == 1
        note = request.set_aside_calls[0]
        assert "different call" in note
        assert "/tools/kyc/fetch-pan" in note
        assert "screenshot" in note

    def test_the_note_carries_no_credential_or_body_value(self):
        request, _response = normalize_messages(self._thread())
        joined = " ".join(request.set_aside_calls)
        for secret in ("someoneelse", "GGTPB7880Q", "8888888888"):
            assert secret not in joined

    def test_a_screenshot_of_the_same_call_still_merges(self):
        """The ordinary case must be untouched: a URL typed in the body and the
        headers shown in a screenshot are one call, and a unit that names no
        endpoint conflicts with nothing."""
        ocr = Attachment(
            attachment_id="a1",
            filename="headers.png",
            text="secret-key: c2lnbmF0dXJl\nsecret-key-timestamp: 1756700000000",
            source=EvidenceSource.ATTACHMENT_OCR,
        )
        request, _response = normalize_messages(
            [Message(message_id="m1", body=self.TEXT, attachments=(ocr,))]
        )
        assert request.set_aside_calls == ()
        assert request.header("secret-key") == "c2lnbmF0dXJl"
        assert request.url.endswith("/dmt-fino/sender/9155927131")

    def test_the_same_endpoint_on_two_environments_is_not_a_conflict(self):
        """A version prefix difference is the URL rules' finding to make, not a
        reason for fusion to throw half the evidence away."""
        ocr = Attachment(
            attachment_id="a1",
            filename="shot.png",
            text="curl 'https://staging.eko.in/ekoapi/v3/tools/kyc/pan-advanced' "
            "--header 'developer_key: devkey123'",
            source=EvidenceSource.ATTACHMENT_OCR,
        )
        request, _response = normalize_messages(
            [
                Message(
                    message_id="m1",
                    body="curl 'https://api.eko.in:25002/ekoicici/v1/tools/kyc/pan-advanced' "
                    "--header 'secret-key: c2ln'",
                    attachments=(ocr,),
                )
            ]
        )
        assert request.set_aside_calls == ()
        assert request.header("developer_key") == "devkey123"

    def test_fusion_stays_reproducible(self):
        first = normalize_messages(self._thread())[0]
        second = normalize_messages(self._thread())[0]
        assert first == second


class TestAUnitThatAssertsNothingCannotDisarmTheGuard:
    """`_signature` grew a third part -- the query fingerprint -- and the filter
    below it still read `sig != (None, None)`. A 3-tuple never equals a 2-tuple,
    so **every** unit counted as identifying, including ones stating no call at
    all. Such a unit could then win `primary_key`, and `_conflicts` never fires
    against an all-`None` primary, so nothing was excluded and the guard went
    silent with no degradation recorded.

    The trigger is the most ordinary thing on a support thread: a follow-up
    saying "any update?" with a couple of labelled values under it. Two genuinely
    different calls then fuse per field, which is exactly the confident answer
    about a request nobody sent that `_one_call_only` exists to prevent.
    """

    BILL = (
        "curl --location --request GET 'https://api.eko.in:25002/ekoicici/v3"
        "/customer/payment/bbps/bill?initiator_id=9962981729'"
    )
    ONBOARD = (
        "curl --location --request POST 'https://api.eko.in:25002/ekoicici/v3"
        "/user/network/eps-agent' --data '{\"name\": \"Rahul\"}'"
    )
    FOLLOW_UP = "Any update on this?\ninitiator_id: 9962981729\nuser_code: 20810200"

    def _messages(self, *, with_follow_up: bool):
        messages = [
            Message(message_id="m1", body=self.BILL),
            Message(message_id="m2", body=self.ONBOARD),
        ]
        if with_follow_up:
            messages.append(Message(message_id="m3", body=self.FOLLOW_UP))
        return messages

    def test_two_conflicting_calls_are_separated(self):
        """The baseline, so the test below cannot pass vacuously."""
        request, _response = normalize_messages(self._messages(with_follow_up=False))
        assert len(request.set_aside_calls) == 1

    def test_a_bare_follow_up_does_not_silence_it(self):
        request, _response = normalize_messages(self._messages(with_follow_up=True))
        assert len(request.set_aside_calls) == 1

    def test_the_follow_up_still_merges_its_own_values(self):
        """Setting a *call* aside must not throw away a value the partner typed
        in prose -- a unit asserting no call conflicts with nothing."""
        request, _response = normalize_messages(self._messages(with_follow_up=True))
        assert request.body_field("user_code") == "20810200"


class TestTheStatusGuardDoesNotSwallowProse:
    """Found in review. `_ASSIGNED_VALUE_POSITION` was `[=&?]\\s*$`, and the
    `\\s*` let it match a *spaced* prose `=` — so the guard added to stop
    `phone_operator_code=164` becoming an HTTP status also silenced
    `Response = 403 Forbidden`, which is the most commonly reported failure in
    the mailbox. The `=` must be glued to an identifier character.
    """

    @pytest.mark.parametrize(
        ("text", "expected"),
        [
            ("Response = 403 Forbidden", 403),
            ("HTTP code = 403 Forbidden", 403),
            ("Response: 403 Forbidden", 403),
            ("HTTP Status 403 - Forbidden", 403),
            ("The response we get is 404 Not Found.", 404),
            ("the call failed with status=403", 403),
        ],
    )
    def test_a_reported_status_still_reads(self, text, expected):
        _request, response = normalize_messages([Message(message_id="m1", body=text + "\n")])
        assert response is not None, text
        assert response.http_status == expected, text

    @pytest.mark.parametrize(
        ("text", "expected"),
        [
            ("Response: 502 Bad Gateway", 502),
            ("Response: 504 Gateway Timeout", 504),
            ("Response: 503 Service Unavailable", 503),
            ("Response: 429 Too Many Requests", 429),
            ("Response: 409 Conflict", 409),
            ("Response: 204 No Content", 204),
            ("RESPONSE : 204 - NO CONTENT", 204),
            ("Response: 502 from your gateway", 502),
            ("Response: 500 Internal Server Error", 500),
            # Single-word labels must keep reading: the snake_case guard below
            # would have silenced these if it excluded every `identifier:`.
            ("Error: 500 Internal Server Error", 500),
            ("Code: 404 Not Found", 404),
        ],
    )
    def test_a_status_outside_the_old_phrase_list_reads(self, text, expected):
        """E2. The lookahead accepted three digits only before one of **eight
        hand-written reason phrases**. *Bad request* was on the list and *bad
        gateway* was not, which is the whole bug in two words.

        Worse than a miss: on a thread titled *502 Bad Gateway* whose body also
        mentioned a 403 further down, the pipeline extracted **403** -- so the
        list decided between two reported statuses on the basis of which phrase
        somebody happened to type, and 403 routes to `ACCESS.IP_WHITELIST`, a
        different diagnosis with a different fix.

        The phrases now come from `http.HTTPStatus`, and a label (`Response:`,
        `Status:`, `HTTP`) carries the code on its own -- a number that has to
        introduce itself as a status is a status.
        """
        _request, response = normalize_messages([Message(message_id="m1", body=text + "\n")])
        assert response is not None, text
        assert response.http_status == expected, text

    def test_an_unquoted_transaction_code_is_still_not_a_status(self):
        """The limit the label branch puts at risk. `_` is a word character, so
        `response_type_id` has no boundary after "response" and cannot match the
        label. 461 is Eko's transaction code on a call that returned 200, and
        reading it as HTTP is the misread this file records four times over."""
        _request, response = normalize_messages(
            [
                Message(
                    message_id="m1",
                    body="The API answered:\nresponse_type_id: 461\nresponse_status_id: -1\n",
                )
            ]
        )
        assert response is None or response.http_status != 461

    def test_and_a_query_value_still_does_not(self):
        _request, response = normalize_messages(
            [
                Message(
                    message_id="m1",
                    body="Request: GET /ekoicici/v1/customer/payment/bbps/bill"
                    "?initiator_id=9962981729&phone_operator_code=164\n",
                )
            ]
        )
        assert response is None or response.http_status is None


class TestOnlyStructuredEvidenceIdentifiesACall:
    """Found in review, and it inverted the fix it was part of.

    `_from_prose` emits any URL containing "eko" as a `url` candidate, so a
    partner writing "the docs are at https://developers.eko.in/docs/pan-advanced"
    gave their message body a `url`. Treating that as a call identity made the
    screenshot holding the *actual* request "a different call" -- discarding its
    method, its headers and every body field, then asking for a request the
    partner had attached.

    Two fixes: a call signature is built only from `P_STRUCTURED` candidates,
    and a documentation host is never a request URL in the first place.
    """

    CURL = (
        "curl --location --request POST "
        "'https://api.eko.in:25002/ekoicici/v3/tools/kyc/pan-advanced' "
        "--header 'developer_key: abc123' "
        '--data \'{"initiator_id": "9000000000", "pan_number": "ABCDE1234F"}\''
    )

    def _thread(self):
        shot = Attachment(
            attachment_id="a1",
            filename="shot.png",
            text=self.CURL,
            source=EvidenceSource.ATTACHMENT_OCR,
        )
        return [
            Message(
                message_id="m1",
                body="Hi team, this call fails. Docs: "
                "https://developers.eko.in/docs/pan-advanced\nPlease help.",
                attachments=(shot,),
            )
        ]

    def test_nothing_is_set_aside(self):
        request, _response = normalize_messages(self._thread())
        assert request.set_aside_calls == ()

    def test_the_screenshot_request_survives_intact(self):
        request, _response = normalize_messages(self._thread())
        assert request.method == "POST"
        assert request.header("developer_key") == "abc123"
        assert request.body_field("initiator_id") == "9000000000"

    def test_the_documentation_link_is_not_taken_as_the_request_url(self):
        request, _response = normalize_messages(self._thread())
        assert request.url.endswith("/tools/kyc/pan-advanced")
        assert "developers.eko.in" not in (request.url or "")

    def test_a_docs_link_alone_yields_no_url(self):
        request, _response = normalize_messages(
            [Message(message_id="m1", body="See https://eps.eko.in/docs/how-auth-works\n")]
        )
        assert request.url is None


class TestAGatewayRefusalReachesTheResponse:
    """`ACCESS.IP_WHITELIST` reads `response.raw_body` to tell a *network*
    refusal from a credential one -- and nothing ever populated it on the live
    path, so the rule was reachable only from a hand-built golden case.

    Production accounts carry 3scale Referrer Filters and a refused IP is the
    eighth largest cluster in the support corpus, so the rule was dead for
    exactly the tickets it was written for.
    """

    PAGE = (
        "We get this back:\n\n"
        "<html><head><title>JBossWeb/2.0.1.GA - Error report</title></head>\n"
        "<body><h1>HTTP Status 403 - Forbidden</h1>"
        "<p>Access to the specified resource has been forbidden.</p></body></html>\n"
    )

    def test_the_page_is_captured_verbatim(self):
        _request, response = normalize_messages([Message(message_id="m1", body=self.PAGE)])
        assert response is not None
        assert "JBossWeb" in (response.raw_body or "")
        assert response.http_status == 403

    def test_no_api_body_is_invented_from_it(self):
        """The rule withdraws its claim when a parsed API body exists, so a
        gateway page must not become one."""
        _request, response = normalize_messages([Message(message_id="m1", body=self.PAGE)])
        assert response.body == ()

    def test_the_response_carries_provenance(self):
        """`NormalizedResponse.evidence` was always empty, so a finding built on
        a response could not say which message it came from."""
        _request, response = normalize_messages([Message(message_id="m1", body=self.PAGE)])
        assert response.evidence.ref("response_status").message_id == "m1"
        assert response.evidence.ref("raw_response_body").message_id == "m1"

    def test_a_bare_forbidden_line_counts_too(self):
        _request, response = normalize_messages(
            [Message(message_id="m1", body="Response: 403\nForbidden\n")]
        )
        assert (response.raw_body or "").strip().lower() == "forbidden"

    def test_an_ordinary_json_response_is_untouched(self):
        _request, response = normalize_messages(
            [Message(message_id="m1", body='{"status": 463, "message": "User not found"}')]
        )
        assert response.raw_body is None
        assert response.body_field("status") == 463


class TestEveryBodyFieldHasProvenance:
    """A rule asking `context.ref("piddata")` got `EvidenceRef.absent()` -- "not
    present in any message or attachment" -- as the stated basis for a finding
    about a value sitting in the request we were reading. Nothing mapped
    non-credential body fields at all.
    """

    REQUEST = (
        "curl --location --request PUT "
        "'https://api.eko.in:25002/ekoicici/v3/user/collection/aeps-fingpay/kyc/biometric' \\\n"
        "--data-urlencode 'initiator_id=9812345678' \\\n"
        "--data-urlencode 'piddata=<Pid wadh=\"WRONG=\" ver=\"2.0\"/>'"
    )

    def test_a_non_credential_body_field_names_its_message(self):
        request, _response = normalize_messages([Message(message_id="m1", body=self.REQUEST)])
        ref = request.evidence.ref("piddata")
        assert ref.message_id == "m1"
        assert ref.source is EvidenceSource.EMAIL_BODY

    def test_an_attachment_keeps_its_filename_in_the_reference(self):
        """`_emit` overwrote the excerpt with the matched text, destroying the
        only human-readable pointer to which attachment a value came from --
        exactly where provenance matters most, because OCR is the least
        trustworthy source. The id survived, but an id is not recognisable."""
        shot = Attachment(
            attachment_id="a1",
            filename="postman-screenshot.png",
            text="developer_key: abc123\nuser_code: 12345678",
            source=EvidenceSource.ATTACHMENT_OCR,
        )
        request, _response = normalize_messages(
            [Message(message_id="m1", body="See attached.", attachments=(shot,))]
        )
        ref = request.evidence.ref("developer_key")
        assert ref.attachment_id == "a1"
        assert "postman-screenshot.png" in (ref.excerpt or "")
        assert "developer_key: abc123" in (ref.excerpt or ""), "the matched text survives too"


def test_a_labelled_value_stops_at_an_ampersand():
    """A labelled credential *inside a query string* swallowed the rest of the
    query: `?initiator_id=9962981729&phone_operator_code=164&…` produced
    `initiator_id` = the whole tail.

    The structured extraction still won the field, so the value was right --
    but two different values in one message is exactly what `_is_ambiguous`
    flags, so a CONFIRMED wrong initiator ID was downgraded to LIKELY and
    rendered under "we could not verify the following" while stating the
    correct value in the same breath.
    """
    request, _response = normalize_messages(
        [
            Message(
                message_id="m1",
                body="Request: GET /ekoicici/v1/customer/payment/bbps/bill"
                "?initiator_id=9962981729&phone_operator_code=164&utility_acc_no=3287820071\n",
            )
        ]
    )
    assert request.body_field("initiator_id") == "9962981729"
    assert not request.evidence.is_ambiguous("initiator_id")


class TestOnlyACredentialValueStopsAtAQuerySeparator:
    """Found in review. Putting the `&`/`?` terminator in the shared label
    pattern also applied it to the `url` alternatives, so a labelled URL was
    truncated at its `?` -- and all of BBPS is GET with query parameters, so
    the corrected command handed back dropped every field the partner sent.

    Worse, the bare-URL prose scan then emitted the *full* URL at the same
    precision in the same message, so `_is_ambiguous` flagged `url` where it
    previously had not, downgrading every URL-derived finding.
    """

    def test_a_labelled_url_keeps_its_query_string(self):
        request, _response = normalize_messages(
            [
                Message(
                    message_id="m1",
                    body="API URL: https://api.eko.in:25002/ekoicici/v1/customer/payment/"
                    "bbps/bill?utility_acc_no=123&initiator_id=9962981729\n",
                )
            ]
        )
        assert request.url.endswith("?utility_acc_no=123&initiator_id=9962981729")
        assert not request.evidence.is_ambiguous("url")

    def test_a_labelled_credential_still_stops_at_the_ampersand(self):
        request, _response = normalize_messages(
            [
                Message(
                    message_id="m1",
                    body="Request: GET /ekoicici/v1/customer/payment/bbps/bill"
                    "?initiator_id=9962981729&phone_operator_code=164\n",
                )
            ]
        )
        assert request.body_field("initiator_id") == "9962981729"
        assert not request.evidence.is_ambiguous("initiator_id")


def test_an_unterminated_html_fragment_does_not_swallow_the_request():
    """Found in review. `_HTML_PAGE`'s open-ended alternatives ran under DOTALL
    with no terminator, so a mangled fragment captured everything after it: on a
    mail whose HTML was followed by the partner's own cURL, `response.raw_body`
    came back holding that command *and its developer_key*.

    Two harms in one -- a request-side credential living on the response
    object, and `_GATEWAY_REFUSAL` matching `<html` inside the blob so any 403
    ticket with a stray tag was told its IP was not allowlisted.
    """
    _request, response = normalize_messages(
        [
            Message(
                message_id="m1",
                body="<html><head><title>403 Forbidden</title>\n\n"
                "Our request was:\n"
                "curl 'https://api.eko.in/x' --header 'developer_key: aaaabbbbcccc'\n",
            )
        ]
    )
    raw = response.raw_body or ""
    assert "403 Forbidden" in raw
    assert "developer_key" not in raw
    assert "curl" not in raw


class TestTwoCallsInOneMessageBody:
    """From a live production ticket. BBPS Fetch Bill worked for one Bangalore
    biller and failed for another, and the partner pasted both commands in one
    mail -- the working one first, as the contrast, and the failing one second.

    `_one_call_only` could not see it. Its unit was *one piece of text*, so both
    commands were one unit, no conflict was possible, and per-field fusion took
    the first of everything. **Every finding in the drafted reply described the
    call the partner had just told us was fine**, down to a corrected command
    carrying the working biller's operator code and account number.

    `CLAUDE.md` recorded this as a known limit of that design; this is it
    happening.
    """

    WORKS = (
        "https://api.eko.in:25002/ekoicici/v3/customer/payment/bbps/bill"
        "?initiator_id=7042769383&phone_operator_code=62&utility_acc_no=1234567890"
        "&category=8&client_ref_id=20260904001"
    )
    FAILS = (
        "https://api.eko.in:25002/ekoicici/v3/customer/payment/bbps/bill"
        "?initiator_id=7042769383&phone_operator_code=56&utility_acc_no=9876543210"
        "&category=8&client_ref_id=20260904002"
    )

    def _body(self, first: str, second: str) -> str:
        return (
            "Bill fetch works for one biller and not the other.\n\n"
            "This one works:\n\n"
            f"curl --location '{first}' \\\n"
            "--header 'developer_key: devkey123'\n\n"
            "This one always fails:\n\n"
            f"curl --location '{second}' \\\n"
            "--header 'developer_key: devkey123'\n"
        )

    def test_the_failing_call_is_the_one_diagnosed(self):
        request, _response = normalize_messages(
            [Message(message_id="m1", body=self._body(self.WORKS, self.FAILS))]
        )
        assert request.query_params()["phone_operator_code"] == "56"
        assert request.query_params()["utility_acc_no"] == "9876543210"

    def test_no_field_of_the_working_call_survives(self):
        request, _response = normalize_messages(
            [Message(message_id="m1", body=self._body(self.WORKS, self.FAILS))]
        )
        assert request.body_field("phone_operator_code") == "56"
        assert request.body_field("utility_acc_no") == "9876543210"
        assert request.body_field("client_ref_id") == "20260904002"

    def test_the_caption_decides_it_not_the_order(self):
        """The failing call written *first*. Document order used to be the whole
        rule, so which call got answered depended on which one the partner
        happened to paste first."""
        body = (
            "This one always fails:\n\n"
            f"curl --location '{self.FAILS}'\n\n"
            "This one works:\n\n"
            f"curl --location '{self.WORKS}'\n"
        )
        request, _response = normalize_messages([Message(message_id="m1", body=body)])
        assert request.query_params()["phone_operator_code"] == "56"

    def test_setting_the_other_one_aside_is_recorded(self):
        request, _response = normalize_messages(
            [Message(message_id="m1", body=self._body(self.WORKS, self.FAILS))]
        )
        assert len(request.set_aside_calls) == 1
        note = request.set_aside_calls[0]
        assert "different parameters" in note
        assert "the message body" in note
        # The note is read by more people than a draft is; an account number and
        # a customer mobile do not belong in it.
        assert "1234567890" not in note
        assert "7042769383" not in note

    def test_an_unlabelled_pair_still_keeps_document_order(self):
        """No caption either way is not a tie to break with guesswork -- it is
        the old behaviour, and the old behaviour is first-block-wins."""
        body = (
            "Two calls:\n\n"
            f"curl --location '{self.WORKS}'\n\n"
            f"curl --location '{self.FAILS}'\n"
        )
        request, _response = normalize_messages([Message(message_id="m1", body=body)])
        assert request.query_params()["phone_operator_code"] == "62"

    def test_one_command_is_still_one_unit_with_its_prose(self):
        """The split must not separate a lone command from the text around it:
        a value a partner typed in a sentence has to keep merging into the call
        they pasted underneath it."""
        body = (
            "This fails. user_code: 12345678\n\n"
            f"curl --location '{self.FAILS}' \\\n"
            "--header 'developer_key: devkey123'\n"
        )
        request, _response = normalize_messages([Message(message_id="m1", body=body)])
        assert request.body_field("user_code") == "12345678"
        assert request.query_params()["phone_operator_code"] == "56"

    def test_a_double_spaced_command_is_masked_to_its_real_end(self):
        """The masking was measured off the wrong string.

        `_take_command` drops blank lines and rstrips each one, so the block it
        returns is shorter than the region it consumed. Both the blanking and
        the caption window used `offset + len(block)`, which on the
        double-spaced HTML mail this parser exists for fell short by a character
        per removed blank line -- leaving the tail of each command visible to
        `_from_json` / `_from_value_lines` / `_from_prose`, the exact re-read the
        masking was added to prevent.
        """
        from app.domain.models import EvidenceRef
        from app.evidence.extractor import _from_curl

        def double_spaced(command: str) -> str:
            return "\n\n".join(command.splitlines())

        first = double_spaced(
            f"curl --location '{self.WORKS}' \\\n--header 'developer_key: devkey123'"
        )
        second = double_spaced(
            f"curl --location '{self.FAILS}' \\\n--header 'developer_key: devkey123'"
        )
        text = f"This one works:\n\n{first}\n\nThis one always fails:\n\n{second}\n"

        _found, remainder, _sections = _from_curl(
            text, EvidenceSource.EMAIL_BODY, 0, EvidenceRef.absent()
        )
        left = [line.strip() for line in remainder.splitlines() if line.strip()]
        assert left == ["This one works:", "This one always fails:"]

    def test_a_retry_of_one_call_is_not_two_calls(self):
        """`client_ref_id` is documented as fresh per attempt, so two pastes
        differing only in that are one call pasted twice. Splitting them would
        record a set-aside note for nothing."""
        first = self.FAILS
        second = self.FAILS.replace("20260904002", "20260904003")
        body = (
            f"curl --location '{first}'\n\n"
            "and again:\n\n"
            f"curl --location '{second}'\n"
        )
        request, _response = normalize_messages([Message(message_id="m1", body=body)])
        assert request.set_aside_calls == ()


class TestABulkAuditIsCounted:
    """D2. The evidence layer, the diagnosis and the drafter are all built on one
    call per thread. `_one_call_only` enforces that by keeping a primary and
    setting the rest aside -- what it cannot do is hold a second call.

    A bulk audit walks straight through it. One live attachment described ten
    distinct problems on ten endpoints; the draft addressed one, and that one did
    not exist. Which call wins is not even stable between runs, because nothing
    about the choice is meaningful when ten compete for one slot.

    `distinct_calls` is the count the drafter refuses on. It is deliberately a
    count of **endpoints**, not of calls or of `(method, endpoint)` pairs -- see
    the two limits below.
    """

    BASE = "https://staging.eko.in:25004/ekoapi/v3"

    def _call(self, path: str, query: str = "") -> str:
        return (
            f"curl --location --request GET '{self.BASE}{path}{query}' "
            "--header 'developer_key: devkey123'"
        )

    def _count(self, body: str) -> int:
        request, _response = normalize_messages([Message(message_id="m1", body=body)])
        return request.distinct_calls

    def test_three_endpoints_count_three(self):
        body = "\n\n".join(
            self._call(p)
            for p in ("/tools/kyc/pan-advanced", "/tools/kyc/fetch-pan", "/user/account/services")
        )
        assert self._count(body) == 3

    def test_one_call_counts_one(self):
        assert self._count(self._call("/tools/kyc/pan-advanced")) == 1

    def test_two_calls_to_one_endpoint_count_one(self):
        """The limit that matters most. This is the ordinary "works for this
        biller, fails for that one" ticket, which `_outcome_rank` and the caption
        already answer by keeping the failing call -- refusing it would throw
        away a shape the project handles correctly today."""
        body = (
            "This one works:\n\n"
            + self._call("/customer/payment/bbps/bill", "?phone_operator_code=62")
            + "\n\nThis one always fails:\n\n"
            + self._call("/customer/payment/bbps/bill", "?phone_operator_code=56")
        )
        assert self._count(body) == 1

    def test_a_screenshot_of_the_same_call_counts_one(self):
        """The ordinary merge: a URL typed in the body, headers in a screenshot.
        Only one unit names an endpoint."""
        ocr = Attachment(
            attachment_id="a1",
            filename="headers.png",
            text="secret-key: c2lnbmF0dXJl\nsecret-key-timestamp: 1756700000000",
            source=EvidenceSource.ATTACHMENT_OCR,
        )
        request, _response = normalize_messages(
            [
                Message(
                    message_id="m1",
                    body=self._call("/tools/kyc/pan-advanced"),
                    attachments=(ocr,),
                )
            ]
        )
        assert request.distinct_calls == 1

    def test_a_transcription_beside_a_curl_of_the_same_call_counts_one(self):
        """Why the method is ignored in the count. A `postman` transcription
        states no verb, so counting `(method, endpoint)` pairs would read one
        endpoint as two whenever a partner pasted both forms of one call."""
        body = (
            self._call("/tools/kyc/pan-advanced")
            + f"\n\npostman request '{self.BASE}/tools/kyc/pan-advanced'"
        )
        assert self._count(body) == 1


class TestADocumentedResponseIsNotEvidence:
    """E4. A partner reporting a response-shape mismatch writes both responses,
    and nothing in the JSON distinguishes them -- so whichever came first won.

    On the ticket this was found on the order happened to be *Actual* then
    *Expected as per document*. Reverse them, which is the order most people
    write (the baseline first), and the documentation's own example becomes the
    evidence for the partner's response: its placeholder PAN, and `1388`, a
    documented **success** id. The reply would then tell a partner reporting a
    mismatch that their call succeeded, quoting an identifier belonging to
    nobody on the thread -- the "stranger's `pan_number`" harm
    `_one_call_only`'s docstring cites, reached by a different road.

    `_call_outcome` already solves this for commands. Nothing read the caption
    above a **response**, though partners label these more consistently than
    they label commands.
    """

    ACTUAL = (
        '{"response_status_id": -1, "message": "Invalid data", "response_type_id": 1387}'
    )
    DOCS = (
        '{"response_status_id": 0, "message": "ITR compliance check successful", '
        '"response_type_id": 1388, "data": {"pan_number": "ABCDE1234F"}}'
    )

    def _response(self, body: str):
        _request, response = normalize_messages([Message(message_id="m1", body=body)])
        return response

    def test_the_actual_response_wins_when_written_first(self):
        response = self._response(
            f"Actual Response:\n\n{self.ACTUAL}\n\n"
            f"Expected Response as per document:\n\n{self.DOCS}\n"
        )
        assert response.body_field("response_type_id") == 1387

    def test_the_actual_response_wins_when_written_second(self):
        """The order that used to lose, and the one most people write."""
        response = self._response(
            f"Expected Response as per document:\n\n{self.DOCS}\n\n"
            f"Actual Response:\n\n{self.ACTUAL}\n"
        )
        assert response.body_field("response_type_id") == 1387

    def test_the_documentation_placeholder_never_reaches_the_response(self):
        response = self._response(
            f"Expected Response as per document:\n\n{self.DOCS}\n\n"
            f"Actual Response:\n\n{self.ACTUAL}\n"
        )
        assert "ABCDE1234F" not in str(response.body)

    @pytest.mark.parametrize(
        "caption",
        [
            "Expected Response as per document:",
            "Response as per doc:",
            "Sample response:",
            "The documentation says:",
            "It should return:",
        ],
    )
    def test_the_captions_partners_actually_write(self, caption):
        response = self._response(f"{caption}\n\n{self.DOCS}\n\nActual:\n\n{self.ACTUAL}\n")
        assert response.body_field("response_type_id") == 1387

    def test_an_uncaptioned_response_is_still_read(self):
        """Dropping is for a block the partner *labelled* as documentation. A
        response pasted with no caption is the ordinary case."""
        assert self._response(f"{self.ACTUAL}\n").body_field("response_type_id") == 1387

    def test_an_apostrophe_in_the_prose_does_not_swallow_the_body(self):
        """The trap that reading captions walked into, caught by the suite.

        Reading the caption needs offsets, and `_brace_spans` has them -- but it
        is a different scanner for a different job: it treats `'` as a string
        delimiter, which is right for the Node object literals it guards the
        status pattern against and wrong here. Swapping the two meant an
        apostrophe anywhere in the surrounding prose swallowed the braces, and
        the whole request body was lost.
        """
        from app.evidence.extractor import find_json_objects, find_json_spans

        text = "Verify a vehicle's registration\n\n" + self.ACTUAL + "\n"
        assert find_json_spans(text), "the object was lost after an apostrophe"
        assert find_json_objects(text) == [text[slice(*find_json_spans(text)[0])]]
        assert self._response(text).body_field("response_type_id") == 1387



def test_the_last_octet_of_an_ip_address_is_not_an_http_status():
    """Rack, 2026-10-06: "kindly white list our ip 103.50.62.201" was HTTP 201."""
    from app.domain.models import Message
    from app.evidence.normalizer import normalize_messages

    for text in (
        "kindly white list our ip 103.50.62.201",
        "Static IP Address: 162.50.60.160",
        "45.50.61.133",
    ):
        _, response = normalize_messages([Message(message_id="m", body=text)])
        assert response is None or response.http_status is None, text


def test_a_status_after_an_ip_address_is_still_read():
    from app.domain.models import Message
    from app.evidence.normalizer import normalize_messages

    _, response = normalize_messages(
        [Message(message_id="m", body="From 103.50.62.201 we get Response: 403 Forbidden")]
    )
    assert response is not None and response.http_status == 403


def test_a_colon_after_a_request_line_url_is_not_part_of_the_path():
    """Rack, 2026-10-06: `POST https://…/tools/kyc/mobile/otp: {` gave the path
    '/tools/kyc/mobile/otp:' and the endpoint could not be placed."""
    from app.domain.models import Message
    from app.evidence.normalizer import normalize_messages

    request, _ = normalize_messages(
        [
            Message(
                message_id="m",
                body='POST https://api.eko.in:25002/ekoicici/v3/tools/kyc/mobile/otp: {\n'
                '"initiator_id": "9999999999"\n}',
            )
        ]
    )
    assert request.url is not None and not request.url.endswith(":")


def test_a_postman_variable_is_a_placeholder_not_a_value():
    from app.evidence.normalizer import is_placeholder

    assert is_placeholder("{{initiator_id}}")
    assert is_placeholder("{{ baseUrl }}")
    assert not is_placeholder('{"initiator_id": 1}')


class TestABoldedJsonLine:
    """A partner pasted a body from rich-text mail with one line bolded:
    `` * "modelname": "Mantra MFS110",*``. The whole object failed to parse,
    and the reply called `modelname` and the next line's `shop_type` missing."""

    BODY = (
        "{\n"
        '"initiator_id": "9999999999",\n'
        ' * "modelname": "Mantra MFS110",*\n'
        '"shop_type": "1"\n'
        "}"
    )

    def test_the_bolded_object_decodes(self):
        from app.evidence.extractor import _decode_json

        assert _decode_json(self.BODY) == {
            "initiator_id": "9999999999",
            "modelname": "Mantra MFS110",
            "shop_type": "1",
        }

    def test_a_masked_value_is_not_read_as_emphasis(self):
        from app.evidence.extractor import _strip_emphasis

        assert _strip_emphasis('{\n"developer_key": "becb****0567"\n}') is None

    def test_valid_json_is_never_rewritten(self):
        from app.evidence.extractor import _decode_json

        assert _decode_json('{"note": "* starred *"}') == {"note": "* starred *"}
