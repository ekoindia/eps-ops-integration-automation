"""The operator API: the shape the dashboard depends on, and what it may not serve.

Two families of test here, and the second is the reason the file exists.

The first is ordinary: every route answers, the page envelope carries a total,
a filter narrows both halves of it together, and an absent state store reads as
an empty page rather than a 500 or -- worse -- a created database.

The second family is the boundary. This API is a **new way out of the
process**, and the things it must never carry are the same things `runlog.py`
excludes and for sharper reasons: a reply body, a credential, a partner's
address. Those are asserted against a store and a settings object that actually
hold such values, so a test passing because there was nothing to leak would be
a test proving nothing.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

fastapi = pytest.importorskip(
    "fastapi", reason="the operator API is the optional `api` extra"
)
from fastapi.testclient import TestClient

from app.api.factory import create_app
from app.api.runner import RunJob, RunRegistry
from app.auth import encode_token
from app.config.settings import Settings
from app.storage.state import StateStore, idempotency_key

ROOT = Path(__file__).resolve().parents[2]

#: A value that must never appear in any response. Registered as a secret by
#: the settings below, so a test asserting its absence is asserting that the
#: redactor is actually on this path rather than that nobody wrote it down.
SECRET_KEY_VALUE = "fakeauthkey0000000000000000000000"
PARTNER_ADDRESS = "someone@partner.example"


def env_mapping(tmp_path: Path, **overrides: str) -> dict[str, str]:
    """A settings mapping that reaches nothing outside ``tmp_path``.

    Built by hand rather than from the project `.env`: this suite must run on a
    machine that has never been configured, and a fixture reading the real file
    is one edit away from opening an SSH tunnel from a unit test.
    """
    mapping = {
        "STAGING_BASE_HOST": "staging.eko.in",
        "STAGING_USER_CODE": "20810200",
        "STAGING_INITIATOR_ID": "9999999999",
        "STAGING_DEVELOPER_KEY": "fakedevkey000000000000000000000f",
        "STAGING_AUTH_KEY": SECRET_KEY_VALUE,
        "STAGING_SECRET_KEY": "ZmFrZXNlY3JldGtleXZhbHVlMDAwMDA=",
        "STAGING_SECRET_KEY_TIMESTAMP": "1735689600000",
        "GMAIL_TOKEN_PATH": str(tmp_path / "no-such-token.json"),
        "DB_PATH": str(tmp_path / "data" / "app.sqlite3"),
        "OCR_CACHE_DIR": str(tmp_path / "ocr"),
        "DEVELOPER_KEY_CACHE": str(tmp_path / "edges.json"),
        "PARTNER_STORE_PATH": str(tmp_path / "partners.json"),
        "EPS_BUNDLE_PATH": str(ROOT / "knowledge" / "eps_bundle.json"),
    }
    mapping.update(overrides)
    return mapping


@pytest.fixture
def settings(tmp_path) -> Settings:
    return Settings.from_mapping(env_mapping(tmp_path))


@pytest.fixture
def client(settings) -> TestClient:
    return TestClient(create_app(settings, cwd=ROOT))


@pytest.fixture
def populated(settings) -> Settings:
    """A store holding one sent thread, one refusal and one ambiguous send."""
    store = StateStore(settings.db_path)
    store.record("thread-sent", "diag-1", "sent", draft_id="msg-1", detail="")
    store.record(
        "thread-refused",
        "diag-2",
        "refused_environment_unknown",
        detail="could not tell staging from production",
    )
    key = idempotency_key("thread-sent", "<a@b>", "diag-1")
    store.claim_send(key, thread_id="thread-sent", diagnosis_id="diag-1", decision="SEND_ALLOWED")
    store.record_sent(key, "msg-1")
    stuck = idempotency_key("thread-ambiguous", "<c@d>", "diag-3")
    store.claim_send(stuck, thread_id="thread-ambiguous", diagnosis_id="diag-3")
    store.record_send_ambiguous(stuck, "the provider neither confirmed nor denied")
    return settings


SECRET = "test-signing-secret-long-enough-to-be-real"
ACCOUNT = "operator@eko.co.in"


def _bearer(sub: str = ACCOUNT) -> dict[str, str]:
    return {"Authorization": f"Bearer {encode_token({'sub': sub}, SECRET, ttl_seconds=600)}"}


# -- the shape ---------------------------------------------------------------
def test_health_needs_no_token_and_reports_the_switches(tmp_path):
    """The one unauthenticated route, and it stays unauthenticated with auth on."""
    settings = Settings.from_mapping(env_mapping(tmp_path, JWT_SECRET=SECRET))
    client = TestClient(create_app(settings, cwd=ROOT))

    response = client.get("/health")
    assert response.status_code == 200
    body = response.json()
    assert body["auth_enabled"] is True
    assert body["send_armed"] is False
    assert body["run_trigger_enabled"] is False
    # The same checks `--health` prints, so the dashboard and the command line
    # cannot disagree about whether this box is ready.
    assert {check["name"] for check in body["checks"]} >= {"sending", "send backlog"}


def test_health_is_also_served_under_the_v1_prefix(client):
    assert client.get("/api/v1/health").status_code == 200


def test_every_v1_route_refuses_without_a_token(tmp_path):
    """Derived from the app's own routes, never from a list somebody remembered.

    It was four hand-written paths, which meant every route added afterwards was
    unguarded by default and nothing said so -- the same reasoning that makes
    the `withheld_*` codes derived from `SendDecision` rather than listed.
    """
    settings = Settings.from_mapping(env_mapping(tmp_path, JWT_SECRET=SECRET))
    app = create_app(settings, cwd=ROOT)
    client = TestClient(app)

    # Read off the OpenAPI schema rather than `app.routes`: this FastAPI wraps an
    # included router in a private `_IncludedRouter` instead of flattening it, so
    # a pass over `app.routes` finds the four docs endpoints and three opaque
    # objects. The schema is the public, version-stable answer to "what does this
    # app serve?". The one route it omits is `/api/v1/health`, which is
    # `include_in_schema=False` and is the route this test excludes anyway.
    paths = {
        path
        for path, operations in app.openapi()["paths"].items()
        if path.startswith("/api/v1") and path != "/api/v1/health" and "get" in operations
    }
    # A floor, because a walk that finds nothing would pass every assertion below
    # it vacuously -- which is how a guard stops guarding without failing.
    assert len(paths) >= 8, f"the route walk found only {len(paths)} paths"

    for path in sorted(paths):
        # Path parameters need *a* value; which one does not matter to a 401.
        response = client.get(path.replace("{thread_id}", "x").replace("{slug}", "x")
                              .replace("{job_id}", "x"))
        assert response.status_code == 401, path
        assert response.json()["code"] == "unauthorized", path


def test_a_valid_token_is_let_through(tmp_path):
    """No account is needed to *verify* one. Verification is offline against the secret
    alone, which is exactly what lets this service accept a token the provisioning
    service minted without being able to see its accounts."""
    settings = Settings.from_mapping(env_mapping(tmp_path, JWT_SECRET=SECRET))
    client = TestClient(create_app(settings, cwd=ROOT))
    assert client.get("/api/v1/meta", headers=_bearer()).status_code == 200


@pytest.mark.parametrize(
    "headers",
    [
        # The whole authentication scheme until 2026-09-21, now inert. A caller still
        # sending it must be refused outright, not let through by a leftover branch.
        {"X-API-Key": SECRET},
        {"Authorization": f"Bearer {SECRET}"},
        {"Authorization": "Bearer not.a.token"},
        {"Authorization": f"Bearer {encode_token({'sub': ACCOUNT}, 'someone-elses-secret', ttl_seconds=60)}"},
        {"Authorization": f"Bearer {encode_token({'sub': ACCOUNT}, SECRET, ttl_seconds=-3600)}"},
    ],
)
def test_anything_that_is_not_our_live_token_is_refused(tmp_path, headers):
    settings = Settings.from_mapping(env_mapping(tmp_path, JWT_SECRET=SECRET))
    client = TestClient(create_app(settings, cwd=ROOT))
    assert client.get("/api/v1/meta", headers=headers).status_code == 401


@pytest.mark.parametrize(
    "authorization",
    [b"Bearer \xe9.x.y", b"Bearer a.b.\xe9", b"Bearer \xff\xff.\xff.\xff"],
)
def test_a_non_ascii_token_on_the_wire_is_a_401_not_a_500(tmp_path, authorization):
    """Starlette decodes headers as latin-1, so these bytes reach `decode_token` as
    non-ASCII text. They used to escape it as `UnicodeEncodeError` / `TypeError`,
    past `security.check`, as a 500 with a traceback -- from an unauthenticated caller.
    Bytes, not `str`: httpx refuses to encode a non-ASCII `str` header, which is how
    this shape survived the first round of tests."""
    settings = Settings.from_mapping(env_mapping(tmp_path, JWT_SECRET=SECRET))
    client = TestClient(create_app(settings, cwd=ROOT), raise_server_exceptions=False)
    response = client.get("/api/v1/meta", headers={"Authorization": authorization})
    assert response.status_code == 401
    assert response.json()["code"] == "unauthorized"


def test_meta_serves_the_outcome_vocabulary(client):
    """So a dashboard never ships its own copy of these codes.

    The `withheld_*` names are derived from `SendDecision` -- `test_runlog`
    walks the enum -- so a UI holding a hand-written list renders the next send
    block as a raw string, and nobody notices until somebody asks why a column
    is blank.
    """
    body = client.get("/api/v1/meta").json()
    codes = {entry["code"]: entry for entry in body["outcomes"]}
    assert codes["sent"]["family"] == "sent"
    assert codes["withheld_fact_guard"]["family"] == "withheld"
    assert codes["refused_our_end"]["family"] == "refused"
    assert codes["skipped_duplicate"]["family"] == "skipped"
    # Every code carries a real sentence, not its own name with the
    # underscores taken out -- the property `test_runlog` already holds.
    assert all(
        entry["meaning"] and entry["meaning"] != entry["code"].replace("_", " ")
        for entry in body["outcomes"]
    )
    assert set(body["send_states"]) == {"IN_PROGRESS", "SENT", "FAILED", "AMBIGUOUS"}


def test_an_untouched_box_reads_as_empty_rather_than_missing(client, settings):
    """And answering must not *create* the store.

    A read that leaves a database behind is a write, and a dashboard opening on
    a fresh box would otherwise be the thing that created it.
    """
    assert not settings.db_path.exists()
    assert client.get("/api/v1/stats").json()["threads_processed"] == 0
    assert client.get("/api/v1/threads").json() == {
        "items": [],
        "total": 0,
        "page": 1,
        "page_size": 50,
        "pages": 0,
        "has_next": False,
    }
    assert client.get("/api/v1/sends/backlog").json() == []
    assert not settings.db_path.exists()


def test_threads_are_listed_newest_first_with_a_total(populated):
    client = TestClient(create_app(populated, cwd=ROOT))
    body = client.get("/api/v1/threads", params={"page_size": 1}).json()
    assert body["total"] == 2
    assert body["pages"] == 2
    assert body["has_next"] is True
    assert len(body["items"]) == 1
    row = body["items"][0]
    # Both, every time: the code is what you filter and alert on, the sentence
    # is what a person reads.
    assert row["outcome"] and row["meaning"]


def test_a_family_filter_narrows_the_rows_and_the_total_together(populated):
    client = TestClient(create_app(populated, cwd=ROOT))
    body = client.get("/api/v1/threads", params={"family": "refused"}).json()
    assert body["total"] == 1
    assert body["items"][0]["outcome"] == "refused_environment_unknown"
    # `sent` carries no underscore, so it cannot be a prefix -- it routes to
    # the exact filter instead, and a page saying "1 of 2" here would be the
    # count describing a different filter from the rows.
    sent = client.get("/api/v1/threads", params={"family": "sent"}).json()
    assert sent["total"] == 1
    assert sent["items"][0]["sent_message_id"] == "msg-1"


def test_one_thread_carries_its_history_and_its_sends(populated):
    client = TestClient(create_app(populated, cwd=ROOT))
    body = client.get("/api/v1/threads/thread-sent").json()
    assert [row["outcome"] for row in body["history"]] == ["sent"]
    assert body["sends"][0]["status"] == "SENT"
    assert body["sends"][0]["provider_message_id"] == "msg-1"
    assert body["sends"][0]["needs_a_human"] is False


def test_an_unknown_thread_is_an_empty_answer_not_a_404(populated):
    """A thread id is pasted in from a mail, not issued by this API. "This box
    has never seen it" is a true and useful answer."""
    client = TestClient(create_app(populated, cwd=ROOT))
    body = client.get("/api/v1/threads/never-seen").json()
    assert body == {
        "thread_id": "never-seen",
        "history": [],
        "sends": [],
        # An unknown thread has no ask either, and `None` says so. The exact body is
        # asserted rather than a subset so a field added here has to be looked at.
        "information": None,
        "subject": None,
        "partner_email": None,
        # Nothing sent, so nothing reviewed (owner, 2026-10-07).
        "reviews": [],
    }


