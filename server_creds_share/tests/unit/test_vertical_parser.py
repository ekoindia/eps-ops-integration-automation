from __future__ import annotations

import pytest

from eko_provision.db.vertical_parser import parse_vertical, single_row

ONE_ROW = """*************************** 1. row ***************************
        CSPCode: 41570001
    DisplayName: ZENTRO FINTECH PRIVATE LIMITED (41570001)
service_provider: 51744
     CellNumber: 6000005341
1 row in set (0.00 sec)
"""

TWO_ROWS = """*************************** 1. row ***************************
        CSPCode: 41570001
    DisplayName: FIRST PARTNER LIMITED
*************************** 2. row ***************************
        CSPCode: 41570002
    DisplayName: SECOND PARTNER LIMITED
2 rows in set (0.01 sec)
"""

EMPTY = "Empty set (0.00 sec)\n"

WITH_NULLS = """*************************** 1. row ***************************
        CSPCode: 41570001
    DisplayName: NULL
     CellNumber:
service_provider: 51744
1 row in set (0.00 sec)
"""

# A DisplayName containing a newline: varchar(400) filled in by humans, and confirmed to contain
# double spaces in production, so a stray newline is entirely plausible.
MULTILINE = """*************************** 1. row ***************************
        CSPCode: 41570001
    DisplayName: ZENTRO FINTECH
PRIVATE LIMITED
     CellNumber: 6000005341
1 row in set (0.00 sec)
"""


def test_single_row_fields() -> None:
    rows = parse_vertical(ONE_ROW)
    assert len(rows) == 1
    assert rows[0]["CSPCode"] == "41570001"
    assert rows[0]["DisplayName"] == "ZENTRO FINTECH PRIVATE LIMITED (41570001)"
    assert rows[0]["service_provider"] == "51744"
    assert rows[0]["CellNumber"] == "6000005341"


def test_two_rows() -> None:
    rows = parse_vertical(TWO_ROWS)
    assert [r["CSPCode"] for r in rows] == ["41570001", "41570002"]


def test_empty_set_is_no_rows_not_an_error() -> None:
    """Zero rows is a legitimate answer the caller turns into a quarantine; conflating it with a
    parse failure would lose that distinction."""
    assert parse_vertical(EMPTY) == []


def test_blank_input() -> None:
    assert parse_vertical("") == []
    assert parse_vertical("   \n  ") == []


def test_null_becomes_none() -> None:
    row = parse_vertical(WITH_NULLS)[0]
    assert row["DisplayName"] is None


def test_empty_value_stays_an_empty_string() -> None:
    """An empty CellNumber is different from a NULL one -- 11,953 live rows have the former."""
    row = parse_vertical(WITH_NULLS)[0]
    assert row["CellNumber"] == ""


def test_multiline_value_keeps_its_newline() -> None:
    row = parse_vertical(MULTILINE)[0]
    assert row["DisplayName"] == "ZENTRO FINTECH\nPRIVATE LIMITED"
    assert row["CellNumber"] == "6000005341"


def test_double_spaces_in_a_value_are_preserved() -> None:
    """Production DisplayNames really do contain them (SHARVIN GAURAV  SOFTWARE …)."""
    output = (
        "*************************** 1. row ***************************\n"
        "    DisplayName: SHARVIN GAURAV  SOFTWARE OPC  PRIVATE LIMITED\n"
        "1 row in set (0.00 sec)\n"
    )
    assert parse_vertical(output)[0]["DisplayName"] == (
        "SHARVIN GAURAV  SOFTWARE OPC  PRIVATE LIMITED"
    )


def test_banner_before_the_first_row_is_ignored() -> None:
    output = "Warning: something\nmysql: [Warning] Using a password on the CLI\n" + ONE_ROW
    assert parse_vertical(output)[0]["CSPCode"] == "41570001"


def test_crlf_line_endings() -> None:
    assert parse_vertical(ONE_ROW.replace("\n", "\r\n"))[0]["CSPCode"] == "41570001"


def test_footer_variants_are_not_data() -> None:
    for footer in ("1 row in set (0.00 sec)", "42 rows in set", "Query OK, 0 rows affected"):
        output = (
            "*************************** 1. row ***************************\n"
            "  CSPCode: 41570001\n" + footer + "\n"
        )
        row = parse_vertical(output)[0]
        assert list(row) == ["CSPCode"]


def test_values_containing_colons_survive() -> None:
    output = (
        "*************************** 1. row ***************************\n"
        "  note: time is 10:30:00 sharp\n"
        "1 row in set\n"
    )
    assert parse_vertical(output)[0]["note"] == "time is 10:30:00 sharp"


def test_trailing_whitespace_is_stripped_from_values() -> None:
    output = (
        "*************************** 1. row ***************************\n"
        "  CSPCode: 41570001   \n"
        "1 row in set\n"
    )
    assert parse_vertical(output)[0]["CSPCode"] == "41570001"


# -- single_row ---------------------------------------------------------------------------------


def test_single_row_returns_the_row() -> None:
    row = single_row(ONE_ROW)
    assert row is not None
    assert row["CSPCode"] == "41570001"


def test_single_row_returns_none_for_empty() -> None:
    assert single_row(EMPTY) is None


def test_single_row_rejects_multiple() -> None:
    """'Which of these two partners did you mean' is not a question this layer may answer."""
    with pytest.raises(ValueError, match="at most one row"):
        single_row(TWO_ROWS)
