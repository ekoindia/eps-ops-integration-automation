"""cURL reconstruction and the deterministic reply draft."""

from __future__ import annotations

from app.curlgen.builder import PLACEHOLDER, build_pair, render_curl
from app.diagnosis.engine import diagnose
from app.domain.models import NormalizedRequest
from app.drafting.drafter import build_draft
from app.evidence.curl_parser import parse_curl
from tests.conftest import (
    FIXTURE_CREDENTIALS,
    foreign_credentials,
    good_body,
    good_headers,
    make_context,
    make_request,
)

# An explicit wrong port: since 2026-09-24 a UAT URL with *no* port is not a
# fault (25004's certificate expired), and these tests need a URL fault.
BROKEN_URL = "https://staging.eko.in:443/ekoapi/v3/tools/kyc/pan-advanced"


def broken(registry, profile):
    """A request with four independently wrong things."""
    headers = good_headers(**{"secret-key": "wrong-secret"})
    del headers["content-type"]
    context = make_context(
        registry,
        profile,
        make_request(
            url=BROKEN_URL, method="GET", headers=headers, body=good_body(user_code="12345678")
        ),
    )
    return context, diagnose(context)


# -- cURL -------------------------------------------------------------------
def test_original_preserves_the_partner_values_including_the_wrong_ones(registry, profile):
    context, result = broken(registry, profile)
    original = build_pair(context, result).original
    assert "--request GET" in original
    assert "12345678" in original
    assert "wrong-secret" in original
    assert ":25004" not in original


def test_corrected_applies_the_confirmed_fixes(registry, profile):
    context, result = broken(registry, profile)
    corrected = build_pair(context, result).corrected
    assert "--request POST" in corrected
    assert ":25004" in corrected
    assert "20810200" in corrected
    assert "wrong-secret" not in corrected
    assert "12345678" not in corrected


def test_corrected_supplies_what_was_simply_absent(registry, profile):
    """A corrected command that still omits a required header would still fail."""
    context, result = broken(registry, profile)
    corrected = build_pair(context, result).corrected
    assert "Content-Type: application/json" in corrected


def test_corrected_round_trips_back_to_the_same_request(registry, profile):
    context, result = broken(registry, profile)
    reparsed = parse_curl(build_pair(context, result).corrected)
    assert reparsed.method == "POST"
    assert reparsed.url == f"{profile.base_url()}/tools/kyc/pan-advanced"
    assert reparsed.body["user_code"] == "20810200"


def test_a_likely_finding_does_not_silently_rewrite_a_value(registry, profile):
    """Ambiguous evidence is explained in words, never quietly 'fixed'."""
    context = make_context(
        registry,
        profile,
        make_request(body=good_body(user_code="12345678"), ambiguous={"user_code"}),
    )
    corrected = build_pair(context, diagnose(context)).corrected
    assert "12345678" in corrected
    assert "20810200" not in corrected


def test_missing_body_fields_become_visible_placeholders_not_inventions(registry, profile):
    body = good_body()
    del body["pan"]
    context = make_context(registry, profile, make_request(body=body))
    pair = build_pair(context, diagnose(context))
    assert PLACEHOLDER in pair.corrected
    assert "pan" in pair.placeholders


def test_secrets_are_withheld_from_the_corrected_command_when_policy_says_so(
    registry, strict_profile
):
    context = make_context(
        registry,
        strict_profile,
        make_request(headers=good_headers(**{"secret-key": "wrong-secret"})),
    )
    pair = build_pair(context, diagnose(context))
    assert FIXTURE_CREDENTIALS["secret_key"] not in pair.corrected
    assert PLACEHOLDER in pair.corrected


def test_shell_quoting_survives_a_body_containing_quotes(registry, profile):
    context = make_context(
        registry, profile, make_request(body=good_body(name="O'Brien \"Jr\""))
    )
    rendered = render_curl(context.request)
    assert parse_curl(rendered).body["name"] == "O'Brien \"Jr\""


