from __future__ import annotations

from app.diagnosis.engine import diagnose
from app.domain.enums import Confidence, IssueCode, ValidationStatus
from app.domain.models import NormalizedResponse
from tests.conftest import good_body, good_headers, make_context, make_request


def run(registry, profile, **kwargs):
    return diagnose(make_context(registry, profile, make_request(**kwargs)))


# -- headers ---------------------------------------------------------------
def test_correct_headers_produce_no_header_issues(registry, profile):
    assert [i.rule_id for i in run(registry, profile).issues if i.category == "HEADER"] == []


def test_content_type_is_accepted_in_any_casing(registry, profile):
    headers = good_headers()
    del headers["content-type"]
    headers["Content-Type"] = "Application/JSON"
    assert not run(registry, profile, headers=headers).has_rule("HEADER.CONTENT_TYPE")


def test_content_type_parameters_are_ignored(registry, profile):
    headers = good_headers(**{"content-type": "application/json; charset=utf-8"})
    assert not run(registry, profile, headers=headers).has_rule("HEADER.CONTENT_TYPE")


def test_wrong_content_type(registry, profile):
    headers = good_headers(**{"content-type": "text/plain"})
    issue = run(registry, profile, headers=headers).by_rule("HEADER.CONTENT_TYPE")[0]
    assert issue.issue_code is IssueCode.WRONG_CONTENT_TYPE
    assert issue.expected_value == "application/json"
    assert issue.confidence is Confidence.CONFIRMED


def test_missing_content_type(registry, profile):
    headers = good_headers()
    del headers["content-type"]
    issue = run(registry, profile, headers=headers).by_rule("HEADER.CONTENT_TYPE")[0]
    assert issue.status is ValidationStatus.MISSING


class TestTheAcceptedSetIsPerEnvironment:
    """The published bundle declares `content-type: application/json`,
    `required: true`, on 100 of its 101 endpoints. `docs/API_Integration_Guide.txt`
    says production takes `application/x-www-form-urlencoded` **or**
    `application/json` -- "can use any of the both" -- and every form-bearing
    sample cURL in it uses form-encoded.

    So one documented value is not the whole answer, and judging against it
    alone reported the notation Eko's own guide teaches as INVALID/CONFIRMED.
    """

    def test_production_accepts_form_encoded_and_reports_nothing(
        self, registry, prod_profile, prod_partner
    ):
        from app.diagnosis.registry import production_registry
        from tests.conftest import make_prod_context, make_prod_request, prod_headers

        context = make_prod_context(
            registry,
            prod_profile,
            prod_partner,
            request=make_prod_request(
                headers=prod_headers(**{"content-type": "application/x-www-form-urlencoded"})
            ),
        )
        result = diagnose(context, production_registry())
        assert not result.has_rule("HEADER.CONTENT_TYPE")

    def test_production_still_reports_a_type_outside_the_set(
        self, registry, prod_profile, prod_partner
    ):
        from app.diagnosis.registry import production_registry
        from tests.conftest import make_prod_context, make_prod_request, prod_headers

        context = make_prod_context(
            registry,
            prod_profile,
            prod_partner,
            request=make_prod_request(headers=prod_headers(**{"content-type": "text/plain"})),
        )
        issue = diagnose(context, production_registry()).by_rule("HEADER.CONTENT_TYPE")[0]
        assert issue.confidence is Confidence.CONFIRMED
        assert issue.expected_value == "application/json"

    def test_staging_accepts_form_encoded_and_says_nothing(self, registry, profile):
        """Staging takes form-encoded, so there is no finding to report.

        This asserted `LIKELY` while UAT was undocumented and the conservative
        reading was all we had. Probed on 2026-09-06: staging answered
        `/tools/kyc/name-match` and `/tools/kyc/cin` HTTP 200 / `status: 0` to a
        form-encoded body and echoed the submitted fields back, which is the
        proof it parsed them rather than reading an empty request.

        Silence is the whole point of the change: every Guide sample cURL is
        form-encoded, so this is the shape partners copy, and a `LIKELY` finding
        here pointed them at the one part of their request that was correct.
        """
        headers = good_headers(**{"content-type": "application/x-www-form-urlencoded"})
        assert run(registry, profile, headers=headers).by_rule("HEADER.CONTENT_TYPE") == ()

    def test_staging_still_rejects_a_type_neither_environment_takes(
        self, registry, profile
    ):
        """The accepted set grew by one member; it did not stop judging.

        Guards the obvious over-correction -- widening `accepted_content_types`
        until it accepts anything at all.
        """
        headers = good_headers(**{"content-type": "text/plain"})
        issue = run(registry, profile, headers=headers).by_rule("HEADER.CONTENT_TYPE")[0]
        assert issue.status is ValidationStatus.INVALID
        assert issue.confidence is Confidence.CONFIRMED

    def test_the_alternatives_are_named_in_prose_not_in_the_expected_value(
        self, registry, prod_profile, prod_partner
    ):
        """`expected_value` is written into the corrected cURL and compared
        verbatim by the fact guard, so it has to stay one runnable media type."""
        from app.diagnosis.registry import production_registry
        from tests.conftest import make_prod_context, make_prod_request, prod_headers

        context = make_prod_context(
            registry,
            prod_profile,
            prod_partner,
            request=make_prod_request(headers=prod_headers(**{"content-type": "text/plain"})),
        )
        issue = diagnose(context, production_registry()).by_rule("HEADER.CONTENT_TYPE")[0]
        assert issue.expected_value == "application/json"
        assert "application/x-www-form-urlencoded" in issue.solution

    def test_a_multipart_endpoint_gets_no_alternatives(self, prod_profile):
        """The one endpoint of the 101 that is not JSON. Three of its required
        fields are file uploads, so form-encoded and JSON are not alternatives
        there -- a JSON body cannot carry a file part."""
        from app.config.environments import MULTIPART

        assert prod_profile.accepted_content_types(MULTIPART) == (MULTIPART,)
        assert prod_profile.tolerated_content_types(MULTIPART) == ()

