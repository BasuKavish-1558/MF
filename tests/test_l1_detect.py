"""L1 detection: header rows, table bounds and sheet roles by content."""

from __future__ import annotations

from pathlib import Path

import pytest

from ingest import IngestError
from ingest.columns import LEDGER, SUMMARY
from ingest.detect import build_column_map, classify_sheets, find_header_row, table_bounds
from ingest.reader import load_workbook


@pytest.fixture(scope="module")
def wb(messy_path: Path) -> dict:
    return load_workbook(messy_path)


def test_header_rows(wb: dict) -> None:
    assert find_header_row(wb["Txns"], LEDGER) == 2
    assert find_header_row(wb["Summary"], SUMMARY) == 1
    assert find_header_row(wb["Summary"], LEDGER) is None
    assert find_header_row(wb["NPS"], SUMMARY) is None


def test_header_needs_three_columns() -> None:
    assert find_header_row([["Date", "Amount"], [1, 2]], LEDGER) is None
    assert find_header_row([["x"], ["Date", "Amount", "MF Name"]], LEDGER) == 1


def test_header_beyond_scan_window_not_found() -> None:
    grid = [["junk"]] * 20 + [["Date", "Amount", "MF Name"]]
    assert find_header_row(grid, LEDGER) is None


def test_table_bounds_exclude_helper_copies(wb: dict) -> None:
    assert table_bounds(wb["Txns"], 2) == (0, 6)  # A:G, helper copy at Y excluded


def test_table_bounds_keep_single_unnamed_column(wb: dict) -> None:
    assert table_bounds(wb["Summary"], 1, SUMMARY) == (0, 18)


def test_table_bounds_start_at_first_mapped() -> None:
    grid = [["Notes", "MF Name", "Date", None, None, "Amount"]]
    assert table_bounds(grid, 0) == (1, 2)


def test_table_bounds_requires_mapped_header() -> None:
    with pytest.raises(IngestError, match="does not look like"):
        table_bounds([["foo", "bar"]], 0)


def test_build_column_map_records_bounds(wb: dict) -> None:
    cmap = build_column_map(wb["Txns"], 2, LEDGER)
    assert cmap.bounds == (0, 6)
    assert set(cmap.columns) == {"name", "folio", "date", "amount", "nav", "code"}


def test_classify_by_content(wb: dict) -> None:
    assert classify_sheets(wb) == {"ledger": "Txns", "summary": "Summary"}


def test_classify_independent_of_names_and_order(wb: dict) -> None:
    renamed = {"Zeta": wb["NPS"], "A1": wb["Txns"], "Other": wb["Summary"]}
    assert classify_sheets(renamed) == {"ledger": "A1", "summary": "Other"}


def test_classify_ledger_only(wb: dict) -> None:
    assert classify_sheets({"Only": wb["Txns"]}) == {"ledger": "Only", "summary": None}


def test_classify_no_ledger_lists_sheets(wb: dict) -> None:
    with pytest.raises(IngestError, match="Sheets seen: 'Summary', 'NPS'"):
        classify_sheets({"Summary": wb["Summary"], "NPS": wb["NPS"]})


def test_classify_prefers_pure_ledger() -> None:
    hybrid = [["MF Name", "Date", "Amount", "SIP Amount", "Agent"]]
    pure = [["MF Name", "Date", "Amount", "NAV"]]
    assert classify_sheets({"hybrid": hybrid, "pure": pure}) == {
        "ledger": "pure",
        "summary": "hybrid",
    }
