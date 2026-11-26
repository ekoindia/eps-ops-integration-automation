"""The LLM boundary and the guard that enforces it.

The contract is not "the prompt asks the model not to change facts". It is "a
changed fact cannot reach the reviewer".
"""

from __future__ import annotations

import os
import subprocess

import pytest

from app.diagnosis.engine import diagnose
from app.drafting.drafter import build_draft
from app.drafting.guard import FORBIDDEN, _facts_in, check
from app.llm.base import LLMProvider, LLMRequest, LLMResponse, NullLLMProvider
from app.llm.claude_code import ClaudeCodeProvider
from app.llm.prompts.rewrite import build
from tests.conftest import (
    FIXTURE_CREDENTIALS,
    good_body,
    good_headers,
    make_context,
    make_request,
)


def broken(registry, profile):
    headers = good_headers(**{"secret-key": "wrong-secret"})
    del headers["content-type"]
    context = make_context(
        registry,
        profile,
        make_request(
            # An explicit wrong port, so the draft states 25004: a UAT URL with
            # no port has not been a fault since 2026-09-24.
            url="https://staging.eko.in:443/ekoapi/v3/tools/kyc/pan-advanced",
            method="GET",
            headers=headers,
            body=good_body(user_code="12345678"),
        ),
    )
    return context, diagnose(context)


class Scripted(LLMProvider):
    """Returns whatever it is told to, so the guard can be attacked directly."""

    name = "scripted"

    def __init__(self, transform) -> None:
        self.transform = transform
        self.calls: list[LLMRequest] = []

    def complete(self, request: LLMRequest) -> LLMResponse:
        self.calls.append(request)
        return LLMResponse(text=self.transform(request.draft), provider=self.name)


# -- the null provider ------------------------------------------------------
def test_the_null_provider_leaves_the_draft_untouched(registry, profile):
    context, result = broken(registry, profile)
    plain = build_draft(context, result).body
    via_null = build_draft(context, result, llm=NullLLMProvider()).body
    assert plain == via_null


# -- the guard --------------------------------------------------------------
def test_the_guard_accepts_a_faithful_rewrite(registry, profile):
    context, result = broken(registry, profile)
    baseline = build_draft(context, result).body
    reworded = baseline.replace("Thank you for writing in.", "Thanks for getting in touch.")
    assert check(reworded, baseline, result).ok


def test_the_guard_rejects_a_changed_expected_value(registry, profile):
    """20810201 instead of 20810200 -- the exact failure the guard exists for."""
    context, result = broken(registry, profile)
    baseline = build_draft(context, result).body
    tampered = baseline.replace("20810200", "20810201")
    verdict = check(tampered, baseline, result)
    assert not verdict.ok
    assert any("AUTH.USER_CODE" in v for v in verdict.violations)


def test_the_guard_rejects_a_dropped_issue(registry, profile):
    context, result = broken(registry, profile)
    baseline = build_draft(context, result).body
    lines = [line for line in baseline.splitlines() if not line.startswith("2. ")]
    verdict = check("\n".join(lines), baseline, result)
    assert not verdict.ok
    assert any("issue count changed" in v for v in verdict.violations)


def test_the_guard_rejects_an_invented_url(registry, profile):
    context, result = broken(registry, profile)
    baseline = build_draft(context, result).body
    verdict = check(baseline + "\nSee https://made-up.example.com/docs", baseline, result)
    assert not verdict.ok
    assert any("introduced a URL" in v for v in verdict.violations)


def test_the_guard_rejects_the_signing_formula(registry, profile):
    """Owner instruction: partners cannot act on a derivation formula."""
    context, result = broken(registry, profile)
    baseline = build_draft(context, result).body
    for term, _pattern in FORBIDDEN:
        verdict = check(f"{baseline}\nCompute it as {term}...", baseline, result)
        assert not verdict.ok, term


def test_the_guard_rejects_an_empty_rewrite(registry, profile):
    context, result = broken(registry, profile)
    assert not check("   ", build_draft(context, result).body, result).ok


# -- the drafting path ------------------------------------------------------
def test_a_tampered_rewrite_falls_back_to_the_deterministic_draft(registry, profile):
    context, result = broken(registry, profile)
    baseline = build_draft(context, result).body
    draft = build_draft(
        context, result, llm=Scripted(lambda d: d.replace("20810200", "20810201"))
    )
    assert draft.source == "template"
    assert draft.body == baseline
    assert "20810201" not in draft.body
    assert draft.guard and not draft.guard.ok


