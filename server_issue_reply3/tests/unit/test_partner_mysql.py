"""The database-backed partner store, exercised with no database.

Every test here runs against a fake :class:`QueryExecutor`. That is the point of
the seam: the two queries, the decode, the read-only guard and every degradation
path are covered without paramiko, PyMySQL, an SSH hop or a secret.

Row shapes are the live ones -- ``password`` arrives as ``bytes`` because the
column is a ``tinyblob``, and ``service_provider`` as ``int`` because it is an
``int(11)``. A fixture that used strings for both would pass while the real
thing failed on the first row.
"""

from __future__ import annotations

from typing import Any

import pytest

from app.partners.mysql import (
    AUTHENTICATOR_BY_PROVIDER,
    CSP_BY_CELL,
    CSP_BY_CODE,
    LookupUnavailable,
    MysqlPartnerRepository,
    decode_authenticator,
)

#: base64 of `691ac2b1-39ff-b3c0-5166-8f52232f1b8a`, as the column stores it.
ENCODED_KEY = b"NjkxYWMyYjEtMzlmZi1iM2MwLTUxNjYtOGY1MjIzMmYxYjhh"
DECODED_KEY = "691ac2b1-39ff-b3c0-5166-8f52232f1b8a"


class FakeExecutor:
    """Canned rows, and a record of exactly what was asked."""

    def __init__(self, responses: dict[str, list[dict[str, Any]]] | None = None) -> None:
        self.responses = responses or {}
        self.calls: list[tuple[str, tuple[Any, ...]]] = []

    def fetch_all(self, sql: str, params: tuple[Any, ...]) -> list[dict[str, Any]]:
        self.calls.append((sql, params))
        return list(self.responses.get(sql, []))


class BrokenExecutor:
    """Whatever the transport raises. Deliberately not a LookupUnavailable --
    the repository's job is to convert an arbitrary library exception."""

    def __init__(self, exc: Exception | None = None) -> None:
        self.exc = exc or OSError("connection refused")

    def fetch_all(self, sql: str, params: tuple[Any, ...]) -> list[dict[str, Any]]:
        raise self.exc


def csp_row(code: str = "24450001", provider: int = 123456, cell: str = "9876543210"):
    return {
        "CSPCode": code,
        "DisplayName": "EXAMPLE SERVICES",
        "service_provider": provider,
        "CellNumber": cell,
    }


def repo(**responses) -> tuple[MysqlPartnerRepository, FakeExecutor]:
    executor = FakeExecutor(responses)
    return MysqlPartnerRepository(executor), executor


class TestDecode:
    def test_base64_of_a_uuid_decodes(self):
        assert decode_authenticator(ENCODED_KEY) == DECODED_KEY

    def test_text_is_accepted_as_well_as_bytes(self):
        assert decode_authenticator(ENCODED_KEY.decode()) == DECODED_KEY

    @pytest.mark.parametrize(
        "value",
        [
            None,
            b"",
            b"   ",
            b"not base64 at all!!",
            # Valid base64, but not a UUID. Accepting this would hand the
            # signing code a key that is wrong in a way nothing downstream can
            # detect -- every signature would mismatch and every partner would
            # be told their HMAC is broken.
            b"aGVsbG8gd29ybGQ=",
        ],
    )
    def test_anything_else_is_none(self, value):
        assert decode_authenticator(value) is None

    def test_the_parsed_form_is_returned_not_the_raw_text(self):
        """A stray space or different case would sign a different message."""
        import base64

        padded = base64.b64encode(f"  {DECODED_KEY.upper()}  ".encode())
        assert decode_authenticator(padded) == DECODED_KEY