class TestTheContentTypeComesFromTheDocumentation:
    """It was hardcoded to `application/json`, and 100 of the 101 documented
    endpoints are JSON -- which is why nobody noticed. The one that is not is
    `activate`, whose three required document fields are file uploads, so it
    takes `multipart/form-data`. Telling that partner to send JSON is telling
    them to keep doing the thing that is failing.
    """

    @staticmethod
    def _multipart_registry():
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
                                "description": "multipart/form-data - let your client set it.",
                                "example": "multipart/form-data",
                            }
                        ],
                    }
                ]
            }
        )

    def _run(self, profile, headers):
        return diagnose(
            make_context(
                self._multipart_registry(),
                profile,
                make_request(
                    url="https://staging.eko.in:25004/ekoapi/v3/admin/network/agent/"
                    "36855003/aeps-fingpay/activate",
                    method="PUT",
                    headers=headers,
                ),
            )
        )

    def test_the_documented_media_type_is_what_we_ask_for(self, profile):
        issue = self._run(profile, good_headers()).by_rule("HEADER.CONTENT_TYPE")[0]
        assert issue.expected_value == "multipart/form-data"
        assert "multipart/form-data" in issue.solution

    def test_the_documented_media_type_is_what_we_accept(self, profile):
        headers = good_headers(**{"content-type": "multipart/form-data; boundary=x"})
        assert not self._run(profile, headers).has_rule("HEADER.CONTENT_TYPE")

    def test_an_absent_content_type_here_says_nothing(self, profile):
        """E1's second consequence. **curl sets this header itself** on a
        `--form` request -- it carries the boundary, and this endpoint's own
        documented description says *"let your client set it"*.

        So "the Content-Type header was not present" asks the partner to do the
        one thing they must not, in the same reply whose corrected command
        deliberately omits the header for exactly that reason.
        """
        headers = good_headers()
        del headers["content-type"]
        assert self._run(profile, headers).by_rule("HEADER.CONTENT_TYPE") == ()

    def test_a_wrong_content_type_here_is_still_reported(self, profile):
        """The guard on the test above. A JSON body on this endpoint is answered
        with 461 and an empty reason, which is the finding the rule exists for --
        standing down on *absence* must not become standing down on *wrong*."""
        headers = good_headers(**{"content-type": "application/json"})
        issue = self._run(profile, headers).by_rule("HEADER.CONTENT_TYPE")[0]
        assert issue.status is ValidationStatus.INVALID
        assert issue.confidence is Confidence.CONFIRMED

    def test_json_is_still_the_answer_where_the_docs_say_json(self, registry, profile):
        headers = good_headers()
        del headers["content-type"]
        issue = run(registry, profile, headers=headers).by_rule("HEADER.CONTENT_TYPE")[0]
        assert issue.expected_value == "application/json"


def test_credential_headers_are_not_double_reported(registry, profile):
    """A missing secret-key is an AUTH finding, not also a HEADER finding."""
    headers = good_headers()
    del headers["secret-key"]
    result = run(registry, profile, headers=headers)
    assert result.by_rule("AUTH.SECRET_KEY")
    assert not any(i.field_name == "secret-key" for i in result.by_rule("HEADER.REQUIRED"))


