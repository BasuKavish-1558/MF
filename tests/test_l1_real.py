"""Opt-in test against the user's REAL workbook (CLAUDE.md hard rule 2).

Skipped unless ``MF_REAL_WORKBOOK`` points to a file OUTSIDE the repo. The workbook is never
copied into the repo and nothing from it is printed by this test.
"""

from __future__ import annotations

import os
from datetime import date
from pathlib import Path

import pandas as pd
import pytest

from core.utils import PROJECT_ROOT
from ingest.columns import SUMMARY, is_credential_header, map_columns
from ingest.detect import classify_sheets, find_header_row, table_bounds
from ingest.pipeline import IngestResult, ingest
from ingest.reader import load_workbook

_ENV = os.environ.get("MF_REAL_WORKBOOK", "")
_PATH = Path(_ENV).resolve() if _ENV else None
_OUTSIDE = _PATH is not None and PROJECT_ROOT.resolve() not in _PATH.parents

pytestmark = pytest.mark.skipif(
    not (_PATH and _PATH.is_file() and _OUTSIDE),
    reason="set MF_REAL_WORKBOOK to a workbook outside the repo to run",
)


@pytest.fixture(scope="module")
def real() -> IngestResult:
    assert _PATH is not None
    return ingest(_PATH)


def _rows(res: IngestResult, *parts: str) -> pd.DataFrame:
    df = res.transactions
    name = df["fund_name_raw"].str.lower()
    mask = pd.Series(True, index=df.index)
    for part in parts:
        mask &= name.str.contains(part.lower(), regex=False)
    return df[mask]


def _summary_folios(res: IngestResult, part: str) -> set[str]:
    """The summary sheet's folios (as typed) on the rows whose name contains ``part``: ledger
    folios are checked against the sheet's own values, never against literals in this file."""
    fm = res.funds_meta
    rows = fm[fm["name_raw"].astype(str).str.lower().str.contains(part, regex=False)]
    return {str(f).strip() for f in rows["folio"].dropna()}


def test_real_shape(real: IngestResult) -> None:
    assert real.transactions["fund_key"].nunique() == 55
    assert real.as_on_date == date(2025, 4, 6)
    assert (real.transactions["type"] == "VALUATION").sum() == 54


def test_real_switches(real: IngestResult) -> None:
    df = real.transactions
    outs, ins = df[df["type"] == "SWITCH_OUT"], df[df["type"] == "SWITCH_IN"]
    assert len(outs) == 3 and len(ins) == 3
    assert outs["fund_name_raw"].str.lower().str.contains("bluechip").all()
    assert ins["fund_name_raw"].str.lower().str.contains("manufacturing").all()
    assert sorted(outs["amount"].round().tolist()) == [10213, 14868, 228444]
    assert sorted((-ins["amount"]).round().tolist()) == [10213, 14868, 228444]
    assert set(outs["link_id"]) == set(ins["link_id"])


def test_real_single_redeem(real: IngestResult) -> None:
    redeems = real.transactions[real.transactions["type"] == "REDEEM"]
    assert len(redeems) == 1
    row = redeems.iloc[0]
    assert "dsp" in row["fund_name_raw"].lower() and "health" in row["fund_name_raw"].lower()
    assert row["amount"] == pytest.approx(20215) and row["date"] == date(2024, 6, 20)


@pytest.mark.parametrize(
    ("parts", "total", "count"),
    [
        (("axis", "growth opp"), 260000, 52),
        (("axis", "small cap"), 215000, None),
        (("nippon", "momentum"), 20000, None),
    ],
)
def test_real_buy_totals(real: IngestResult, parts: tuple, total: float, count: int | None) -> None:
    buys = _rows(real, *parts)
    buys = buys[buys["type"] == "BUY"]
    assert -buys["amount"].sum() == pytest.approx(total)
    if count is not None:
        assert len(buys) == count


def test_real_no_credentials_leak(real: IngestResult) -> None:
    assert _PATH is not None
    wb = load_workbook(_PATH)
    summary = classify_sheets(wb)["summary"]
    assert summary is not None
    grid = wb[summary]
    hdr = find_header_row(grid, SUMMARY)
    assert hdr is not None
    first, last = table_bounds(grid, hdr, SUMMARY)
    header = grid[hdr]
    cols = [
        c
        for c in range(first, last + 1)
        if c >= len(header)
        or header[c] is None
        or not str(header[c]).strip()
        or is_credential_header(header[c])
    ]
    secrets = {
        str(row[c]).strip()
        for row in grid[hdr + 1 :]
        for c in cols
        if c < len(row) and row[c] is not None and len(str(row[c]).strip()) >= 4
    }
    outputs: set[str] = {repr(real.report), *real.warnings}
    for df in (real.transactions, real.funds_meta):
        if df is not None:
            outputs.update(str(c) for c in df.columns)
            outputs.update(str(v) for v in df.to_numpy().ravel())
    assert secrets.isdisjoint(outputs)
    blob = "\n".join(outputs)
    assert not [s for s in secrets if s in blob]


