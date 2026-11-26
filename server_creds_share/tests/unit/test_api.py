"""API tests, with the pipeline injected so no credential or network is needed.

The load-bearing tests here are the negative ones: that no response body can carry a fingerprint,
a draft id, or a rendered credential.
"""

from __future__ import annotations

from typing import Any

import pytest
from fastapi.testclient import TestClient

from eko_provision.api import create_app
from eko_provision.config import Config
from eko_provision.intake import IntakeLedger
from eko_provision.intake import Outcome as IntakeOutcome
from eko_provision.models import IncomingMessage, Stage
from eko_provision.pipeline import Outcome, Result
from eko_provision.state import StateStore, fingerprint

CSP = "37728001"
USER_KEY = "9f8e7d6c5b4a39281706f5e4d3c2b1a0"


class FakePipeline:
    def __init__(self, outcomes: list[Outcome] | None = None) -> None:
        self.outcomes = outcomes or [Outcome(Result.COMPLETED, "msg-1", CSP)]
        self.calls: list[tuple[str, Any]] = []

    def run_once(self, *, dry_run: bool | None = None) -> list[Outcome]:
        self.calls.append(("run_once", dry_run))
        return self.outcomes

    def process(self, message_id: str, *, dry_run: bool | None = None) -> Outcome:
        self.calls.append(("process", (message_id, dry_run)))
        return self.outcomes[0]


@pytest.fixture
def env(valid_env: dict[str, str], tmp_path) -> dict[str, str]:  # type: ignore[no-untyped-def]
    valid_env["STATE_DB_PATH"] = str(tmp_path / "state.sqlite3")
    valid_env["INTAKE_DB_PATH"] = str(tmp_path / "intake.sqlite3")
    valid_env["GMAIL_TOKEN_PATH"] = str(tmp_path / "token.json")
    return valid_env


@pytest.fixture
def cfg_with_state(env: dict[str, str]) -> Config:
    return Config.load(env=env)


@pytest.fixture
def populated(cfg_with_state: Config) -> StateStore:
    """A store carrying one completed request, with fingerprints and draft ids set."""
    store = StateStore(cfg_with_state.pipeline.state_db_path)
    message = IncomingMessage(
        message_id="msg-1",
        thread_id="thread-1",
        rfc822_message_id="<abc@x>",
        from_addr="onboarding.teamsupport@eko.co.in",  # type: ignore[arg-type]
        subject="s",
        body_text="b",
    )
    store.begin(CSP, message)
    store.advance(CSP, Stage.PARSED)
    store.advance(CSP, Stage.DB_RESOLVED)
    store.advance(
        CSP,
        Stage.ACCOUNT_CREATED,
        account_path="created",
        threescale_account_id="acct-1",
        threescale_application_id="app-1",
        password_fingerprint=fingerprint("the-generated-password"),
    )
    store.advance(CSP, Stage.APP_ACCEPTED)
    store.advance(CSP, Stage.WHITELISTED)
    store.advance(CSP, Stage.KEY_HARVESTED, user_key_fingerprint=fingerprint(USER_KEY))
    store.advance(CSP, Stage.CREDS_SENT, credentials_draft_id="draft-1")
    store.advance(CSP, Stage.COMPLETED, reply_draft_id="draft-2")
    return store


def _client(cfg: Config, pipeline: FakePipeline | None = None) -> TestClient:
    return TestClient(create_app(cfg, pipeline))  # type: ignore[arg-type]


# -- health -------------------------------------------------------------------------------------


def test_health_is_degraded_without_a_token(cfg_with_state: Config) -> None:
    body = _client(cfg_with_state).get("/health").json()
    assert body["status"] == "degraded"
    assert body["gmail_token_present"] is False


def test_health_reports_the_creation_gate(cfg_with_state: Config) -> None:
    """An operator should be able to see at a glance whether a run could create an account."""
    body = _client(cfg_with_state).get("/health").json()
    assert body["account_creation_enabled"] is False


