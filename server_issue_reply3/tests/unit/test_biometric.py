"""The one checkable attribute in a PID block.

The Production Guide states a fixed `wadh` for eKYC and then names it as the fix
for "Authentication Failed. Invalid Biometric data." A fixed string in a field
we can see is an exact comparison, not a judgement -- which is why this is a
rule and not a "needs a human".
"""

from __future__ import annotations

import pytest

from app.diagnosis.engine import diagnose
from app.diagnosis.registry import registry_for
from app.diagnosis.rules.biometric import DOCUMENTED_WADH
from app.domain.enums import Confidence, IssueCode, ValidationStatus
from tests.conftest import (
    make_prod_context,
    make_prod_request,
    prod_body,
)

KYC = "https://api.eko.in:25002/ekoicici/v3/user/collection/aeps-fingpay/kyc/biometric"


def pid(wadh: str | None) -> str:
    attr = f' wadh="{wadh}"' if wadh is not None else ""
    return f'<?xml version="1.0"?><Pid ts="2026-09-01T14:00:00" ver="2.0"{attr} env="P"><Data/></Pid>'


def run(registry, profile, partner, piddata):
    context = make_prod_context(
        registry,
        profile,
        partner,
        request=make_prod_request(url=KYC, method="PUT", body=prod_body(piddata=piddata)),
    )
    return diagnose(context, registry_for("production"))


class TestWadh:
    def test_the_documented_value_passes(self, registry, prod_profile, prod_partner):
        result = run(registry, prod_profile, prod_partner, pid(DOCUMENTED_WADH))
        assert result.by_rule("PAYLOAD.WADH") == ()

    def test_a_different_value_is_confirmed_wrong(self, registry, prod_profile, prod_partner):
        result = run(registry, prod_profile, prod_partner, pid("Zm9vYmFyYmF6cXV1eA=="))
        issue = result.by_rule("PAYLOAD.WADH")[0]
        assert issue.issue_code is IssueCode.WRONG_WADH
        assert issue.status is ValidationStatus.INVALID
        assert issue.confidence is Confidence.CONFIRMED

    def test_the_reply_states_the_correct_value_in_full(
        self, registry, prod_profile, prod_partner
    ):
        """Published to every partner in their integration guide, so quoting it
        back is the answer -- not a disclosure."""
        result = run(registry, prod_profile, prod_partner, pid("Zm9vYmFyYmF6cXV1eA=="))
        assert DOCUMENTED_WADH in result.by_rule("PAYLOAD.WADH")[0].solution

    def test_a_pid_block_with_no_wadh_at_all(self, registry, prod_profile, prod_partner):
        result = run(registry, prod_profile, prod_partner, pid(None))
        issue = result.by_rule("PAYLOAD.WADH")[0]
        assert issue.status is ValidationStatus.MISSING
        assert issue.confidence is Confidence.CONFIRMED

    @pytest.mark.parametrize(
        "placeholder",
        ["<PID block from the Mantra device>", "...", "<xml>", "xxxxxx"],
    )
    def test_a_redacted_pid_block_is_unconfirmed_not_wrong(
        self, registry, prod_profile, prod_partner, placeholder
    ):
        """They abbreviated their capture. Reporting a missing wadh against a
        redaction is confidently wrong about a deliberate act."""
        result = run(registry, prod_profile, prod_partner, placeholder)
        issue = result.by_rule("PAYLOAD.WADH")[0]
        assert issue.status is ValidationStatus.UNCONFIRMED
        assert issue.confidence is Confidence.UNCONFIRMED

    def test_no_piddata_means_no_finding(self, registry, prod_profile, prod_partner):
        """Whether piddata is required is the payload rules' question."""
        context = make_prod_context(registry, prod_profile, prod_partner)
        assert diagnose(context, registry_for("production")).by_rule("PAYLOAD.WADH") == ()

    def test_an_unquoted_wadh_from_a_log_paste_is_read(
        self, registry, prod_profile, prod_partner
    ):
        result = run(registry, prod_profile, prod_partner, f"Pid ver=2.0 wadh={DOCUMENTED_WADH} env=P")
        assert result.by_rule("PAYLOAD.WADH") == ()

    def test_it_applies_on_staging_too(self, registry, profile):
        """The PID requirement is about the capture, not the environment."""
        assert "PAYLOAD.WADH" in registry_for("staging").rule_ids()
        assert "PAYLOAD.WADH" in registry_for("production").rule_ids()


