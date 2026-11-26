"""G2 end to end -- a mangled API segment must not become an accusation.

`ekoicici` was transcribed as `ekoicilc`, `ekoicil`, `ekolicic` and `ekoicid`:
six wrong reads of seventeen sightings across `data/ocr_cache/`. Each one cost
two things at once -- `URL.API_VERSION` fired **against the partner** for a URL
they had written correctly, and the corrected cURL reprinted the mangled prefix,
so the command we handed back 404'd.

`app/evidence/repair.py` is tested standalone in `test_evidence_repair.py`.
What is tested here is the wiring: that the pipeline supplies a vocabulary, that
the repair is inert without one, that it is recorded, and that the R3 co-design
does not manufacture a disagreement.
"""

from __future__ import annotations

import pytest

from app.curlgen.builder import build_pair
from app.diagnosis.context import build_context
from app.diagnosis.engine import diagnose
from app.domain.enums import EvidenceSource
from app.domain.models import Attachment, Message
from app.evidence.normalizer import normalize_messages
from app.evidence.repair import known_api_names

#: What the orchestrator computes from the two configured version prefixes.
PREFIXES = known_api_names("/ekoapi/v3", "/ekoicici/v3")

GOOD = "https://staging.eko.in:25004/ekoapi/v3/tools/kyc/pan-advanced"
MANGLED = "https://staging.eko.in:25004/ekoapl/v3/tools/kyc/pan-advanced"
OTHER = "https://staging.eko.in:25004/ekoapi/v3/tools/kyc/gst-basic"


def messages(*, body: str = "", screenshot: str = "") -> list[Message]:
    attachments = ()
    if screenshot:
        attachments = (
            Attachment(
                attachment_id="a1",
                filename="postman.png",
                text=screenshot,
                source=EvidenceSource.ATTACHMENT_OCR,
            ),
        )
    return [Message(message_id="m1", body=body, attachments=attachments)]


def shot(url: str) -> str:
    return f"POST {url}\ndeveloper_key: {'d' * 32}\nuser_code: 20810200\n"


# -- default-off ------------------------------------------------------------
def test_no_vocabulary_means_no_repair_at_the_pipeline_level():
    """`normalize_messages` with no prefixes is byte-identical to what it was.

    This is what makes every existing caller -- the golden suite, a direct
    engine call, a test fixture -- unaffected by any of this.
    """
    request, _response = normalize_messages(messages(screenshot=shot(MANGLED)))
    assert request.url == MANGLED
    assert request.repairs == ()


# -- the repair, and its record --------------------------------------------
def test_a_mangled_segment_read_from_a_screenshot_is_snapped():
    request, _response = normalize_messages(
        messages(screenshot=shot(MANGLED)), (), PREFIXES
    )
    assert request.url == GOOD


def test_the_repair_is_recorded_rather_than_silent():
    request, _response = normalize_messages(
        messages(screenshot=shot(MANGLED)), (), PREFIXES
    )
    assert len(request.repairs) == 1
    note = request.repairs[0]
    assert "ekoapl" in note and "ekoapi" in note and "snapped" in note


def test_the_record_reaches_the_diagnosis_degradations(registry, profile):
    """Operator-facing, and it has to arrive where a reviewer reads it.

    `repairs` is a sibling of `set_aside_calls`, not a reuse -- one means
    "evidence about a different call", the other "evidence about this call we
    did not take at face value" -- and both are merged in `aggregate`.
    """
    request, response = normalize_messages(
        messages(screenshot=shot(MANGLED)), registry.endpoints(), PREFIXES
    )
    context = build_context(
        request=request, profile=profile, registry=registry, response=response
    )
    result = diagnose(context)
    assert any("snapped" in note for note in result.degradations), result.degradations


# -- the false accusation, gone --------------------------------------------
def test_the_url_rule_no_longer_fires_on_a_misread_prefix(registry, profile):
    def rules_for(prefixes):
        request, response = normalize_messages(
            messages(screenshot=shot(MANGLED)), registry.endpoints(), prefixes
        )
        context = build_context(
            request=request, profile=profile, registry=registry, response=response
        )
        return {issue.rule_id for issue in diagnose(context).issues}

    # The bug, reproduced: with no vocabulary the partner is told their API
    # version is wrong about a URL they wrote correctly.
    assert "URL.API_VERSION" in rules_for(())
    assert "URL.API_VERSION" not in rules_for(PREFIXES)