# -- draft ------------------------------------------------------------------
def test_every_confirmed_issue_becomes_a_numbered_item(registry, profile):
    context, result = broken(registry, profile)
    body = build_draft(context, result, subject="PAN API failing").body
    for number in ("1.", "2.", "3.", "4."):
        assert number in body
    assert "Please use the staging user code 20810200." not in body  # solution is restructured
    assert "20810200" in body


def test_the_draft_states_the_correct_values(registry, profile):
    context, result = broken(registry, profile)
    body = build_draft(context, result).body
    assert "Please use: POST" in body
    assert "Please use: 20810200" in body
    assert "Provided: 12345678" in body


def test_verified_credentials_are_stated_even_when_nothing_is_provably_wrong(
    registry, profile
):
    """A ticket with no confirmed fault still gets the reassurance line.

    Gating it on a confirmed fix told a partner we could not verify four things
    and said nothing about the credentials whose signature we had just
    recomputed and matched -- which reads as "we checked nothing". That is the
    Biometric eKYC reply the owner rejected.
    """
    context = make_context(
        registry,
        profile,
        make_request(
            url="https://staging.eko.in:25004/ekoapi/v3/tools/kyc/not-in-the-docs",
            method="GET",
            headers=good_headers(),
            body=good_body(),
        ),
    )
    result = diagnose(context)
    assert not [i for i in result.issues if i.confidence == "CONFIRMED"]
    body = build_draft(context, result).body
    assert "are correct and need no change" in body


def test_the_response_code_is_context_not_an_action_item(registry, profile):
    from app.domain.models import NormalizedResponse

    context = make_context(
        registry,
        profile,
        make_request(url=BROKEN_URL),
        NormalizedResponse.build(http_status=404),
    )
    body = build_draft(context, diagnose(context)).body
    assert "HTTP 404 you reported" in body
    # It must not appear as a numbered thing for the partner to change.
    assert "1. API Response" not in body


def test_a_clean_request_produces_an_honest_draft_not_an_invented_problem(registry, profile):
    context = make_context(registry, profile)
    body = build_draft(context, diagnose(context)).body
    assert "could not identify the problem" in body
    assert "1." not in body


def test_the_signing_formula_never_reaches_the_draft(registry, profile):
    context, result = broken(registry, profile)
    body = build_draft(context, result).body
    for forbidden in ("HMAC", "hmac", "base64"):
        assert forbidden not in body


def test_no_draft_is_produced_for_a_production_request(registry, profile):
    context = make_context(
        registry,
        profile,
        make_request(
            url="https://api.eko.in/ekoicici/v3/tools/kyc/pan-advanced",
            # Every credential must be foreign: leaving even one staging
            # constant in place would (correctly) mark this a staging request
            # sent to the wrong host.
            headers=good_headers(
                developer_key="theirs",
                **{
                    "secret-key": "theirs",
                    "secret-key-timestamp": "1799999999999",
                    "auth-key": "11111111-1111-4111-8111-111111111111",
                },
            ),
            body=good_body(user_code="99887766", initiator_id="8888888888"),
        ),
    )
    draft = build_draft(context, diagnose(context), subject="Production issue")
    assert not draft.should_create
    assert draft.body == ""
    assert "staging" in draft.refused_reason


def test_the_subject_is_prefixed_once(registry, profile):
    context, result = broken(registry, profile)
    assert build_draft(context, result, subject="PAN failing").subject == "Re: PAN failing"
    assert build_draft(context, result, subject="Re: PAN failing").subject == "Re: PAN failing"


def test_drafting_is_reproducible(registry, profile):
    context, result = broken(registry, profile)
    assert build_draft(context, result).body == build_draft(context, result).body


