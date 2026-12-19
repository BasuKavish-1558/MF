"""L5 benchmark replay (PME), proxy selection, fallbacks, portfolio comparison."""

from __future__ import annotations

from datetime import date

import pytest

from analytics.benchmark import (
    BenchContext,
    ReplayError,
    benchmark_codes,
    fund_vs_benchmark,
    portfolio_vs_benchmark,
    proxy_key,
    replay,
)
from analytics.common import NavSource
from analytics.returns import xirr
from tests.fixtures import l5_navs as fx
from tests.l4_helpers import navs_db
from tests.l5_helpers import DEBT_SHORT, EQUITY_LARGE, EQUITY_MID, model_on

AS_ON = date(2024, 6, 14)


def _flow(day: date, kind: str, amount: float, units: float) -> dict:
    return {"date": day, "type": kind, "amount": amount, "units": units}


# --------------------------------------------------------------------- pure replay
def test_replay_into_an_identical_series_has_zero_alpha_exactly() -> None:
    nav = fx.as_frame(fx.FIX_SMOOTH12)
    pts = [(date(2017, 1, 2), 10000), (date(2017, 7, 3), 25000), (date(2018, 3, 1), 5000)]
    flows, held, cash = [], 0.0, []
    for day, amt in pts:  # exact (unrounded) units: the fund IS the proxy
        u = amt / fx.nav(fx.FIX_SMOOTH12, day)
        held += u
        flows.append(_flow(day, "BUY", -amt, u))
        cash.append((day, -amt))
    sold = held * 0.3
    sell_day = date(2019, 2, 1)
    flows.append(_flow(sell_day, "REDEEM", sold * fx.nav(fx.FIX_SMOOTH12, sell_day), -sold))
    cash.append((sell_day, sold * fx.nav(fx.FIX_SMOOTH12, sell_day)))
    cash.append((AS_ON, (held - sold) * fx.nav(fx.FIX_SMOOTH12, AS_ON)))
    res = replay(flows, fx.as_frame(fx.FIX_INDEX12), AS_ON)
    assert res.bench_value == pytest.approx((held - sold) * fx.nav(fx.FIX_SMOOTH12, AS_ON))
    assert res.bench_xirr == pytest.approx(xirr(cash), abs=1e-9)
    assert nav is not None


def test_a_sale_sells_the_same_fraction_of_proxy_units() -> None:
    flows = [_flow(date(2017, 1, 2), "BUY", -10000, 100.0),
             _flow(date(2017, 6, 1), "REDEEM", 4000, -40.0)]  # fmt: skip
    res = replay(flows, fx.as_frame(fx.FIX_INDEX12), AS_ON)
    bought = 10000 / fx.nav(fx.FIX_INDEX12, date(2017, 1, 2))
    assert res.events[0]["proxy_units"] == pytest.approx(bought)
    assert res.events[1]["proxy_units"] == pytest.approx(bought * 0.6)
    assert res.proceeds == pytest.approx(bought * 0.4 * fx.nav(fx.FIX_INDEX12, date(2017, 6, 1)))


def test_a_weekend_purchase_uses_the_next_nav() -> None:
    res = replay(
        [_flow(date(2017, 1, 7), "BUY", -10000, 10.0)], fx.as_frame(fx.FIX_INDEX12), AS_ON
    )  # Saturday
    assert res.events[0]["proxy_units"] == pytest.approx(
        10000 / fx.nav(fx.FIX_INDEX12, date(2017, 1, 9))
    )


def test_bench_series_ends_at_the_bench_value() -> None:
    res = replay([_flow(date(2017, 1, 2), "BUY", -10000, 10.0)], fx.as_frame(fx.FIX_INDEX12), AS_ON)
    assert res.bench_series["date"].iloc[-1] == AS_ON
    assert res.bench_series["value"].iloc[-1] == pytest.approx(res.bench_value)
    assert res.bench_series["value"].iloc[0] == pytest.approx(10000)


def test_full_exit_leaves_no_terminal_value() -> None:
    flows = [_flow(date(2017, 1, 2), "BUY", -10000, 100.0),
             _flow(date(2018, 1, 2), "SWITCH_OUT", 11000, -100.0)]  # fmt: skip
    res = replay(flows, fx.as_frame(fx.FIX_INDEX12), AS_ON)
    assert res.bench_value == 0.0 and res.flows[-1][0] == date(2018, 1, 2)


