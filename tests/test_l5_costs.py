"""L5 Regular -> Direct cost leak."""

from __future__ import annotations

import math
from datetime import date

import pandas as pd
import pytest

from analytics.common import NavSource
from analytics.costs import (
    COST_COLUMNS,
    annual_gap,
    cost_leak,
    leak_from_series,
    portfolio_cost_summary,
)
from tests.fixtures import l5_navs as fx
from tests.l5_helpers import EQUITY_LARGE, model_on

START, END = date(2016, 3, 1), date(2019, 3, 1)  # exactly 1095 days, no leap day, no stamp duty


def _lumpsum() -> list[dict]:
    return [{"date": START, "type": "BUY", "amount": -100000.0, "units": 1.0}]


def test_lumpsum_leak_over_exactly_three_years() -> None:
    out = leak_from_series(_lumpsum(), fx.as_frame(fx.FIX_REGULAR12), fx.as_frame(fx.FIX_DIRECT13),
                           END)  # fmt: skip
    assert out["leak_so_far"] == pytest.approx(100000 * (1.13**3 - 1.12**3), abs=1)
    assert out["annual_gap"] == pytest.approx(math.log(1.13 / 1.12), abs=1e-6)
    assert out["regular_value"] == pytest.approx(100000 * 1.12**3, abs=0.01)
    assert out["is_estimate"] is True


def test_leak_10y_uses_twelve_percent_minus_the_gap() -> None:
    out = leak_from_series(_lumpsum(), fx.as_frame(fx.FIX_REGULAR12), fx.as_frame(fx.FIX_DIRECT13),
                           END, current_value=200000, monthly_sip=0)  # fmt: skip
    gap = math.log(1.13 / 1.12)
    assert out["leak_10y"] == pytest.approx(200000 * (1.12**10 - (1.12 - gap) ** 10), rel=1e-9)


def test_leak_counts_sale_proceeds_too() -> None:
    flows = _lumpsum() + [
        {"date": date(2017, 3, 1), "type": "REDEEM", "amount": 50000.0, "units": -1.0}
    ]  # full exit after one year
    out = leak_from_series(flows, fx.as_frame(fx.FIX_REGULAR12), fx.as_frame(fx.FIX_DIRECT13), END)
    assert out["regular_value"] == 0 and out["direct_value"] == 0
    assert out["leak_so_far"] == pytest.approx(100000 * (1.13 - 1.12), abs=1)


def test_annual_gap_needs_overlapping_history() -> None:
    assert annual_gap(None, fx.as_frame(fx.FIX_DIRECT13), START, END) is None
    early = fx.as_frame(fx.FIX_REGULAR12, end=date(2016, 2, 1))
    assert annual_gap(early, fx.as_frame(fx.FIX_DIRECT13), START, END) is None


# ----------------------------------------------------------------- model-level
REG = {
    "code": fx.FIX_REGULAR12,
    "name": "Fix Growth Fund - Regular Plan - Growth",
    "plan": "Regular",
    "asset_class": EQUITY_LARGE[0],
    "sebi_category": EQUITY_LARGE[1],
}
DIR = {**REG, "code": fx.FIX_DIRECT13, "name": "Fix Growth Fund - Direct Plan - Growth",
       "plan": "Direct"}  # fmt: skip
EVENTS = [(date(2017, 1, 2), "BUY", 50000), (date(2018, 1, 2), "BUY", 50000)]


def test_cost_leak_for_a_regular_holding(tmp_path) -> None:
    model, conn = model_on(tmp_path, [{"key": "r__1", "code": fx.FIX_REGULAR12, "plan": "Regular",
                                       "events": EVENTS}], [REG, DIR],
                           extra_codes=(fx.FIX_DIRECT13,))  # fmt: skip
    try:
        warnings: list = []
        row = cost_leak(model, "r__1", NavSource(conn, offline=True), conn, warnings)
        assert set(row) == set(COST_COLUMNS)
        assert row["direct_code"] == fx.FIX_DIRECT13 and row["leak_so_far"] > 0
        assert row["annual_gap"] == pytest.approx(math.log(1.13 / 1.12), abs=1e-6)
        assert row["leak_10y"] > row["leak_so_far"] and warnings == []
        assert row["agent_plan_guess"] is None  # no agent column in this ledger
    finally:
        conn.close()


def test_no_direct_counterpart_warns(tmp_path) -> None:
    model, conn = model_on(tmp_path, [{"key": "r__1", "code": fx.FIX_REGULAR12, "plan": "Regular",
                                       "events": EVENTS}], [REG])  # fmt: skip
    try:
        warnings: list = []
        row = cost_leak(model, "r__1", NavSource(conn, offline=True), conn, warnings)
        assert row["direct_code"] is None and row["leak_so_far"] is None
        assert [w.code for w in warnings] == ["NO_DIRECT_COUNTERPART"]
    finally:
        conn.close()


def test_direct_holding_has_no_leak_row(tmp_path) -> None:
    model, conn = model_on(tmp_path, [{"key": "d__1", "code": fx.FIX_DIRECT13, "plan": "Direct",
                                       "events": EVENTS}], [REG, DIR])  # fmt: skip
    try:
        warnings: list = []
        assert cost_leak(model, "d__1", NavSource(conn, offline=True), conn, warnings) is None
        assert warnings == []
    finally:
        conn.close()


def test_offline_missing_direct_nav_gives_no_leak(tmp_path) -> None:
    model, conn = model_on(
        tmp_path,
        [{"key": "r__1", "code": fx.FIX_REGULAR12, "plan": "Regular", "events": EVENTS}],
        [REG, DIR],
    )  # direct NAV not cached
    try:
        warnings: list = []
        navs = NavSource(conn, offline=True)
        row = cost_leak(model, "r__1", navs, conn, warnings)
        assert row["direct_code"] == fx.FIX_DIRECT13 and row["leak_so_far"] is None
        assert [w.code for w in navs.warnings] == ["NAV_UNAVAILABLE"]
    finally:
        conn.close()


def test_portfolio_cost_summary_sorts_and_crosstabs() -> None:
    rows = [dict.fromkeys(COST_COLUMNS) | {"fund_key": k, "leak_so_far": v,
                                           "leak_10y": None if v is None else v * 3}
            for k, v in (("a", 100.0), ("b", 900.0), ("c", None))]  # fmt: skip
    hold = pd.DataFrame(
        {
            "account": ["BM", "BM", "KB", " kb ", None],
            "plan": ["Regular", "Regular", "Direct", "Direct", "Regular"],
        }
    )
    out = portfolio_cost_summary(rows, hold)
    assert list(out["rows"]["fund_key"]) == ["b", "a", "c"]
    assert out["total_leak"] == 1000 and out["total_leak_10y"] == 3000
    assert out["n_regular"] == 3 and out["is_estimate"] is True
    cross = out["agent_vs_plan"]
    assert cross.loc["BM", "Regular"] == 2 and cross.loc["KB", "Direct"] == 2
    assert cross.loc["?", "Regular"] == 1