class TestCorrectedCurlAndPid:
    def test_a_wrong_wadh_replaces_the_pid_with_a_recapture_instruction(
        self, registry, prod_profile, prod_partner
    ):
        """Telling them the wadh is wrong and then handing back the same block
        gives them a command that fails for the reason we just named."""
        from app.curlgen.builder import RECAPTURE_PID
        from app.drafting.drafter import build_draft

        context = make_prod_context(
            registry,
            prod_profile,
            prod_partner,
            request=make_prod_request(
                url=KYC, method="PUT", body=prod_body(piddata=pid("Zm9vYmFyYmF6cXV1eA=="))
            ),
        )
        draft = build_draft(context, diagnose(context, registry_for("production")), subject="x")
        assert RECAPTURE_PID in (draft.curls.corrected or "")
        assert "Zm9vYmFyYmF6cXV1eA==" not in (draft.curls.corrected or "")

    def test_a_correct_pid_block_is_left_exactly_as_sent(
        self, registry, prod_profile, prod_partner
    ):
        """Nothing to fix, so nothing is touched."""
        from app.drafting.drafter import build_draft

        block = pid(DOCUMENTED_WADH)
        context = make_prod_context(
            registry,
            prod_profile,
            prod_partner,
            request=make_prod_request(url=KYC, method="PUT", body=prod_body(piddata=block)),
        )
        draft = build_draft(context, diagnose(context, registry_for("production")), subject="x")
        assert DOCUMENTED_WADH in (draft.curls.corrected or "")

    def test_the_pid_block_is_never_requested_when_it_was_supplied(
        self, registry, prod_profile, prod_partner
    ):
        """The partner sent it. Asking again says nobody read their mail."""
        from app.drafting.drafter import build_draft

        context = make_prod_context(
            registry,
            prod_profile,
            prod_partner,
            request=make_prod_request(
                url=KYC, method="PUT", body=prod_body(piddata=pid(DOCUMENTED_WADH))
            ),
        )
        body = build_draft(
            context, diagnose(context, registry_for("production")), subject="x"
        ).body
        assert "include piddata" not in body
        assert "share the PID" not in body


DAILY = "https://api.eko.in:25002/ekoicici/v3/user/collection/aeps-fingpay/kyc/biometric/daily"


class TestTheWadhIsScopedToTheEndpointThatDocumentsIt:
    """C2, 2026-09-22. The rule keyed on `piddata` alone, and six endpoints carry
    one. Only biometric eKYC documents this `wadh`; Daily Auth says it must be
    **blank**, so the old rule told those partners to do what the docs forbid."""

    def test_ekyc_without_a_wadh_is_still_reported(self, registry, prod_profile, prod_partner):
        result = run(registry, prod_profile, prod_partner, pid(None))
        assert [i.status for i in result.by_rule("PAYLOAD.WADH")] == [ValidationStatus.MISSING]

    def test_daily_auth_without_a_wadh_is_correct_and_says_nothing(
        self, registry, prod_profile, prod_partner
    ):
        context = make_prod_context(
            registry,
            prod_profile,
            prod_partner,
            request=make_prod_request(url=DAILY, method="PUT", body=prod_body(piddata=pid(None))),
        )
        assert context.endpoint is not None and context.endpoint.slug == "aeps-fingpay-daily-auth"
        assert diagnose(context, registry_for("production")).by_rule("PAYLOAD.WADH") == ()

    def test_daily_auth_is_not_told_to_use_the_ekyc_value(
        self, registry, prod_profile, prod_partner
    ):
        """A wrong value there is not ours to correct with the eKYC constant."""
        context = make_prod_context(
            registry,
            prod_profile,
            prod_partner,
            request=make_prod_request(
                url=DAILY, method="PUT", body=prod_body(piddata=pid("Zm9vYmFyYmF6cXV1eA=="))
            ),
        )
        assert diagnose(context, registry_for("production")).by_rule("PAYLOAD.WADH") == ()

    def test_an_unresolved_endpoint_says_nothing_about_the_wadh(
        self, registry, prod_profile, prod_partner
    ):
        """Fail closed: a wrong instruction is worse than a missing one."""
        context = make_prod_context(
            registry,
            prod_profile,
            prod_partner,
            request=make_prod_request(
                url="https://api.eko.in:25002/ekoicici/v3/no/such/endpoint",
                method="PUT",
                body=prod_body(piddata=pid(None)),
            ),
        )
        assert context.endpoint is None
        assert diagnose(context, registry_for("production")).by_rule("PAYLOAD.WADH") == ()