def test_a_genuinely_wrong_prefix_is_still_reported(registry, profile):
    """The repair must not become a way to hide a real fault.

    `payments` shares no leading characters with either known name, so the
    shared-lead floor refuses it outright -- it is not a transcription of
    anything we serve, it is a different API, and the URL rule says so.

    Deliberately not `/ekoicici/` on staging: that is a *profile* mismatch and
    `ENGINE.ENVIRONMENT_SCOPE` refuses the whole thread before any URL rule
    runs, so it would test the refusal rather than the repair.
    """
    wrong = "https://staging.eko.in:25004/payments/v3/tools/kyc/pan-advanced"
    request, response = normalize_messages(
        messages(screenshot=shot(wrong)), registry.endpoints(), PREFIXES
    )
    assert request.url == wrong
    assert request.repairs == ()
    context = build_context(
        request=request, profile=profile, registry=registry, response=response
    )
    assert {i.rule_id for i in diagnose(context).issues} & {"URL.API_VERSION"}


# -- the broken corrected cURL, gone --------------------------------------
def test_the_corrected_command_does_not_reprint_the_mangled_prefix(registry, profile):
    request, response = normalize_messages(
        messages(screenshot=shot(MANGLED)), registry.endpoints(), PREFIXES
    )
    context = build_context(
        request=request, profile=profile, registry=registry, response=response
    )
    pair = build_pair(context, diagnose(context))
    assert "ekoapl" not in (pair.corrected or "")


def test_the_builder_repairs_the_segment_even_with_no_vocabulary(registry, profile):
    """Step 2.5, and why it is kept now that fusion repairs the URL too.

    A caller that supplies no `known_prefixes` -- a golden case, a direct
    engine call, `build_context` in a test -- still must not be handed a
    command carrying a prefix that 404s. The two layers guard different
    entrances to the same failure.
    """
    request, response = normalize_messages(
        messages(screenshot=shot(MANGLED)), registry.endpoints()
    )
    assert request.url == MANGLED  # fusion left it alone
    context = build_context(
        request=request, profile=profile, registry=registry, response=response
    )
    pair = build_pair(context, diagnose(context))
    assert "ekoapl" not in (pair.corrected or "")


# -- R3: a repair must never manufacture a disagreement -------------------
def test_a_typed_copy_of_the_same_mangled_url_is_not_repaired():
    """A partner who typed it *and* screenshotted it told us what they meant.

    Repairing only the OCR copy would make two agreeing values disagree, which
    fires `_is_ambiguous`, caps the genuine fault to LIKELY through R-04, and
    emits a "which of these did you send?" ask nobody can answer.
    """
    request, _response = normalize_messages(
        messages(body=f"We call {MANGLED}", screenshot=shot(MANGLED)), (), PREFIXES
    )
    assert request.url == MANGLED
    assert request.repairs == ()
    assert not request.evidence.is_ambiguous("url")


def test_a_correct_typed_url_beside_a_misread_one_is_no_longer_ambiguous():
    """The R3 win, stated as the before and after.

    Without the canonical projection these two are "two values for url", so
    every URL finding on a screenshot ticket was capped to LIKELY and rendered
    under "we could not verify".
    """
    thread = messages(body=f"We call {GOOD}", screenshot=shot(MANGLED))
    assert normalize_messages(thread)[0].evidence.is_ambiguous("url")
    assert not normalize_messages(thread, (), PREFIXES)[0].evidence.is_ambiguous("url")


def test_a_real_disagreement_survives_the_projection():
    """Two different endpoints are still two values. The projection collapses
    two spellings of one API name and nothing else."""
    thread = messages(body=f"We call {GOOD}", screenshot=shot(OTHER))
    assert normalize_messages(thread, (), PREFIXES)[0].evidence.is_ambiguous("url")


# -- the version is never a candidate -------------------------------------
@pytest.mark.parametrize("version", ["v1", "v2", "v3"])
def test_the_version_survives_a_repair(version):
    url = f"https://api.eko.in:25002/ekoicilc/{version}/aeps/user/service"
    request, _response = normalize_messages(messages(screenshot=shot(url)), (), PREFIXES)
    assert request.url == url.replace("ekoicilc", "ekoicici")


def test_two_typed_urls_are_still_two_values():
    """The scope of the projection, in the direction that is easy to overshoot.

    A one-glyph difference in the API name between two values a partner *typed*
    is a real typo they made twice, not a transcription artefact -- so R-04's
    cap on it is correct, and projecting unconditionally would state the fault
    more firmly on evidence we had chosen between.
    """
    thread = [
        Message(
            message_id="m1",
            body=f"We tried {GOOD} and also {MANGLED}",
        )
    ]
    assert normalize_messages(thread, (), PREFIXES)[0].evidence.is_ambiguous("url")
