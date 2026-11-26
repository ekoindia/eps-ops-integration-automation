"""Response codes corroborate; they never accuse on their own."""

from __future__ import annotations

from app.diagnosis.engine import diagnose
from app.domain.enums import Confidence, IssueCode, ValidationStatus
from app.domain.models import NormalizedResponse
from tests.conftest import good_body, good_headers, make_context, make_request


def run(registry, profile, response=None, **kwargs):
    return diagnose(make_context(registry, profile, make_request(**kwargs), response))


def test_no_response_means_no_response_findings(registry, profile):
    assert [i.rule_id for i in run(registry, profile).issues if i.category == "RESPONSE"] == []


def test_403_alone_is_likely_and_blames_only_the_documented_fields(registry, profile):
    result = run(registry, profile, response=NormalizedResponse.build(http_status=403))
    issue = result.by_rule("RESPONSE.HTTP_STATUS")[0]
    assert issue.confidence is Confidence.LIKELY
    assert "secret-key or timestamp" in issue.explanation
    # It must not implicate a credential we have no evidence about.
    assert "user code" not in issue.explanation.lower()
    assert not result.has_rule("AUTH.USER_CODE")


def test_403_plus_a_proven_credential_error_promotes_to_confirmed(registry, profile):
    result = run(
        registry,
        profile,
        headers=good_headers(**{"secret-key": "wrong"}),
        response=NormalizedResponse.build(http_status=403),
    )
    assert result.by_rule("AUTH.SECRET_KEY")[0].confidence is Confidence.CONFIRMED
    assert result.by_rule("RESPONSE.HTTP_STATUS")[0].confidence is Confidence.CONFIRMED


def test_404_corroborates_a_url_finding(registry, profile):
    result = run(
        registry,
        profile,
        url="https://staging.eko.in:443/ekoapi/v3/tools/kyc/pan-advanced",
        response=NormalizedResponse.build(http_status=404),
    )
    assert result.by_rule("URL.PORT")
    assert result.by_rule("RESPONSE.HTTP_STATUS")[0].confidence is Confidence.CONFIRMED


def test_405_corroborates_a_method_finding(registry, profile):
    result = run(
        registry, profile, method="GET", response=NormalizedResponse.build(http_status=405)
    )
    assert result.by_rule("RESPONSE.HTTP_STATUS")[0].confidence is Confidence.CONFIRMED


def test_403_does_not_promote_on_an_unrelated_proven_finding(registry, profile):
    """A wrong port is proven, but a 403 is not evidence about the port."""
    result = run(
        registry,
        profile,
        url="https://staging.eko.in/ekoapi/v3/tools/kyc/pan-advanced",
        response=NormalizedResponse.build(http_status=403),
    )
    assert result.by_rule("RESPONSE.HTTP_STATUS")[0].confidence is Confidence.LIKELY


def test_success_status_produces_nothing(registry, profile):
    response = NormalizedResponse.build(http_status=200, body={"status": 0, "message": "ok"})
    assert [i.rule_id for i in run(registry, profile, response=response).issues
            if i.category == "RESPONSE"] == []


def test_http_200_with_a_transaction_failure_is_not_a_success(registry, profile):
    response = NormalizedResponse.build(
        http_status=200, body={"status": 463, "message": "User not found"}
    )
    result = run(registry, profile, response=response)
    issue = result.by_rule("RESPONSE.TRANSACTION_STATUS")[0]
    assert issue.status is ValidationStatus.INVALID
    assert issue.provided_value == "463"
    assert "User not found" in issue.explanation
    assert not result.has_rule("RESPONSE.HTTP_STATUS")


def test_undocumented_transaction_code_is_unconfirmed(registry, profile):
    response = NormalizedResponse.build(http_status=200, body={"status": 99999})
    issue = run(registry, profile, response=response).by_rule("RESPONSE.TRANSACTION_STATUS")[0]
    assert issue.confidence is Confidence.UNCONFIRMED
    assert "not documented" in issue.explanation


def test_undocumented_http_code_still_reports_the_code(registry, profile):
    issue = run(
        registry, profile, response=NormalizedResponse.build(http_status=418)
    ).by_rule("RESPONSE.HTTP_STATUS")[0]
    assert issue.provided_value == "418"