def _one(res: IngestResult, *parts: str) -> pd.DataFrame:
    rows = _rows(res, *parts)
    assert rows["fund_key"].nunique() == 1, f"{parts} must match exactly one holding"
    return rows


def test_real_sheets_and_columns(real: IngestResult) -> None:
    rep = real.report
    assert rep["ledger_sheet"] == "MF Detail" and rep["summary_sheet"] == "MF SIP"
    assert rep["header_rows"] == {"MF Detail": 1, "MF SIP": 2}
    assert rep["sheets"]["MF Detail"]["columns"] == "A:I"  # helper copies at Y+ ignored


def test_real_dropped_credentials_match_headers(real: IngestResult) -> None:
    assert _PATH is not None
    grid = load_workbook(_PATH)["MF SIP"]
    hdr = find_header_row(grid, SUMMARY)
    assert hdr is not None
    first, last = table_bounds(grid, hdr, SUMMARY)
    present = map_columns(grid[hdr][first : last + 1], SUMMARY).dropped_credential
    assert real.report["dropped_credential_columns"] == present  # 0 in the cleaned copy


def test_real_valuations_cover_all_but_bluechip(real: IngestResult) -> None:
    df = real.transactions
    has_val = df.groupby("fund_key")["type"].apply(lambda t: (t == "VALUATION").sum())
    assert has_val.max() == 1
    missing = has_val[has_val == 0].index.tolist()
    assert len(missing) == 1
    name = df.loc[df["fund_key"] == missing[0], "fund_name_raw"].iloc[0].lower()
    assert "axis" in name and "bluechip" in name


def test_real_switch_pairs_detail(real: IngestResult) -> None:
    df = real.transactions
    ins = df[df["type"] == "SWITCH_IN"]
    assert ins["fund_name_raw"].str.lower().str.contains("india manufacturing").all()
    assert ins["fund_key"].nunique() == 1 and ins["folio"].nunique() == 1
    assert set(ins["folio"]) <= _summary_folios(real, "india manufacturing")
    for link, pair in df[df["link_id"].notna()].groupby("link_id"):
        out = pair[pair["type"] == "SWITCH_OUT"].iloc[0]
        into = pair[pair["type"] == "SWITCH_IN"].iloc[0]
        assert (into["date"] - out["date"]).days == 2, link
        assert into["amount"] == -out["amount"], link


def test_real_two_axis_manufacturing_holdings(real: IngestResult) -> None:
    rows = _rows(real, "axis india manufacturing")
    folios = rows.groupby("fund_key")["folio"].first()
    assert len(folios) == 2
    assert folios.nunique() == 2
    assert set(folios) <= _summary_folios(real, "india manufacturing")


def test_real_no_rows_from_junk_or_helper_columns(real: IngestResult) -> None:
    df = real.transactions
    assert df["src_row"].is_unique  # helper/junk columns never add a second row per sheet row
    assert real.report["rows_kept"] <= real.report["rows_read"]
    assert not df["fund_name_raw"].str.strip().str.fullmatch(r"[\d.,\s-]+").any()
    assert (df["src_row"] == 528).sum() <= 1


def _types_amounts(rows: pd.DataFrame) -> list[tuple[str, float]]:
    return [(t, round(a, 2)) for t, a in zip(rows["type"], rows["amount"], strict=True)]


@pytest.mark.parametrize(
    ("parts", "buy_count", "buy_total", "valuation"),
    [
        (("growth opportunities",), 52, 260000, 348927.24),
        (("axis bluechip fund - growth",), 43, 215000, None),  # another name cell mentions it
        (("axis", "small cap fund - regular"), None, 215000, 271503.84),
    ],
)
def test_real_drilldowns(
    real: IngestResult,
    parts: tuple,
    buy_count: int | None,
    buy_total: float,
    valuation: float | None,
) -> None:
    rows = _one(real, *parts)
    buys = rows[rows["type"] == "BUY"]
    assert -buys["amount"].sum() == pytest.approx(buy_total)
    if buy_count is not None:
        assert len(buys) == buy_count
    vals = rows[rows["type"] == "VALUATION"]
    if valuation is None:
        assert vals.empty
        assert (rows["type"] == "SWITCH_OUT").sum() == 3
    else:
        assert len(vals) == 1
        assert vals["amount"].iloc[0] == pytest.approx(valuation)
        assert vals["date"].iloc[0] == date(2025, 4, 6)


def test_real_dsp_healthcare_sequence(real: IngestResult) -> None:
    rows = _one(real, "dsp healthcare").sort_values("src_row")
    assert _types_amounts(rows) == [
        ("BUY", -20000.0),
        ("REDEEM", 20215.0),
        ("BUY", -20000.0),
        ("VALUATION", 20856.55),
    ]


def test_real_nippon_momentum(real: IngestResult) -> None:
    rows = _rows(real, "nippon", "nifty 500 momentum 50")
    assert rows["fund_key"].nunique() == 1
    assert -rows.loc[rows["type"] == "BUY", "amount"].sum() == pytest.approx(20000)
    assert rows.loc[rows["type"] == "VALUATION", "amount"].iloc[0] == pytest.approx(18135.49)