#: The shape a real RD service returns, structure only: `<PidData>` wrapping
#: `<Resp>`, `<DeviceInfo>`, `<Skey>`, `<Hmac>` and `<Data>`. Modelled on the
#: Mantra MFS110 L1 capture from the Techglow thread (`errCode="0"`,
#: `qScore="92"`); every value here is invented. No `wadh` -- the RD protocol
#: takes it as an input and does not echo it.
RD_OUTPUT = (
    '<?xml version="1.0"?><PidData>'
    '<Resp errCode="0" errInfo="Capture Success" fCount="1" fType="2" nmPoints="38" '
    'qScore="92"/>'
    '<DeviceInfo dpId="MANTRA.MSIPL" rdsId="MANTRA.WIN.001" rdsVer="1.0.8" '
    'mi="MFS110" mc="TUlJRVRlc3RDZXJ0aWZpY2F0ZQ==" dc="00000000-0000-0000-0000-000000000000"/>'
    '<Skey ci="20250923">U2Vzc2lvbktleUV4YW1wbGVPbmx5</Skey>'
    "<Hmac>SG1hY0V4YW1wbGVPbmx5</Hmac>"
    '<Data type="X">RW5jcnlwdGVkRGF0YUV4YW1wbGVPbmx5</Data>'
    "</PidData>"
)


class TestTheCaptureOutputCannotProveAbsence:
    """I1. `wadh` is an input to the capture, not a field of the RD output.

    The `_absent` arm stamped CONFIRMED on any `piddata` without `wadh=`, and
    every real capture takes that branch -- so a partner whose wadh was correct
    was told, as fix #1, that it was missing.
    """

    def test_rd_output_is_unconfirmed_not_missing(self, registry, prod_profile, prod_partner):
        issue = run(registry, prod_profile, prod_partner, RD_OUTPUT).by_rule("PAYLOAD.WADH")[0]
        assert issue.status is ValidationStatus.UNCONFIRMED
        assert issue.confidence is Confidence.UNCONFIRMED
        assert "could not be checked" in issue.explanation

    def test_the_value_is_still_offered(self, registry, prod_profile, prod_partner):
        """Offered rather than demanded: it is the answer if the wadh is wrong."""
        issue = run(registry, prod_profile, prod_partner, RD_OUTPUT).by_rule("PAYLOAD.WADH")[0]
        assert DOCUMENTED_WADH in issue.solution

    @pytest.mark.parametrize(
        "where",
        [
            '<PidOptions ver="1.0"><Opts fCount="1" fType="2" env="P"/></PidOptions>',
            '<Pid ts="2026-09-01T14:00:00" ver="2.0" env="P"><Data/></Pid>',
        ],
    )
    def test_absence_is_still_proof_where_the_attribute_could_have_been(
        self, registry, prod_profile, prod_partner, where
    ):
        """The capture request and a hand-built `<Pid>` both carry `wadh` when it
        is set, so its absence there is a finding."""
        issue = run(registry, prod_profile, prod_partner, where).by_rule("PAYLOAD.WADH")[0]
        assert issue.status is ValidationStatus.MISSING
        assert issue.confidence is Confidence.CONFIRMED

    def test_pid_data_is_not_mistaken_for_a_pid_element(self):
        from app.diagnosis.rules.biometric import _CARRIES_THE_INPUT

        assert not _CARRIES_THE_INPUT.search("<PidData><Resp/></PidData>")