def test_the_curl_never_states_a_value_the_prose_withholds(registry, profile):
    """These were computed by two different checks that drifted apart: the reply
    withheld every credential while the cURL below it printed the real staging
    values."""
    from app.curlgen.builder import PLACEHOLDER, build_pair
    from app.diagnosis.context import build_context
    from app.domain.enums import IssueCategory

    # Foreign credentials, so the environment really is unestablished: the
    # ladder settles it from a fixed staging credential alone, and a confirmed
    # environment withholds nothing.
    headers, body = foreign_credentials()
    context = build_context(
        request=make_request(
            url="https://unknown-proxy.example.com/ekoapi/v3/tools/kyc/pan-advanced",
            headers=headers,
            body=body,
        ),
        profile=profile,
        registry=registry,
    )
    result = diagnose(context)
    corrected = build_pair(context, result).corrected or ""

    for issue in result.issues:
        if issue.category is not IssueCategory.AUTH:
            continue
        expected = profile.expected_credential(issue.field_name)
        if expected.is_empty:
            continue
        withheld_in_prose = expected.reveal() not in (issue.expected_value or "")
        if withheld_in_prose:
            assert expected.reveal() not in corrected, (
                f"{issue.field_name} is withheld in the reply but printed in the cURL"
            )
    assert PLACEHOLDER in corrected


def test_a_masked_credential_is_replaced_in_the_corrected_command(registry, profile):
    """A partner who redacts their key before emailing must still get a command
    they can run — echoing their own `becb****40567` back is useless."""
    from app.curlgen.builder import build_pair
    from app.diagnosis.context import build_context

    context = build_context(
        request=make_request(
            headers=good_headers(
                developer_key="becb**************40567",
                **{"secret-key": "d2fe****************7dcf46df30"},
            )
        ),
        profile=profile,
        registry=registry,
    )
    result = diagnose(context)
    corrected = build_pair(context, result).corrected

    assert "becb**************40567" not in corrected
    assert FIXTURE_CREDENTIALS["developer_key"] in corrected
    assert FIXTURE_CREDENTIALS["secret_key"] in corrected
    # ...and the finding is a real verdict, because the characters the partner
    # left visible do not match the key we hold. `becb…40567` against
    # `fakedevkey000000000000000000000f` disagrees on the very first character,
    # and they showed us that character themselves.
    issue = result.by_rule("AUTH.DEVELOPER_KEY")[0]
    assert issue.status.value == "INVALID"
    assert "masked" in issue.explanation
    assert "becb…40567" in issue.explanation


def test_the_original_command_keeps_the_partners_mask(registry, profile):
    from app.curlgen.builder import build_pair
    from app.diagnosis.context import build_context

    context = build_context(
        request=make_request(headers=good_headers(developer_key="becb****40567")),
        profile=profile,
        registry=registry,
    )
    original = build_pair(context, diagnose(context)).original
    assert "becb****40567" in original


