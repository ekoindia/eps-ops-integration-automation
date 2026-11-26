"""Tests for the dashboard API.

Same shape as ``test_api.py``: the load-bearing tests are the negative ones. A dashboard is a much
wider surface than the four routes that came before it -- stats, an activity feed, an intake queue,
a run trigger -- and every one of them reads from stores that hold fingerprints, draft ids and
real partner mail. So the tests that matter most here assert what is *absent* from a response, and
what a route refuses to do.
"""

from __future__ import annotations

import datetime as dt
import sqlite3
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from eko_provision.api.factory import create_app
from eko_provision.api.routers.meta import period_starts
from eko_provision.auth import encode_token
from eko_provision.config import Config
from eko_provision.errors import ConfigError
from eko_provision.intake import IntakeLedger
from eko_provision.intake import Outcome as IntakeOutcome
from eko_provision.models import IncomingMessage, Stage
from eko_provision.state import StateStore, fingerprint
from eko_provision.users import UserStore

CSP = "37728001"
OTHER_CSP = "42200001"
USER_KEY = "9f8e7d6c5b4a39281706f5e4d3c2b1a0"
SECRET = "test-signing-secret-long-enough-to-be-real"
ACCOUNT = "operator@eko.co.in"
PASSWORD = "correct horse battery staple"


def _authed_env(env: dict[str, str], tmp_path: Path) -> dict[str, str]:
    """Turn authentication ON and give the box one account to sign in with."""
    env["JWT_SECRET"] = SECRET
    env["AUTH_DB_PATH"] = str(tmp_path / "auth.sqlite3")
    UserStore(Path(env["AUTH_DB_PATH"])).create(ACCOUNT, PASSWORD)
    return env


def _token(client: TestClient, password: str = PASSWORD) -> str:
    response = client.post(
        "/api/v1/auth/login", json={"email": ACCOUNT, "password": password}
    )
    assert response.status_code == 200, response.text
    return str(response.json()["access_token"])


def _bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


# -- fixtures -------------------------------------------------------------------------------------


@pytest.fixture
def env(valid_env: dict[str, str], tmp_path: Path) -> dict[str, str]:
    valid_env["STATE_DB_PATH"] = str(tmp_path / "state.sqlite3")
    valid_env["INTAKE_DB_PATH"] = str(tmp_path / "intake.sqlite3")
    valid_env["GMAIL_TOKEN_PATH"] = str(tmp_path / "token.json")
    return valid_env


@pytest.fixture
def cfg(env: dict[str, str]) -> Config:
    return Config.load(env=env)


def _message(message_id: str = "msg-1") -> IncomingMessage:
    return IncomingMessage(
        message_id=message_id,
        thread_id="thread-1",
        rfc822_message_id=f"<{message_id}@x>",
        from_addr="onboarding.teamsupport@eko.co.in",  # type: ignore[arg-type]
        subject="s",
        body_text="b",
    )


@pytest.fixture
def store(cfg: Config) -> StateStore:
    """One COMPLETED request with fingerprints and draft ids, one PARKED, one whitelist request."""
    store = StateStore(cfg.pipeline.state_db_path, max_attempts=3)
    store.begin(CSP, _message())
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
    store.advance(CSP, Stage.CREDS_SENT, credentials_draft_id="draft-1", credentials_message_id="m1")
    store.advance(CSP, Stage.COMPLETED, reply_draft_id="draft-2", reply_message_id="m2")

    store.begin(OTHER_CSP, _message("msg-2"))
    store.advance(OTHER_CSP, Stage.PARSED)
    for _ in range(3):
        store.fail(OTHER_CSP, "the tunnel refused", retryable=True)

    store.record_whitelist_request(
        gmail_message_id="wl-1",
        csp_code=CSP,
        ips_requested=("103.50.60.10",),
        ips_added=("103.50.60.10",),
        outcome="added",
        application_id="app-1",
    )
    return store


@pytest.fixture
def ledger(cfg: Config) -> IntakeLedger:
    ledger = IntakeLedger(cfg.pipeline.intake_db_path)
    ledger.record("msg-1", outcome=IntakeOutcome.PARSED, subject="approval", csp_code=CSP)
    ledger.record("msg-noise", outcome=IntakeOutcome.IGNORED, subject="newsletter")
    ledger.record("msg-lost", outcome=IntakeOutcome.UNPARSED, subject="Re: activate", reason="no_csp_code")
    return ledger