def test_headers_are_not_judged_without_a_resolved_endpoint(registry, profile):
    result = run(
        registry,
        profile,
        url="https://staging.eko.in:25004/ekoapi/v3/tools/kyc/mystery",
        headers={},
    )
    assert not result.has_rule("HEADER.REQUIRED")
    assert not result.has_rule("HEADER.CONTENT_TYPE")


# -- payload ---------------------------------------------------------------
def test_correct_body_produces_no_payload_issues(registry, profile):
    assert [i.rule_id for i in run(registry, profile).issues if i.category == "PAYLOAD"] == []


def test_missing_required_field(registry, profile):
    body = good_body()
    del body["pan"]
    issue = run(registry, profile, body=body).by_rule("PAYLOAD.REQUIRED_FIELD")[0]
    assert issue.field_name == "pan"
    assert issue.issue_code is IssueCode.MISSING_REQUIRED_FIELD


def test_credential_body_fields_are_not_double_reported(registry, profile):
    body = good_body()
    del body["initiator_id"]
    result = run(registry, profile, body=body)
    assert result.by_rule("AUTH.INITIATOR_ID")
    assert not any(i.field_name == "initiator_id" for i in result.by_rule("PAYLOAD.REQUIRED_FIELD"))


def test_wrong_field_type(registry, profile):
    issue = run(registry, profile, body=good_body(pan=12345)).by_rule("PAYLOAD.TYPE")[0]
    assert issue.field_name == "pan"
    assert issue.expected_value == "string"


def test_boolean_does_not_satisfy_a_documented_string(registry, profile):
    assert run(registry, profile, body=good_body(name=True)).has_rule("PAYLOAD.TYPE")


def test_documented_length_constraint_is_enforced(registry, profile):
    issue = run(registry, profile, body=good_body(client_ref_id="x" * 21)).by_rule(
        "PAYLOAD.CONSTRAINT"
    )[0]
    assert issue.expected_value == "at most 20 characters"


def test_value_within_the_documented_limit_passes(registry, profile):
    assert not run(registry, profile, body=good_body(client_ref_id="x" * 20)).has_rule(
        "PAYLOAD.CONSTRAINT"
    )


def test_undocumented_constraints_are_not_invented(registry, profile):
    """`pan` has a described format but no documented length constraint, so no
    length rule may fire on it."""
    result = run(registry, profile, body=good_body(pan="TOO-LONG-TO-BE-A-PAN-NUMBER"))
    assert not result.has_rule("PAYLOAD.CONSTRAINT")


def test_an_unknown_field_is_a_question_not_an_error(registry, profile):
    """This asserted total silence, and that is superseded by owner decision:
    `PAYLOAD.UNDOCUMENTED_FIELD` is in, **at `LIKELY` only**.

    Never `CONFIRMED`, and not out of caution for its own sake -- the published
    bundle is demonstrably incomplete (the Integration Guide's own ISSUES
    section lists corrections to it), so "this is not a documented parameter"
    is a statement about our snapshot rather than about the request. The reply
    asks rather than instructs.
    """
    result = run(registry, profile, body=good_body(extra_field="x"))
    issue = result.by_rule("PAYLOAD.UNDOCUMENTED_FIELD")[0]
    assert issue.field_name == "extra_field"
    assert issue.confidence is Confidence.LIKELY
    assert "confirm whether" in issue.solution
    # And it is the only thing said about it: no type, length or shape claim on
    # a field the documentation never described.
    assert [i.rule_id for i in result.issues if i.field_name == "extra_field"] == [
        "PAYLOAD.UNDOCUMENTED_FIELD"
    ]


def test_it_is_silent_where_the_docs_say_the_set_is_open(profile):
    """BBPS bill-fetch and pay both say the fields "vary by operator" and name
    `Get Operator Parameters` as the source of truth, so a field we cannot see
    is exactly what those endpoints are documented to expect. Read from the
    documentation, not from a hand-maintained list."""
    from app.apidocs.registry import EndpointRegistry
    from app.diagnosis.context import build_context

    real = EndpointRegistry.load("knowledge/eps_bundle.json")
    endpoint = real.lookup("/customer/payment/bbps/bill", "GET")
    assert endpoint.parameters_vary, "premise: the docs say so"

    context = build_context(
        request=make_request(
            url="https://staging.eko.in:25004/ekoapi/v3/customer/payment/bbps/bill",
            method="GET",
            body={"district_discome": "Lucknow-MVVNL", "some_operator_field": "x"},
        ),
        profile=profile,
        registry=real,
    )
    assert not diagnose(context).has_rule("PAYLOAD.UNDOCUMENTED_FIELD")