def test_403_is_not_corroborated_by_an_unrelated_credential_error(registry, profile):
    """The docs tie 403 to the secret-key and its timestamp. A proven wrong user
    code is also a credential problem, but it is not evidence about this code."""
    result = run(
        registry,
        profile,
        body=good_body(user_code="12345678"),
        response=NormalizedResponse.build(http_status=403),
    )
    assert result.by_rule("AUTH.USER_CODE")[0].confidence is Confidence.CONFIRMED
    assert result.by_rule("RESPONSE.HTTP_STATUS")[0].confidence is Confidence.LIKELY


def test_415_is_corroborated_by_a_proven_content_type_error(registry, profile):
    result = run(
        registry,
        profile,
        headers=good_headers(**{"content-type": "text/plain"}),
        response=NormalizedResponse.build(http_status=415),
    )
    assert result.by_rule("RESPONSE.HTTP_STATUS")[0].confidence is Confidence.CONFIRMED


class TestAnInformationalCode:
    """`1295` means already-activated. It is the answer, not the fault.

    The engine compared it against `0` and the draft opened "including the
    response status 1295 you reported" -- framing a working service as the
    problem under investigation.
    """

    @staticmethod
    def _table(informational, partner_note=""):
        from app.apidocs.models import ErrorCodeTable, StatusCode

        return ErrorCodeTable(
            codes=(
                StatusCode(
                    code=1295,
                    scope="transaction",
                    meaning="Already active -- read data.service_status_desc.",
                    informational=informational,
                    partner_note=partner_note,
                ),
            )
        )

    def _result(self, registry, profile, *, informational, partner_note=""):
        from app.diagnosis.engine import diagnose as run_engine

        registry.error_codes = self._table(informational, partner_note)
        context = make_context(
            registry,
            profile,
            make_request(headers=good_headers(), body=good_body()),
            NormalizedResponse.build(http_status=200, body={"status": 1295}),
        )
        return run_engine(context)

    def test_it_is_state_not_a_fault(self, registry, profile):
        from app.domain.enums import IssueCode

        issue = self._result(registry, profile, informational=True).by_rule(
            "RESPONSE.TRANSACTION_STATUS"
        )[0]
        assert issue.issue_code is IssueCode.TRANSACTION_STATE
        assert issue.status is ValidationStatus.NOT_APPLICABLE
        # No `expected='0'`: there is nothing to change.
        assert issue.expected_value is None

    def test_the_same_code_without_the_flag_is_still_an_error(self, registry, profile):
        from app.domain.enums import IssueCode

        issue = self._result(registry, profile, informational=False).by_rule(
            "RESPONSE.TRANSACTION_STATUS"
        )[0]
        assert issue.issue_code is IssueCode.TRANSACTION_ERROR_STATUS
        assert issue.expected_value == "0"

    def test_the_partner_sentence_is_used_not_the_operator_meaning(self, registry, profile):
        """`meaning` carries operator detail that has no place in a reply."""
        issue = self._result(
            registry,
            profile,
            informational=True,
            partner_note="This service is already active.",
        ).by_rule("RESPONSE.TRANSACTION_STATUS")[0]
        assert issue.explanation == "This service is already active."
        assert "data.service_status_desc" not in issue.explanation

    def test_the_draft_states_it_after_the_greeting_and_before_the_fixes(
        self, registry, profile
    ):
        from app.drafting.drafter import build_draft
        from app.drafting.templates import GREETING

        registry.error_codes = self._table(True, "This service is already active.")
        headers = good_headers()
        del headers["content-type"]
        context = make_context(
            registry,
            profile,
            make_request(headers=headers, body=good_body()),
            NormalizedResponse.build(http_status=200, body={"status": 1295}),
        )
        body = build_draft(context, diagnose(context)).body
        assert "This service is already active." in body
        assert body.index(GREETING) < body.index("This service is already active.")
        assert body.index("This service is already active.") < body.index("Content-Type")
        # Never framed as the symptom being investigated.
        assert "including the response status 1295" not in body


