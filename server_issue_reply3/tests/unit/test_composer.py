"""The composer: Claude + the eps MCP answering what the rules cannot (2026-10-06).

**Since 2026-10-11 it answers only from the MCP** (owner decision): Claude
returns quotes of doc units, never sentences, and our code renders the email.
No real CLI is ever started here: every runner is a fake that returns what the
CLI's `--output-format json` returns. What is pinned:

* the command line locks Claude down (no built-in tools, one MCP, six read
  tools, Sonnet at medium effort, no API key in the environment);
* every point must quote its doc unit word for word, the unit must be about
  the chosen API, asks come from the menu, and one bad point holds everything;
* house facts and the partner's mail are no longer sources;
* the composer refuses when the MCP serves a different bundle than we pin;
* an answer about a different API than the mail's is held (off topic);
* every line of a rendered body is our template or a verified quote.
"""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.apidocs.registry import EndpointRegistry
from app.config.settings import Settings
from app.domain.models import Message, Thread
from app.drafting import composer
from app.drafting.grounding import check
from app.emailing.filesystem import FilesystemProvider
from app.llm.base import NullLLMProvider
from app.llm.compose_runner import ALLOWED_TOOLS, ComposeRunner
from app.llm.prompts.compose import SCHEMA
from app.pipeline.orchestrator import Orchestrator
from app.storage.state import StateStore
from tests.unit.probe_support import STAGING_CREDS

ROOT = Path(__file__).resolve().parents[2]
BUNDLE = ROOT / "knowledge" / "eps_bundle.json"


@pytest.fixture(scope="module")
def real_registry() -> EndpointRegistry:
    return EndpointRegistry.load(BUNDLE)


@pytest.fixture(scope="module")
def library(real_registry) -> composer.Library:
    return composer.Library.load(
        BUNDLE, real_registry.endpoints(), field_values=real_registry.field_values
    )


@pytest.fixture
def settings() -> Settings:
    return Settings.from_mapping(
        {
            "STAGING_BASE_HOST": "staging.eko.in",
            **{f"STAGING_{k.upper()}": v for k, v in STAGING_CREDS.items()},
        }
    )


def _cli_output(structured: dict, *, error: bool = False) -> str:
    return json.dumps(
        {
            "is_error": error,
            "result": json.dumps(structured),
            "structured_output": structured,
            "modelUsage": {"claude-sonnet-5-5": {}},
            "num_turns": 3,
            "permission_denials": [],
        }
    )


def _fake_runner(structured: dict, calls: list | None = None):
    def run(argv, **kwargs):
        if calls is not None:
            calls.append((argv, kwargs))
        return SimpleNamespace(returncode=0, stdout=_cli_output(structured), stderr="")

    return run


def _mcp(tmp_path, version: str | None = None) -> str:
    """A fake eps MCP install: a config naming dist/index.js, and data/eps.json."""
    if version is None:
        version = json.loads(BUNDLE.read_text(encoding="utf-8"))["bundle"]["meta"]["bundleVersion"]
    package = tmp_path / "eps-mcp"
    (package / "dist").mkdir(parents=True, exist_ok=True)
    (package / "data").mkdir(exist_ok=True)
    (package / "dist" / "index.js").write_text("", encoding="utf-8")
    (package / "data" / "eps.json").write_text(
        json.dumps({"meta": {"bundleVersion": version}}), encoding="utf-8"
    )
    config = tmp_path / "mcp.json"
    config.write_text(
        json.dumps({"mcpServers": {"eps": {"command": "node", "args": [str(package / "dist" / "index.js")]}}}),
        encoding="utf-8",
    )
    return str(config)


def _runner(tmp_path, structured, calls=None, *, version: str | None = None) -> ComposeRunner:
    return ComposeRunner(
        command="claude",
        mcp_config=_mcp(tmp_path, version),
        runner=_fake_runner(structured, calls),
    )


PAN_ANSWER = {
    "verdict": "answer",
    "environment": "staging",
    "environment_quote": "on UAT",
    "endpoint_slug": "pan-advanced",
    "summary": "PAN Advanced returns an error for a missing parameter",
    "points": [
        {
            "ref": "api:pan-advanced:param:initiator_id",
            "quote": "Registered mobile number of the API user",
        },
        {
            "ref": "api:pan-advanced:error:2",
            "quote": "Bad request — missing or malformed parameter",
        },
    ],
    "asks": [],
    "our_end_reason": "",
}