def test_the_backlog_lists_exactly_the_rows_nothing_will_touch_again(populated):
    client = TestClient(create_app(populated, cwd=ROOT))
    backlog = client.get("/api/v1/sends/backlog").json()
    assert [row["thread_id"] for row in backlog] == ["thread-ambiguous"]
    assert backlog[0]["needs_a_human"] is True
    # And it is what degrades health, because each row is one partner not being
    # answered by anything that will ever run again.
    health = client.get("/health").json()
    assert health["send_backlog"] == 1
    assert health["status"] == "degraded"


def test_a_page_over_the_maximum_is_refused_rather_than_trimmed(client):
    """A quietly-capped page reads exactly like a complete one."""
    response = client.get("/api/v1/threads", params={"page_size": 5000})
    assert response.status_code == 422
    assert "API_MAX_PAGE_SIZE" in response.json()["detail"]


def test_endpoints_come_from_the_same_registry_the_rules_read(client):
    body = client.get("/api/v1/endpoints", params={"q": "fetch-bill"}).json()
    assert body["total"] >= 1
    slugs = {row["slug"] for row in body["items"]}
    assert "bbps-fetch-bill" in slugs
    one = client.get("/api/v1/endpoints/bbps-fetch-bill").json()
    assert one["method"] == "GET"
    # `source` and `enumerates_parameters` were served here until 2026-09-21,
    # to separate bundle entries from the Integration Guide's. One document
    # now, so both were constant on every row.
    assert "enumerates_parameters" not in one
    assert "source" not in one
    assert client.get("/api/v1/endpoints/no-such-endpoint").status_code == 404