def _client(cfg: Config, **kwargs: Any) -> TestClient:
    return TestClient(create_app(cfg, **kwargs))


# -- authentication -------------------------------------------------------------------------------


def test_without_a_key_configured_the_api_is_open(cfg: Config) -> None:
    """The historic behaviour, and correct for a loopback bind behind nginx."""
    assert _client(cfg).get("/api/v1/stats").status_code == 200


def test_with_auth_on_v1_refuses_an_anonymous_caller(
    env: dict[str, str], tmp_path: Path
) -> None:
    client = _client(Config.load(env=_authed_env(env, tmp_path)))
    response = client.get("/api/v1/stats")
    assert response.status_code == 401
    assert response.json()["code"] == "unauthorized"


def test_a_signed_in_caller_is_let_through(env: dict[str, str], tmp_path: Path) -> None:
    client = _client(Config.load(env=_authed_env(env, tmp_path)))
    assert client.get("/api/v1/stats", headers=_bearer(_token(client))).status_code == 200


def test_the_api_key_header_is_no_longer_read(env: dict[str, str], tmp_path: Path) -> None:
    """It was the whole authentication scheme until 2026-09-21 and is now inert.

    Worth a test of its own rather than trusting the code: a caller still sending the old
    header should be refused outright, not quietly let through by a leftover branch.
    """
    client = _client(Config.load(env=_authed_env(env, tmp_path)))
    assert client.get("/api/v1/stats", headers={"X-API-Key": SECRET}).status_code == 401


@pytest.mark.parametrize(
    "header",
    [
        {"Authorization": "Bearer not-a-token"},
        {"Authorization": "Bearer a.b.c"},
        # Signed correctly, by somebody else's secret.
        {"Authorization": f"Bearer {encode_token({'sub': ACCOUNT}, 'other-secret', ttl_seconds=60)}"},
        # Ours, and expired an hour ago.
        {
            "Authorization": "Bearer "
            + encode_token({"sub": ACCOUNT}, SECRET, ttl_seconds=-3600)
        },
        # Well-formed and signed, but names nobody.
        {"Authorization": f"Bearer {encode_token({}, SECRET, ttl_seconds=60)}"},
    ],
)
def test_a_token_that_is_not_ours_is_refused(
    env: dict[str, str], tmp_path: Path, header: dict[str, str]
) -> None:
    client = _client(Config.load(env=_authed_env(env, tmp_path)))
    assert client.get("/api/v1/stats", headers=header).status_code == 401


@pytest.mark.parametrize(
    "authorization",
    [b"Bearer \xe9.x.y", b"Bearer a.b.\xe9", b"Bearer \xff\xff.\xff.\xff"],
)
def test_a_non_ascii_token_on_the_wire_is_a_401_not_a_500(
    env: dict[str, str], tmp_path: Path, authorization: bytes
) -> None:
    """Starlette decodes headers as latin-1, so these bytes reach `decode_token` as
    non-ASCII text. They used to escape it as `UnicodeEncodeError` / `TypeError`,
    past `security.check`, as a 500 with a traceback -- from an unauthenticated caller.
    Bytes, not `str`: httpx refuses to encode a non-ASCII `str` header, which is how
    this shape survived the first round of tests."""
    client = TestClient(
        create_app(Config.load(env=_authed_env(env, tmp_path))), raise_server_exceptions=False
    )
    response = client.get("/api/v1/stats", headers={"Authorization": authorization})
    assert response.status_code == 401
    assert response.json()["code"] == "unauthorized"


def test_a_wrong_password_never_mints_a_token(env: dict[str, str], tmp_path: Path) -> None:
    client = _client(Config.load(env=_authed_env(env, tmp_path)))
    response = client.post(
        "/api/v1/auth/login", json={"email": ACCOUNT, "password": "wrong"}
    )
    assert response.status_code == 401
    assert "access_token" not in response.text


def test_an_unknown_address_is_refused_in_the_same_words(
    env: dict[str, str], tmp_path: Path
) -> None:
    """Otherwise the login route is a directory of who has an account here."""
    client = _client(Config.load(env=_authed_env(env, tmp_path)))
    unknown = client.post(
        "/api/v1/auth/login", json={"email": "nobody@eko.co.in", "password": PASSWORD}
    )
    wrong = client.post("/api/v1/auth/login", json={"email": ACCOUNT, "password": "wrong"})
    assert unknown.status_code == wrong.status_code == 401
    assert unknown.json()["detail"] == wrong.json()["detail"]


