"""Reading the threads a partner is actually waiting on (2026-10-01).

Gmail lists threads by when they *started*. A run read the newest 40, so a
partner writing again on a thread that began last week was never listed -- 14
of the 35 threads active in the last two days were outside it on the day this
was measured. One quota refusal on the shared mailbox also failed the thread
outright.
"""

from __future__ import annotations

import io
import json
import urllib.error

import pytest

from app.domain.errors import ProviderError
from app.domain.models import Thread
from app.emailing.base import EmailProvider
from app.emailing.gmail import GmailProvider
from app.pipeline.orchestrator import RECENT_WINDOW, Orchestrator


class _Response(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def _token(request) -> _Response | None:
    if "oauth2" in request.full_url:
        return _Response(json.dumps({"access_token": "tok"}).encode())
    return None


def _provider(opener, sleeps: list[float] | None = None) -> GmailProvider:
    return GmailProvider(
        client_id="i",
        client_secret="s",
        refresh_token="r",
        opener=opener,
        sleep=(sleeps.append if sleeps is not None else lambda _s: None),
    )


# -- pagination -------------------------------------------------------------
def test_the_listing_follows_gmails_pages_up_to_the_limit():
    pages = {
        "": {"threads": [{"id": "A"}, {"id": "B"}], "nextPageToken": "p2"},
        "p2": {"threads": [{"id": "C"}, {"id": "D"}], "nextPageToken": "p3"},
        "p3": {"threads": [{"id": "E"}]},
    }
    seen: list[str] = []

    def opener(request, timeout=None):
        if (token := _token(request)) is not None:
            return token
        url = request.full_url
        seen.append(url)
        page = url.split("pageToken=")[1].split("&")[0] if "pageToken=" in url else ""
        return _Response(json.dumps(pages[page]).encode())

    assert _provider(opener).list_thread_ids("in:inbox", 4) == ["A", "B", "C", "D"]
    assert len(seen) == 2
    assert _provider(opener).list_thread_ids("in:inbox", 50) == ["A", "B", "C", "D", "E"]


# -- quota backoff ----------------------------------------------------------
QUOTA_BODY = b'{"error":{"code":403,"message":"Quota exceeded for quota metric ' \
    b"'Total Query Cost' and limit 'Units per minute per user'\"}}"


def _refusing(times: int, status: int = 403, body: bytes = QUOTA_BODY):
    calls = {"n": 0}

    def opener(request, timeout=None):
        if (token := _token(request)) is not None:
            return token
        calls["n"] += 1
        if calls["n"] <= times:
            raise urllib.error.HTTPError(request.full_url, status, "x", {}, io.BytesIO(body))
        return _Response(json.dumps({"threads": [{"id": "T1"}]}).encode())

    opener.calls = calls
    return opener


def test_a_read_refused_for_quota_waits_and_succeeds():
    sleeps: list[float] = []
    opener = _refusing(2)
    assert _provider(opener, sleeps).list_thread_ids("in:inbox", 5) == ["T1"]
    assert opener.calls["n"] == 3
    assert sleeps == [5.0, 20.0]


def test_a_429_is_a_quota_refusal_too():
    sleeps: list[float] = []
    assert _provider(_refusing(1, status=429, body=b"{}"), sleeps).list_thread_ids("q", 5) == [
        "T1"
    ]
    assert sleeps == [5.0]


def test_the_backoff_gives_up_after_its_waits():
    sleeps: list[float] = []
    with pytest.raises(ProviderError, match="HTTP 403"):
        _provider(_refusing(10), sleeps).list_thread_ids("in:inbox", 5)
    assert sleeps == [5.0, 20.0, 40.0]


def test_a_403_that_is_not_quota_is_never_retried():
    """A permission refusal is not cured by waiting."""
    sleeps: list[float] = []
    with pytest.raises(ProviderError):
        _provider(_refusing(1, body=b'{"error":"insufficientPermissions"}'), sleeps).list_thread_ids(
            "in:inbox", 5
        )
    assert sleeps == []


def test_a_send_is_never_retried_on_quota():
    """Sends keep their own rules: a retried send can be a second mail."""
    from app.emailing.base import AmbiguousSend

    sleeps: list[float] = []
    with pytest.raises((ProviderError, AmbiguousSend)):
        _provider(_refusing(1, status=429, body=b"{}"), sleeps).send_reply(
            "T1", "Re: x", "b", to="p@example.com", in_reply_to="<a@b>"
        )
    assert sleeps == []


def test_a_read_whose_connection_dropped_is_tried_again():
    """Rack, 2026-10-05: "Remote end closed connection without response" failed
    the whole thread."""
    import http.client

    sleeps: list[float] = []
    calls = {"n": 0}

    def opener(request, timeout=None):
        if (token := _token(request)) is not None:
            return token
        calls["n"] += 1
        if calls["n"] == 1:
            raise http.client.RemoteDisconnected("Remote end closed connection without response")
        return _Response(json.dumps({"threads": [{"id": "T1"}]}).encode())

    assert _provider(opener, sleeps).list_thread_ids("in:inbox", 5) == ["T1"]
    assert sleeps == [5.0]


def test_a_send_refused_for_quota_says_quota_not_scope():
    sleeps: list[float] = []
    with pytest.raises(ProviderError, match="quota") as raised:
        _provider(_refusing(1), sleeps).send_reply(
            "T1", "Re: x", "b", to="p@example.com", in_reply_to="<a@b>"
        )
    assert "gmail.send scope" not in str(raised.value)
    assert sleeps == []


# -- the run reads recently active threads too ------------------------------
class _Listing(EmailProvider):
    name = "listing"

    def __init__(self, by_query: dict[str, list[str]], fail_recent: bool = False):
        self.by_query = by_query
        self.fail_recent = fail_recent
        self.queries: list[tuple[str, int]] = []

    def list_thread_ids(self, query, limit):
        self.queries.append((query, limit))
        if self.fail_recent and RECENT_WINDOW in query:
            raise ProviderError("quota")
        return self.by_query.get(query, [])[:limit]

    def get_thread(self, thread_id):
        return Thread(thread_id=thread_id)

    def get_messages(self, thread_id):
        return []

    def get_attachment(self, message_id, attachment):
        return None

    def send_reply(self, *args, **kwargs):  # pragma: no cover - never reached
        raise AssertionError("no send in a listing test")


def _orchestrator(provider, profile, registry, cap: int) -> Orchestrator:
    return Orchestrator(
        provider=provider, registry=registry, profile=profile, recent_threads_cap=cap
    )


def test_recently_active_threads_are_appended_once(profile, registry):
    provider = _Listing(
        {
            "in:inbox": ["N1", "N2", "N3"],
            f"in:inbox {RECENT_WINDOW}": ["N2", "OLD1", "OLD2", "OLD1"],
        }
    )
    outcomes = _orchestrator(provider, profile, registry, cap=100).run("in:inbox", 3)
    assert [o.thread_id for o in outcomes] == ["N1", "N2", "N3", "OLD1", "OLD2"]
    assert provider.queries[1] == (f"in:inbox {RECENT_WINDOW}", 100)


def test_a_failed_recent_listing_keeps_the_run_going(profile, registry):
    provider = _Listing({"in:inbox": ["N1"]}, fail_recent=True)
    outcomes = _orchestrator(provider, profile, registry, cap=100).run("in:inbox", 5)
    assert [o.thread_id for o in outcomes] == ["N1"]


def test_cap_zero_is_the_old_single_listing(profile, registry):
    provider = _Listing({"in:inbox": ["N1"], f"in:inbox {RECENT_WINDOW}": ["OLD1"]})
    outcomes = _orchestrator(provider, profile, registry, cap=0).run("in:inbox", 5)
    assert [o.thread_id for o in outcomes] == ["N1"]
    assert len(provider.queries) == 1