class TestAskingForTheRawResponse:
    """`461` names nothing; its cause is inside the response.

    The partner's HTTP client mapped responses into a fixed schema and dropped
    `invalid_params` before logging. We asked for "the full response" and they
    believed they had sent it. Six days.
    """

    @staticmethod
    def _table(cause_in_response=True):
        from app.apidocs.models import ErrorCodeTable, StatusCode

        return ErrorCodeTable(
            codes=(
                StatusCode(
                    code=461,
                    scope="transaction",
                    meaning="Failed! Please try after some time.",
                    cause_in_response=cause_in_response,
                ),
            )
        )

    def _result(self, registry, profile, body, *, cause_in_response=True):
        registry.error_codes = self._table(cause_in_response)
        context = make_context(
            registry,
            profile,
            make_request(headers=good_headers(), body=good_body()),
            NormalizedResponse.build(http_status=200, body=body),
        )
        return diagnose(context)

    def test_it_asks_for_the_raw_body(self, registry, profile):
        from app.diagnosis.aggregation import RAW_RESPONSE_ASK

        result = self._result(registry, profile, {"status": 461})
        assert RAW_RESPONSE_ASK in result.asks
        # The wording has to say *raw*: "the full response" is what was asked
        # last time, and they believed they had already sent it.
        assert "raw response body" in RAW_RESPONSE_ASK
        assert "invalid_params" in RAW_RESPONSE_ASK

    def test_nothing_to_ask_once_invalid_params_is_present(self, registry, profile):
        result = self._result(
            registry,
            profile,
            {"status": 461, "invalid_params": {"modelname": "Incorrect model name"}},
        )
        assert result.asks == ()

    def test_it_still_asks_beside_a_confirmed_finding(self, registry, profile):
        """Gating on "no other finding" suppressed the ask on the very ticket
        it was written for. A finding we can prove does not mean we can explain
        a 461 whose `reason` is empty -- the cause may be something else.

        The confirmed premise used to be a form-encoded Content-Type. That is
        no longer `CONFIRMED` on staging -- nothing documents whether UAT
        accepts form-encoded and production demonstrably does, so it is now
        `LIKELY`. A wrong `user_code` is an exact match against a fixed staging
        constant, which is as provable as this system gets.
        """
        registry.error_codes = self._table()
        context = make_context(
            registry,
            profile,
            make_request(headers=good_headers(), body=good_body(user_code="12345678")),
            NormalizedResponse.build(http_status=200, body={"status": 461}),
        )
        result = diagnose(context)
        assert result.confirmed(), "the premise: something is provably wrong"
        assert result.asks, "and we still need the raw response"

    def test_a_code_whose_meaning_is_specific_asks_for_nothing(self, registry, profile):
        result = self._result(registry, profile, {"status": 461}, cause_in_response=False)
        assert result.asks == ()

    def test_no_response_means_no_ask(self, registry, profile):
        context = make_context(
            registry, profile, make_request(headers=good_headers(), body=good_body())
        )
        assert diagnose(context).asks == ()


class TestATransactionCodeIsNotAnHttpStatus:
    """A live BBPS ticket wrote `Response: 461` in prose and pasted no body, so
    the code arrived as `http_status` -- and the reply opened *"including the
    HTTP 461 you reported"* on a call that never returned an HTTP error.

    `461`, `463`, `342`, `347`, `319` and `346` are all documented Eko
    transaction outcomes sitting in the numeric range an HTTP status occupies,
    and none is a real HTTP code. The fourth appearance of this family, after a
    quoted JSON key, an unquoted one, and a query value.
    """

    @staticmethod
    def _run(registry, prod_profile, prod_partner, status):
        from app.diagnosis.registry import production_registry
        from app.domain.models import NormalizedResponse
        from tests.conftest import make_prod_context, make_prod_request

        context = make_prod_context(
            registry,
            prod_profile,
            prod_partner,
            request=make_prod_request(),
            response=NormalizedResponse.build(http_status=status),
        )
        return diagnose(context, production_registry())

    def test_it_is_not_reported_as_an_http_status(self, registry, prod_profile, prod_partner):
        result = self._run(registry, prod_profile, prod_partner, 461)
        assert not result.has_rule("RESPONSE.HTTP_STATUS")

    def test_it_is_still_explained_as_what_it_is(self, registry, prod_profile, prod_partner):
        """The honest alternative to a wrong sentence is a right one, not
        silence about the only code the partner gave us."""
        result = self._run(registry, prod_profile, prod_partner, 461)
        issue = result.by_rule("RESPONSE.TRANSACTION_STATUS")[0]
        assert issue.provided_value == "461"

    def test_a_real_http_status_is_untouched(self, registry, prod_profile, prod_partner):
        """`403` and `404` are documented HTTP codes and must stay that way."""
        for status in (403, 404, 405, 415, 500):
            result = self._run(registry, prod_profile, prod_partner, status)
            assert result.has_rule("RESPONSE.HTTP_STATUS"), status
            assert not result.has_rule("RESPONSE.TRANSACTION_STATUS"), status