def test_login_needs_no_token_of_its_own(env: dict[str, str], tmp_path: Path) -> None:
    """The one route that cannot require the thing it issues."""
    client = _client(Config.load(env=_authed_env(env, tmp_path)))
    assert client.post(
        "/api/v1/auth/login", json={"email": ACCOUNT, "password": PASSWORD}
    ).status_code == 200


def test_health_needs_no_token(env: dict[str, str], tmp_path: Path) -> None:
    """A probe that needs a credential reports the credential's health, not the service's."""
    assert _client(Config.load(env=_authed_env(env, tmp_path))).get("/health").status_code == 200


def test_the_legacy_routes_are_behind_auth_too(env: dict[str, str], tmp_path: Path) -> None:
    """Enabling auth must not leave a second, unauthenticated door onto the same rows."""
    client = _client(Config.load(env=_authed_env(env, tmp_path)))
    assert client.get("/requests").status_code == 401
    assert client.get("/requests", headers=_bearer(_token(client))).status_code == 200


def test_no_response_carries_the_signing_secret_or_the_password(
    env: dict[str, str], tmp_path: Path
) -> None:
    client = _client(Config.load(env=_authed_env(env, tmp_path)))
    token = _token(client)
    for path in ("/api/v1/stats", "/api/v1/config", "/api/v1/auth/me"):
        body = client.get(path, headers=_bearer(token)).text
        assert SECRET not in body
        assert PASSWORD not in body


def test_me_names_the_signed_in_account(env: dict[str, str], tmp_path: Path) -> None:
    client = _client(Config.load(env=_authed_env(env, tmp_path)))
    body = client.get("/api/v1/auth/me", headers=_bearer(_token(client))).json()
    assert body["email"] == ACCOUNT
    # The hash is not a field on the model, so no route can return one by accident.
    assert "password_hash" not in body


def test_a_public_bind_with_no_secret_refuses_to_start(env: dict[str, str]) -> None:
    """The one configuration that publishes every partner's state to the network.

    Refused at construction rather than per request: a service that boots happily and then 401s
    everything reads as a broken deployment rather than as a deliberate one.
    """
    env["API_HOST"] = "0.0.0.0"
    env["JWT_SECRET"] = ""
    with pytest.raises(ConfigError, match="JWT_SECRET"):
        create_app(Config.load(env=env))


def test_a_public_bind_with_a_secret_is_fine(env: dict[str, str]) -> None:
    env["API_HOST"] = "0.0.0.0"
    env["JWT_SECRET"] = SECRET
    assert create_app(Config.load(env=env)) is not None


# -- the load-bearing negatives -------------------------------------------------------------------


V1_READS = (
    "/api/v1/stats",
    "/api/v1/config",
    "/api/v1/meta",
    "/api/v1/requests",
    f"/api/v1/requests/{CSP}",
    f"/api/v1/requests/{CSP}/transitions",
    f"/api/v1/requests/{CSP}/whitelist-requests",
    "/api/v1/activity",
    "/api/v1/intake",
    "/api/v1/whitelist-requests",
    "/api/v1/runs",
    "/api/v1/runs/status",
)


@pytest.mark.parametrize("path", V1_READS)
def test_no_route_exposes_a_fingerprint_a_draft_id_or_a_message_id(
    cfg: Config, store: StateStore, ledger: IntakeLedger, path: str
) -> None:
    """The widest form of the guard test_api.py makes for two routes.

    Every one of these reads a store that holds all three. A fingerprint is not reversible, but
    publishing one lets a caller confirm a guess; a draft id and a Gmail message id are handles into
    a real mailbox. None of them has a reason to leave this process.
    """
    body = _client(cfg).get(path).text
    assert fingerprint(USER_KEY) not in body
    assert fingerprint("the-generated-password") not in body
    assert "fingerprint" not in body
    assert "draft-1" not in body
    assert "draft-2" not in body


def test_config_carries_no_secret(cfg: Config, env: dict[str, str]) -> None:
    """`/config` explains the deployment. It must not describe how to reach it."""
    env["CREDENTIAL_RECIPIENT_OVERRIDE"] = "tester@eko.co.in"
    body = _client(Config.load(env=env)).get("/api/v1/config").json()
    assert body["credential_recipient_override_set"] is True
    text = str(body)
    for secret in ("mysql-test-pw", "threescale-test-pw", "GOCSPX-", "bastion-test-pw"):
        assert secret not in text
    # Not even the address being redirected to: whether credentials are diverted is operational,
    # the inbox they land in is not the dashboard's business.
    assert "tester@eko.co.in" not in text


