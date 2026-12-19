"""L1 ledger parsing on small hand-made grids (fixture anchors live in test_l1_pipeline)."""

from __future__ import annotations

from datetime import date, datetime

import pandas as pd
import pytest

from ingest import IngestError
from ingest.columns import LEDGER, map_columns
from ingest.detect import build_column_map
from ingest.ledger import TRANSACTION_COLUMNS, fund_house, fund_slug, parse_ledger

HDR = ["MF Name", "Folio No.", "Date", "Amount", "NAV", "MF Code"]
AS_ON = datetime(2025, 4, 6)


def _parse(rows: list[list], header: list | None = None) -> pd.DataFrame:
    grid = [list(header or HDR)] + [list(r) for r in rows]
    return parse_ledger(grid, 0, build_column_map(grid, 0, LEDGER), sheet_name="S")


def test_block_fill_down_and_contract_columns() -> None:
    df = _parse(
        [
            ["Axis Bluechip Fund", 123, datetime(2024, 1, 5), -5000, 50.0, 120465],
            [None, None, datetime(2024, 2, 5), -5000, 51.0, 120465],
            [None, None, AS_ON, 11000, 55.0, 120465],
        ]
    )
    assert list(df.columns) == TRANSACTION_COLUMNS
    assert df["fund_name_raw"].tolist() == ["Axis Bluechip Fund"] * 3
    assert df["folio"].tolist() == ["123"] * 3
    assert df["type"].tolist() == ["BUY", "BUY", "VALUATION"]
    assert df["src_row"].tolist() == [2, 3, 4]
    assert df["src_sheet"].unique().tolist() == ["S"]
    assert df["code_raw"].iloc[0] == "120465"
    assert df["txn_id"].tolist() == ["T00001", "T00002", "T00003"]
    assert df["date"].iloc[0] == date(2024, 1, 5)
    assert df["link_id"].isna().all() and str(df["link_id"].dtype) == "Int64"
    assert df.attrs["as_on_date"] == date(2025, 4, 6)


def test_folio_kept_as_trimmed_string() -> None:
    df = _parse([["F", " 9651543/82 ", AS_ON, 100, None, None], ["G", 7.0, AS_ON, 5, None, None]])
    assert df["folio"].tolist() == ["9651543/82", "7"]


def test_positive_not_last_or_not_as_on_is_redeem() -> None:
    df = _parse(
        [
            ["A Fund", 1, datetime(2024, 1, 1), -1000, None, None],
            [None, None, datetime(2024, 6, 1), 500, None, None],
            [None, None, AS_ON, 900, None, None],
            ["B Fund", 2, datetime(2024, 1, 1), -1000, None, None],
            [None, None, datetime(2024, 9, 1), 1200, None, None],  # exited, last row
            ["C Fund", 3, datetime(2024, 1, 1), -1000, None, None],
            [None, None, AS_ON, 1100, None, None],
        ]
    )
    assert df["type"].tolist() == [
        "BUY",
        "REDEEM",
        "VALUATION",
        "BUY",
        "REDEEM",
        "BUY",
        "VALUATION",
    ]


def test_as_on_is_most_common_last_date() -> None:
    df = _parse(
        [
            ["A", 1, datetime(2024, 1, 1), -1, None, None],
            [None, None, datetime(2025, 1, 1), 5, None, None],
            ["B", 2, datetime(2024, 1, 1), -1, None, None],
            [None, None, datetime(2024, 12, 1), 5, None, None],
            ["C", 3, datetime(2024, 1, 1), -1, None, None],
            [None, None, datetime(2024, 12, 1), 5, None, None],
        ]
    )
    assert df.attrs["as_on_date"] == date(2024, 12, 1)
    assert df["type"].tolist() == ["BUY", "REDEEM", "BUY", "VALUATION", "BUY", "VALUATION"]


def test_no_valuation_falls_back_to_latest_date() -> None:
    df = _parse(
        [
            ["A", 1, datetime(2024, 1, 1), -1000, None, None],
            [None, None, datetime(2024, 3, 1), -1000, None, None],
        ]
    )
    assert df.attrs["as_on_date"] == date(2024, 3, 1)
    assert "latest transaction date" in df.attrs["warnings"][0]


def test_partial_rows_kept_with_notes_and_empty_rows_skipped() -> None:
    df = _parse(
        [
            ["A", 1, datetime(2024, 1, 1), -1000, None, None],
            [None, None, None, -2000, None, None],
            [None, None, datetime(2024, 2, 1), None, 10.0, None],
            [None, None, "31/31/2024", -3000, None, None],
            [None, None, datetime(2024, 3, 1), "abc", None, None],
            [None, None, None, None, 12.0, "code-only"],
            [None, None, None, None, None, None],
            [None, None, AS_ON, 0, None, None],
        ]
    )
    assert df["parse_note"].tolist()[1:] == [
        "missing date", "missing amount", "unparseable date", "unparseable amount", "zero amount",
    ]  # fmt: skip
    assert pd.isna(df["parse_note"].iloc[0])
    types = [None if pd.isna(t) else t for t in df["type"]]  # pandas 3: missing str -> NaN
    assert types[1:] == ["BUY", None, "BUY", None, None]
    assert df.attrs["rows_skipped"] == {"no_date_or_amount": 1, "blank": 1}