def test_absent_body_is_reported_as_missing_not_invalid(registry, profile):
    issue = run(registry, profile, body={}, raw_body=None).by_rule("PAYLOAD.REQUIRED_FIELD")[0]
    assert issue.status is ValidationStatus.MISSING
    assert issue.issue_code is IssueCode.PAYLOAD_UNCONFIRMED


def test_body_is_unconfirmed_when_the_endpoint_is_unknown(registry, profile):
    result = run(
        registry, profile, url="https://staging.eko.in:25004/ekoapi/v3/tools/kyc/mystery"
    )
    issue = result.by_rule("PAYLOAD.REQUIRED_FIELD")[0]
    assert issue.status is ValidationStatus.UNCONFIRMED


class TestLookupIds:
    """`state_id` is the id from Get States, not the state's name.

    The confirmed root cause of a real activation failure: the partner sent
    `state_id: "Madhya Pradesh"` where `14` was wanted, and the API answered
    461 "Failed! Please try after some time", which names nothing. Six days.
    """

    @staticmethod
    def _registry(with_addresses=True):
        from app.apidocs.registry import EndpointRegistry

        params = [
            {"name": "shop_type", "type": "string", "required": True},
            {"name": "initiator_id", "type": "string", "required": True},
        ]
        if with_addresses:
            params += [
                {"name": "address_as_per_proof", "type": "object", "required": True},
                {"name": "office_address", "type": "object", "required": True},
            ]
        return EndpointRegistry.from_bundle(
            {
                "apis": [
                    {
                        "slug": "activate",
                        "method": "PUT",
                        "path": "/admin/network/agent/{user_code}/aeps-fingpay/activate",
                        "requestParams": params,
                    },
                    # The lookup the finding points at. `by_name` is the only
                    # join between the two, so without it there is no command.
                    {
                        "slug": "get-states",
                        "name": "Get States",
                        "method": "GET",
                        "path": "/user/collection/aeps-fingpay/get-states",
                    },
                ]
            }
        )

    URL = (
        "https://staging.eko.in:25004/ekoapi/v3/admin/network/agent/"
        "36855003/aeps-fingpay/activate"
    )

    def _run(self, profile, body, *, with_addresses=True):
        return diagnose(
            make_context(
                self._registry(with_addresses),
                profile,
                make_request(url=self.URL, method="PUT", headers=good_headers(), body=body),
            )
        )

    def _address(self, state_id):
        return {"line": "x", "city": "Gwalior", "state": "Madhya Pradesh", "state_id": state_id}

    def test_a_state_name_where_an_id_belongs_is_confirmed_wrong(self, profile):
        result = self._run(
            profile,
            {
                "shop_type": "5199",
                "address_as_per_proof": self._address("Madhya Pradesh"),
                "office_address": self._address("Madhya Pradesh"),
            },
        )
        found = result.by_rule("PAYLOAD.LOOKUP_ID")
        assert [i.field_name for i in found] == [
            "address_as_per_proof.state_id",
            "office_address.state_id",
        ]
        assert all(i.confidence == "CONFIRMED" for i in found)

    def test_it_never_states_the_right_id(self, profile):
        """We do not hold the lookup tables. A guessed state code in a support
        reply is worse than saying where to fetch it."""
        issue = self._run(
            profile,
            {"address_as_per_proof": self._address("Madhya Pradesh")},
        ).by_rule("PAYLOAD.LOOKUP_ID")[0]
        assert issue.expected_value is None
        assert "Get States" in issue.solution

    def test_it_hands_over_a_runnable_lookup_call(self, profile):
        """"Call the Get States API" leaves the partner to work out the host,
        the path and three headers. That is most of the ticket."""
        issue = self._run(
            profile,
            {
                "initiator_id": "9000000000",
                "address_as_per_proof": self._address("Madhya Pradesh"),
            },
        ).by_rule("PAYLOAD.LOOKUP_ID")[0]
        assert "curl --location" in issue.prerequisite_command
        assert "initiator_id=9000000000" in issue.prerequisite_command
        # Never a real credential, and never a signature we may not disclose.
        assert "<your developer_key>" in issue.prerequisite_command
        assert "<your secret-key>" in issue.prerequisite_command

    def test_no_initiator_id_means_no_command_rather_than_a_guess(self, profile):
        issue = self._run(
            profile, {"address_as_per_proof": self._address("Madhya Pradesh")}
        ).by_rule("PAYLOAD.LOOKUP_ID")[0]
        assert issue.prerequisite_command == ""

    def test_one_command_even_though_two_fields_need_it(self, profile):
        """Both `state_id` fields come from the same call."""
        from app.drafting.drafter import build_draft

        context = make_context(
            self._registry(),
            profile,
            make_request(
                url=self.URL,
                method="PUT",
                headers=good_headers(),
                body={
                    "initiator_id": "9000000000",
                    "address_as_per_proof": self._address("Madhya Pradesh"),
                    "office_address": self._address("Madhya Pradesh"),
                },
            ),
        )
        body = build_draft(context, diagnose(context)).body
        assert body.count("get-states?initiator_id=9000000000") == 1

    def test_a_numeric_id_passes_as_a_string_or_a_number(self, profile):
        for value in ("14", 14):
            result = self._run(profile, {"address_as_per_proof": self._address(value)})
            assert not result.has_rule("PAYLOAD.LOOKUP_ID"), value

    def test_a_numeric_shop_type_passes(self, profile):
        assert not self._run(profile, {"shop_type": "5199"}).has_rule("PAYLOAD.LOOKUP_ID")

    def test_a_named_shop_type_is_caught(self, profile):
        issue = self._run(profile, {"shop_type": "General Store"}).by_rule("PAYLOAD.LOOKUP_ID")[0]
        assert issue.field_name == "shop_type"
        assert "Get Shop Types" in issue.solution

    def test_an_absent_field_is_not_a_finding_here(self, profile):
        """A missing required field is RequiredFieldRule's business, once."""
        assert not self._run(profile, {"initiator_id": "9000000000"}).has_rule(
            "PAYLOAD.LOOKUP_ID"
        )

    def test_an_endpoint_that_does_not_document_the_field_is_left_alone(self, profile):
        """The table must not leak onto an API using the same name for
        something else."""
        result = self._run(
            profile,
            {"address_as_per_proof": self._address("Madhya Pradesh")},
            with_addresses=False,
        )
        assert not result.has_rule("PAYLOAD.LOOKUP_ID")


