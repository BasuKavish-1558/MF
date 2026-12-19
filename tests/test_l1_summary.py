"""L1 summary sheet parsing."""

from __future__ import annotations

from datetime import date, datetime
from typing import Any

import pandas as pd
import pytest

from ingest import IngestError
from ingest.columns import SUMMARY, map_columns
from ingest.detect import build_column_map
from ingest.pipeline import IngestResult
from ingest.summary import SUMMARY_COLUMNS, parse_rate, parse_sip_day, parse_summary


def test_fixture_summary(result: IngestResult, expected: dict[str, Any]) -> None:
    meta = result.funds_meta
    assert meta is not None
    assert list(meta.columns) == SUMMARY_COLUMNS
    assert len(meta) == expected["summary_rows"]  # totals/pivot after the blank row ignored
    assert meta["name_raw"].tolist() == expected["summary_names"]
    days = [None if pd.isna(d) else int(d) for d in meta["sip_day"]]
    assert days == expected["summary_sip_days"]
    assert meta["mode"].tolist() == expected["summary_modes"]
    first = meta.iloc[0]
    assert first["urn"] == "URN0001" and first["folio"] == "701168584048"
    assert first["sip_amount"] == 5000 and first["start_date"] == date(2024, 9, 4)
    assert first["agent"] == "BM" and first["category"] == "Sectoral"
    assert first["target"] == 100000 and first["exit_load_text"].startswith("1% exit load")
    assert first["sheet_installments"] == 7 and first["sheet_invested"] == 45000
    assert first["sheet_value"] == 52000 and first["sheet_interest"] == 7000
    assert first["sheet_xirr"] == pytest.approx(0.142)
    assert meta.iloc[1]["sheet_xirr"] == pytest.approx(0.135)
    assert meta.iloc[2]["target"] == "Retirement"
    first_row = expected["summary_header_row"] + 1
    assert meta["src_row"].tolist() == list(range(first_row, first_row + expected["summary_rows"]))


@pytest.mark.parametrize(
    ("raw", "out"),
    [("2nd", (2, "SIP")), ("20th", (20, "SIP")), ("1st", (1, "SIP")), ("3rd", (3, "SIP")),
     ("One time", (None, "LUMPSUM")), ("Lumpsum", (None, "LUMPSUM")),
     ("lump sum", (None, "LUMPSUM")), (5, (5, "SIP")), (5.0, (5, "SIP")), (40, (None, "SIP")),
     (5.5, (None, "SIP")), ("32nd", (None, "SIP")), ("abc", (None, "SIP")), (None, (None, "SIP"))],
)  # fmt: skip
def test_parse_sip_day(raw: Any, out: tuple) -> None:
    assert parse_sip_day(raw) == out


def test_parse_rate() -> None:
    assert parse_rate("14.2%") == pytest.approx(0.142)
    assert parse_rate(0.1) == 0.1
    assert parse_rate("x%") is None
    assert parse_rate(None) is None


def test_rows_without_name_dropped_and_stop_at_blank() -> None:
    grid = [
        ["MF Type", "SIP Amount (Rs)", "Agent", "Start Date"],
        ["Fund A", "5,000", "BM", "06/04/2024"],
        [None, 100, "KB", None],
        ["Fund B", None, None, datetime(2024, 1, 2)],
        [None, None, None, None],
        ["Total", 5000, None, None],
    ]
    df = parse_summary(grid, 0, build_column_map(grid, 0, SUMMARY))
    assert df["name_raw"].tolist() == ["Fund A", "Fund B"]
    assert df["sip_amount"].iloc[0] == 5000 and pd.isna(df["sip_amount"].iloc[1])
    assert df["start_date"].tolist() == [date(2024, 4, 6), date(2024, 1, 2)]
    assert df["src_row"].tolist() == [2, 4]


def test_empty_summary_and_missing_name() -> None:
    grid = [["MF Type", "SIP Amount", "Agent"]]
    assert parse_summary(grid, 0, build_column_map(grid, 0, SUMMARY)).empty
    no_name = [["URN", "SIP Amount", "Agent"]]
    with pytest.raises(IngestError, match="no fund name"):
        parse_summary(no_name, 0, map_columns(no_name[0], SUMMARY))