# -- 1. the command line ----------------------------------------------------
def test_the_command_line_locks_claude_down(tmp_path):
    runner = _runner(tmp_path, PAN_ANSWER)
    argv = runner.argv(SCHEMA)
    assert argv[argv.index("--tools") + 1] == ""
    assert "--strict-mcp-config" in argv
    assert argv[argv.index("--model") + 1] == "sonnet"
    assert argv[argv.index("--effort") + 1] == "medium"
    allowed = argv[argv.index("--allowedTools") + 1].split(",")
    assert allowed == list(ALLOWED_TOOLS)
    assert all(tool.startswith("mcp__eps__") for tool in allowed)
    assert not any("signing" in tool or "debug_auth" in tool for tool in allowed)
    assert "--bare" not in argv
    assert argv[argv.index("--setting-sources") + 1] == ""


def test_no_api_key_reaches_the_cli(tmp_path, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-should-never-pass")
    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "also-not")
    runner = ComposeRunner(command="claude", mcp_config="x", config_dir="/seat")
    env = runner.environment()
    assert "ANTHROPIC_API_KEY" not in env and "ANTHROPIC_AUTH_TOKEN" not in env
    assert env["CLAUDE_CONFIG_DIR"] == "/seat"


def test_a_missing_mcp_config_composes_nothing():
    runner = ComposeRunner(command="claude", mcp_config="/nope.json", runner=_fake_runner({}))
    assert not runner.run("x", SCHEMA).ok


# -- 2. the checks: quotes only -------------------------------------------
PARTNER = "We are on UAT and PAN Advanced says a parameter is missing for initiator 9999999999."


def _with(**changes) -> dict:
    return {**PAN_ANSWER, **changes}


def test_a_verbatim_answer_passes(library):
    grounding = check(PAN_ANSWER, library.knowledge, PARTNER)
    assert grounding.ok, grounding.problems
    assert grounding.environment == "staging"
    assert grounding.endpoint_slug == "pan-advanced"


def test_case_spacing_and_markup_do_not_matter(library):
    point = {"ref": "api:pan-advanced:param:initiator_id", "quote": "REGISTERED  mobile number of the API user"}
    assert check(_with(points=[point]), library.knowledge, PARTNER).ok


@pytest.mark.parametrize(
    ("point", "why"),
    [
        ({"ref": "api:pan-advanced:param:initiator_id", "quote": "The registered phone of the API user"}, "a paraphrase"),
        ({"ref": "api:pan-advanced:param:initiator_id", "quote": "Bad request — missing or malformed parameter"}, "a real quote under the wrong unit"),
        ({"ref": "api:pan-lite:summary", "quote": "anything at all from another API"}, "another API's unit"),
        ({"ref": "api:pan-advanced:param:pan_number", "quote": "Send the PAN as pan_number please"}, "a unit the docs do not have"),
        ({"ref": "house:pan_advanced_field", "quote": "Send the PAN in a body field named pan_number"}, "a house fact"),
        ({"ref": "partner", "quote": "PAN Advanced says a parameter is missing"}, "the partner's own mail"),
        ({"ref": "api:pan-advanced:param:initiator_id", "quote": "mobile"}, "too short to mean anything"),
        ({"ref": "topic:auth", "quote": "used to compute the per-request secret-key (HMAC-SHA256)"}, "the signing formula"),
    ],
)
def test_anything_but_a_verbatim_doc_quote_is_rejected(library, point, why):
    assert not check(_with(points=[point]), library.knowledge, PARTNER).ok, why


def test_one_bad_point_holds_the_whole_answer(library):
    good = PAN_ANSWER["points"][0]
    bad = {"ref": "api:pan-advanced:param:initiator_id", "quote": "send it in the header instead"}
    grounding = check(_with(points=[good, bad]), library.knowledge, PARTNER)
    assert not grounding.ok and grounding.endpoint_slug == ""


def test_asks_come_from_the_menu_only(library):
    assert check(_with(verdict="ask", points=[], asks=["response", "url"]), library.knowledge, PARTNER).ok
    free = _with(verdict="ask", points=[], asks=["Please send your secret key"])
    assert not check(free, library.knowledge, PARTNER).ok