def test_a_faithful_rewrite_is_used(registry, profile):
    context, result = broken(registry, profile)
    draft = build_draft(
        context, result, llm=Scripted(lambda d: d.replace("Dear Partner,", "Hi team,"))
    )
    assert draft.source == "llm"
    assert draft.body.startswith("Hi team,")


def test_an_unavailable_llm_still_produces_a_complete_draft(registry, profile):
    class Broken(LLMProvider):
        name = "broken"

        def complete(self, request):
            return LLMResponse("", self.name, failed_reason="CLI not found")

    context, result = broken(registry, profile)
    draft = build_draft(context, result, llm=Broken())
    assert draft.source == "template"
    assert "20810200" in draft.body
    assert any("llm unavailable" in note for note in draft.notes)


def test_no_secret_reaches_the_prompt(registry, profile):
    """The reply may state a staging credential; the subprocess prompt need not."""
    context, result = broken(registry, profile)
    provider = Scripted(lambda d: d)
    draft = build_draft(context, result, llm=provider)

    request = provider.calls[0]
    prompt = build(request.diagnosis, request.draft, request.endpoint, request.format_profile)
    assert FIXTURE_CREDENTIALS["secret_key"] not in prompt
    assert "{{SECRET:secret_key}}" in prompt
    # ...and the real value is restored in what the reviewer sees.
    assert FIXTURE_CREDENTIALS["secret_key"] in draft.body


def test_the_prompt_carries_one_endpoint_not_the_registry(registry, profile):
    context, result = broken(registry, profile)
    provider = Scripted(lambda d: d)
    build_draft(context, result, llm=provider)
    request = provider.calls[0]
    assert request.endpoint["path"] == "/tools/kyc/pan-advanced"
    prompt = build(request.diagnosis, request.draft, request.endpoint, request.format_profile)
    assert "pan-lite" not in prompt  # a sibling endpoint from the same registry
    assert len(prompt) < 20000


def test_exactly_one_llm_call_per_thread(registry, profile):
    """The CLI has no cross-invocation caching, so N calls cost N full prompts."""
    context, result = broken(registry, profile)
    provider = Scripted(lambda d: d)
    build_draft(context, result, llm=provider)
    assert len(provider.calls) == 1


def test_the_prompt_forbids_altering_the_findings():
    prompt = build({"issues": []}, "draft", {}, {})
    lowered = prompt.lower()
    assert "do not change any technical value" in lowered
    assert "do not add, remove, merge or reorder" in lowered


# -- claude code provider ---------------------------------------------------
def test_claude_provider_returns_the_cli_output():
    def runner(argv, **kwargs):
        assert argv[0] == "claude"
        assert "-p" in argv
        return subprocess.CompletedProcess(argv, 0, stdout="rewritten body", stderr="")

    response = ClaudeCodeProvider(runner=runner).complete(
        LLMRequest(instruction="rewrite", diagnosis={}, draft="original")
    )
    assert response.ok
    assert response.text == "rewritten body"


def test_claude_provider_degrades_on_a_timeout():
    def runner(argv, **kwargs):
        raise subprocess.TimeoutExpired(argv, 1)

    response = ClaudeCodeProvider(runner=runner, max_retries=0).complete(
        LLMRequest(instruction="rewrite", diagnosis={}, draft="original")
    )
    assert not response.ok
    assert "timed out" in response.failed_reason


def test_claude_provider_degrades_on_a_nonzero_exit():
    def runner(argv, **kwargs):
        return subprocess.CompletedProcess(argv, 1, stdout="", stderr="not logged in")

    response = ClaudeCodeProvider(runner=runner, max_retries=0).complete(
        LLMRequest(instruction="rewrite", diagnosis={}, draft="original")
    )
    assert not response.ok
    assert "not logged in" in response.failed_reason