def test_health_is_ok_with_a_token(env: dict[str, str], tmp_path) -> None:  # type: ignore[no-untyped-def]
    (tmp_path / "token.json").write_text("{}", encoding="utf-8")
    body = _client(Config.load(env=env)).get("/health").json()
    assert body["status"] == "ok"
    assert body["unparsed_count"] == 0


def test_health_is_degraded_by_a_mail_nobody_can_read(
    env: dict[str, str], tmp_path
) -> None:  # type: ignore[no-untyped-def]
    """The alarm for the failure that had no alarm.

    An unreadable approval mail has NO request row -- no CSP code means nothing to key one on --
    so before the ledger, `/health` was indistinguishable from a quiet week. This is the one
    ledger state that degrades health, and it is why `unparsed` and `ignored` are separate
    outcomes: most mail from the approval sender is not an approval, and counting those would put
    this permanently red.
    """
    (tmp_path / "token.json").write_text("{}", encoding="utf-8")
    cfg = Config.load(env=env)
    ledger = IntakeLedger(cfg.pipeline.intake_db_path)
    ledger.record("msg-lost", outcome=IntakeOutcome.UNPARSED, reason="no_csp_code")

    body = _client(cfg).get("/health").json()
    assert body["unparsed_count"] == 1
    assert body["status"] == "degraded"

    ledger.resolve("msg-lost", note="sent by hand")
    after = _client(cfg).get("/health").json()
    assert after["unparsed_count"] == 0
    assert after["status"] == "ok"


def test_ordinary_noise_does_not_degrade_health(
    env: dict[str, str], tmp_path
) -> None:  # type: ignore[no-untyped-def]
    """A health signal that is red every week stops being read within a fortnight."""
    (tmp_path / "token.json").write_text("{}", encoding="utf-8")
    cfg = Config.load(env=env)
    IntakeLedger(cfg.pipeline.intake_db_path).record(
        "msg-noise", outcome=IntakeOutcome.IGNORED, reason="structure_mismatch"
    )

    body = _client(cfg).get("/health").json()
    assert body["unparsed_count"] == 0
    assert body["status"] == "ok"


# -- listing ------------------------------------------------------------------------------------


def test_requests_is_empty_without_a_store(cfg_with_state: Config) -> None:
    assert _client(cfg_with_state).get("/requests").json() == []


def test_requests_lists_the_row(cfg_with_state: Config, populated: StateStore) -> None:
    body = _client(cfg_with_state).get("/requests").json()
    assert len(body) == 1
    assert body[0]["csp_code"] == CSP
    assert body[0]["stage"] == "COMPLETED"


def test_requests_filters_by_stage(cfg_with_state: Config, populated: StateStore) -> None:
    client = _client(cfg_with_state)
    assert len(client.get("/requests", params={"stage": "COMPLETED"}).json()) == 1
    assert client.get("/requests", params={"stage": "FAILED"}).json() == []


def test_unknown_stage_is_rejected(cfg_with_state: Config, populated: StateStore) -> None:
    assert _client(cfg_with_state).get("/requests", params={"stage": "NONSENSE"}).status_code == 422


def test_detail_includes_transitions(cfg_with_state: Config, populated: StateStore) -> None:
    body = _client(cfg_with_state).get(f"/requests/{CSP}").json()
    assert [t["to_stage"] for t in body["transitions"]][:3] == ["NEW", "PARSED", "DB_RESOLVED"]
    assert body["threescale_account_id"] == "acct-1"


def test_detail_404_for_unknown_code(cfg_with_state: Config, populated: StateStore) -> None:
    assert _client(cfg_with_state).get("/requests/00000000").status_code == 404


def test_detail_404_without_a_store(cfg_with_state: Config) -> None:
    assert _client(cfg_with_state).get(f"/requests/{CSP}").status_code == 404


# -- the load-bearing negatives -----------------------------------------------------------------


def test_no_fingerprint_is_ever_exposed(cfg_with_state: Config, populated: StateStore) -> None:
    """Not reversible, but publishing one lets a caller confirm a guess."""
    client = _client(cfg_with_state)
    bodies = [client.get("/requests").text, client.get(f"/requests/{CSP}").text]
    for body in bodies:
        assert fingerprint(USER_KEY) not in body
        assert fingerprint("the-generated-password") not in body
        assert "fingerprint" not in body