@pytest.mark.parametrize("verdict", ["our_end", "not_api"])
def test_only_answer_and_ask_may_be_sent(library, verdict):
    assert not check(_with(verdict=verdict), library.knowledge, PARTNER).ok


def test_an_unknown_endpoint_is_rejected(library):
    assert not check(_with(endpoint_slug="pan-supreme"), library.knowledge, PARTNER).ok


def test_an_environment_the_partner_never_stated_is_unknown(library):
    output = _with(environment="production", environment_quote="we are live")
    grounding = check(output, library.knowledge, PARTNER)
    assert grounding.ok
    assert grounding.environment == "unknown"


def test_the_signing_formula_units_are_never_quotable(library):
    auth = library.knowledge.units["topic:auth"].text
    assert "testVector" not in auth
    bundle = json.loads(BUNDLE.read_text(encoding="utf-8"))["bundle"]
    generation = json.dumps(bundle["topics"]["auth"].get("secretKeyGeneration", ""))
    for line in (generation[i : i + 60] for i in range(0, len(generation), 60)):
        if len(line.strip()) > 40:
            assert line not in auth


# -- 3. the prompt ----------------------------------------------------------
def test_the_partners_secrets_never_reach_the_prompt(library):
    key = "443a5f0c9d8e7b6a5f4e3d2c1b0a8622"
    thread = Thread(
        thread_id="t",
        subject="PAN issue",
        messages=(
            Message(
                message_id="m1",
                sender="p@partner.in",
                body=f"developer_key: {key}\nAadhaar 2345 6789 0123\nPAN fails on UAT.",
            ),
        ),
    )
    prompt = composer.prompt_for(composer.compose_input(thread, library))
    assert key not in prompt
    assert "2345 6789 0123" not in prompt
    assert "PAN fails on UAT." in prompt


def test_the_prompt_carries_no_house_facts(library):
    thread = Thread(thread_id="t", subject="s", messages=(Message(message_id="m", body="hi"),))
    prompt = composer.prompt_for(composer.compose_input(thread, library))
    assert "house" not in prompt.lower()
    assert "WORD FOR WORD" in prompt


# -- 4. the email: our templates around verified quotes ---------------------
def _template_or_quote(line: str, quotes: list[str]) -> bool:
    if not line.strip():
        return True
    if any(q in line for q in quotes):
        return True
    fixed = (
        "Dear Partner,", "Thank you for writing to us.", "Sample request for ",
        "Please replace the values", "The full specification for ",
        "How to generate and send these headers", "Regards,", "Eko Support Team",
        "To help us check further", "- ", "curl ", "--", "'", "}", "{", "\"",
    )
    return line.strip().startswith(fixed) or line.startswith(" ")


def test_every_body_line_is_a_template_or_a_verified_quote(library, settings):
    grounding = check(PAN_ANSWER, library.knowledge, PARTNER)
    draft = composer.render(
        PAN_ANSWER, grounding, library, subject="PAN issue",
        staging=settings.staging_profile(), production=settings.production_profile(),
    )
    assert draft is not None and draft.source == "composed"
    quotes = [p["quote"] for p in PAN_ANSWER["points"]]
    for line in draft.body.splitlines():
        assert _template_or_quote(line, quotes), line
    assert 'For the field initiator_id, our documentation says: "Registered mobile number' in draft.body
    assert "curl --location --request POST 'https://staging.eko.in/ekoapi/v3/tools/kyc/pan-advanced'" in draft.body
    assert ":25004" not in draft.body
    assert draft.body.rstrip().endswith("Eko Support Team")


def test_an_ask_renders_the_menu_wording(library, settings):
    output = _with(verdict="ask", points=[], asks=["response"])
    grounding = check(output, library.knowledge, PARTNER)
    draft = composer.render(
        output, grounding, library, subject="s",
        staging=settings.staging_profile(), production=settings.production_profile(),
    )
    assert "The exact response you receive, including the HTTP status" in draft.body


def test_an_unknown_environment_carries_both_commands(library, settings):
    output = _with(environment="unknown", environment_quote="")
    grounding = check(output, library.knowledge, PARTNER)
    draft = composer.render(
        output, grounding, library, subject="s",
        staging=settings.staging_profile(), production=settings.production_profile(),
    )
    assert "on UAT (staging)" in draft.body and "on production" in draft.body