class TestTheApiNamesItsOwnBrokenField:
    """`invalid_params` is the platform speaking, not us inferring.

    461 is "Failed! Please try after some time" and names nothing;
    `config/production_status_codes.json` has always said the real cause is in
    `invalid_params`, and nothing read it. A partner sat six days on a 461
    whose response had been naming the broken field the whole time.

    Filed under PAYLOAD, not RESPONSE: the drafter renders every RESPONSE
    finding as a one-clause symptom, so filed there the only finding naming the
    broken field never appeared as something to fix.
    """

    @staticmethod
    def _response(invalid_params):
        return NormalizedResponse.build(
            http_status=200,
            body={
                "response_status_id": 1,
                "invalid_params": invalid_params,
                "message": "Failed!Please try after some time",
                "status": 461,
            },
        )

    @staticmethod
    def _run(registry, profile, response):
        return diagnose(
            make_context(
                registry,
                profile,
                make_request(headers=good_headers(), body=good_body()),
                response,
            )
        )

    def test_the_named_field_is_confirmed_and_quoted(self, registry, profile):
        result = self._run(
            registry, profile, self._response({"modelname": "Incorrect model name"})
        )
        issue = result.by_rule("PAYLOAD.API_REJECTED_FIELD")[0]
        assert issue.field_name == "modelname"
        assert issue.confidence is Confidence.CONFIRMED
        assert issue.status is ValidationStatus.INVALID
        assert "Incorrect model name" in issue.explanation

    def test_several_fields_report_in_a_stable_order(self, registry, profile):
        """A dict's order is the partner's paste order; a diagnosis is not."""
        result = self._run(
            registry,
            profile,
            self._response({"modelname": "Incorrect model name", "account": "Invalid"}),
        )
        assert [i.field_name for i in result.by_rule("PAYLOAD.API_REJECTED_FIELD")] == [
            "account",
            "modelname",
        ]

    def test_no_invalid_params_is_no_finding(self, registry, profile):
        """The shape the partner's own client produces, having dropped the key."""
        result = self._run(
            registry, profile, NormalizedResponse.build(http_status=200, body={"status": 461})
        )
        assert not result.has_rule("PAYLOAD.API_REJECTED_FIELD")

    def test_a_non_object_invalid_params_is_ignored(self, registry, profile):
        result = self._run(registry, profile, self._response(""))
        assert not result.has_rule("PAYLOAD.API_REJECTED_FIELD")

    def test_a_value_we_never_saw_is_not_reported_as_a_blank(self, registry, profile):
        """The `Provided:` line with nothing after it.

        The rule read `str(body_field(field) or "")`, so a ticket pasting a
        response and no request produced `provided_value=""` -- and the renderer
        prints the label whenever the value is not None. A real reply carried

            1. modelname
               The API rejected modelname and said so ... "Incorrect model name".
               Provided:
               Please correct modelname and retry.

        which tells a partner what they sent and then does not say.
        """
        result = diagnose(
            make_context(
                registry,
                profile,
                make_request(headers=good_headers(), body={}),
                self._response({"modelname": "Incorrect model name"}),
            )
        )
        issue = result.by_rule("PAYLOAD.API_REJECTED_FIELD")[0]
        assert issue.provided_value is None

    def test_the_advice_says_so_rather_than_asking_them_to_fix_it(
        self, registry, profile
    ):
        """"Please correct modelname and retry" is their own error message
        returned to them when we cannot see the value. The useful thing to say
        is that we cannot see it."""
        result = diagnose(
            make_context(
                registry,
                profile,
                make_request(headers=good_headers(), body={}),
                self._response({"modelname": "Incorrect model name"}),
            )
        )
        solution = result.by_rule("PAYLOAD.API_REJECTED_FIELD")[0].solution
        assert "does not show us" in solution
        assert "Please correct" not in solution

    def test_the_advice_is_actionable_where_we_can_see_the_value(
        self, registry, profile
    ):
        result = diagnose(
            make_context(
                registry,
                profile,
                make_request(
                    headers=good_headers(), body=good_body(modelname="Mantra MFS110")
                ),
                self._response({"modelname": "Incorrect model name"}),
            )
        )
        issue = result.by_rule("PAYLOAD.API_REJECTED_FIELD")[0]
        assert issue.provided_value == "Mantra MFS110"
        assert "Please correct modelname" in issue.solution