# -- the boundary ------------------------------------------------------------
def test_config_serves_no_credential_at_all(client):
    """Not the value, and not a masked hint either.

    A hint still says how long a value is and what it starts with, and there is
    no question a dashboard asks that a hint answers.
    """
    body = client.get("/api/v1/config").text
    assert SECRET_KEY_VALUE not in body
    assert "fakedevkey" not in body
    assert "***" not in body


def test_a_thread_row_carries_no_field_that_could_hold_mail(populated):
    """Asserted on the field set, not on a sample row, and that is the point.

    Since 2026-09-30 the subject line and the partner's address ARE served, by
    owner decision; what this still guards is that no reply body can travel.

    A test that writes an address into a row and then greps for it proves only
    that this row did not carry one -- `detail` is operator text and really is
    served, so such a test would either fail on honest content or pass on a
    fixture nobody kept realistic. The durable guarantee is structural: there
    is no field here in which a reply body, a subject line or a partner's
    address could travel, because none is served at all. The sent message is in
    Gmail under the id these rows do carry, and the thread id resolves to the
    person. Same exclusion `runlog.py` makes, on a surface with more readers.
    """
    client = TestClient(create_app(populated, cwd=ROOT))
    row = client.get("/api/v1/threads").json()["items"][0]
    assert set(row) == {
        "thread_id",
        "diagnosis_id",
        "outcome",
        "meaning",
        "family",
        "detail",
        "sent_message_id",
        "processed_at",
        # A version string -- two content hashes joined by a `+`. It names the
        # documentation a verdict was reached against and can hold no mail, no
        # credential and no address. Added to the pin deliberately rather than
        # the pin being loosened: the guard is the exhaustive set, so a field
        # that could carry a reply body still fails here.
        "knowledge_version",
        # Served since 2026-09-30, owner request, so a person can find a thread.
        # The subject is redacted on the way out; the address is off the envelope.
        "subject",
        "partner_email",
    }
    send = client.get("/api/v1/sends").json()["items"][0]
    assert not {"body", "text", "subject", "to", "recipient"} & set(send)