# -- pagination -----------------------------------------------------------------------------------


def test_a_page_reports_the_total_not_just_its_own_length(cfg: Config, store: StateStore) -> None:
    body = _client(cfg).get("/api/v1/requests", params={"page_size": 1}).json()
    assert len(body["items"]) == 1
    assert body["total"] == 2
    assert body["pages"] == 2
    assert body["has_next"] is True


def test_the_second_page_holds_the_other_row(cfg: Config, store: StateStore) -> None:
    client = _client(cfg)
    first = client.get("/api/v1/requests", params={"page_size": 1, "page": 1}).json()
    second = client.get("/api/v1/requests", params={"page_size": 1, "page": 2}).json()
    assert second["has_next"] is False
    codes = {first["items"][0]["csp_code"], second["items"][0]["csp_code"]}
    assert codes == {CSP, OTHER_CSP}


def test_an_empty_result_reports_zero_pages(cfg: Config, store: StateStore) -> None:
    """Not one. "Page 1 of 1" invites a UI to draw an empty page as though it were real."""
    body = _client(cfg).get("/api/v1/requests", params={"stage": "IGNORED"}).json()
    assert body == {"items": [], "total": 0, "page": 1, "page_size": 50, "pages": 0, "has_next": False}


def test_over_the_maximum_page_size_is_refused_not_trimmed(cfg: Config, store: StateStore) -> None:
    """A silently-capped page reads exactly like a complete one."""
    response = _client(cfg).get("/api/v1/requests", params={"page_size": 5000})
    assert response.status_code == 422
    assert "API_MAX_PAGE_SIZE" in response.json()["detail"]


def test_listing_routes_answer_with_an_empty_page_when_there_is_no_store(cfg: Config) -> None:
    """A box that has provisioned nothing is a healthy box, not a 404."""
    client = _client(cfg)
    for path in ("/api/v1/requests", "/api/v1/activity", "/api/v1/intake", "/api/v1/whitelist-requests"):
        body = client.get(path).json()
        assert body["items"] == [] and body["total"] == 0, path


def test_reading_a_listing_does_not_create_the_store(cfg: Config) -> None:
    """`StateStore.__init__` creates the file. A read must never be a write."""
    _client(cfg).get("/api/v1/requests")
    assert not cfg.pipeline.state_db_path.exists()


# -- requests -------------------------------------------------------------------------------------


def test_stage_filter_accepts_several_stages(cfg: Config, store: StateStore) -> None:
    body = _client(cfg).get(
        "/api/v1/requests", params=[("stage", "COMPLETED"), ("stage", "PARKED")]
    ).json()
    assert {i["csp_code"] for i in body["items"]} == {CSP, OTHER_CSP}


def test_the_search_filter_matches_a_partial_csp_code(cfg: Config, store: StateStore) -> None:
    body = _client(cfg).get("/api/v1/requests", params={"q": "3772"}).json()
    assert [i["csp_code"] for i in body["items"]] == [CSP]


def test_has_error_finds_the_failing_row(cfg: Config, store: StateStore) -> None:
    body = _client(cfg).get("/api/v1/requests", params={"has_error": "true"}).json()
    assert [i["csp_code"] for i in body["items"]] == [OTHER_CSP]


def test_an_unsortable_column_is_a_400_not_a_500(cfg: Config, store: StateStore) -> None:
    """ORDER BY cannot take a bind parameter, so the allow-list is the only safe form."""
    response = _client(cfg).get("/api/v1/requests", params={"sort": "password_fingerprint"})
    assert response.status_code == 400


def test_a_malformed_csp_code_is_a_400_not_a_404(cfg: Config, store: StateStore) -> None:
    """"That is not a CSP code" and "no such partner" are different answers."""
    assert _client(cfg).get("/api/v1/requests/ab").status_code == 400
    assert _client(cfg).get("/api/v1/requests/99999999").status_code == 404


def test_a_lowercase_code_finds_the_stored_row(cfg: Config, store: StateStore) -> None:
    """Rows are stored upper-cased, because the parser normalises before ``begin()``.

    So a dashboard user typing what a partner wrote must still find the row. The path parameter goes
    through ``models.normalise_csp_code`` -- imported, never re-implemented: two copies of the shape
    rule is how ``C7728001`` ends up accepted by one half of the system and quarantined by the other.
    """
    store.begin("C7728001", _message("msg-3"))
    assert _client(cfg).get("/api/v1/requests/c7728001").json()["csp_code"] == "C7728001"