class TestQueryAndPathParameters:
    """The rules the loader change made possible. `bbps-fetch-bill` is the
    motivating endpoint: eight required parameters, all of them query
    parameters, on the live APEX TRADING ticket.
    """

    @staticmethod
    def _real():
        from app.apidocs.registry import EndpointRegistry

        return EndpointRegistry.load("knowledge/eps_bundle.json")

    def _run(self, profile, url, method="GET", body=None):
        from app.diagnosis.context import build_context

        return diagnose(
            build_context(
                request=make_request(url=url, method=method, body=body or {}),
                profile=profile,
                registry=self._real(),
            )
        )

    def test_the_missing_query_parameters_are_all_reported(self, profile):
        """One sent of eight; `initiator_id` belongs to the AUTH rules, so
        six remain."""
        result = self._run(
            profile,
            "https://staging.eko.in:25004/ekoapi/v3/customer/payment/bbps/bill"
            "?utility_acc_no=3287820071",
        )
        reported = sorted(
            i.field_name for i in result.by_rule("PAYLOAD.REQUIRED_QUERY_PARAM")
        )
        assert reported == [
            "category",
            "client_ref_id",
            "confirmation_mobile_no",
            "phone_operator_code",
            "sender_name",
            "source_ip",
        ]
        assert all(
            i.confidence is Confidence.CONFIRMED
            for i in result.by_rule("PAYLOAD.REQUIRED_QUERY_PARAM")
        )

    def test_the_body_rule_stays_silent_about_them(self, profile):
        """Its every sentence says "request body", and with query parameters
        loaded it would have told a partner a query parameter was missing from
        a body they never sent one in."""
        result = self._run(
            profile,
            "https://staging.eko.in:25004/ekoapi/v3/customer/payment/bbps/bill"
            "?utility_acc_no=3287820071",
        )
        assert not result.has_rule("PAYLOAD.REQUIRED_FIELD")

    def test_a_query_parameter_that_was_sent_is_not_reported(self, profile):
        result = self._run(
            profile,
            "https://staging.eko.in:25004/ekoapi/v3/customer/payment/bbps/bill"
            "?utility_acc_no=1&phone_operator_code=53&confirmation_mobile_no=9903457748"
            "&sender_name=Asaad&category=8&client_ref_id=abc&source_ip=1.2.3.4"
            "&initiator_id=9999999999",
        )
        assert not result.has_rule("PAYLOAD.REQUIRED_QUERY_PARAM")

    def test_a_path_placeholder_left_in_the_url_is_reported(self, profile):
        """43 of the 101 documented paths carry a `{param}`, and the registry
        matches by template -- so a path pasted straight from the docs
        *resolves*, and nothing noticed the value was a placeholder."""
        result = self._run(
            profile,
            "https://staging.eko.in:25004/ekoapi/v3/admin/network/agent/"
            "{user_code}/aeps-fingpay/activate",
            method="PUT",
        )
        issue = result.by_rule("PAYLOAD.REQUIRED_PATH_PARAM")[0]
        assert issue.field_name == "user_code"
        assert issue.provided_value == "{user_code}"

    def test_a_real_path_value_is_not_reported(self, profile):
        result = self._run(
            profile,
            "https://staging.eko.in:25004/ekoapi/v3/admin/network/agent/"
            "36855003/aeps-fingpay/activate",
            method="PUT",
        )
        assert not result.has_rule("PAYLOAD.REQUIRED_PATH_PARAM")

    def test_an_angle_bracket_placeholder_counts_too(self, profile):
        result = self._run(
            profile,
            "https://staging.eko.in:25004/ekoapi/v3/admin/network/agent/"
            "<user_code>/aeps-fingpay/activate",
            method="PUT",
        )
        assert result.has_rule("PAYLOAD.REQUIRED_PATH_PARAM")