class TestAReportedCodeIsNeverSilentlyDropped:
    """Found in review. `HttpStatusRule` stands down on any code the
    transaction table documents, but `TransactionStatusRule` only claimed
    `http_status` when the body carried neither `status` nor
    `response_status_id`. A body reporting *success* beside a reported failure
    code therefore made both rules silent -- the only path where a code the
    partner reported produced no finding at all.
    """

    @staticmethod
    def _run(body):
        from app.apidocs.registry import EndpointRegistry
        from app.diagnosis.context import build_context
        from app.diagnosis.registry import production_registry
        from app.partners.models import PartnerCredentials
        from tests.conftest import make_prod_profile, make_prod_request

        context = build_context(
            request=make_prod_request(),
            response=NormalizedResponse.build(http_status=461, body=body),
            profile=make_prod_profile(PartnerCredentials()),
            registry=EndpointRegistry.load("knowledge/eps_bundle.json"),
        )
        return diagnose(context, production_registry())

    def test_a_success_body_does_not_hide_the_reported_failure(self):
        """A success body cannot explain the failure they wrote in."""
        result = self._run({"status": 0, "message": "Success"})
        assert [i.provided_value for i in result.by_rule("RESPONSE.TRANSACTION_STATUS")] == [
            "461"
        ]

    def test_no_body_at_all_still_reports_it(self):
        result = self._run({})
        assert [i.provided_value for i in result.by_rule("RESPONSE.TRANSACTION_STATUS")] == [
            "461"
        ]

    def test_a_real_failure_in_the_body_wins(self):
        """The body's own failure is the more specific evidence."""
        result = self._run({"status": 463})
        assert [i.provided_value for i in result.by_rule("RESPONSE.TRANSACTION_STATUS")] == [
            "463"
        ]

    def test_the_raw_response_ask_fires_for_a_prose_reported_code(self):
        """`_asks` read only `body_field("status")`, so `cause_in_response`
        never fired for a code that arrived as `http_status` -- the one ask
        that would have named the real cause, absent on the very ticket it
        exists for."""
        assert self._run({}).asks


class TestTheEndpointIsAskedFirst:
    """41 documented response types across 25 endpoints and 136 error scenarios
    across 59, and none of it was read: every verdict came from a **global**
    sixteen-code table plus nine hand-transcribed Guide codes.

    A global table cannot express what the documentation says. `status: 97` is
    "invalid Aadhaar encryption" on the AePS eKYC calls and "a required field
    is missing" on BBPS -- one table has to pick one and be wrong about the
    other.

    Deliberately **not** a second rule beside the existing ones: two rules
    reporting the same code is one symptom with two owners, which this codebase
    already records as the way a partner gets sent in two directions at once.
    """

    BASE = "https://api.eko.in:25002/ekoicici/v3"

    @staticmethod
    def _run(url, body, method="GET"):
        from app.apidocs.registry import EndpointRegistry
        from app.diagnosis.context import build_context
        from app.diagnosis.registry import production_registry
        from app.partners.models import PartnerCredentials
        from tests.conftest import make_prod_profile, make_prod_request

        context = build_context(
            request=make_prod_request(url=url, method=method),
            response=NormalizedResponse.build(http_status=200, body=body),
            profile=make_prod_profile(PartnerCredentials()),
            registry=EndpointRegistry.load("knowledge/eps_bundle.json"),
        )
        return diagnose(context, production_registry())

    def test_the_endpoints_own_meaning_is_used(self):
        result = self._run(
            f"{self.BASE}/customer/payment/dmt-fino/sender/9155927131", {"status": 308}
        )
        issue = result.by_rule("RESPONSE.TRANSACTION_STATUS")[0]
        assert "Sender not found" in issue.explanation

    def test_a_code_the_global_table_never_carried_is_now_explained(self):
        """`208` is BBPS's amount-mismatch code. It is in no global table."""
        result = self._run(f"{self.BASE}/customer/payment/bbps", {"status": 208}, method="POST")
        issue = result.by_rule("RESPONSE.TRANSACTION_STATUS")[0]
        assert "Amount does not match" in issue.explanation

    def test_only_one_rule_reports_a_code(self):
        result = self._run(
            f"{self.BASE}/customer/payment/dmt-fino/sender/9155927131", {"status": 308}
        )
        reporting = {
            i.rule_id for i in result.issues if i.field_name in ("status", "http_status")
        }
        assert reporting == {"RESPONSE.TRANSACTION_STATUS"}

    def test_the_global_table_still_answers_an_unresolved_endpoint(self):
        result = self._run(f"{self.BASE}/not/a/documented/endpoint", {"status": 463})
        issue = result.by_rule("RESPONSE.TRANSACTION_STATUS")[0]
        assert "User not found" in issue.explanation

    def test_state_inside_a_success_envelope_is_reported_as_state(self):
        """`bbps-district-discome` documents 2434 as *"Districts could not be
        fetched. The envelope still carries `status: 0`, so branch on this id
        rather than on `status`"* -- and returning on the success code read the
        envelope while ignoring the documentation's own instruction about it.

        Derived from the example's `status: 0`, not from the prose, so it is a
        fact about the documentation rather than a reading of it.
        """
        result = self._run(
            f"{self.BASE}/customer/payment/bbps/operators/190/district-discome",
            {"status": 0, "response_type_id": 2434},
        )
        issue = result.by_rule("RESPONSE.TRANSACTION_STATUS")[0]
        assert issue.issue_code is IssueCode.TRANSACTION_STATE
        assert issue.expected_value is None, "there is nothing to change"

    def test_a_plain_success_still_says_nothing(self):
        assert not self._run(f"{self.BASE}/customer/payment/bbps/bill", {"status": 0}).has_rule(
            "RESPONSE.TRANSACTION_STATUS"
        )