class TestLookups:
    def test_a_csp_code_resolves_to_an_identity(self):
        store, executor = repo(**{CSP_BY_CODE: [csp_row()]})
        found = store.by_csp_code("24450001")
        assert [i.csp_code for i in found] == ["24450001"]
        assert found[0].service_provider == "123456"
        assert executor.calls == [(CSP_BY_CODE, ("24450001",))]

    def test_an_initiator_id_is_tried_in_all_three_spellings(self):
        """`CellNumber` is char(13), wide enough for `+919876543210`, and all
        three forms are real in that column."""
        store, executor = repo(**{CSP_BY_CELL: [csp_row()]})
        store.by_initiator_id("+91 98765 43210")
        assert executor.calls == [
            (CSP_BY_CELL, ("9876543210", "919876543210", "+919876543210"))
        ]

    def test_two_partners_on_one_mobile_are_both_returned(self):
        """`CellNumber` is not unique. Returning one would attribute a request
        to an arbitrary partner, which is the guess this system refuses."""
        store, _ = repo(
            **{CSP_BY_CELL: [csp_row("24450001"), csp_row("41930001", provider=778899)]}
        )
        assert len(store.by_initiator_id("9876543210")) == 2

    def test_the_authenticator_key_is_fetched_and_decoded(self):
        store, _ = repo(
            **{
                CSP_BY_CODE: [csp_row()],
                AUTHENTICATOR_BY_PROVIDER: [{"password": ENCODED_KEY}],
            }
        )
        identity = store.by_csp_code("24450001")[0]
        held = store.credentials_for(identity)
        assert held.access_key.reveal() == DECODED_KEY
        assert held.initiator_id == "9876543210"

    def test_the_initiator_id_comes_from_the_row_already_read(self):
        """`ekocsp.CellNumber` is on the identity row, so fetching it again
        would be a second round trip through two SSH hops for a value we have."""
        store, executor = repo(
            **{
                CSP_BY_CODE: [csp_row()],
                AUTHENTICATOR_BY_PROVIDER: [{"password": ENCODED_KEY}],
            }
        )
        store.credentials_for(store.by_csp_code("24450001")[0])
        assert [sql for sql, _ in executor.calls].count(CSP_BY_CODE) == 1

    def test_no_developer_key_ever_comes_from_this_store(self):
        """It lives in 3scale, not in this database."""
        store, _ = repo(
            **{
                CSP_BY_CODE: [csp_row()],
                AUTHENTICATOR_BY_PROVIDER: [{"password": ENCODED_KEY}],
            }
        )
        held = store.credentials_for(store.by_csp_code("24450001")[0])
        assert held.developer_key.is_empty
        assert held.developer_key_fingerprint == ""

    def test_results_are_memoised_within_one_run(self):
        store, executor = repo(**{CSP_BY_CODE: [csp_row()]})
        store.by_csp_code("24450001")
        store.by_csp_code("24450001")
        assert len(executor.calls) == 1


class TestDegradation:
    """Every one of these must produce "cannot verify", never a wrong verdict."""

    def test_a_transport_failure_becomes_lookup_unavailable(self):
        store = MysqlPartnerRepository(BrokenExecutor())
        with pytest.raises(LookupUnavailable):
            store.by_csp_code("24450001")

    def test_a_missing_authenticator_row_leaves_the_key_empty(self):
        store, _ = repo(**{CSP_BY_CODE: [csp_row()], AUTHENTICATOR_BY_PROVIDER: []})
        held = store.credentials_for(store.by_csp_code("24450001")[0])
        assert held.access_key.is_empty

    def test_two_authenticator_rows_are_refused_rather_than_picked(self):
        """`service_provider` was unique when last verified, so two rows means
        the schema changed and a human should look."""
        store, _ = repo(
            **{
                CSP_BY_CODE: [csp_row()],
                AUTHENTICATOR_BY_PROVIDER: [
                    {"password": ENCODED_KEY},
                    {"password": ENCODED_KEY},
                ],
            }
        )
        held = store.credentials_for(store.by_csp_code("24450001")[0])
        assert held.access_key.is_empty

    def test_a_non_numeric_service_provider_is_not_queried_with(self):
        store, executor = repo(**{CSP_BY_CODE: [csp_row(provider="not-a-number")]})
        held = store.credentials_for(store.by_csp_code("24450001")[0])
        assert held.access_key.is_empty
        assert AUTHENTICATOR_BY_PROVIDER not in [sql for sql, _ in executor.calls]

    def test_an_undecodable_password_leaves_the_key_empty(self):
        store, _ = repo(
            **{
                CSP_BY_CODE: [csp_row()],
                AUTHENTICATOR_BY_PROVIDER: [{"password": b"}}}not base64{{{"}],
            }
        )
        held = store.credentials_for(store.by_csp_code("24450001")[0])
        assert held.access_key.is_empty


class TestReadOnly:
    def test_a_write_statement_is_refused_before_it_reaches_the_executor(self):
        executor = FakeExecutor()
        store = MysqlPartnerRepository(executor)
        with pytest.raises(LookupUnavailable, match="reads only"):
            store._fetch("UPDATE ekocsp SET CellNumber = %s", ("x",))
        assert executor.calls == []

    def test_every_query_this_module_issues_is_a_select(self):
        """A guard on the constants themselves, so a new query cannot be added
        as a write and only be caught if someone happens to exercise it."""
        for sql in (CSP_BY_CODE, CSP_BY_CELL, AUTHENTICATOR_BY_PROVIDER):
            assert sql.strip().lower().startswith("select")

    def test_no_query_interpolates_a_value(self):
        """Bind parameters only. These queries are built from text a partner
        wrote in an email, so a formatted string here is an injection."""
        for sql in (CSP_BY_CODE, CSP_BY_CELL, AUTHENTICATOR_BY_PROVIDER):
            assert "%s" in sql
            assert "'" not in sql
            assert '"' not in sql


