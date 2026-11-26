from __future__ import annotations

from typing import Any

import pytest

from eko_provision.db.mysql_client import (
    AUTHENTICATOR_QUERY,
    CSP_QUERY,
    MysqlClient,
)
from eko_provision.db.transport import ShellExecutor
from eko_provision.errors import ProvisionError, QuarantineError

# Values mirroring the live row for CSPCode 37728001, including its real double spaces.
LIVE_DISPLAY_NAME = "SHARVIN GAURAV  SOFTWARE OPC  PRIVATE LIMITED"


class FakeExecutor:
    """Canned rows, plus a record of what was asked. No network."""

    def __init__(self, rows: list[dict[str, Any]] | None = None) -> None:
        self.rows = rows if rows is not None else []
        self.calls: list[tuple[str, tuple[Any, ...]]] = []

    def fetch_all(self, sql: str, params: tuple[Any, ...]) -> list[dict[str, Any]]:
        self.calls.append((sql, params))
        return self.rows


def _csp_row(**overrides: Any) -> dict[str, Any]:
    row = {
        "CSPCode": "37728001",
        "DisplayName": LIVE_DISPLAY_NAME,
        "service_provider": 51744,
        "CellNumber": "7000092143",
    }
    row.update(overrides)
    return row


# -- query 1 ------------------------------------------------------------------------------------


def test_resolves_the_live_shaped_row() -> None:
    client = MysqlClient(FakeExecutor([_csp_row()]))
    record = client.fetch_csp_record("37728001")
    assert record.display_name == LIVE_DISPLAY_NAME
    assert record.service_provider == "51744"
    assert record.cell == "7000092143"


def test_query_uses_the_confirmed_column_names() -> None:
    """The spec's `cell` does not exist; it is `CellNumber`. See docs/PLAN.md 8a."""
    assert "CellNumber" in CSP_QUERY
    assert "CSPCode" in CSP_QUERY
    assert " cell " not in CSP_QUERY
    assert "SELECT *" not in CSP_QUERY


def test_parameters_are_bound_not_interpolated() -> None:
    executor = FakeExecutor([_csp_row()])
    MysqlClient(executor).fetch_csp_record("37728001")
    sql, params = executor.calls[0]
    assert "%s" in sql
    assert params == ("37728001",)
    assert "37728001" not in sql


def test_zero_rows_quarantines_with_a_useful_message() -> None:
    """The real case: C7728001 does not exist; the code is 37728001."""
    with pytest.raises(QuarantineError, match="mistranscribed"):
        MysqlClient(FakeExecutor([])).fetch_csp_record("C7728001")


def test_multiple_rows_quarantines() -> None:
    with pytest.raises(QuarantineError, match="2 ekocsp rows"):
        MysqlClient(FakeExecutor([_csp_row(), _csp_row()])).fetch_csp_record("37728001")


def test_empty_display_name_quarantines() -> None:
    with pytest.raises(QuarantineError, match="DisplayName is empty"):
        MysqlClient(FakeExecutor([_csp_row(DisplayName="")])).fetch_csp_record("37728001")


def test_null_display_name_quarantines() -> None:
    with pytest.raises(QuarantineError, match="DisplayName is empty"):
        MysqlClient(FakeExecutor([_csp_row(DisplayName=None)])).fetch_csp_record("37728001")


def test_empty_service_provider_quarantines() -> None:
    with pytest.raises(QuarantineError, match="service_provider is empty"):
        MysqlClient(FakeExecutor([_csp_row(service_provider=None)])).fetch_csp_record("37728001")


def test_empty_cell_number_is_carried_through_not_rejected_here() -> None:
    """11,953 live rows have an empty CellNumber. The quarantine belongs to the username/identity
    derivation, not to the query layer -- keeping them separate makes the error specific."""
    record = MysqlClient(FakeExecutor([_csp_row(CellNumber="")])).fetch_csp_record("37728001")
    assert record.cell == ""


def test_char_columns_arriving_as_bytes_are_decoded() -> None:
    row = _csp_row(DisplayName=LIVE_DISPLAY_NAME.encode(), CellNumber=b"7000092143")
    record = MysqlClient(FakeExecutor([row])).fetch_csp_record("37728001")
    assert record.display_name == LIVE_DISPLAY_NAME
    assert record.cell == "7000092143"


# -- query 2 ------------------------------------------------------------------------------------