class TestResponseStatusIdIsNoLongerTheOutcome:
    """The Guide is explicit: *"response_status_id may be 0, -1, or 1 across
    these APIs (lookups and bill fetch often return -1 on success); rely on
    status and the documented response_type_id to branch."*

    Reading it as the outcome therefore called a **successful lookup** a
    failure -- and a `!= 0` test for "is this a failure" reproduced that same
    fault while the fallback was being removed.
    """

    _run = staticmethod(TestTheEndpointIsAskedFirst._run)
    BASE = TestTheEndpointIsAskedFirst.BASE

    def test_minus_one_is_not_a_failure(self):
        assert not self._run(
            f"{self.BASE}/customer/payment/bbps/bill", {"response_status_id": -1}
        ).has_rule("RESPONSE.TRANSACTION_STATUS")

    def test_zero_is_not_a_failure(self):
        assert not self._run(
            f"{self.BASE}/customer/payment/bbps/bill", {"response_status_id": 0}
        ).has_rule("RESPONSE.TRANSACTION_STATUS")

    def test_one_is_a_failure_that_names_nothing(self):
        """Dropping the field entirely would lose a real case. What it must
        never do is put a number beside "expected 0"."""
        issue = self._run(
            f"{self.BASE}/customer/payment/bbps/bill", {"response_status_id": 1}
        ).by_rule("RESPONSE.TRANSACTION_STATUS")[0]
        assert issue.confidence is Confidence.UNCONFIRMED
        assert issue.expected_value is None
        assert "does not carry a status code" in issue.explanation

    def test_response_type_id_is_the_documented_alternative(self):
        issue = self._run(
            f"{self.BASE}/customer/payment/dmt-fino/sender/9155927131",
            {"response_type_id": 2134},
        ).by_rule("RESPONSE.TRANSACTION_STATUS")[0]
        assert "Biometric eKYC pending" in issue.explanation

    def test_an_undocumented_response_type_id_says_nothing(self):
        """`-1` appears in every documented failure in the Guide and names
        nothing by design."""
        assert not self._run(
            f"{self.BASE}/customer/payment/bbps/bill", {"response_type_id": -1}
        ).has_rule("RESPONSE.TRANSACTION_STATUS")