def test_a_registered_secret_in_the_run_log_is_redacted_on_the_way_out(populated, tmp_path):
    """The log is written not to hold one; this proves the response cannot serve one.

    A file being *designed* not to carry a secret is not the same guarantee as
    a response that redacts whatever it finds -- and the run log is assembled
    from rule output and partner-written subject lines.
    """
    log = tmp_path / "data" / "logs" / "runs.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    log.write_text(f"decision SEND_ALLOWED key={SECRET_KEY_VALUE}\n", encoding="utf-8")
    client = TestClient(create_app(populated, cwd=ROOT))
    body = client.get("/api/v1/runs/log").json()
    assert body["present"] is True
    assert SECRET_KEY_VALUE not in body["text"]
    assert "***" in body["text"]


def test_an_unexpected_failure_returns_a_fixed_sentence(client, monkeypatch):
    """An unforeseen exception's ``str()`` is the least predictable text in the
    process -- the one place a value nobody classified as a secret can surface --
    so it is not returned even redacted."""
    from app.api.routers import meta as meta_router

    def explode(*_args, **_kwargs):
        raise RuntimeError(f"connection failed for key {SECRET_KEY_VALUE}")

    monkeypatch.setattr(meta_router.outcomes, "catalogue", explode)
    # The handler is what is under test, so the client must not re-raise past
    # it -- which is what a real HTTP caller sees.
    client = TestClient(client.app, raise_server_exceptions=False)
    response = client.get("/api/v1/meta")
    assert response.status_code == 500
    assert SECRET_KEY_VALUE not in response.text
    assert response.json()["code"] == "internal_error"