def test_claude_provider_runs_the_configured_cli_on_the_logged_in_seat(monkeypatch):
    """The rack bug of 2026-10-07: a bare `claude` is off PATH there, so every
    rewrite fell back to the template. The full path, the seat and the effort
    must all reach the child."""
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-should-never-pass")
    seen = {}

    def runner(argv, **kwargs):
        seen["argv"], seen["kwargs"] = argv, kwargs
        return subprocess.CompletedProcess(argv, 0, stdout="rewritten body", stderr="")

    response = ClaudeCodeProvider(
        runner=runner,
        command="/opt/claude_cli/claude",
        config_dir="/opt/claude_cli/.claude_home",
        effort="medium",
    ).complete(LLMRequest(instruction="rewrite", diagnosis={}, draft="original"))

    assert response.ok
    argv = seen["argv"]
    assert argv[0] == "/opt/claude_cli/claude"
    assert argv[argv.index("--effort") + 1] == "medium"
    assert argv[argv.index("--tools") + 1] == ""
    env = seen["kwargs"]["env"]
    assert env["CLAUDE_CONFIG_DIR"] == "/opt/claude_cli/.claude_home"
    assert "ANTHROPIC_API_KEY" not in env
    assert seen["kwargs"]["cwd"] != os.getcwd()


def test_claude_provider_reports_a_missing_cli():
    response = ClaudeCodeProvider(command="/nonexistent/claude").complete(
        LLMRequest(instruction="rewrite", diagnosis={}, draft="original")
    )
    assert not response.ok
    assert "not found" in response.failed_reason


# -- R-17: the five gaps, one test each -------------------------------------
class TestTheFiveGapsThatWereClosed:
    """Each of these passed the guard before Phase 30, and each was a way for a
    rewrite to be wrong and be accepted. They are separate tests rather than one
    because a single failure has to name which gap reopened."""

    def test_an_empty_rewrite_still_reports_the_other_violations(
        self, registry, profile
    ):
        """`return` came before the containment check, so a draft that was both
        empty and carried a never-disclosable value reported only "empty". The
        rejection was right; the violation list a reviewer reads was short by
        one, and that list is the only record of what happened."""
        context, result = broken(registry, profile)
        baseline = build_draft(context, result).body
        verdict = check("   ", baseline, result, forbidden_values=("a-real-secret",))
        assert not verdict.ok
        assert any("empty" in v for v in verdict.violations)
        # An empty candidate cannot contain the secret, so the point of the
        # change is the ordering: every check runs, and the list is complete.
        assert len(verdict.violations) >= 1
        with_secret = check(
            "a-real-secret", baseline, result, forbidden_values=("a-real-secret",)
        )
        assert any("must never be disclosed" in v for v in with_secret.violations)

    def test_reordering_the_corrections_is_rejected(self, registry, profile):
        """The count matched, so this passed. The order is the diagnosis's own
        priority order -- confidence, then category -- so swapping them changes
        what the partner does first."""
        context, result = broken(registry, profile)
        baseline = build_draft(context, result).body
        lines = baseline.splitlines()
        first = next(i for i, line in enumerate(lines) if line.startswith("1. "))
        second = next(i for i, line in enumerate(lines) if line.startswith("2. "))
        swapped = list(lines)
        swapped[first], swapped[second] = (
            "1. " + lines[second][3:],
            "2. " + lines[first][3:],
        )
        verdict = check("\n".join(swapped), baseline, result)
        assert not verdict.ok
        assert any("reordered" in v for v in verdict.violations)

    def test_dropping_a_url_is_rejected(self, registry, profile):
        """The check ran one direction only: an introduced URL was caught and a
        deleted one was clean, so a rewrite could drop the corrected endpoint or
        the documentation link and pass."""
        context, result = broken(registry, profile)
        baseline = build_draft(context, result).body
        url = next(
            line.split("'")[1]
            for line in baseline.splitlines()
            if "curl --location" in line
        )
        verdict = check(baseline.replace(url, "the URL above"), baseline, result)
        assert not verdict.ok
        assert any("dropped a URL" in v for v in verdict.violations)

    def test_changing_a_number_stated_only_in_the_prose_is_rejected(
        self, registry, profile
    ):
        """`explanation` and `solution` were not compared at all -- only
        `expected_value` and `provided_value` -- so every fact in the sentences
        the engine writes could be reworded into a different number."""
        context, result = broken(registry, profile)
        baseline = build_draft(context, result).body
        fact = next(
            f
            for issue in result.issues
            for f in _facts_in(issue.explanation)
            if f in baseline
        )
        verdict = check(baseline.replace(fact, "something else"), baseline, result)
        assert not verdict.ok

    def test_rewording_around_a_fact_is_still_accepted(self, registry, profile):
        """The check has to be fact by fact, not verbatim: rewording is the
        model's job, and forbidding it would make the guard reject every
        rewrite."""
        context, result = broken(registry, profile)
        baseline = build_draft(context, result).body
        reworded = baseline.replace(
            "Please apply the changes above and retry the request.",
            "Once the changes above are in place, please try the call again.",
        )
        assert check(reworded, baseline, result).ok

    def test_a_spaced_or_hyphenated_formula_is_rejected(self, registry, profile):
        """`FORBIDDEN` was a lowercase substring list, so `base64 (` and
        `SHA-256` passed while `base64(` and `sha256` were caught."""
        context, result = broken(registry, profile)
        baseline = build_draft(context, result).body
        for formula in ("base64 (hash)", "BASE_64(x)", "SHA-256", "sha 256", "Hmac"):
            verdict = check(f"{baseline}\nCompute it as {formula}", baseline, result)
            assert not verdict.ok, formula

    def test_base64_encoded_stays_sayable(self, registry, profile):
        """The published description of the AePS `aadhar` field is
        "RSA-encrypted, Base64-encoded", and a reply has to be able to write it.
        Normalising away punctuation would have made every such draft a
        violation -- so the patterns tolerate separators *between* their parts
        and nothing else."""
        context, result = broken(registry, profile)
        baseline = build_draft(context, result).body
        candidate = (
            f"{baseline}\nSend the RSA-encrypted, Base64-encoded Aadhaar number."
        )
        verdict = check(candidate, baseline, result)
        assert verdict.ok, verdict.violations