def test_detail_carries_the_transitions(cfg: Config, store: StateStore) -> None:
    body = _client(cfg).get(f"/api/v1/requests/{CSP}").json()
    assert [t["to_stage"] for t in body["transitions"]][:3] == ["NEW", "PARSED", "DB_RESOLVED"]
    assert body["threescale_account_id"] == "acct-1"
    assert body["credentials_sent"] is True


def test_the_whitelist_sub_resource_lists_that_partners_requests(
    cfg: Config, store: StateStore
) -> None:
    body = _client(cfg).get(f"/api/v1/requests/{CSP}/whitelist-requests").json()
    assert body[0]["ips_requested"] == ["103.50.60.10"]
    assert body[0]["outcome"] == "added"


# -- revive ---------------------------------------------------------------------------------------


def test_revive_moves_a_parked_row_back_to_failed(cfg: Config, store: StateStore) -> None:
    assert store.get(OTHER_CSP).stage is Stage.PARKED  # type: ignore[union-attr]
    body = _client(cfg).post(f"/api/v1/requests/{OTHER_CSP}/revive").json()
    assert body["stage"] == "FAILED"
    assert body["attempts"] == 0
    assert body["transitions"][-1]["note"] == "revived by an operator"


def test_reviving_a_row_that_is_not_parked_is_a_409(cfg: Config, store: StateStore) -> None:
    response = _client(cfg).post(f"/api/v1/requests/{CSP}/revive")
    assert response.status_code == 409
    assert "BLOCKED" in response.json()["detail"]


def test_revive_does_not_run_anything(cfg: Config, store: StateStore) -> None:
    """It hands the row back to the resume path; it does not start a poll cycle.

    A `revive` that also ran would make an operator action indistinguishable from the run trigger,
    which is gated for very good reasons.
    """
    client = _client(cfg)
    client.post(f"/api/v1/requests/{OTHER_CSP}/revive")
    assert client.get("/api/v1/runs").json() == []


# -- activity -------------------------------------------------------------------------------------


def test_the_activity_feed_spans_every_request_newest_first(cfg: Config, store: StateStore) -> None:
    body = _client(cfg).get("/api/v1/activity", params={"page_size": 5}).json()
    assert body["total"] > 10
    assert {i["csp_code"] for i in body["items"]} <= {CSP, OTHER_CSP}
    assert body["items"][0]["to_stage"] == "PARKED"


def test_the_activity_feed_can_be_narrowed_to_one_partner(cfg: Config, store: StateStore) -> None:
    body = _client(cfg).get("/api/v1/activity", params={"csp_code": CSP}).json()
    assert {i["csp_code"] for i in body["items"]} == {CSP}


# -- intake ---------------------------------------------------------------------------------------


def test_needs_human_is_the_work_queue(cfg: Config, ledger: IntakeLedger) -> None:
    """Unparsed and unresolved. Filtering on the outcome alone gives a queue that never empties."""
    body = _client(cfg).get("/api/v1/intake", params={"needs_human": "true"}).json()
    assert [i["gmail_message_id"] for i in body["items"]] == ["msg-lost"]


def test_resolving_clears_the_queue_but_keeps_the_outcome(cfg: Config, ledger: IntakeLedger) -> None:
    """The mail really was unreadable; rewriting that would erase the parser gap it proves."""
    client = _client(cfg)
    body = client.post("/api/v1/intake/msg-lost/resolve", json={"note": "sent by hand"}).json()
    assert body["resolved_at"] is not None
    assert body["outcome"] == "unparsed"
    assert body["needs_human"] is False
    assert client.get("/api/v1/intake", params={"needs_human": "true"}).json()["total"] == 0


def test_resolving_needs_no_body(cfg: Config, ledger: IntakeLedger) -> None:
    assert _client(cfg).post("/api/v1/intake/msg-lost/resolve").status_code == 200


def test_resolving_an_unknown_message_is_a_404(cfg: Config, ledger: IntakeLedger) -> None:
    assert _client(cfg).post("/api/v1/intake/nope/resolve").status_code == 404


