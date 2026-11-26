"""The 3scale Developer Key edge lookup: cache, budget, and every way it gives up.

The fetch itself is a subprocess into another project, so what is tested here is
everything around it -- which is where the failures that matter live. A browser
login per ticket would outlive a cron slot; a fetch that fails twenty times on a
bad morning would do the same; and any of it becoming a *verdict* rather than a
"could not check" would be the confidently-wrong reply this rule set exists to
avoid.
"""

from __future__ import annotations

import json

from app.partners.developer_keys import EdgeCache, ThreescaleEdges

EDGES = "443a5…8622"


class Recorder(ThreescaleEdges):
    """Counts fetches and returns canned results, without a subprocess."""

    def __init__(self, cache, results, **kwargs):
        super().__init__(cache, tool="/nonexistent/tool.py", **kwargs)
        self.results = list(results)
        self.calls: list[str] = []

    @property
    def can_fetch(self) -> bool:
        return True

    def _fetch(self, csp_code):  # type: ignore[override]
        if self._failed or self._spent >= self.budget:
            return ""
        self._spent += 1
        self.calls.append(csp_code)
        result = self.results.pop(0) if self.results else ""
        if result == "FAIL":
            self._failed = True
            return ""
        return result


class TestCache:
    def test_a_hit_costs_no_fetch(self, tmp_path):
        path = tmp_path / "edges.json"
        path.write_text(json.dumps({"48820001": EDGES}))
        source = Recorder(EdgeCache(path), [])
        assert source.edges_for("48820001") == EDGES
        assert source.calls == []

    def test_a_fetched_value_is_written_back(self, tmp_path):
        path = tmp_path / "edges.json"
        source = Recorder(EdgeCache(path), [EDGES])
        assert source.edges_for("48820001") == EDGES
        assert json.loads(path.read_text())["48820001"] == EDGES

    def test_the_write_is_atomic(self, tmp_path):
        """An interrupted write must not leave a file the next run refuses to
        parse -- that failure is silent, because an unreadable cache reads as an
        empty one and every partner quietly stops being verifiable."""
        path = tmp_path / "edges.json"
        EdgeCache(path).put("48820001", EDGES)
        assert not (tmp_path / "edges.tmp").exists()
        assert json.loads(path.read_text()) == {"48820001": EDGES}

    def test_a_corrupt_cache_is_an_empty_one_not_a_crash(self, tmp_path):
        path = tmp_path / "edges.json"
        path.write_text("{not json")
        assert EdgeCache(path).get("48820001") == ""

    def test_a_second_lookup_in_one_run_is_served_from_memory(self, tmp_path):
        source = Recorder(EdgeCache(tmp_path / "edges.json"), [EDGES])
        source.edges_for("48820001")
        source.edges_for("48820001")
        assert source.calls == ["48820001"]


class TestBudget:
    def test_the_budget_caps_harvests_per_run(self, tmp_path):
        """A login is tens of seconds against a shared production admin account.
        Twenty tickets must not mean twenty browsers."""
        source = Recorder(EdgeCache(tmp_path / "e.json"), [EDGES, EDGES, EDGES], budget=2)
        for code in ("1", "2", "3"):
            source.edges_for(code)
        assert source.calls == ["1", "2"]

    def test_one_failure_stops_the_rest_of_the_run(self, tmp_path):
        """Twenty tickets on a morning when the portal is down should cost one
        timeout, not twenty."""
        source = Recorder(EdgeCache(tmp_path / "e.json"), ["FAIL", EDGES], budget=5)
        assert source.edges_for("1") == ""
        assert source.edges_for("2") == ""
        assert source.calls == ["1"]


class TestGivingUp:
    """Every one of these must be "", never a verdict."""

    def test_no_tool_configured(self, tmp_path):
        source = ThreescaleEdges(EdgeCache(tmp_path / "e.json"), tool=None)
        assert not source.can_fetch
        assert source.edges_for("48820001") == ""

    def test_a_missing_tool_path(self, tmp_path):
        source = ThreescaleEdges(EdgeCache(tmp_path / "e.json"), tool=tmp_path / "gone.py")
        assert not source.can_fetch
        assert source.edges_for("48820001") == ""

    def test_a_missing_interpreter_is_not_a_crash(self, tmp_path):
        tool = tmp_path / "bin" / "tool.py"
        tool.parent.mkdir()
        tool.write_text("")
        source = ThreescaleEdges(EdgeCache(tmp_path / "e.json"), tool=tool)
        assert source.edges_for("48820001") == ""

    def test_an_empty_code_asks_nothing(self, tmp_path):
        source = Recorder(EdgeCache(tmp_path / "e.json"), [EDGES])
        assert source.edges_for("   ") == ""
        assert source.calls == []


class TestChain:
    """Where the source sits: last, and only when nothing cheaper answered."""

    def test_the_ledger_wins_and_3scale_is_never_asked(self, tmp_path):
        from app.partners.models import PartnerCredentials, PartnerIdentity
        from app.partners.resolver import _with_provisioned_fingerprint

        class Ledger:
            def fingerprint_for(self, code):
                return "a1b2c3d4e5f60718"

            def edges_for(self, code):
                return EDGES

        source = Recorder(EdgeCache(tmp_path / "e.json"), [EDGES])
        held = _with_provisioned_fingerprint(
            PartnerCredentials(), PartnerIdentity("48820001"), Ledger(), source
        )
        assert held.developer_key_edges == EDGES
        assert source.calls == [], "3scale was asked despite the ledger answering"

    def test_3scale_answers_when_the_ledger_has_no_row(self, tmp_path):
        """Most of the mailbox: the ledger only knows partners this pipeline
        provisioned, and support mail predates it."""
        from app.partners.models import PartnerCredentials, PartnerIdentity
        from app.partners.resolver import _with_provisioned_fingerprint

        class EmptyLedger:
            def fingerprint_for(self, code):
                return None

            def edges_for(self, code):
                return ""

        source = Recorder(EdgeCache(tmp_path / "e.json"), [EDGES])
        held = _with_provisioned_fingerprint(
            PartnerCredentials(), PartnerIdentity("48820001"), EmptyLedger(), source
        )
        assert held.developer_key_edges == EDGES
        assert source.calls == ["48820001"]

    def test_no_ledger_at_all_still_reaches_3scale(self, tmp_path):
        from app.partners.models import PartnerCredentials, PartnerIdentity
        from app.partners.resolver import _with_provisioned_fingerprint

        source = Recorder(EdgeCache(tmp_path / "e.json"), [EDGES])
        held = _with_provisioned_fingerprint(
            PartnerCredentials(), PartnerIdentity("48820001"), None, source
        )
        assert held.developer_key_edges == EDGES