def test_every_response_is_uncacheable_and_carries_its_request_id(client):
    response = client.get("/api/v1/meta", headers={"X-Request-ID": "trace-1\nINJECTED"})
    assert response.headers["Cache-Control"] == "no-store"
    # Filtered rather than trusted: a newline in a log line is how one record
    # becomes two.
    assert response.headers["X-Request-ID"] == "trace-1INJECTED"


def test_binding_the_network_without_a_secret_is_refused_at_startup(tmp_path):
    """The one configuration that is a startup error rather than a 401.

    A service that boots happily and then refuses everything reads as broken
    rather than as deliberate -- and the alternative here is every decision
    this box has made being readable by anyone who can reach the port.
    """
    from app.domain.errors import ConfigurationError

    settings = Settings.from_mapping(env_mapping(tmp_path, API_HOST="0.0.0.0", JWT_SECRET=""))
    with pytest.raises(ConfigurationError, match="JWT_SECRET"):
        create_app(settings, cwd=ROOT)
    # Loopback with no secret is the rack's working shape and stays allowed.
    loopback = Settings.from_mapping(env_mapping(tmp_path, API_HOST="127.0.0.1", JWT_SECRET=""))
    assert create_app(loopback, cwd=ROOT) is not None


# -- the run trigger ---------------------------------------------------------
def test_the_run_trigger_is_off_by_default_and_names_the_variable(client):
    response = client.post("/api/v1/runs")
    assert response.status_code == 403
    assert response.json()["code"] == "gate_closed"
    assert "API_ALLOW_RUN_TRIGGER" in response.json()["detail"]


class RecordingLauncher:
    """Captures the argv instead of spawning anything."""

    def __init__(self) -> None:
        self.calls: list[list[str]] = []

    def launch(self, argv, *, cwd, timeout):
        self.calls.append(argv)
        return 0, "1 reply sent to partners."


@pytest.mark.parametrize("mode", ["dry-run", "run"])
def test_no_mode_reachable_over_http_can_arm_a_deployment(tmp_path, mode):
    """The safety property of the whole trigger, asserted on the argv.

    ``--send`` is never passed in either mode, so the worst a wrongly-clicked
    button can do on an armed box is start, early, the run cron would have
    started anyway -- and on an unarmed box it can deliver nothing at all.
    ``dry-run`` goes further and passes ``--no-send``, which forces sending off
    whatever ``.env`` holds.
    """
    settings = Settings.from_mapping(
        env_mapping(tmp_path, API_ALLOW_RUN_TRIGGER="1", SEND_REPLIES="1")
    )
    launcher = RecordingLauncher()
    client = TestClient(create_app(settings, cwd=ROOT, launcher=launcher))

    response = client.post("/api/v1/runs", json={"mode": mode})
    assert response.status_code == 202
    job_id = response.json()["id"]
    _await(client, job_id)

    argv = launcher.calls[0]
    assert "--send" not in argv
    assert ("--no-send" in argv) is (mode == "dry-run")
    assert client.get(f"/api/v1/runs/{job_id}").json()["status"] == "succeeded"


def test_a_thread_id_is_passed_through_as_a_repeated_flag(tmp_path):
    settings = Settings.from_mapping(env_mapping(tmp_path, API_ALLOW_RUN_TRIGGER="1"))
    launcher = RecordingLauncher()
    client = TestClient(create_app(settings, cwd=ROOT, launcher=launcher))
    response = client.post("/api/v1/runs", json={"mode": "dry-run", "threads": ["t1", "t2"]})
    _await(client, response.json()["id"])
    argv = launcher.calls[0]
    assert argv.count("--thread") == 2
    assert argv[-1] == "t2"