def test_draft_ids_are_reduced_to_booleans(cfg_with_state: Config, populated: StateStore) -> None:
    """Whether a draft exists is the operational question; the id is a handle into a mailbox."""
    body = _client(cfg_with_state).get(f"/requests/{CSP}").json()
    assert body["has_credentials_draft"] is True
    assert body["has_reply_draft"] is True
    assert "draft-1" not in _client(cfg_with_state).get(f"/requests/{CSP}").text


def test_response_models_do_not_leak_new_state_columns(
    cfg_with_state: Config, populated: StateStore
) -> None:
    """Fields are listed explicitly, so a column added to the table cannot leak by default."""
    from eko_provision.api import RequestDetail
    from eko_provision.state import RequestRow

    exposed = set(RequestDetail.model_fields)
    stored = set(RequestRow.model_fields)
    assert not (exposed & {"password_fingerprint", "user_key_fingerprint"})
    # A message id is a handle into a real mailbox, so the send state is exposed as a boolean too
    # -- "did it go out" is the operational question, and the id itself answers nothing extra.
    assert not (exposed & {"credentials_message_id", "reply_message_id"})
    # every exposed field either exists on the row or is a derived boolean/list we chose
    derived = {
        "has_credentials_draft",
        "has_reply_draft",
        "credentials_sent",
        "reply_sent",
        "transitions",
    }
    assert exposed - stored == derived


# -- /run ---------------------------------------------------------------------------------------


@pytest.fixture
def cfg_run_allowed(env: dict[str, str]) -> Config:
    """``API_ALLOW_RUN_TRIGGER=1`` -- the only configuration in which a non-dry ``/run`` runs."""
    return Config.load(env={**env, "API_ALLOW_RUN_TRIGGER": "1"})


def test_run_triggers_a_poll_cycle(cfg_run_allowed: Config) -> None:
    pipeline = FakePipeline()
    body = _client(cfg_run_allowed, pipeline).post("/run").json()
    assert body[0]["result"] == "COMPLETED"
    assert pipeline.calls == [("run_once", False)]


@pytest.mark.parametrize("params", [{}, {"message_id": "msg-42"}])
def test_a_real_run_is_refused_while_the_trigger_gate_is_shut(
    cfg_with_state: Config, params: dict[str, str]
) -> None:
    """The legacy route honours the gate ``POST /api/v1/runs`` does.

    It had none: with ``JWT_SECRET`` empty, as on the rack, anyone who could reach the port started
    a non-dry in-process run, and each one spent an attempt on every pending approval -- three
    presses parked them all. The pipeline is never even built.
    """
    assert cfg_with_state.api.allow_run_trigger is False
    pipeline = FakePipeline()
    response = _client(cfg_with_state, pipeline).post("/run", params=params)
    assert response.status_code == 403
    assert "API_ALLOW_RUN_TRIGGER" in response.json()["detail"]
    assert pipeline.calls == []


def test_a_dry_run_is_still_allowed_with_the_gate_shut(cfg_with_state: Config) -> None:
    """A dry run writes no provisioning state, so it is the free thing and needs no gate."""
    pipeline = FakePipeline([Outcome(Result.DRY_RUN, "msg-1", CSP)])
    response = _client(cfg_with_state, pipeline).post("/run", params={"dry_run": "true"})
    assert response.status_code == 200
    assert pipeline.calls == [("run_once", True)]


def test_a_real_run_refuses_while_the_run_lock_is_held(cfg_run_allowed: Config) -> None:
    """In-process, so it has to take the cron's lock itself or land on top of a scheduled run."""
    from eko_provision.runlock import hold_run_lock

    pipeline = FakePipeline()
    with hold_run_lock(cfg_run_allowed.pipeline.state_db_path) as acquired:
        assert acquired
        response = _client(cfg_run_allowed, pipeline).post("/run")
    assert response.status_code == 409
    assert pipeline.calls == []


def test_run_passes_dry_run_through(cfg_with_state: Config) -> None:
    pipeline = FakePipeline([Outcome(Result.DRY_RUN, "msg-1", CSP)])
    _client(cfg_with_state, pipeline).post("/run", params={"dry_run": "true"})
    assert pipeline.calls == [("run_once", True)]