class TestTheGuideTableStaysHonest:
    """`config/production_status_codes.json` exists because the published
    bundle's *global* table carries sixteen codes and none of the ones
    production tickets are about. Its header says to delete each entry when it
    reaches the bundle -- and nothing checked.
    """

    @staticmethod
    def _guide():
        from app.apidocs.status_codes import load

        return load()

    @staticmethod
    def _bundle():
        from app.apidocs.registry import EndpointRegistry

        return EndpointRegistry.load("knowledge/eps_bundle.json")

    def test_no_entry_duplicates_the_global_published_table(self):
        """The only truly dead entry: a code the bundle states globally is one
        this file can never be consulted for. Code 0 was exactly that."""
        table = self._bundle().error_codes
        duplicated = [
            c.code for c in self._guide().codes if table.transaction(c.code) is not None
        ]
        assert duplicated == []

    def test_the_entries_that_remain_are_still_reachable(self):
        """Seven of them are *also* documented per endpoint now, and the
        endpoint's own meaning wins there. They stay because this table is the
        fallback for every endpoint the bundle does not scope them on -- 461 on
        `activate-aeps-fingpay`, 1295 anywhere at all."""
        bundle = self._bundle()
        unreachable = []
        for code in self._guide().codes:
            scoped_everywhere = all(
                e.status_code(code.code, scope="transaction") is not None
                for e in bundle.endpoints()
            )
            if scoped_everywhere:
                unreachable.append(code.code)
        assert unreachable == []

    def test_an_endpoint_scoped_meaning_wins_over_this_table(self):
        """Precedence, asserted rather than assumed: the endpoint is a page a
        partner can be linked to, and this file is a hand transcription."""
        from app.apidocs.registry import EndpointRegistry
        from app.diagnosis.context import build_context
        from app.diagnosis.registry import production_registry
        from app.domain.enums import RuleAuthority
        from app.partners.models import PartnerCredentials
        from tests.conftest import make_prod_profile, make_prod_request

        context = build_context(
            request=make_prod_request(
                url="https://api.eko.in:25002/ekoicici/v3/admin/network/agent/"
                "36855003/aeps-fingpay/activate",
                method="PUT",
            ),
            response=NormalizedResponse.build(http_status=200, body={"status": 1297}),
            profile=make_prod_profile(PartnerCredentials()),
            registry=EndpointRegistry.load("knowledge/eps_bundle.json"),
        )
        issue = diagnose(context, production_registry()).by_rule(
            "RESPONSE.TRANSACTION_STATUS"
        )[0]
        # The endpoint's own wording, and DOCUMENTATION rather than GUIDE.
        assert "User does not exist" in issue.explanation
        assert issue.authority is RuleAuthority.DOCUMENTATION


class TestADocumentedSuccessIsNotAFault:
    """Found in review, and the worst regression of the change.

    `responseTypes` mixes success and failure ids with **no flag between
    them**, and deriving `informational` only from a `status: 0` error scenario
    caught the "state inside a success envelope" subset and nothing else. So 27
    documented success types became faults: a partner pasting `status: 1259` --
    "AePS Registration Successful" -- was told their activation had failed,
    against `expected: 0`.

    Worse, it *shadowed* `production_status_codes.json`, which marks 1259
    informational with the partner note "The AePS service has been activated
    for this agent successfully." The endpoint is asked first, so the correct
    answer was overwritten by the wrong one.

    `sampleSuccessResponse` names the success id on 100 of the 101 endpoints.
    """

    _run = staticmethod(TestTheEndpointIsAskedFirst._run)
    BASE = TestTheEndpointIsAskedFirst.BASE

    def test_the_documented_success_id_is_state(self):
        issue = self._run(
            f"{self.BASE}/admin/network/agent/36855003/aeps-fingpay/activate",
            {"status": 1259},
            method="PUT",
        ).by_rule("RESPONSE.TRANSACTION_STATUS")[0]
        assert issue.issue_code is IssueCode.TRANSACTION_STATE
        assert issue.expected_value is None, "there is nothing to change"

    def test_it_holds_across_the_bundle(self):
        """Not one endpoint: every endpoint whose success id the documentation
        names must treat it as state."""
        from app.apidocs.registry import EndpointRegistry

        faults = []
        for endpoint in EndpointRegistry.load("knowledge/eps_bundle.json").endpoints():
            code = endpoint.success_response_type_id
            if code is None:
                continue
            documented = endpoint.status_code(code, scope="transaction")
            if documented is not None and not documented.informational:
                faults.append((endpoint.slug, code))
        assert faults == []

    def test_a_real_fault_is_still_a_fault(self):
        issue = self._run(
            f"{self.BASE}/user/collection/aeps-fingpay/kyc/biometric",
            {"status": 461},
            method="PUT",
        ).by_rule("RESPONSE.TRANSACTION_STATUS")[0]
        assert issue.issue_code is IssueCode.TRANSACTION_ERROR_STATUS
        assert issue.expected_value == "0"