class TestAMultipartEndpoint:
    """One endpoint of the 101 is `multipart/form-data`, and it is the AePS
    activation partners write in about.

    The single-shape renderer printed `--data '{...}'` under a
    `Content-Type: multipart/form-data` header -- a command that cannot work,
    directly beneath a finding that had correctly named the media type.
    """

    @staticmethod
    def _registry():
        from app.apidocs.registry import EndpointRegistry

        return EndpointRegistry.from_bundle(
            {
                "apis": [
                    {
                        "slug": "activate",
                        "method": "PUT",
                        "path": "/admin/network/agent/{user_code}/aeps-fingpay/activate",
                        "headers": [
                            {
                                "name": "content-type",
                                "required": True,
                                "example": "multipart/form-data",
                            }
                        ],
                        "requestParams": [
                            {"name": "initiator_id", "type": "string", "required": True},
                            {"name": "shop_type", "type": "string", "required": True},
                            {"name": "office_address", "type": "object", "required": True},
                            {"name": "pan_card", "type": "file", "required": True},
                            {"name": "aadhar_front", "type": "file", "required": True},
                            {"name": "aadhar_back", "type": "file", "required": True},
                        ],
                    }
                ]
            }
        )

    URL = (
        "https://staging.eko.in:25004/ekoapi/v3/admin/network/agent/"
        "36855003/aeps-fingpay/activate"
    )

    def _pair(self, profile, body=None):
        context = make_context(
            self._registry(),
            profile,
            make_request(
                url=self.URL,
                method="PUT",
                headers=good_headers(),
                body=body
                or {
                    "initiator_id": "9000000000",
                    "shop_type": "5199",
                    "office_address": {"city": "Gwalior", "state_id": "Madhya Pradesh"},
                },
            ),
        )
        return build_pair(context, diagnose(context))

    def test_the_body_becomes_one_named_form_data_part(self, profile):
        corrected = self._pair(profile).corrected
        assert "--form 'form-data={" in corrected
        assert "--data" not in corrected
        assert ";type=application/json'" in corrected

    def test_each_document_is_its_own_part(self, profile):
        corrected = self._pair(profile).corrected
        for name in ("pan_card", "aadhar_front", "aadhar_back"):
            assert f"--form '{name}=@" in corrected

    def test_the_files_are_not_also_inside_the_json_part(self, profile):
        """A file travels as its own part, never as a JSON string."""
        corrected = self._pair(profile).corrected
        json_part = corrected.split("--form 'form-data=")[1].split(";type=")[0]
        for name in ("pan_card", "aadhar_front", "aadhar_back"):
            assert f'"{name}"' not in json_part

    def test_the_content_type_header_is_left_for_curl_to_set(self, profile):
        """The documentation says so outright: it carries the boundary."""
        corrected = self._pair(profile).corrected
        assert "multipart/form-data" not in corrected.split("--form")[0]
        assert "Content-Type" not in corrected

    def test_a_wrong_lookup_id_is_not_reprinted_in_the_command(self, profile):
        """The corrected command never echoes a value the reply called wrong."""
        pair = self._pair(profile)
        assert "Madhya Pradesh" not in pair.corrected
        assert "<the numeric id from the Get States API>" in pair.corrected
        assert any("Get States" in note for note in pair.placeholders)

    def test_a_nested_object_the_partner_never_sent_is_not_invented(self, profile):
        """No half-built `{"state_id": ...}` in a command presented as runnable."""
        pair = self._pair(
            profile, body={"initiator_id": "9000000000", "shop_type": "5199"}
        )
        assert "<the numeric id from the Get States API>" not in pair.corrected

    def test_a_json_endpoint_is_untouched(self, registry, profile):
        context, result = broken(registry, profile)
        corrected = build_pair(context, result).corrected
        assert "--data" in corrected
        assert "--form" not in corrected