class TestAnAllCapsValueIsNotAPlaceholder:
    """Found in review. `_PLACEHOLDER_VALUE` carried `[A-Z][A-Z_]{3,}`, which
    matched `IDFB` -- the documented example value for `bank_code` on
    `GET /tools/reference/bank/{bank_code}`. A correct request was told "the
    URL still contains the placeholder for bank_code", at **CONFIRMED**, as
    numbered fix #1.

    It also matched `MANTRA`, the device model this repository already records
    as accepted and not to be "fixed". Same lesson twice over: a value with no
    documented counterpart is not thereby wrong. A placeholder announces itself
    with punctuation; capital letters are just capital letters.
    """

    def test_a_real_all_caps_value_is_accepted(self, profile):
        from app.apidocs.registry import EndpointRegistry
        from app.diagnosis.context import build_context

        context = build_context(
            request=make_request(
                url="https://staging.eko.in:25004/ekoapi/v3/tools/reference/bank/IDFB"
                "?initiator_id=9999999999",
                method="GET",
            ),
            profile=profile,
            registry=EndpointRegistry.load("knowledge/eps_bundle.json"),
        )
        assert not diagnose(context).has_rule("PAYLOAD.REQUIRED_PATH_PARAM")

    def test_the_real_placeholders_still_match(self):
        from app.diagnosis.rules.payload import _is_a_placeholder

        for value in ("{user_code}", "<user_code>", ":user_code", "...", "xxxx", "****"):
            assert _is_a_placeholder(value), value
        for value in ("IDFB", "MANTRA", "36855003", "HDFC"):
            assert not _is_a_placeholder(value), value


def test_a_credential_in_the_query_string_is_found(profile):
    """Found in review. `find_credential` searched headers then body, so every
    BBPS and DMT GET -- which carry `initiator_id` in the query -- reported it
    `MISSING`: "the initiator ID was not present in the request you shared", on
    a URL reading `?initiator_id=9999999999`.

    Asking a partner for a value printed in the request we are answering is the
    specific annoyance this extractor exists to prevent.
    """
    from app.apidocs.registry import EndpointRegistry
    from app.diagnosis.context import build_context

    context = build_context(
        request=make_request(
            url="https://staging.eko.in:25004/ekoapi/v3/customer/payment/bbps/bill"
            "?initiator_id=9999999999",
            method="GET",
            headers={},
        ),
        profile=profile,
        registry=EndpointRegistry.load("knowledge/eps_bundle.json"),
    )
    assert not diagnose(context).has_rule("AUTH.INITIATOR_ID")


# -- a URL carries no types ------------------------------------------------
BILL_URL = (
    "https://staging.eko.in:25004/ekoapi/v3/customer/payment/bbps/bill"
    "?initiator_id=9962981729&phone_operator_code=56&utility_acc_no=9876543210"
    "&confirmation_mobile_no=9903457748&sender_name=Ramesh&category=8"
    "&client_ref_id=20260904002&source_ip=182.50.60.4"
)


def bill_fetch(registry, profile, url: str = BILL_URL, response=None):
    """A BBPS bill fetch as real extraction produces it.

    The query parameters appear in `body` because the extractor puts them there
    -- that is what lets the credential rules find an `initiator_id` living in a
    URL -- and `raw_body` is `None` because a GET carries no body.
    """
    from urllib.parse import parse_qsl

    body = dict(parse_qsl(url.partition("?")[2]))
    request = make_request(
        url=url,
        method="GET",
        headers=good_headers(),
        body=body,
        raw_body="",
    )
    return diagnose(make_context(registry, profile, request, response=response))