def test_replay_errors_when_the_proxy_starts_too_late_or_is_empty() -> None:
    late = fx.as_frame(fx.FIX_INDEX12, start=date(2018, 1, 1))
    with pytest.raises(ReplayError, match="starts"):
        replay([_flow(date(2017, 1, 2), "BUY", -1000, 1.0)], late, AS_ON)
    with pytest.raises(ReplayError):
        replay([_flow(date(2017, 1, 2), "BUY", -1000, 1.0)], None, AS_ON)
    with pytest.raises(ReplayError):
        replay([], fx.as_frame(fx.FIX_INDEX12), AS_ON)


# ---------------------------------------------------------------- proxy selection
@pytest.mark.parametrize("cat, asset, name, key", [
    ("Large Cap Fund", "Equity", "X", "large_cap"),
    ("Large & Mid Cap Fund", "Equity", "X", "large_and_mid"),
    ("Mid Cap Fund", "Equity", "X", "mid_cap"),
    ("Small Cap Fund", "Equity", "X", "small_cap"),
    ("Flexi Cap Fund", "Equity", "X", "flexi_cap"),
    ("Multi Cap Fund", "Equity", "X", "default"),
    ("Focused Fund", "Equity", "X", "focused"),
    ("Contra Fund", "Equity", "X", "value"),
    ("ELSS", "Equity", "X", "elss"),
    ("Sectoral/ Thematic", "Equity", "X", "sectoral"),
    ("Thematic Fund", "Equity", "X", "thematic"),
    ("Index Funds", "Other", "UTI Nifty 50 Index Fund", "large_cap"),
    ("Index Funds", "Other", "UTI Nifty Next 50 Index Fund", "default"),
    ("Index Funds", "Other", "Motilal Oswal Nifty Midcap 150 Index Fund", "mid_cap"),
    ("Index Funds", "Other", "Zerodha Nifty LargeMidcap 250 Index Fund", "large_and_mid"),
    ("Equity Funds", "Index Funds", "Nippon India Nifty 500 Momentum 50 Index", "default"),
    ("Index Funds", "Other", "ICICI Nifty Gilt Index Fund", None),
    ("Short Duration Fund", "Debt", "X", None),
    ("Multi Asset Allocation Fund", "Hybrid", "X", None),
    ("FoF Domestic", "Other", "X", None),
    (None, None, "X", None),
])  # fmt: skip
def test_proxy_key_by_category(cat, asset, name, key) -> None:
    assert proxy_key(cat, asset, name) == key


def test_benchmark_codes_read_the_l3_table(tmp_path) -> None:
    conn = navs_db(tmp_path / "b.db", {})
    try:
        with conn:
            conn.execute("INSERT INTO benchmarks VALUES ('large_cap', '900001', 'N50', 'now')")
        assert benchmark_codes(conn) == {"large_cap": "900001"}
        assert benchmark_codes(None) == {}
    finally:
        conn.close()


def test_benchmark_codes_on_an_empty_master_are_unresolved(tmp_path) -> None:
    conn = navs_db(tmp_path / "e.db", {})
    try:
        assert all(v is None for v in benchmark_codes(conn).values())
    finally:
        conn.close()


# ----------------------------------------------------------------- model-level
SMOOTH_SCHEME = {"code": fx.FIX_SMOOTH12, "name": "Fix Smooth Fund - Direct Plan - Growth",
                 "asset_class": EQUITY_LARGE[0], "sebi_category": EQUITY_LARGE[1]}  # fmt: skip
EVENTS = [(date(2021, 1, 4), "BUY", 50000), (date(2021, 7, 5), "BUY", 20000),
          (date(2022, 4, 4), "REDEEM", 15000), (date(2023, 2, 1), "BUY", 30000)]  # fmt: skip


@pytest.fixture
def smooth(tmp_path):
    model, conn = model_on(tmp_path, [{"key": "smooth__1", "code": fx.FIX_SMOOTH12,
                                       "events": EVENTS}],
                           [SMOOTH_SCHEME], extra_codes=(fx.FIX_INDEX12,))  # fmt: skip
    yield model, conn
    conn.close()


def _ctx(conn, codes):
    return BenchContext(NavSource(conn, offline=True), codes)


def test_fund_vs_identical_index_has_near_zero_alpha(smooth) -> None:
    # Tolerance 1e-4 (0.01 pp): the fund's purchases carry 0.005% stamp duty and units rounded
    # to 3 decimals; the proxy replay has neither. Over ~3.4 years that costs ~2e-5 a year.
    model, conn = smooth
    r = fund_vs_benchmark(model, "smooth__1", _ctx(conn, {"large_cap": fx.FIX_INDEX12}))
    assert r["proxy_key"] == "large_cap" and r["proxy_code"] == fx.FIX_INDEX12
    assert r["alpha_pp"] == pytest.approx(0.0, abs=1e-4)
    assert r["alpha_pp"] <= 0  # stamp duty only ever lowers the fund side
    assert r["value_diff"] == pytest.approx(0.0, abs=20)
    assert r["years"] == pytest.approx((AS_ON - date(2021, 1, 4)).days / 365.0)