def test_a_run_output_is_redacted_before_it_is_ever_held(tmp_path):
    """Redacted on the way in, not on the way out.

    The tail is kept in memory and served more than once, so a credential in a
    traceback should never be resident, not merely unserved.
    """
    class LeakyLauncher:
        def launch(self, argv, *, cwd, timeout):
            return 1, f"Traceback: bad key {SECRET_KEY_VALUE}"

    registry = RunRegistry(cwd=ROOT, launcher=LeakyLauncher())
    job = registry.submit("dry-run")
    _drain(registry, job)
    assert SECRET_KEY_VALUE not in registry.get(job.id).output
    assert registry.get(job.id).status == "failed"


def test_only_one_triggered_run_at_a_time(tmp_path):
    settings = Settings.from_mapping(env_mapping(tmp_path, API_ALLOW_RUN_TRIGGER="1"))

    import threading

    started = threading.Event()
    release = threading.Event()

    class BlockingLauncher:
        def launch(self, argv, *, cwd, timeout):
            started.set()
            release.wait(timeout=5)
            return 0, ""

    client = TestClient(create_app(settings, cwd=ROOT, launcher=BlockingLauncher()))
    first = client.post("/api/v1/runs")
    assert first.status_code == 202
    assert started.wait(timeout=5)
    second = client.post("/api/v1/runs")
    assert second.status_code == 409
    assert second.json()["code"] == "conflict"
    release.set()


def test_the_openapi_schema_is_generatable(client):
    """`npm run gen:api` reads this; a schema that will not build is a client
    that silently keeps yesterday's types."""
    schema = client.get("/openapi.json")
    assert schema.status_code == 200
    paths = json.loads(schema.text)["paths"]
    assert "/api/v1/threads/{thread_id}" in paths
    assert "/health" in paths


def _await(client: TestClient, job_id: str) -> None:
    for _ in range(200):
        if client.get(f"/api/v1/runs/{job_id}").json()["status"] != "running":
            return
        _sleep()
    raise AssertionError(f"run {job_id} never finished")


def _drain(registry: RunRegistry, job: RunJob) -> None:
    for _ in range(200):
        if registry.get(job.id).status != "running":
            return
        _sleep()
    raise AssertionError("the job never finished")


def _sleep() -> None:
    import time

    time.sleep(0.02)


class TestReplyReviews:
    """A person marks a sent reply right or wrong (owner, 2026-10-07)."""

    def test_a_sent_reply_can_be_marked_and_is_read_back(self, populated):
        client = TestClient(create_app(populated, cwd=ROOT))
        answer = client.post(
            "/api/v1/threads/thread-sent/reviews",
            json={"provider_message_id": "msg-1", "verdict": "wrong", "note": "wrong endpoint"},
        )
        assert answer.status_code == 200, answer.text
        assert answer.json()["verdict"] == "wrong"
        reviews = client.get("/api/v1/threads/thread-sent").json()["reviews"]
        assert [(r["provider_message_id"], r["verdict"]) for r in reviews] == [("msg-1", "wrong")]

    def test_a_later_verdict_replaces_the_earlier_one(self, populated):
        client = TestClient(create_app(populated, cwd=ROOT))
        for verdict in ("wrong", "right"):
            client.post(
                "/api/v1/threads/thread-sent/reviews",
                json={"provider_message_id": "msg-1", "verdict": verdict},
            )
        stats = client.get("/api/v1/stats").json()["reviews"]
        assert stats == {"right": 1, "wrong": 0, "unreviewed": 0}

    def test_a_message_this_box_never_sent_is_refused(self, populated):
        client = TestClient(create_app(populated, cwd=ROOT))
        answer = client.post(
            "/api/v1/threads/thread-sent/reviews",
            json={"provider_message_id": "not-ours", "verdict": "right"},
        )
        assert answer.status_code == 404

    def test_another_threads_reply_is_refused(self, populated):
        client = TestClient(create_app(populated, cwd=ROOT))
        answer = client.post(
            "/api/v1/threads/thread-ambiguous/reviews",
            json={"provider_message_id": "msg-1", "verdict": "right"},
        )
        assert answer.status_code == 404

    def test_only_right_or_wrong_is_accepted(self, populated):
        client = TestClient(create_app(populated, cwd=ROOT))
        answer = client.post(
            "/api/v1/threads/thread-sent/reviews",
            json={"provider_message_id": "msg-1", "verdict": "maybe"},
        )
        assert answer.status_code == 422

    def test_unreviewed_counts_every_sent_reply(self, populated):
        client = TestClient(create_app(populated, cwd=ROOT))
        assert client.get("/api/v1/stats").json()["reviews"] == {
            "right": 0,
            "wrong": 0,
            "unreviewed": 1,
        }