class TestAFormEncodedCorrectedCommandIsRunnable:
    """Found in review, and it is the same failure the multipart branch above
    exists to prevent: the media type and the body must be reconstructed
    together or not at all.

    Accepting `application/x-www-form-urlencoded` on production removed the
    false `WRONG_CONTENT_TYPE` finding -- but nothing else learned about
    form-encoded, so a partner who copies the Integration Guide's own sample
    and has any *other* confirmed fault got a "corrected request" carrying
    their own form-encoded Content-Type above a JSON body. A command that
    cannot run, with nothing in the reply saying why.
    """

    @staticmethod
    def _built(registry, prod_profile, prod_partner):
        from app.diagnosis.registry import production_registry
        from tests.conftest import make_prod_context, make_prod_request, prod_headers

        context = make_prod_context(
            registry,
            prod_profile,
            prod_partner,
            # Port missing, so there is a confirmed fault and a corrected
            # command really is produced.
            request=make_prod_request(
                url="https://api.eko.in/ekoicici/v3/tools/kyc/pan-advanced",
                headers=prod_headers(**{"content-type": "application/x-www-form-urlencoded"}),
                body={"initiator_id": "9876543210", "pan_number": "ABCDE1234F"},
            ),
        )
        result = diagnose(context, production_registry())
        return context, result

    def test_the_body_is_form_encoded_not_json(self, registry, prod_profile, prod_partner):
        context, result = self._built(registry, prod_profile, prod_partner)
        corrected = build_pair(context, result).corrected
        assert "--data-urlencode 'pan_number=ABCDE1234F'" in corrected
        assert "--data '{" not in corrected

    def test_the_partners_own_media_type_is_preserved(
        self, registry, prod_profile, prod_partner
    ):
        """Production accepts either, so switching them to the other notation
        would be changing a value we did not call wrong."""
        context, result = self._built(registry, prod_profile, prod_partner)
        corrected = build_pair(context, result).corrected
        assert "application/x-www-form-urlencoded" in corrected
        assert "application/json" not in corrected

    def test_a_json_request_is_unaffected(self, registry, prod_profile, prod_partner):
        from app.diagnosis.registry import production_registry
        from tests.conftest import make_prod_context, make_prod_request

        context = make_prod_context(
            registry,
            prod_profile,
            prod_partner,
            request=make_prod_request(
                url="https://api.eko.in/ekoicici/v3/tools/kyc/pan-advanced"
            ),
        )
        corrected = build_pair(context, diagnose(context, production_registry())).corrected
        assert "--data '{" in corrected
        assert "--data-urlencode" not in corrected


class TestTheReplySaysWhatTheApiReported:
    """`response_notes` fed only the opening clause -- "including the response
    status 461 you reported" -- and the explanation behind it was computed and
    then thrown away.

    That cost little while every 461 was answered from a global table saying
    "a generic failure, try after some time". It costs a great deal now the
    endpoint's own documentation is read, because on the biometric eKYC call
    the same code means *"OTP steps skipped -- Send OTP and Verify OTP must
    both succeed first"* -- the most actionable sentence on the whole ticket.
    """

    @staticmethod
    def _draft(body, url, method="PUT"):
        from app.apidocs.registry import EndpointRegistry
        from app.diagnosis.context import build_context
        from app.diagnosis.engine import diagnose as run_engine
        from app.diagnosis.registry import production_registry
        from app.domain.models import NormalizedResponse
        from app.drafting.drafter import build_draft
        from app.partners.models import PartnerCredentials
        from tests.conftest import make_prod_profile, make_prod_request

        context = build_context(
            request=make_prod_request(url=url, method=method),
            response=NormalizedResponse.build(http_status=200, body=body),
            profile=make_prod_profile(PartnerCredentials()),
            registry=EndpointRegistry.load("knowledge/eps_bundle.json"),
        )
        return build_draft(
            context, run_engine(context, production_registry()), subject="Issue"
        )

    def test_the_endpoints_own_meaning_reaches_the_partner(self):
        draft = self._draft(
            {"status": 461},
            "https://api.eko.in:25002/ekoicici/v3/user/collection/aeps-fingpay/kyc/biometric",
        )
        assert "What the API reported:" in draft.body
        assert "Send OTP and Verify OTP must both succeed first" in draft.body

    def test_an_undocumented_code_is_not_dressed_up_as_an_answer(self):
        """"not documented" under a heading reading "What the API reported" is
        noise wearing the clothes of an explanation."""
        draft = self._draft(
            {"status": 99999},
            "https://api.eko.in:25002/ekoicici/v3/user/collection/aeps-fingpay/kyc/biometric",
        )
        assert "What the API reported:" not in draft.body

    def test_it_is_said_once(self):
        draft = self._draft(
            {"status": 461},
            "https://api.eko.in:25002/ekoicici/v3/user/collection/aeps-fingpay/kyc/biometric",
        )
        assert draft.body.count("Send OTP and Verify OTP must both succeed first") == 1