# -- 5. the version lock -------------------------------------------------------
def test_a_different_mcp_bundle_composes_nothing(tmp_path, library, settings):
    calls: list = []
    runner = _runner(tmp_path, PAN_ANSWER, calls, version="deadbeef")
    thread = Thread(thread_id="t", subject="PAN", messages=(Message(message_id="m", body="hi"),))
    composition = composer.compose(
        runner, library, thread,
        staging=settings.staging_profile(), production=settings.production_profile(),
    )
    assert not composition.result.ok
    assert "deadbeef" in composition.result.failed_reason
    assert calls == [], "Claude must not even be started"


# -- 6. end to end ------------------------------------------------------------
NO_URL_TICKET = """From: partner@example.com
Message-ID: <q@partner.example.com>
Subject: PAN Advanced on UAT says a parameter is missing

Hi team, we are on UAT and PAN Advanced keeps saying a parameter is missing for
initiator 9999999999. What should we send?
"""

WHITELIST_TICKET = """From: partner@example.com
Message-ID: <w@partner.example.com>
Subject: Confirm IP Whitelisting and Active Services

Hi team, please confirm our server IP is whitelisted and which services are active.
"""


def _orchestrator(tmp_path, real_registry, settings, library, structured, *, armed=True, ticket=NO_URL_TICKET):
    inbox = tmp_path / "inbox"
    inbox.mkdir(exist_ok=True)
    (inbox / "T1.txt").write_text(ticket, encoding="utf-8")
    return Orchestrator(
        provider=FilesystemProvider(inbox, sent=tmp_path / "sent"),
        registry=real_registry,
        profile=settings.staging_profile(),
        settings=settings,
        llm=NullLLMProvider(),
        send_replies=armed,
        state=StateStore(tmp_path / "state.sqlite3"),
        composer=_runner(tmp_path, structured),
        compose_library=library,
        send_composed_answers=armed,
    )


def _sent(tmp_path) -> list[str]:
    return [p.read_text() for p in sorted((tmp_path / "sent").glob("*.sent.txt"))]


def test_a_refused_question_gets_a_quoted_answer(tmp_path, real_registry, settings, library):
    orchestrator = _orchestrator(tmp_path, real_registry, settings, library, PAN_ANSWER)
    outcome = orchestrator.process("T1")
    assert outcome.outcome == "sent", (outcome.outcome, outcome.detail)
    assert outcome.draft.source == "composed"
    sent = _sent(tmp_path)
    assert len(sent) == 1 and "Registered mobile number of the API user" in sent[0]
    rows = orchestrator.state.compositions("T1")
    assert len(rows) == 1 and rows[0]["decision"] == "SEND_ALLOWED"
    again = orchestrator.process("T1")
    assert again.outcome == "skipped_duplicate"
    assert len(_sent(tmp_path)) == 1


def test_an_answer_about_another_api_is_held(tmp_path, real_registry, settings, library):
    """The rack case of 2026-10-08: IP whitelisting answered about bank verification."""
    bank = {
        **PAN_ANSWER,
        "endpoint_slug": "bank-account-verification",
        "environment": "unknown",
        "environment_quote": "",
        "points": [
            {
                "ref": "api:bank-account-verification:summary",
                "quote": library.knowledge.units["api:bank-account-verification:summary"].text[:60],
            }
        ],
    }
    orchestrator = _orchestrator(
        tmp_path, real_registry, settings, library, bank, ticket=WHITELIST_TICKET
    )
    outcome = orchestrator.process("T1")
    assert outcome.outcome != "sent"
    assert _sent(tmp_path) == []
    rows = orchestrator.state.compositions("T1")
    assert all(row["decision"] != "SEND_ALLOWED" for row in rows)


def test_unarmed_it_composes_and_sends_nothing(tmp_path, real_registry, settings, library):
    orchestrator = _orchestrator(
        tmp_path, real_registry, settings, library, PAN_ANSWER, armed=False
    )
    outcome = orchestrator.process("T1")
    assert outcome.outcome == "composed_not_armed"
    assert _sent(tmp_path) == []