class TestAnAmbiguousCodeIsNotGivenACause:
    """Found in review. The error-scenario fallback returned the **first**
    scenario matching a code, and codes are many-to-one on scenarios: 31 of the
    101 endpoints document two or more distinct causes for one code.

    `dmt-initiate-transfer` documents four for `status: 55` -- "OTP already
    consumed", "insufficient balance in agent wallet", "wrong OTP entered",
    "sender monthly limit exhausted" -- so a transfer that failed on wallet
    balance was told its OTP had been consumed. And `example.status` is the
    generic failure marker `1` on 81 of the 136 scenarios, which names nothing
    at all.
    """

    _run = staticmethod(TestTheEndpointIsAskedFirst._run)
    BASE = TestTheEndpointIsAskedFirst.BASE

    def test_a_code_with_several_documented_causes_states_none_of_them(self):
        issue = self._run(
            f"{self.BASE}/customer/payment/dmt-fino", {"status": 55}, method="POST"
        ).by_rule("RESPONSE.TRANSACTION_STATUS")[0]
        assert "not documented" in issue.explanation
        for invented in ("OTP already", "insufficient balance", "monthly limit"):
            assert invented not in issue.explanation

    def test_the_generic_failure_marker_names_nothing(self):
        issue = self._run(f"{self.BASE}/tools/kyc/pan-lite", {"status": 1}, method="POST").by_rule(
            "RESPONSE.TRANSACTION_STATUS"
        )[0]
        assert "not documented" in issue.explanation

    def test_a_code_with_exactly_one_documented_cause_still_states_it(self):
        issue = self._run(
            f"{self.BASE}/customer/payment/bbps", {"status": 208}, method="POST"
        ).by_rule("RESPONSE.TRANSACTION_STATUS")[0]
        assert "Amount does not match" in issue.explanation


def test_no_integrator_instruction_reaches_the_partner():
    """Found in review. `partner_note = meaning` defeated the split the field
    exists for: `meaning` carries operator detail, and 2434's reads "…so branch
    on this id rather than on `status`" -- an instruction addressed to somebody
    writing the integration, not reading the reply.

    Every documented meaning has the same shape: the outcome, then an em dash
    or a full stop, then guidance.
    """
    from app.apidocs.registry import EndpointRegistry

    endpoint = EndpointRegistry.load("knowledge/eps_bundle.json").lookup(
        "/customer/payment/bbps/operators/190/district-discome", "GET"
    )
    state = endpoint.status_code(2434, scope="transaction")
    assert state.informational
    assert state.partner_note == "Districts could not be fetched."
    assert "branch on this id" not in state.partner_note
    assert "`" not in state.partner_note, "markdown backticks read as noise in an email"