def test_fetches_the_authenticator_as_bytes() -> None:
    blob = b"NjkxYWMyYjEtMzlmZi1iM2MwLTUxNjYtOGY1MjIzMmYxYjhh"
    result = MysqlClient(FakeExecutor([{"password": blob}])).fetch_authenticator("51744")
    assert result == blob


def test_service_provider_is_cast_to_int() -> None:
    """The column is int(11); MySQL would coerce a string, but a non-numeric value should fail
    here rather than silently match nothing."""
    executor = FakeExecutor([{"password": b"x" * 8}])
    MysqlClient(executor).fetch_authenticator(" 51744 ")
    _sql, params = executor.calls[0]
    assert params == (51744,)


def test_non_numeric_service_provider_quarantines() -> None:
    with pytest.raises(QuarantineError, match="not numeric"):
        MysqlClient(FakeExecutor([])).fetch_authenticator("not-a-number")


def test_zero_authenticator_rows_quarantines() -> None:
    with pytest.raises(QuarantineError, match="no serviceproviderauthenticator row"):
        MysqlClient(FakeExecutor([])).fetch_authenticator("51744")


def test_multiple_authenticator_rows_quarantines() -> None:
    """service_provider was unique when verified (38,826/38,826), so >1 means the schema moved."""
    rows = [{"password": b"a" * 8}, {"password": b"b" * 8}]
    with pytest.raises(QuarantineError, match="unique when last verified"):
        MysqlClient(FakeExecutor(rows)).fetch_authenticator("51744")


def test_null_password_quarantines() -> None:
    with pytest.raises(QuarantineError, match="is NULL"):
        MysqlClient(FakeExecutor([{"password": None}])).fetch_authenticator("51744")


def test_authenticator_query_names_its_column() -> None:
    assert "SELECT password" in AUTHENTICATOR_QUERY
    assert "SELECT *" not in AUTHENTICATOR_QUERY


# -- read-only assertion ------------------------------------------------------------------------


@pytest.mark.parametrize(
    "sql",
    [
        "DELETE FROM ekocsp WHERE CSPCode = %s",
        "UPDATE ekocsp SET DisplayName = %s",
        "INSERT INTO ekocsp VALUES (%s)",
        "DROP TABLE ekocsp",
        "  drop table ekocsp",
    ],
)
def test_writes_are_refused_before_reaching_the_wire(sql: str) -> None:
    client = MysqlClient(FakeExecutor([]), read_only=True)
    with pytest.raises(ProvisionError, match="refusing to run"):
        client._fetch(sql, ("x",))


@pytest.mark.parametrize("sql", ["SELECT 1", "show columns from ekocsp", "EXPLAIN SELECT 1"])
def test_reads_are_allowed(sql: str) -> None:
    MysqlClient(FakeExecutor([]), read_only=True)._fetch(sql, ())


def test_read_only_can_be_disabled_deliberately() -> None:
    client = MysqlClient(FakeExecutor([]), read_only=False)
    client._fetch("UPDATE ekocsp SET x = 1", ())


def test_comment_prefix_does_not_smuggle_a_write_past_the_check() -> None:
    client = MysqlClient(FakeExecutor([]), read_only=True)
    with pytest.raises(ProvisionError, match="refusing to run"):
        client._fetch("/* harmless */ DELETE FROM ekocsp", ())


# -- shell transport interpolation --------------------------------------------------------------


class FakeSsh:
    def exec_command(self, command: str, timeout: float | None = None) -> Any:
        raise AssertionError("should not be reached in these tests")


def test_shell_executor_refuses_unsafe_values(cfg: Any) -> None:
    """No bind parameters exist over a shell, so values must match a strict allowlist."""
    executor = ShellExecutor(FakeSsh(), cfg.mysql)
    with pytest.raises(ProvisionError, match="not plain alphanumeric"):
        executor._interpolate("SELECT 1 FROM t WHERE a = %s", ("'; DROP TABLE ekocsp; --",))


def test_shell_executor_quotes_safe_values(cfg: Any) -> None:
    executor = ShellExecutor(FakeSsh(), cfg.mysql)
    rendered = executor._interpolate(CSP_QUERY, ("37728001",))
    assert "'37728001'" in rendered
    assert "%s" not in rendered


def test_shell_executor_rejects_a_placeholder_count_mismatch(cfg: Any) -> None:
    executor = ShellExecutor(FakeSsh(), cfg.mysql)
    with pytest.raises(ProvisionError, match="placeholders"):
        executor._interpolate("SELECT 1 WHERE a = %s AND b = %s", ("only-one",))