class TestResolverDegradation:
    """An outage must not be reported to a partner as a fact about them."""

    def test_an_unreachable_store_is_not_partner_not_found(self, registry):
        from app.domain.models import Thread
        from app.partners.models import ResolutionOutcome
        from app.partners.resolver import resolve
        from tests.conftest import make_prod_request

        thread = Thread(
            thread_id="t1",
            subject="Production API failing, Eko Code: 24450001",
            messages=(),
        )
        resolution = resolve(thread, make_prod_request(), MysqlPartnerRepository(BrokenExecutor()))
        assert resolution.outcome is ResolutionOutcome.LOOKUP_UNAVAILABLE
        assert not resolution.identified

    def test_the_reply_asks_the_partner_for_nothing(
        self, registry, prod_profile, prod_partner
    ):
        """There is nothing they can do about our SSH tunnel."""
        from app.diagnosis.engine import diagnose
        from app.partners.models import PartnerResolution, ResolutionOutcome
        from tests.conftest import make_prod_context

        unavailable = PartnerResolution(
            ResolutionOutcome.LOOKUP_UNAVAILABLE,
            signal="partner store unreachable",
            detail="could not reach the bastion hop",
        )
        context = make_prod_context(registry, prod_profile, unavailable)
        issue = diagnose(context).by_rule("PARTNER.RESOLUTION")[0]
        assert "could not be reached" in issue.explanation
        assert "No action is needed from you" in issue.solution
        assert "does not match" not in issue.explanation


class TestDeveloperKeyEdges:
    """Judging a redacted Developer Key against a partially-known one.

    Neither side is whole. ``server_creds_share`` stores ``443a5…8622`` because
    the key itself lives in 3scale and is never persisted; the partner sent
    ``443a5**************8622`` because they redacted it. The overlap is still a
    real verdict, and it is the only thing that can answer them -- the
    fingerprint beside it has no whole value to hash.
    """

    LEDGER_EDGES = "443a5…8622"

    @staticmethod
    def _mask(value: str, lead: int = 5, tail: int = 4) -> str:
        return f"{value[:lead]}{'*' * 18}{value[-tail:]}"

    def _profile(self, edges: str = LEDGER_EDGES):
        from app.config.environments import ProductionFoundation

        return ProductionFoundation(
            host="api.eko.in",
            port=25002,
            version_prefix="/ekoicici/v3",
            developer_key_fingerprint="a1b2c3d4e5f60718",
            developer_key_edges=edges,
        )

    def test_matching_ends_agree(self):
        from app.config.environments import MaskedMatch

        assert self._profile().masked_agreement(
            "developer_key", "443a5**************8622"
        ) is MaskedMatch.AGREES

    def test_a_different_end_differs(self):
        from app.config.environments import MaskedMatch

        assert self._profile().masked_agreement(
            "developer_key", "443a5**************9999"
        ) is MaskedMatch.DIFFERS

    def test_a_different_start_differs(self):
        from app.config.environments import MaskedMatch

        assert self._profile().masked_agreement(
            "developer_key", "99999**************8622"
        ) is MaskedMatch.DIFFERS

    def test_only_the_overlap_is_compared(self):
        """They revealed eight leading characters; we stored five. Five is what
        can be checked -- claiming the other three would compare their key
        against nothing."""
        from app.config.environments import MaskedMatch

        assert self._profile().masked_agreement(
            "developer_key", "443a5f1c**********8622"
        ) is MaskedMatch.AGREES

    def test_no_edge_record_says_nothing(self):
        """A partner provisioned before the column existed. Not recoverable, and
        must not become a verdict."""
        from app.config.environments import MaskedMatch

        assert self._profile(edges="").masked_agreement(
            "developer_key", "443a5**************8622"
        ) is MaskedMatch.UNKNOWN

    def test_the_masked_status_is_invalid_only_on_a_real_disagreement(self):
        from app.config.masking import Secret
        from app.domain.enums import ValidationStatus

        strategy = self._profile().strategy_for("developer_key")
        assert strategy.compare("443a5**************9999", Secret("")) is ValidationStatus.INVALID
        assert (
            strategy.compare("443a5**************8622", Secret(""))
            is ValidationStatus.UNCONFIRMED
        )

    def test_a_whole_key_is_still_judged_by_fingerprint(self):
        """The edges must not displace the stronger check."""
        from app.config.environments import ProductionFoundation
        from app.config.masking import Secret
        from app.domain.enums import ValidationStatus
        from app.partners.fingerprints import fingerprint

        key = "aaaabbbbccccddddeeeeffff00001111"
        profile = ProductionFoundation(
            host="api.eko.in",
            port=25002,
            version_prefix="/ekoicici/v3",
            developer_key_fingerprint=fingerprint(key),
            developer_key_edges="aaaab…1111",
        )
        strategy = profile.strategy_for("developer_key")
        assert strategy.compare(key, Secret("")) is ValidationStatus.VALID
        assert (
            strategy.compare("ffffbbbbccccddddeeeeffff00001111", Secret(""))
            is ValidationStatus.INVALID
        )

    def test_the_edge_record_is_offered_back_as_the_hint(self):
        """Production may never state the key. The edges are already the shape a
        hint takes, so withholding them would tell the partner less than we
        know for no gain."""
        assert self._profile().masked_hint_for("developer_key") == self.LEDGER_EDGES

    def test_the_ledger_column_is_read_when_present(self, tmp_path):
        import sqlite3

        from app.partners.provisioning_store import ProvisioningStore

        path = tmp_path / "provisioning.sqlite3"
        with sqlite3.connect(path) as conn:
            conn.execute(
                "CREATE TABLE requests (csp_code TEXT PRIMARY KEY, "
                "user_key_fingerprint TEXT, user_key_edges TEXT)"
            )
            conn.execute(
                "INSERT INTO requests VALUES (?, ?, ?)",
                ("48820001", "a1b2c3d4e5f60718", self.LEDGER_EDGES),
            )
        assert ProvisioningStore(path).edges_for("48820001") == self.LEDGER_EDGES

    def test_a_ledger_without_the_column_degrades_quietly(self, tmp_path):
        """The rack's file is at the older schema until that project is
        deployed. Asking for a missing column is a sqlite error, not a NULL, and
        it must not take a run down."""
        import sqlite3

        from app.partners.provisioning_store import ProvisioningStore

        path = tmp_path / "old.sqlite3"
        with sqlite3.connect(path) as conn:
            conn.execute(
                "CREATE TABLE requests (csp_code TEXT PRIMARY KEY, user_key_fingerprint TEXT)"
            )
            conn.execute("INSERT INTO requests VALUES (?, ?)", ("48820001", "a1b2c3d4e5f60718"))
        store = ProvisioningStore(path)
        assert store.edges_for("48820001") == ""
        # The fingerprint path is untouched by the missing column.
        assert store.fingerprint_for("48820001") == "a1b2c3d4e5f60718"