class TestTheCorrectedCommandDoesNotContradictItself:
    """All three found in review, in the block whose own comment says "a
    corrected command that sends the value we just called wrong is worse than
    no command"."""

    BASE = "https://api.eko.in:25002/ekoicici/v3"

    @staticmethod
    def _pair(url, method="GET", body=None, initiator="9876543210"):
        from app.apidocs.registry import EndpointRegistry
        from app.curlgen.builder import build_pair
        from app.diagnosis.context import build_context
        from app.diagnosis.engine import diagnose as run_engine
        from app.diagnosis.registry import production_registry
        from app.partners.models import PartnerCredentials
        from tests.conftest import make_prod_profile, make_prod_request

        context = build_context(
            request=make_prod_request(url=url, method=method, body=body or {}),
            profile=make_prod_profile(PartnerCredentials(initiator_id=initiator)),
            registry=EndpointRegistry.load("knowledge/eps_bundle.json"),
        )
        return build_pair(context, run_engine(context, production_registry()))

    def test_the_uncorrected_body_is_not_re_printed(self):
        """`_render_body` falls through to `request.raw_body` when `body` is
        empty, so clearing only the dict left the *wrong* value printed under
        the corrected query: one command carrying both."""
        corrected = self._pair(
            f"{self.BASE}/tools/reference/bank/IDFB?initiator_id=9962981729",
            body={"initiator_id": "9962981729"},
        ).corrected
        assert "initiator_id=9876543210" in corrected
        assert "9962981729" not in corrected
        assert "--data" not in corrected

    def test_a_parameter_the_partner_sent_is_never_dropped(self):
        """Keeping only the keys that appeared in `body` meant the "corrected"
        command sent *fewer* parameters than the original."""
        corrected = self._pair(
            f"{self.BASE}/tools/reference/bank/IDFB"
            "?initiator_id=9962981729&client_ref_id=ACT1788",
            body={"initiator_id": "9962981729"},
        ).corrected
        assert "client_ref_id=ACT1788" in corrected

    def test_a_repeated_key_is_emitted_once(self):
        corrected = self._pair(
            f"{self.BASE}/tools/reference/bank/IDFB?initiator_id=1&initiator_id=2",
            body={},
        ).corrected
        assert corrected.count("initiator_id=") == 1

    def test_a_path_placeholder_is_marked_in_the_command(self):
        """The reply said "substitute the real user_code into the path" and the
        command underneath printed `{user_code}` unchanged."""
        pair = self._pair(
            f"{self.BASE}/admin/network/agent/{{user_code}}/aeps-fingpay/activate",
            method="PUT",
        )
        assert "{user_code}" not in pair.corrected
        assert "<the real user_code>" in pair.corrected
        assert "the real user_code in the path" in pair.placeholders


class TestAStateIsSaidOnce:
    """Found in review. `_partition` renders every `TRANSACTION_STATE`
    explanation after the greeting, and `_response_meanings` then emitted the
    identical string under "What the API reported:" -- the same sentence twice
    in one reply."""

    def test_the_state_sentence_appears_once(self):
        from app.apidocs.registry import EndpointRegistry
        from app.diagnosis.context import build_context
        from app.diagnosis.engine import diagnose as run_engine
        from app.diagnosis.registry import production_registry
        from app.domain.models import NormalizedResponse
        from app.drafting.drafter import build_draft
        from app.partners.models import PartnerCredentials
        from tests.conftest import make_prod_profile, make_prod_request

        context = build_context(
            request=make_prod_request(
                url="https://api.eko.in:25002/ekoicici/v3/customer/payment/bbps"
                "/operators/190/district-discome",
                method="GET",
            ),
            response=NormalizedResponse.build(
                http_status=200, body={"status": 0, "response_type_id": 2434}
            ),
            profile=make_prod_profile(PartnerCredentials()),
            registry=EndpointRegistry.load("knowledge/eps_bundle.json"),
        )
        draft = build_draft(
            context, run_engine(context, production_registry()), subject="Issue"
        )
        assert draft.body.count("Districts could not be fetched") == 1