def test_an_answer_held_unarmed_goes_once_composed_sending_is_armed(
    tmp_path, real_registry, settings, library
):
    """Rack, 1a1255a6502d418b: composed while SEND_COMPOSED_ANSWERS was off, the
    refusal row made every later run a duplicate, so it never went once armed."""
    unarmed = _orchestrator(tmp_path, real_registry, settings, library, PAN_ANSWER, armed=False)
    assert unarmed.process("T1").outcome == "composed_not_armed"
    still_off = replace(unarmed, send_replies=True)
    assert still_off.process("T1").outcome == "skipped_duplicate"
    armed = replace(unarmed, send_replies=True, send_composed_answers=True)
    outcome = armed.process("T1")
    assert outcome.outcome == "sent", (outcome.outcome, outcome.detail)
    assert len(_sent(tmp_path)) == 1
    assert armed.process("T1").outcome == "skipped_duplicate"
    assert len(_sent(tmp_path)) == 1


def test_a_held_composed_answer_tells_staff():
    from app.pipeline import escalation

    assert "composed_not_armed" in escalation.ISSUE_OF
    assert "composed_not_armed" not in escalation.NOT_ESCALATED


def test_our_end_sends_nothing(tmp_path, real_registry, settings, library):
    structured = _with(verdict="our_end", our_end_reason="service not activated")
    orchestrator = _orchestrator(tmp_path, real_registry, settings, library, structured)
    outcome = orchestrator.process("T1")
    assert outcome.outcome != "sent"
    rows = orchestrator.state.compositions("T1")
    assert rows[0]["decision"] == "SEND_BLOCKED_COMPOSED_UNGROUNDED"


def test_a_paraphrased_answer_sends_nothing(tmp_path, real_registry, settings, library):
    structured = _with(points=[{"ref": "api:pan-advanced:param:initiator_id", "quote": "your registered phone number"}])
    orchestrator = _orchestrator(tmp_path, real_registry, settings, library, structured)
    outcome = orchestrator.process("T1")
    assert outcome.outcome != "sent"
    assert _sent(tmp_path) == []


def test_the_budget_stops_composing(tmp_path, real_registry, settings, library):
    orchestrator = _orchestrator(tmp_path, real_registry, settings, library, PAN_ANSWER)
    orchestrator.compose_budget.limit = 0
    outcome = orchestrator.process("T1")
    assert outcome.outcome != "sent"
    assert orchestrator.state.compositions("T1") == []


@pytest.mark.parametrize("verdict", ["not_api", "our_end"])
def test_a_quiet_verdict_also_stops_the_ask(tmp_path, real_registry, settings, library, verdict):
    orchestrator = _orchestrator(
        tmp_path, real_registry, settings, library, _with(verdict=verdict)
    )
    from dataclasses import replace

    orchestrator = replace(orchestrator, send_information_requests=True)
    outcome = orchestrator.process("T1")
    assert not outcome.outcome.startswith("information_")
    assert "no ask" in outcome.detail
    assert _sent(tmp_path) == []


def test_the_topic_check_itself(tmp_path, real_registry, settings, library):
    """Decided from the thread by `issue_category`, never by the model."""
    from app.domain.models import NormalizedRequest

    orchestrator = _orchestrator(tmp_path, real_registry, settings, library, PAN_ANSWER)
    context = SimpleNamespace(request=NormalizedRequest())

    def thread(subject: str) -> Thread:
        return Thread("T", messages=(Message("m", sender="p@x.in", body="Hello team"),), subject=subject)

    plans = thread("Recharge Plans API – Lower Value Plans Missing")
    assert orchestrator._composed_on_topic(plans, context, "bbps-recharge-plans")[0]
    held, why = orchestrator._composed_on_topic(plans, context, "bank-account-verification")
    assert not held and "BBPS" in why

    # A URL names the API: the same product is on topic, another product is not.
    fetch = SimpleNamespace(
        request=NormalizedRequest(url="https://api.eko.in:25002/ekoicici/v3/customer/payment/bbps/bill", method="GET")
    )
    assert orchestrator._composed_on_topic(thread("help"), fetch, "bbps-get-operator-parameters")[0]
    assert not orchestrator._composed_on_topic(thread("help"), fetch, "pan-advanced")[0]

    # Nothing names an API: nothing to answer about.
    assert not orchestrator._composed_on_topic(thread("hello"), context, "pan-advanced")[0]