def test_run_can_target_one_message(cfg_run_allowed: Config) -> None:
    pipeline = FakePipeline()
    _client(cfg_run_allowed, pipeline).post("/run", params={"message_id": "msg-42"})
    assert pipeline.calls == [("process", ("msg-42", False))]


def test_run_never_returns_the_dry_run_plan(cfg_with_state: Config) -> None:
    """A masked plan is still a rendered credential email; the CLI is the place to read one."""
    from eko_provision.pipeline import DryRunPlan

    plan = DryRunPlan(
        csp_code=CSP,
        username="SHARVIN.GAURAV",
        org_name="Org",
        initiator_id_masked="****2281",
        authenticator_masked="****5555",
        credential_email="p@example.com",
        credentials_subject="Production Credentials for Eko API",
        indian_ips=(),
        reply_to=("a@b.com",),
        reply_cc=(),
        reply_subject="Re: x",
        account_action="would create",
        credentials_preview=("Developer Key: SECRET-LOOKING-VALUE",),
    )
    pipeline = FakePipeline([Outcome(Result.DRY_RUN, "msg-1", CSP, plan=plan)])
    text = _client(cfg_with_state, pipeline).post("/run", params={"dry_run": "true"}).text
    assert "SECRET-LOOKING-VALUE" not in text
    assert "credentials_preview" not in text


def test_run_reports_a_provision_error_as_503(cfg_run_allowed: Config) -> None:
    from eko_provision.errors import ProvisionError

    class Failing(FakePipeline):
        def run_once(self, *, dry_run: bool | None = None) -> list[Outcome]:
            raise ProvisionError("the tunnel could not be opened")

    response = _client(cfg_run_allowed, Failing()).post("/run")
    assert response.status_code == 503
    assert "tunnel" in response.json()["detail"]


def test_error_detail_is_scrubbed(cfg_run_allowed: Config) -> None:
    from eko_provision.errors import ProvisionError
    from eko_provision.redact import REDACTOR

    REDACTOR.register("SENTINEL-abcd-1234-LEAK")

    class Failing(FakePipeline):
        def run_once(self, *, dry_run: bool | None = None) -> list[Outcome]:
            raise ProvisionError("failed using SENTINEL-abcd-1234-LEAK")

    response = _client(cfg_run_allowed, Failing()).post("/run")
    # Not vacuous: the run must actually have failed, or a 403 would pass this trivially.
    assert response.status_code == 503
    assert "SENTINEL-abcd-1234-LEAK" not in response.text
_API_PACKAGE = "eko_provision.api"


def test_the_asgi_entry_point_is_callable() -> None:
    """``uvicorn PKG.api:app`` must hand uvicorn an ASGI app, not a module.

    **This failed in production shape and no test noticed.** The factory used to live in
    ``api/app.py``, and importing a submodule binds it on its parent package -- so
    ``getattr(api, "app")`` returned the *module*, the package's ``__getattr__`` was never reached,
    and every request died with ``TypeError: 'module' object is not callable``. An eager
    ``app = create_app()`` had been masking it by overwriting the binding; the moment that went
    lazy, the entry point broke. The whole suite stayed green because every other test imports
    ``create_app`` directly and none of them goes through the name uvicorn actually reads.

    So this asserts on the attribute uvicorn asks for, by the route uvicorn takes -- and it is the
    only test that does.
    """
    import importlib

    # Exactly what uvicorn does: import the module, then read the attribute.
    package = importlib.import_module(_API_PACKAGE)
    app = package.app

    import types

    assert not isinstance(app, types.ModuleType), (
        f"{_API_PACKAGE}:app resolves to a MODULE, so uvicorn would fail per request with "
        "\"TypeError: 'module' object is not callable\". A submodule is shadowing the attribute."
    )
    assert callable(app), f"{_API_PACKAGE}:app is not callable"
    # An ASGI3 application is `async def (scope, receive, send)`; FastAPI satisfies it.
    assert hasattr(app, "router"), "not a FastAPI application"