class TestTheOriginalCommandIsOnlyWhatTheySent:
    """"As the partner sent it" has to be exactly that.

    Two fabrications lived in this rendering, and both reached production
    replies on the same BBPS ticket: an absent method was printed as
    `--request POST`, and the query-string parameters -- which the extractor
    copies into `body` so the credential rules can find an `initiator_id` in a
    URL -- were printed back a second time as a `--data` JSON block on a GET
    that carried no body at all.
    """

    URL = (
        "https://api.eko.in:25002/ekoicici/v3/customer/payment/bbps/bill"
        "?initiator_id=7042769383&phone_operator_code=56&category=8"
    )

    def _request(self, **body):
        # Built directly rather than through `make_request`, which fills a
        # missing `raw_body` in from the parsed fields. That is right for a
        # POST fixture and wrong here: a GET parsed out of a real cURL has body
        # candidates from its query string and `raw_body` of `None`, and it is
        # exactly that combination the rendering got wrong.
        return NormalizedRequest.build(
            url=self.URL,
            method=None,
            headers={"developer_key": "devkey123"},
            body=body or {
                "initiator_id": "7042769383",
                "phone_operator_code": "56",
                "category": "8",
            },
            raw_body=None,
        )

    def test_no_method_is_printed_when_none_was_seen(self):
        rendered = render_curl(self._request(), verbatim_body=True)
        assert "--request" not in rendered
        assert rendered.startswith("curl --location '")

    def test_the_query_string_is_not_reprinted_as_a_body(self):
        rendered = render_curl(self._request(), verbatim_body=True)
        assert "--data" not in rendered

    def test_a_field_that_is_only_in_prose_is_still_shown(self):
        """The rule is "the URL already carries it", not "drop the body". A
        value a partner described in a sentence has nowhere else to appear."""
        request = self._request(initiator_id="7042769383", user_code="12345678")
        rendered = render_curl(request, verbatim_body=True)
        assert "user_code" in rendered
        assert "phone_operator_code" not in rendered.split("--data", 1)[-1]

    def test_a_real_pasted_body_is_untouched(self):
        request = make_request(method="POST", raw_body='{"pan": "ABCDE1234F"}')
        assert '{"pan": "ABCDE1234F"}' in render_curl(request, verbatim_body=True)