class TestWhatAPresenceOnlyGuardMissed:
    """C1, 2026-09-22. Every check asked only whether a baseline value still
    appeared *somewhere*, so each of these was recorded `clean` -- and a clean
    verdict is what lets `sendgate` mail the partner unattended."""

    def test_swapping_provided_and_expected_is_rejected(self, registry, profile):
        """Both strings stay present, so presence passed it -- and the partner is
        told to use the method they were just told is wrong."""
        context, result = broken(registry, profile)
        baseline = build_draft(context, result).body
        assert "Provided: GET" in baseline and "Please use: POST" in baseline
        swapped = baseline.replace("Provided: GET", "Provided: \0").replace(
            "Please use: POST", "Please use: GET"
        ).replace("Provided: \0", "Provided: POST")
        verdict = check(swapped, baseline, result)
        assert not verdict.ok
        assert any("Provided/Please use" in v for v in verdict.violations)

    def test_moving_a_value_into_another_item_is_rejected(self, registry, profile):
        """Same value, same document, wrong correction."""
        context, result = broken(registry, profile)
        baseline = build_draft(context, result).body
        lines = baseline.splitlines()
        markers = [i for i, line in enumerate(lines) if line.strip().startswith("Please use:")]
        lines[markers[0]], lines[markers[1]] = lines[markers[1]], lines[markers[0]]
        assert not check("\n".join(lines), baseline, result).ok

    def test_an_invented_port_or_address_is_rejected(self, registry, profile):
        context, result = broken(registry, profile)
        baseline = build_draft(context, result).body
        invented = baseline.replace(
            "Thank you for writing in.",
            "Thank you for writing in. Also set your port to 25010 and whitelist IP "
            "10.0.0.9 before retrying.",
        )
        verdict = check(invented, baseline, result)
        assert not verdict.ok
        flagged = " ".join(verdict.violations)
        assert "25010" in flagged and "10.0.0.9" in flagged

    def test_a_near_miss_of_a_stated_fact_is_new(self, registry, profile):
        """Tokens, not substrings: `2500` is inside `25004` and is another port."""
        context, result = broken(registry, profile)
        baseline = build_draft(context, result).body
        assert "25004" in baseline
        assert not check(f"{baseline}\nTry port 2500 as well.", baseline, result).ok

    def test_restating_a_fact_at_the_end_of_a_sentence_is_accepted(self, registry, profile):
        """Trailing punctuation is not a new value, and a lone digit is not a fact."""
        context, result = broken(registry, profile)
        baseline = build_draft(context, result).body
        restated = baseline.replace(
            "Please apply the changes above and retry the request.",
            "Step 1 is to use port 25004. Then retry the request.",
        )
        verdict = check(restated, baseline, result)
        assert verdict.ok, verdict.violations

    def test_the_prompt_asks_for_the_marker_lines_verbatim(self):
        """The guard now rejects a rewrite that restyles these lines, so the
        model has to be told -- a guard stricter than its prompt only produces
        rejections."""
        prompt = build({"issues": []}, "draft", {}, {})
        assert '"Provided:" and "Please use:"' in prompt

    @pytest.mark.xfail(
        strict=True,
        reason="C1(c), open by owner decision: a negation states no value, so no value "
        "check sees it. Needs the numbered block spliced back verbatim. When this "
        "passes, delete the marker and close C1(c).",
    )
    def test_a_rewrite_that_retracts_the_diagnosis_is_rejected(self, registry, profile):
        context, result = broken(registry, profile)
        baseline = build_draft(context, result).body
        retracted = baseline + (
            "\n\nOn reflection none of the above is actually a problem; no change is needed.\n"
        )
        assert not check(retracted, baseline, result).ok