def test_fund_key_unique_and_folio_split() -> None:
    df = _parse(
        [
            ["Axis India Manufacturing", "910-1", datetime(2024, 1, 1), -1, None, None],
            ["Axis India Manufacturing", "910-2", datetime(2024, 1, 1), -1, None, None],
            ["Axis India Manufacturing", "910-1", datetime(2024, 1, 1), -1, None, None],
            ["No Folio Fund", None, datetime(2024, 1, 1), -1, None, None],
        ]
    )
    assert df["fund_key"].tolist() == [
        "axis-india-manufacturing__9101",
        "axis-india-manufacturing__9102",
        "axis-india-manufacturing__9101-2",
        "no-folio-fund__nofolio",
    ]
    assert df["block_id"].tolist() == [1, 2, 3, 4]


def test_duplicates_and_order_preserved() -> None:
    dup = [None, None, datetime(2024, 1, 1), -500, 10.0, None]
    df = _parse([["A", 1, datetime(2024, 3, 1), -500, 10.0, None], dup, list(dup)])
    assert len(df) == 3
    assert [d.month for d in df["date"]] == [3, 1, 1]


def test_junk_wide_row_outside_table_and_before_first_block() -> None:
    header = HDR + [None] * 10 + ["MF Name", "Date", "Amount"]
    junk = [45000] * 19
    helper_only = [None] * 16 + ["A", datetime(2024, 1, 1), -1]
    df = _parse(
        [
            [None, None, datetime(2024, 1, 1), -1, None, None],
            junk,
            helper_only,
            ["A", 1, datetime(2024, 1, 1), -1, None, None, None, None, "note"],
        ],
        header=header,
    )
    assert len(df) == 1
    assert df.attrs["rows_skipped"] == {
        "before_first_block": 1,
        "junk_wide_row": 1,
        "outside_table": 1,
    }


def test_txn_type_column_signs_positive_amounts() -> None:
    header = ["Fund Name", "Folio", "Txn Date", "Amount", "Transaction Type"]
    df = _parse(
        [
            ["A", 1, datetime(2024, 1, 1), 1000, "Purchase"],
            [None, None, datetime(2024, 2, 1), 1000, "SIP"],
            [None, None, datetime(2024, 3, 1), 500, "Redemption"],
            [None, None, datetime(2024, 3, 2), 400, "Switch Out"],
            [None, None, datetime(2024, 3, 3), 300, "Bonus"],
        ],
        header=header,
    )
    assert df["amount"].tolist() == [-1000, -1000, 500, 400, 300]
    assert df["parse_note"].iloc[4] == "unknown transaction type"


def test_txn_type_ignored_when_amounts_already_signed() -> None:
    header = ["Fund Name", "Folio", "Txn Date", "Amount", "Transaction Type"]
    df = _parse(
        [
            ["A", 1, datetime(2024, 1, 1), -1000, "Redemption"],
            [None, None, AS_ON, 900, "Valuation"],
        ],
        header=header,
    )
    assert df["amount"].tolist() == [-1000, 900]


def test_empty_ledger_and_missing_columns() -> None:
    df = _parse([])
    assert df.empty and list(df.columns) == TRANSACTION_COLUMNS
    assert df.attrs["as_on_date"] is None
    grid = [["MF Name", "Folio", "NAV", "Amount"]]
    with pytest.raises(IngestError, match="missing required column"):
        parse_ledger(grid, 0, map_columns(grid[0], LEDGER))


def test_colmap_without_bounds_uses_mapped_span() -> None:
    grid = [HDR, ["A", 1, AS_ON, 100, 1.0, 9]]
    df = parse_ledger(grid, 0, map_columns(HDR, LEDGER))
    assert len(df) == 1 and df["type"].iloc[0] == "VALUATION"


def test_slug_and_house() -> None:
    assert fund_slug("DELTA INDEX FUND DIRECT GROWTH ") == "delta-index-fund-direct-growth"
    assert (
        fund_slug("Gamma Healthcare Fund -Direct - Growth") == "gamma-healthcare-fund-direct-growth"
    )
    assert fund_slug("---") == "unnamed"
    assert fund_house("  Axis Bluechip") == "axis"
    assert fund_house("") == ""


def test_wide_helper_copies_are_not_junk() -> None:
    """Regression (real workbook): several helper copies to the right put 15-31 filled cells
    outside the table on normal rows; those rows must be kept, only a true junk row skipped."""
    copies = 4
    header = HDR + [None] * 18  # gap up to column Y
    for _ in range(copies):
        header += HDR + [None]

    def wide(cells: list) -> list:
        row = cells + [None] * 18
        for _ in range(copies):
            row += cells + [None]
        return row

    rows = [
        wide(["Axis Bluechip", 9101, datetime(2024, 1, 5), -5000, 50.0, 120465]),
        wide([None, None, datetime(2024, 2, 5), -5000, 51.0, 120465]),
        wide([None, None, datetime(2024, 3, 5), -5000, 52.0, 120465]) + ["note"],
        [45000] * 60,
        wide(["Axis Midcap", 9102, AS_ON, 900, 10.0, 1]),
    ]
    df = _parse(rows, header=header)
    assert df["fund_name_raw"].tolist() == ["Axis Bluechip"] * 3 + ["Axis Midcap"]
    assert df.attrs["rows_skipped"] == {"junk_wide_row": 1}