class TestEveryAbsentCredentialReachesTheCorrectedCommand:
    """A required credential the reply calls missing must appear in the command.

    The command is headed "Corrected request" and a partner copies and runs it.
    A credential named as missing in the prose, then missing again from the
    command underneath, hands them back the exact failure they wrote in about.

    This was live. "Error in payout api" (Harish Sharma, 2026-09-07, production
    fund-transfer) was answered with a corrected cURL carrying `secret-key` and
    `secret-key-timestamp` placeholders and **no `developer_key` header at
    all**, while the prose above it said the developer key was not present. The
    absent-credential branch had a hand-written `if` per field -- the two
    signature headers, added one at a time -- and everything without a case
    fell out through a bare `continue`.
    """

    BASE = "https://api.eko.in:25002/ekoicici/v3"

    @staticmethod
    def _pair(body=None, headers=None):
        from app.apidocs.registry import EndpointRegistry
        from app.curlgen.builder import build_pair
        from app.diagnosis.context import build_context
        from app.diagnosis.engine import diagnose as run_engine
        from app.diagnosis.registry import production_registry
        from app.partners.models import PartnerCredentials
        from tests.conftest import make_prod_profile, make_prod_request

        request = make_prod_request(
            url=f"{TestEveryAbsentCredentialReachesTheCorrectedCommand.BASE}"
            "/user/payment/fund-transfer",
            method="POST",
            body=body if body is not None else {},
            headers=headers or {},
        )
        context = build_context(
            request=request,
            profile=make_prod_profile(PartnerCredentials(initiator_id="7000029853")),
            registry=EndpointRegistry.load("knowledge/eps_bundle.json"),
        )
        result = run_engine(context, production_registry())
        return build_pair(context, result), result

    def test_the_developer_key_header_is_present(self):
        """The reported bug, at the shape that produced it."""
        pair, _result = self._pair(
            body={
                "initiator_id": "7000029853",
                "user_code": "212312312",
                "amount": "10",
                "account": "159460049293",
            }
        )
        assert pair.corrected is not None
        assert "developer_key" in pair.corrected

    def test_no_credential_called_missing_is_left_out_of_the_command(self):
        """The general invariant, not just the one field that was reported.

        Every `AUTH` finding the builder can place has to land somewhere in the
        command. Asserting the whole set is the point: the previous shape
        passed for `secret_key` and `secret_key_timestamp` while silently
        failing for the rest, and a test naming only the reported field would
        have gone green in exactly the same way.
        """
        from app.curlgen.builder import _CREDENTIAL_LOCATIONS
        from app.domain.enums import IssueCategory

        pair, result = self._pair(body={"amount": "10", "account": "159460049293"})
        corrected = pair.corrected
        assert corrected is not None

        placeable = {
            issue.field_name
            for issue in result.issues
            if issue.category is IssueCategory.AUTH
        } & set(_CREDENTIAL_LOCATIONS)
        assert placeable, "the fixture stopped producing AUTH findings"
        for field_name in sorted(placeable):
            _where, key = _CREDENTIAL_LOCATIONS[field_name]
            assert key in corrected, f"{field_name} was called missing but is not in the command"

    def test_every_placeable_credential_has_a_marker(self):
        """A credential added to `_CREDENTIAL_LOCATIONS` later cannot fall through.

        The old code answered per field and dropped whatever it did not
        recognise. `_marker_for_absent` must answer for the whole table, and
        the marker has to be a visible placeholder rather than an empty string
        somebody has to notice is missing.
        """
        from app.curlgen.builder import _CREDENTIAL_LOCATIONS, _marker_for_absent

        for field_name, (_where, key) in _CREDENTIAL_LOCATIONS.items():
            marker, note, change = _marker_for_absent(field_name, key)
            assert marker.startswith("<") and marker.endswith(">"), field_name
            assert note and change, field_name


def test_a_blank_provided_value_prints_no_provided_line(registry, profile):
    """The line a real reply carried, and the reason the renderer checks the
    value rather than only whether it is None.

        1. modelname
           The API rejected modelname and said so ... "Incorrect model name".
           Provided:
           Please correct modelname and retry.

    A rule that could not read what the partner sent leaves the value empty; a
    rule reporting an *absent* field says so in its explanation instead.
    """
    from app.diagnosis.models import Issue
    from app.domain.enums import (
        Confidence,
        IssueCategory,
        IssueCode,
        RuleAuthority,
        ValidationStatus,
    )
    from app.domain.models import EvidenceRef
    from app.drafting.templates import _render_fix

    def rendered(provided):
        return _render_fix(
            1,
            Issue(
                issue_code=IssueCode.API_REPORTED_INVALID_PARAM,
                category=IssueCategory.PAYLOAD,
                field_name="modelname",
                status=ValidationStatus.INVALID,
                rule_id="PAYLOAD.API_REJECTED_FIELD",
                authority=RuleAuthority.BUSINESS_RULE,
                confidence=Confidence.CONFIRMED,
                evidence_reference=EvidenceRef.absent(),
                provided_value=provided,
                explanation="The API rejected modelname.",
                solution="Please share the value you are sending.",
            ),
        )

    assert "Provided:" not in rendered(None)
    assert "Provided:" not in rendered("")
    assert "Provided:" not in rendered("   ")
    assert "Provided: Mantra MFS110" in rendered("Mantra MFS110")