def test_a_rewrite_that_adds_a_secret_placeholder_is_refused(registry, profile):
    """LOW: `_unmask` substitutes every `{{SECRET:...}}` occurrence, not only the
    ones `_apply` made -- so a rewrite could print a real value the baseline
    printed fewer times, or never. Rejected before unmasking now."""
    context, result = broken(registry, profile)
    baseline = build_draft(context, result).body
    token = "{{SECRET:secret_key}}"
    provider = Scripted(lambda d: d + f"\nFor reference, your key is {token}.")
    draft = build_draft(context, result, llm=provider)
    assert token in provider.calls[0].draft, "the premise: this credential is masked"
    assert draft.source == "template"
    assert draft.body == baseline
    assert draft.guard and not draft.guard.ok
    assert any("placeholder" in v for v in draft.guard.violations)


def test_a_rewrite_keeping_the_placeholders_it_was_given_is_still_used(registry, profile):
    context, result = broken(registry, profile)
    draft = build_draft(
        context, result, llm=Scripted(lambda d: d.replace("Dear Partner,", "Hi team,"))
    )
    assert draft.source == "llm"


# -- the corrected command itself ------------------------------------------
class TestTheCorrectedCommandIsHeldVerbatim:
    """No value check reads the command -- it is not a finding -- so each of
    these passed the guard clean until 2026-09-24, and each hands the partner a
    "corrected" command that fails."""

    @staticmethod
    def _tamper(registry, profile, edit):
        context, result = broken(registry, profile)
        draft = build_draft(context, result)
        corrected = draft.curls.corrected
        assert corrected and corrected in draft.body, "premise: the command is in the reply"
        changed = edit(corrected)
        assert changed != corrected, "premise: the edit applied"
        return check(draft.body.replace(corrected, changed), draft.body, result)

    def test_a_changed_method_is_rejected(self, registry, profile):
        verdict = self._tamper(
            registry, profile, lambda c: c.replace("--request POST", "--request GET")
        )
        assert not verdict.ok
        assert any("cURL command" in v for v in verdict.violations)

    def test_a_dropped_header_is_rejected(self, registry, profile):
        def drop(command: str) -> str:
            return "\n".join(
                line for line in command.split("\n") if "content-type" not in line.lower()
            )

        verdict = self._tamper(registry, profile, drop)
        assert not verdict.ok
        assert any("cURL command" in v for v in verdict.violations)

    def test_a_renamed_body_field_is_rejected(self, registry, profile):
        verdict = self._tamper(
            registry, profile, lambda c: c.replace('"name"', '"full_name"')
        )
        assert not verdict.ok
        assert any("cURL command" in v for v in verdict.violations)

    def test_an_added_command_is_rejected(self, registry, profile):
        context, result = broken(registry, profile)
        baseline = build_draft(context, result).body
        extra = baseline.replace(
            "Regards,",
            "You can also try:\n\ncurl --location 'https://staging.eko.in:25004/x'\n\nRegards,",
        )
        verdict = check(extra, baseline, result)
        assert not verdict.ok
        assert any("did not produce" in v for v in verdict.violations)

    def test_prose_starting_with_the_word_curl_is_not_a_command(self, registry, profile):
        context, result = broken(registry, profile)
        baseline = build_draft(context, result).body
        reworded = baseline.replace(
            "Corrected request:", "Corrected request (run it with\ncurl as usual):"
        )
        assert check(reworded, baseline, result).ok

    def test_a_rewrite_that_edits_the_command_falls_back_to_the_template(
        self, registry, profile
    ):
        context, result = broken(registry, profile)
        template = build_draft(context, result)
        llm = Scripted(lambda draft: draft.replace("--request POST", "--request GET"))
        drafted = build_draft(context, result, llm=llm)
        assert drafted.source == "template"
        assert drafted.body == template.body