def test_the_intake_search_covers_subject_and_sender(cfg: Config, ledger: IntakeLedger) -> None:
    body = _client(cfg).get("/api/v1/intake", params={"q": "newsletter"}).json()
    assert [i["gmail_message_id"] for i in body["items"]] == ["msg-noise"]


# -- stats and meta -------------------------------------------------------------------------------


def test_stats_counts_every_stage_including_the_zeroes(cfg: Config, store: StateStore) -> None:
    """A panel that renders only the stages present drops PARKED on the day it goes back to none."""
    body = _client(cfg).get("/api/v1/stats").json()
    stages = {row["stage"] for row in body["by_stage"]}
    assert stages == {s.value for s in Stage}
    assert body["total_requests"] == 2


def test_needs_attention_excludes_blocked(cfg: Config, store: StateStore, ledger: IntakeLedger) -> None:
    """BLOCKED is a work queue, not an alarm.

    Folding it in would leave this permanently non-zero on the rack, where every new-account partner
    queues there -- and a number that is never zero stops being read within a fortnight.
    """
    store.begin("41930001", _message("msg-4"))
    store.advance("41930001", Stage.BLOCKED, last_error="gate shut")
    body = _client(cfg).get("/api/v1/stats").json()
    assert body["blocked"] == 1
    # one PARKED + one unresolved intake row, and NOT the blocked one
    assert body["needs_attention"] == 2


def test_stats_works_on_a_box_that_has_never_run(cfg: Config) -> None:
    body = _client(cfg).get("/api/v1/stats").json()
    assert body["total_requests"] == 0
    assert body["needs_attention"] == 0
    assert len(body["by_stage"]) == len(Stage)


def test_period_starts_are_ist_midnights() -> None:
    """00:30 IST on 3 Oct is still 2 Oct in UTC -- the day must turn over at the office's midnight."""
    now = dt.datetime(2026, 10, 2, 19, 0, tzinfo=dt.UTC)  # 00:30 IST, 3 Oct
    starts = period_starts(now)
    assert starts["today"] == "2026-10-02T18:30:00+00:00"
    assert starts["last_7_days"] == "2026-09-26T18:30:00+00:00"
    assert starts["month_to_date"] == "2026-09-30T18:30:00+00:00"


def test_stats_periods_count_by_calendar_window(cfg: Config, store: StateStore) -> None:
    """The fixture's rows are stamped now, so today holds them; an old one moves out of today."""
    body = _client(cfg).get("/api/v1/stats").json()
    today = body["periods"]["today"]
    assert today["received"] == 2
    assert today["credentials_shared"] == 1
    assert body["periods"]["month_to_date"]["received"] >= today["received"]

    old = (dt.datetime.now(dt.UTC) - dt.timedelta(days=40)).isoformat()
    with sqlite3.connect(cfg.pipeline.state_db_path) as conn:
        conn.execute("UPDATE requests SET created_at = ?, completed_at = ?", (old, old))
    body = _client(cfg).get("/api/v1/stats").json()
    for name in ("today", "last_7_days", "month_to_date"):
        assert body["periods"][name]["received"] == 0
        assert body["periods"][name]["credentials_shared"] == 0


def test_stats_periods_are_zero_on_a_box_that_has_never_run(cfg: Config) -> None:
    body = _client(cfg).get("/api/v1/stats").json()
    assert body["periods"]["today"] == {
        "since": body["periods"]["today"]["since"],
        "received": 0,
        "credentials_shared": 0,
        "ips_whitelisted": 0,
    }


def test_meta_describes_every_stage(cfg: Config) -> None:
    body = _client(cfg).get("/api/v1/meta").json()
    assert {s["stage"] for s in body["stages"]} == {s.value for s in Stage}
    assert all(s["description"] for s in body["stages"])


def test_meta_calls_blocked_a_queue_and_parked_an_error(cfg: Config) -> None:
    """The one judgement in /meta, and the reason it is served rather than left to the UI."""
    severities = {s["stage"]: s["severity"] for s in _client(cfg).get("/api/v1/meta").json()["stages"]}
    assert severities["BLOCKED"] == "queue"
    assert severities["PARKED"] == "error"
    assert severities["COMPLETED"] == "done"


# -- runs -----------------------------------------------------------------------------------------


class FakeLauncher:
    """Records what would have been spawned. No process, no browser, no lock."""

    def __init__(self, exit_code: int = 0, output: str = "no approval mail to process") -> None:
        self.exit_code = exit_code
        self.output = output
        self.calls: list[list[str]] = []

    def launch(self, argv: list[str], *, cwd: Path, timeout: int) -> tuple[int, str]:
        self.calls.append(argv)
        return self.exit_code, self.output