class TestTheDataShapeRule:
    """E5. `status: 0` with content that is wrong or empty.

    Three of one live ticket's ten issues were this shape and no rule could
    speak on any of them, because every rule judges the request and on all
    three the request was correct. The reply fell through to a credential
    checklist: use GET, add a `Content-Type`, send your Developer Key -- on a
    call that had returned `status: 0`, with `entries` never mentioned.

    What bounds this rule is what the bundle actually is: **one worked example
    per endpoint, not a schema.** So a key's presence in the example is
    evidence and its absence is not, and the silences below are as much the
    design as the findings.
    """

    BASE = "https://staging.eko.in:25004/ekoapi/v3"
    BULK = "/tools/kyc/pan/bulk/status"
    ACTIVATE = "/admin/network/agent/20810200/aeps-fingpay/activate"

    def _run(self, registry, profile, path, response, *, method="GET"):
        return diagnose(
            make_context(
                registry,
                profile,
                make_request(url=f"{self.BASE}{path}", method=method, body=good_body()),
                response,
            )
        )

    def _issue(self, result):
        found = result.by_rule("RESPONSE.DATA_SHAPE")
        return found[0] if found else None

    # -- what it says ------------------------------------------------------
    def test_a_documented_collection_that_came_back_empty(self, registry, profile):
        issue = self._issue(
            self._run(
                registry,
                profile,
                self.BULK,
                NormalizedResponse.build(
                    body={"status": 0, "data": {"count": 0, "entries": []}}
                ),
            )
        )
        assert issue is not None
        assert issue.confidence is Confidence.CONFIRMED
        assert "entries" in issue.explanation

    def test_an_empty_payload_where_one_is_documented(self, registry, profile):
        issue = self._issue(
            self._run(
                registry,
                profile,
                self.BULK,
                NormalizedResponse.build(body={"status": 0, "data": {}}),
            )
        )
        assert issue is not None
        assert issue.confidence is Confidence.CONFIRMED

    def test_a_204_is_positive_evidence_of_emptiness(self, registry, profile):
        """The only arm that needs no pasted body: `204` *means* no content."""
        issue = self._issue(
            self._run(
                registry, profile, self.BULK, NormalizedResponse.build(http_status=204)
            )
        )
        assert issue is not None
        assert issue.provided_value == "HTTP 204"

    def test_a_wholly_different_object_is_only_likely(self, registry, profile):
        """Never `CONFIRMED`, for the reason `PAYLOAD.UNDOCUMENTED_FIELD` never
        is: the published bundle is demonstrably incomplete, so a mismatch
        against one worked example is a statement about our snapshot."""
        issue = self._issue(
            self._run(
                registry,
                profile,
                self.BULK,
                NormalizedResponse.build(
                    body={"status": 0, "data": {"errorCode": "K-547", "detail": "x"}}
                ),
            )
        )
        assert issue is not None
        assert issue.confidence is Confidence.LIKELY

    def test_it_accuses_nobody_and_quotes_no_correct_value(self, registry, profile):
        """The request was correct. An `expected_value` renders under "Please
        use:", which here would be telling a partner to send a response."""
        issue = self._issue(
            self._run(
                registry,
                profile,
                self.BULK,
                NormalizedResponse.build(body={"status": 0, "data": {}}),
            )
        )
        assert issue.expected_value is None
        assert issue.category == "RESPONSE", "renders as a symptom, not a numbered fix"

    # -- what it does not say ---------------------------------------------
    def test_silent_where_the_documentation_shows_an_empty_payload(
        self, registry, profile
    ):
        """`activate-aeps-fingpay` is the fixture's stand-in for the shape:
        where the documented example carries a payload the rule may speak, and
        `activate-user-service` documents `"data": {}` in the real bundle, so
        an empty payload there is the documented success. Comparing against the
        documentation rather than assuming emptiness is wrong is the whole
        reason `DocumentedData.populated` exists.
        """
        from app.apidocs.registry import EndpointRegistry

        endpoint = EndpointRegistry.load("knowledge/eps_bundle.json").lookup(
            "/admin/network/agent/20810200/service/43/activate", "PUT"
        )
        assert not endpoint.documented_data.populated

    def test_silent_when_only_some_documented_fields_are_present(
        self, registry, profile
    ):
        """A worked example omitting an optional key is ordinary, so a
        *partial* mismatch says nothing. Only a total one is worth a sentence.
        """
        assert (
            self._issue(
                self._run(
                    registry,
                    profile,
                    self.BULK,
                    NormalizedResponse.build(
                        body={"status": 0, "data": {"entries": [{"pan": "ABCPV1234D"}]}}
                    ),
                )
            )
            is None
        )

    def test_silent_when_no_data_key_was_pasted(self, registry, profile):
        """Absence of evidence. A partner who pasted only `{"status": 0}` has
        not shown us an empty payload, they have shown us part of a response --
        and reading the second as the first is the mistake this codebase has
        paid for more than once."""
        assert (
            self._issue(
                self._run(
                    registry,
                    profile,
                    self.BULK,
                    NormalizedResponse.build(body={"status": 0, "message": "Success"}),
                )
            )
            is None
        )

    def test_silent_on_a_failure_which_has_its_own_owner(self, registry, profile):
        """A non-zero `status` belongs to `RESPONSE.TRANSACTION_STATUS`. One
        symptom, one owner -- two is how a partner gets sent in two directions
        at once."""
        result = self._run(
            registry,
            profile,
            self.BULK,
            NormalizedResponse.build(body={"status": 461, "data": {}}),
        )
        assert self._issue(result) is None
        assert result.has_rule("RESPONSE.TRANSACTION_STATUS")

    def test_silent_on_an_http_error(self, registry, profile):
        assert (
            self._issue(
                self._run(
                    registry,
                    profile,
                    self.BULK,
                    NormalizedResponse.build(http_status=500, body={"data": {}}),
                )
            )
            is None
        )

    def test_silent_with_no_endpoint_to_compare_against(self, registry, profile):
        assert (
            self._issue(
                self._run(
                    registry,
                    profile,
                    "/tools/kyc/not-a-documented-endpoint",
                    NormalizedResponse.build(body={"status": 0, "data": {}}),
                )
            )
            is None
        )