class TestSupplement:
    """The database cannot hold a Developer Key, so the local file may supply it.

    Not an edge case: the provisioning ledger only knows partners *this* pipeline
    provisioned, and support mail arrives from partners onboarded years earlier.
    Without this the Developer Key line reads "could not check it" for most of
    the mailbox even with the database fully configured.
    """

    class Supplement:
        def __init__(self, credentials):
            self.credentials = credentials

        def by_csp_code(self, csp_code):
            return ()

        def by_initiator_id(self, initiator_id):
            return ()

        def credentials_for(self, identity):
            return self.credentials

        def close(self):
            pass

    class BrokenSupplement(Supplement):
        def credentials_for(self, identity):
            raise RuntimeError("the local file is corrupt")

    def _store(self, supplement):
        return MysqlPartnerRepository(
            FakeExecutor(
                {
                    CSP_BY_CODE: [csp_row()],
                    AUTHENTICATOR_BY_PROVIDER: [{"password": ENCODED_KEY}],
                }
            ),
            supplement=supplement,
        )

    def test_the_edges_come_from_the_file(self):
        from app.partners.models import PartnerCredentials

        store = self._store(self.Supplement(PartnerCredentials(developer_key_edges="443a5…8622")))
        held = store.credentials_for(store.by_csp_code("24450001")[0])
        assert held.developer_key_edges == "443a5…8622"
        # ...and the database still wins for everything it holds.
        assert held.access_key.reveal() == DECODED_KEY
        assert held.initiator_id == "9876543210"

    def test_a_stale_file_cannot_override_the_live_credentials(self):
        """The whole risk of a second source. A hand-maintained file goes stale;
        `ekocsp` is what the credentials were issued from."""
        from app.config.masking import Secret
        from app.partners.models import PartnerCredentials

        store = self._store(
            self.Supplement(
                PartnerCredentials(
                    initiator_id="0000000000",
                    access_key=Secret("11111111-1111-4111-8111-111111111111"),
                    developer_key_edges="443a5…8622",
                )
            )
        )
        held = store.credentials_for(store.by_csp_code("24450001")[0])
        assert held.initiator_id == "9876543210"
        assert held.access_key.reveal() == DECODED_KEY

    def test_a_broken_supplement_does_not_cost_the_database_answer(self):
        store = self._store(self.BrokenSupplement(None))
        held = store.credentials_for(store.by_csp_code("24450001")[0])
        assert held.access_key.reveal() == DECODED_KEY
        assert held.developer_key_edges == ""

    def test_no_supplement_is_the_normal_case(self):
        store = self._store(None)
        held = store.credentials_for(store.by_csp_code("24450001")[0])
        assert held.developer_key_edges == ""