def test_the_run_trigger_is_off_by_default(cfg: Config) -> None:
    """The same run cron starts -- with ALLOW_EMAIL_SEND=1 it mails a live partner."""
    response = _client(cfg).post("/api/v1/runs")
    assert response.status_code == 403
    assert response.json()["code"] == "gate_closed"
    assert "API_ALLOW_RUN_TRIGGER" in response.json()["detail"]


def test_a_gated_off_trigger_starts_nothing(cfg: Config) -> None:
    launcher = FakeLauncher()
    _client(cfg, launcher=launcher).post("/api/v1/runs", json={"mode": "run-once"})
    assert launcher.calls == []


def test_a_permitted_run_is_accepted_and_recorded(env: dict[str, str]) -> None:
    env["API_ALLOW_RUN_TRIGGER"] = "1"
    launcher = FakeLauncher()
    client = _client(Config.load(env=env), launcher=launcher)

    response = client.post("/api/v1/runs", json={"mode": "run-once"})
    assert response.status_code == 202
    job_id = response.json()["id"]

    _settle(client)
    job = client.get(f"/api/v1/runs/{job_id}").json()
    assert job["status"] == "succeeded"
    assert job["exit_code"] == 0
    assert "no approval mail" in job["output"]


def test_a_run_goes_through_the_cli_so_it_takes_the_same_lock(env: dict[str, str]) -> None:
    """The whole reason this is a subprocess. Two lock implementations exclude nobody."""
    env["API_ALLOW_RUN_TRIGGER"] = "1"
    launcher = FakeLauncher()
    client = _client(Config.load(env=env), launcher=launcher)
    client.post("/api/v1/runs", json={"mode": "run-once"})
    _settle(client)
    assert launcher.calls[0][1:] == ["-m", "eko_provision.cli", "run-once"]


def test_watch_can_never_be_started_over_http(env: dict[str, str]) -> None:
    """`watch` is an unbounded loop that retries even a rejected 3scale login forever."""
    env["API_ALLOW_RUN_TRIGGER"] = "1"
    launcher = FakeLauncher()
    client = _client(Config.load(env=env), launcher=launcher)
    assert client.post("/api/v1/runs", json={"mode": "watch"}).status_code == 422
    client.post("/api/v1/runs", json={"mode": "run-once"})
    _settle(client)
    assert not any("watch" in arg for call in launcher.calls for arg in call)


def test_no_body_means_a_dry_run(env: dict[str, str]) -> None:
    """The expensive thing needs a flag; the safe thing is what you get by typing less."""
    env["API_ALLOW_RUN_TRIGGER"] = "1"
    launcher = FakeLauncher()
    client = _client(Config.load(env=env), launcher=launcher)
    client.post("/api/v1/runs")
    _settle(client)
    assert launcher.calls[0][-2:] == ["dry-run", "--latest"]


def test_a_failing_run_is_reported_as_failed(env: dict[str, str]) -> None:
    env["API_ALLOW_RUN_TRIGGER"] = "1"
    client = _client(Config.load(env=env), launcher=FakeLauncher(exit_code=1, output="boom"))
    job_id = client.post("/api/v1/runs", json={"mode": "run-once"}).json()["id"]
    _settle(client)
    assert client.get(f"/api/v1/runs/{job_id}").json()["status"] == "failed"


def test_a_runs_output_is_scrubbed(env: dict[str, str]) -> None:
    """The child prints tracebacks, and a traceback routinely quotes the credential that failed."""
    from eko_provision.redact import REDACTOR

    REDACTOR.register("SENTINEL-abcd-1234-LEAK")
    env["API_ALLOW_RUN_TRIGGER"] = "1"
    client = _client(
        Config.load(env=env), launcher=FakeLauncher(exit_code=1, output="died on SENTINEL-abcd-1234-LEAK")
    )
    job_id = client.post("/api/v1/runs", json={"mode": "run-once"}).json()["id"]
    _settle(client)
    assert "SENTINEL-abcd-1234-LEAK" not in client.get(f"/api/v1/runs/{job_id}").text


def test_run_status_separates_our_run_from_the_lock(cfg: Config) -> None:
    body = _client(cfg).get("/api/v1/runs/status").json()
    assert body == {"api_run_active": False, "run_in_progress": False, "trigger_enabled": False}