def test_a_documented_number_sent_in_the_query_string_is_not_a_type_fault(registry, profile):
    """`category` is documented `number` and every query value is text on the
    wire. A live BBPS reply told a partner that `category=8` in their URL "is
    documented as number, but a str was sent" -- the only correction available
    was the one they had already made."""
    result = bill_fetch(registry, profile)
    assert not any(i.field_name == "category" for i in result.by_rule("PAYLOAD.TYPE"))


def test_a_query_value_that_cannot_be_a_number_is_still_reported(registry, profile):
    """Narrowed, not dropped."""
    result = bill_fetch(registry, profile, BILL_URL.replace("category=8", "category=eight"))
    assert [i.field_name for i in result.by_rule("PAYLOAD.TYPE")] == ["category"]


def test_a_json_body_field_is_judged_as_before(registry, profile):
    assert run(registry, profile, body=good_body(pan=12345)).has_rule("PAYLOAD.TYPE")


# -- the parameter set another call decides --------------------------------
class TestOperatorSpecificParameters:
    """From a live production ticket: BBPS Fetch Bill failed on every account
    for one Bangalore biller (operator 56) while another worked, same code and
    same credentials.

    The bundle records `Parameters vary by operator` as
    `EndpointSpec.parameters_vary`, and it was read by exactly one thing -- a
    guard stopping `PAYLOAD.UNDOCUMENTED_FIELD` firing on a field the operator
    legitimately requires. Nothing said the positive half, so the reply listed
    findings about the eight parameters the bundle *can* enumerate, none of
    which differ between two billers, and never mentioned the documented call
    that answers the question.
    """

    def _failed(self):
        return NormalizedResponse.build(
            body={"status": 1468, "message": "Bill fetch failed", "response_status_id": 1}
        )

    def _issue(self, registry, profile, response=None):
        result = bill_fetch(registry, profile, response=response or self._failed())
        found = result.by_rule("PAYLOAD.PREREQUISITE_LOOKUP")
        return found[0] if found else None

    def test_it_names_the_call_that_supplies_them(self, registry, profile):
        issue = self._issue(registry, profile)
        assert issue is not None
        assert issue.issue_code is IssueCode.PREREQUISITE_CALL
        assert "Get Operator Parameters" in issue.solution
        assert "56" in issue.solution

    def test_the_command_is_runnable(self, registry, profile):
        """A command a partner cannot paste is worse than none. The auth
        headers used to be emitted as bare `name: value` lines, which the shell
        reads as further positional arguments."""
        command = self._issue(registry, profile).prerequisite_command
        assert command.startswith("curl --location '")
        assert "/customer/payment/bbps/operator/56/parameters" in command
        assert command.count("--header '") == 3
        assert "\ndeveloper_key:" not in command

    def test_it_never_names_a_parameter(self, registry, profile):
        """We do not hold the per-operator table. The finding is that the set is
        unestablished, and the fix is the call that establishes it."""
        issue = self._issue(registry, profile)
        assert issue.expected_value is None
        assert issue.provided_value is None

    def test_it_does_not_report_the_operator_code_as_absent(self, registry, profile):
        """`phone_operator_code` is present and correct, and it is quoted in the
        same reply. Filing the finding under that field name put
        "phone_operator_code: not provided in the thread" beside its value."""
        result = bill_fetch(registry, profile, response=self._failed())
        assert not any(
            note.startswith("phone_operator_code:") for note in result.missing_information
        )

    def test_it_is_silent_without_a_response(self, registry, profile):
        """Otherwise it fires on every successful bill fetch, telling partners
        to look up parameters for a call that worked."""
        assert self._issue(registry, profile, response=NormalizedResponse.build(body={})) is None

    def test_it_is_silent_on_the_documented_success(self, registry, profile):
        success = NormalizedResponse.build(body={"status": 1052})
        assert self._issue(registry, profile, response=success) is None

    def test_it_is_silent_where_the_parameter_set_is_closed(self, registry, profile):
        """`parameters_vary` is false on all but the two BBPS endpoints, and a
        closed set has no lookup behind it."""
        response = NormalizedResponse.build(body={"status": 461})
        result = diagnose(make_context(registry, profile, make_request(), response=response))
        assert not result.has_rule("PAYLOAD.PREREQUISITE_LOOKUP")