def test_portfolio_vs_benchmark_both_modes(smooth) -> None:
    model, conn = smooth
    ctx = _ctx(conn, {"large_cap": fx.FIX_INDEX12})
    one = portfolio_vs_benchmark(model, ctx, "nifty50")
    cat = portfolio_vs_benchmark(model, ctx, "by_category")
    assert one["alpha_pp"] == pytest.approx(0.0, abs=1e-4)
    assert cat["alpha_pp"] == pytest.approx(0.0, abs=1e-4)
    with pytest.raises(ValueError):
        portfolio_vs_benchmark(model, ctx, "sensex")


def test_fallback_to_a_broader_proxy_when_history_is_short(tmp_path) -> None:
    mid = {**SMOOTH_SCHEME, "asset_class": EQUITY_MID[0], "sebi_category": EQUITY_MID[1]}
    model, conn = model_on(tmp_path, [{"key": "m__1", "code": fx.FIX_SMOOTH12, "events": EVENTS}],
                           [mid], extra_codes=(fx.FIX_INDEX12, fx.FIX_DIP))  # fmt: skip
    try:
        ctx = _ctx(conn, {"mid_cap": "999999", "default": fx.FIX_INDEX12})
        r = fund_vs_benchmark(model, "m__1", ctx)
        assert r["proxy_key"] == "default" and r["bench_xirr"] is not None
        assert [w.code for w in ctx.warnings] == ["BENCH_FALLBACK"]
        assert [w.code for w in ctx.navs.warnings] == ["NAV_UNAVAILABLE"]  # 999999 not cached
        ctx2 = _ctx(conn, {"mid_cap": fx.FIX_INDEX12})  # covers: no fallback
        fund_vs_benchmark(model, "m__1", ctx2)
        assert "BENCH_FALLBACK" not in [w.code for w in ctx2.warnings]
    finally:
        conn.close()


def test_no_proxy_covering_the_first_purchase(smooth) -> None:
    model, conn = smooth
    ctx = _ctx(conn, {})
    r = fund_vs_benchmark(model, "smooth__1", ctx)
    assert r["bench_xirr"] is None and r["fund_xirr"] is not None
    assert [w.code for w in ctx.warnings] == ["BENCH_HISTORY_SHORT"]


def test_debt_fund_has_no_benchmark(tmp_path) -> None:
    debt = {**SMOOTH_SCHEME, "asset_class": DEBT_SHORT[0], "sebi_category": DEBT_SHORT[1]}
    model, conn = model_on(tmp_path, [{"key": "d__1", "code": fx.FIX_SMOOTH12, "events": EVENTS}],
                           [debt])  # fmt: skip
    try:
        ctx = _ctx(conn, {"large_cap": fx.FIX_SMOOTH12, "default": fx.FIX_SMOOTH12})
        r = fund_vs_benchmark(model, "d__1", ctx)
        assert r["bench_xirr"] is None and r["proxy_key"] is None
        assert [w.code for w in ctx.warnings] == ["NO_BENCHMARK"]
        assert "Short Duration Fund" in ctx.warnings[0].message
    finally:
        conn.close()


def test_equity_fund_gets_no_no_benchmark_warning(smooth) -> None:
    model, conn = smooth
    ctx = _ctx(conn, {"large_cap": fx.FIX_INDEX12})
    fund_vs_benchmark(model, "smooth__1", ctx)
    assert "NO_BENCHMARK" not in [w.code for w in ctx.warnings]


@pytest.mark.parametrize("name, key", [
    ("UTI Nifty50 Index Fund", "large_cap"), ("Nifty 50 Equal Weight Index Fund", "large_cap"),
    ("BSE Sensex Index Fund", "large_cap"), ("Nifty 100 Low Volatility 30 Index", "large_cap"),
    ("Nifty 200 Momentum 30 Index Fund", "large_and_mid"),
    ("Nifty500 Momentum 50 Index Fund", "default"),
    ("Nifty Midcap 150 Momentum 50 Index Fund", "mid_cap"),
    ("Nifty Smallcap 250 Quality 50 Index Fund", "small_cap"),
    ("Nifty IT Index Fund", "default"),
])  # fmt: skip
def test_index_fund_universe_rules(name, key) -> None:
    assert proxy_key("Index Funds", "Other", name) == key