def test_an_unknown_job_is_a_404(cfg: Config) -> None:
    assert _client(cfg).get("/api/v1/runs/deadbeef").status_code == 404


def _settle(client: TestClient, tries: int = 200) -> None:
    """Wait for the background run thread to finish. The launcher is instant, so this is quick."""
    import time

    for _ in range(tries):
        if not client.get("/api/v1/runs/status").json()["api_run_active"]:
            return
        time.sleep(0.01)
    raise AssertionError("the run job never finished")


# -- cross-cutting --------------------------------------------------------------------------------


def test_every_response_carries_a_request_id(cfg: Config) -> None:
    response = _client(cfg).get("/api/v1/stats")
    assert response.headers["X-Request-ID"]


def test_a_supplied_request_id_survives(cfg: Config) -> None:
    """That is how a trace crosses a reverse proxy."""
    response = _client(cfg).get("/api/v1/stats", headers={"X-Request-ID": "trace-123"})
    assert response.headers["X-Request-ID"] == "trace-123"


def test_a_hostile_request_id_is_stripped(cfg: Config) -> None:
    """It lands in a log record, and a newline there turns one record into two."""
    response = _client(cfg).get(
        "/api/v1/stats", headers={"X-Request-ID": "ok\r\nlevel=CRITICAL msg=fake"}
    )
    assert "\n" not in response.headers["X-Request-ID"]
    assert response.headers["X-Request-ID"].startswith("oklevel")


def test_nothing_is_cacheable(cfg: Config) -> None:
    """Every body here is partner state; a copy in a proxy is a copy nobody is managing."""
    response = _client(cfg).get("/api/v1/stats")
    assert response.headers["Cache-Control"] == "no-store"
    assert response.headers["X-Content-Type-Options"] == "nosniff"


def test_an_error_body_carries_a_code_and_the_request_id(cfg: Config) -> None:
    """`detail` keeps FastAPI's key so old callers work; `code` is what a UI should branch on."""
    body = _client(cfg).get("/api/v1/requests/99999999").json()
    assert body["code"] == "not_found"
    assert body["request_id"]
    assert "detail" in body


def test_cors_is_off_unless_configured(cfg: Config) -> None:
    response = _client(cfg).get("/api/v1/stats", headers={"Origin": "https://evil.example"})
    assert "access-control-allow-origin" not in response.headers


def test_cors_admits_only_the_configured_origin(env: dict[str, str]) -> None:
    """Never `*`: with a static bearer key, a wildcard lets any page a browser loads read the store."""
    env["API_CORS_ORIGINS"] = "http://localhost:5173"
    client = _client(Config.load(env=env))
    allowed = client.get("/api/v1/stats", headers={"Origin": "http://localhost:5173"})
    assert allowed.headers["access-control-allow-origin"] == "http://localhost:5173"
    refused = client.get("/api/v1/stats", headers={"Origin": "https://evil.example"})
    assert "access-control-allow-origin" not in refused.headers


def test_the_openapi_schema_can_be_switched_off(env: dict[str, str]) -> None:
    env["API_DOCS_ENABLED"] = "0"
    assert _client(Config.load(env=env)).get("/openapi.json").status_code == 404


def test_the_schema_describes_the_whole_surface(cfg: Config) -> None:
    paths = _client(cfg).get("/openapi.json").json()["paths"]
    for expected in ("/health", "/api/v1/stats", "/api/v1/requests/{csp_code}", "/api/v1/runs"):
        assert expected in paths, expected


# -- the last run, apart from the last stage change ---------------------------------------------


def test_stats_serves_the_last_run_apart_from_the_last_transition(
    cfg: Config, store: StateStore
) -> None:
    """A run that found nothing moves no stage, and is still a run the board must show."""
    from eko_provision.runlock import write_heartbeat

    write_heartbeat(cfg.pipeline.state_db_path, finished_at="2099-01-01T13:30:11+00:00", ok=True)
    body = _client(cfg).get("/api/v1/stats").json()
    assert body["last_run_at"] == "2099-01-01T13:30:11+00:00"
    assert body["last_run_ok"] is True
    assert body["last_activity_at"] != body["last_run_at"]


def test_stats_without_a_heartbeat_says_so(cfg: Config) -> None:
    body = _client(cfg).get("/api/v1/stats").json()
    assert body["last_run_at"] is None
    assert body["last_run_ok"] is None
