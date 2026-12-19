"""L5 returns: XIRR anchors and properties, CAGR, fund / portfolio / period / rolling returns."""

from __future__ import annotations

import random
from datetime import date, timedelta

import pandas as pd
import pytest

from analytics.returns import (
    abs_return,
    cagr,
    fund_returns,
    group_returns,
    ledger_flows,
    npv,
    period_returns,
    portfolio_returns,
    rolling_returns,
    twr_series,
    xirr,
    xirr_detail,
)
from core.model import build_portfolio
from tests.fixtures import l5_navs as fx
from tests.l4_helpers import d, fixture_model, frame, matches, navs_db, stand_in, txn

MS_EXAMPLE = [(d("2008-01-01"), -10000), (d("2008-03-01"), 2750), (d("2008-10-30"), 4250),
              (d("2009-02-15"), 3250), (d("2009-04-01"), 2750)]  # fmt: skip


# ------------------------------------------------------------------------- XIRR anchors
def test_xirr_microsoft_documented_example() -> None:
    assert xirr(MS_EXAMPLE) == pytest.approx(0.373362535, abs=1e-6)


def test_xirr_ten_percent_over_one_year_exactly() -> None:
    assert xirr([(d("2021-01-01"), -10000), (d("2022-01-01"), 11000)]) == pytest.approx(
        0.10, abs=1e-9)  # fmt: skip


def test_xirr_none_for_all_negative_flows() -> None:
    assert xirr_detail([(d("2021-01-01"), -1000), (d("2022-01-01"), -500)]) == (
        None,
        "insufficient",
    )


def test_xirr_none_for_a_single_flow() -> None:
    assert xirr([(d("2021-01-01"), -1000)]) is None


def test_xirr_sums_same_date_flows_first() -> None:
    split = [(d("2021-01-01"), -6000), (d("2021-01-01"), -4000), (d("2022-01-01"), 11000)]
    assert xirr(split) == pytest.approx(0.10, abs=1e-9)


def test_xirr_none_when_the_span_is_below_the_minimum() -> None:
    assert xirr_detail([(d("2021-01-01"), -1000), (d("2021-01-20"), 1010)]) == (
        None,
        "insufficient",
    )


def test_xirr_flags_a_short_span_as_annualised_short() -> None:
    rate, flag = xirr_detail([(d("2021-01-01"), -1000), (d("2021-07-01"), 1050)])
    assert flag == "annualised_short" and rate is not None and rate > 0.05


def test_xirr_full_year_is_ok() -> None:
    assert xirr_detail(MS_EXAMPLE)[1] == "ok"


def test_xirr_no_root_when_npv_never_crosses_zero() -> None:
    # -100 + 300x - 250x^2 (x = discount factor) has no real root: discriminant < 0.
    flows = [(d("2020-01-01"), -100), (d("2021-01-01"), 300), (d("2022-01-01"), -250)]
    assert xirr_detail(flows) == (None, "no_root")


def test_xirr_handles_very_high_returns_by_widening_the_bracket() -> None:
    rate = xirr([(d("2021-01-01"), -100), (d("2022-01-01"), 5000)])
    assert rate == pytest.approx(49.0, rel=1e-9)


def test_xirr_handles_a_near_total_loss() -> None:
    rate = xirr([(d("2021-01-01"), -100000), (d("2024-01-01"), 1)])
    assert rate is not None and -1 < rate < -0.97


# ---------------------------------------------------------------------- property test
def _random_flows(rng: random.Random, conventional: bool) -> list[tuple[date, float]]:
    start = date(2015, 1, 1) + timedelta(days=rng.randint(0, 2000))
    flows, day = [], start
    for _ in range(rng.randint(1, 15)):
        flows.append((day, -rng.uniform(500, 50000)))
        day += timedelta(days=rng.randint(5, 120))
        if not conventional and rng.random() < 0.2:
            flows.append((day, rng.uniform(100, 20000)))
    total = -sum(a for _, a in flows if a < 0)
    flows.append((day + timedelta(days=rng.randint(40, 900)), total * rng.uniform(0.3, 3.0)))
    return flows


@pytest.mark.parametrize("seed", range(200))
def test_property_xirr_zeroes_the_npv_and_is_monotonic(seed: int) -> None:
    rng = random.Random(seed)
    mixed = _random_flows(rng, conventional=False)
    rate = xirr(mixed)
    if rate is not None:
        assert abs(npv(rate, mixed)) < 0.01
    plain = _random_flows(rng, conventional=True)  # one sign change: a unique root
    low = xirr(plain)
    higher = plain[:-1] + [(plain[-1][0], plain[-1][1] * 1.05)]
    high = xirr(higher)
    if low is not None and high is not None:
        assert high >= low - 1e-12


# ---------------------------------------------------------------- CAGR and absolute
def test_cagr_doubling_in_six_years() -> None:
    assert cagr(100000, 200000, 6 * 365) == pytest.approx(0.12246, abs=1e-5)
    assert round(cagr(100000, 200000, 6 * 365) * 100, 2) == 12.25


@pytest.mark.parametrize("args", [(0, 100, 365), (100, 200, 0), (100, -1, 365), (None, 1, 1)])
def test_cagr_none_for_bad_inputs(args) -> None:
    assert cagr(*args) is None


def test_abs_return_counts_withdrawals() -> None:
    assert abs_return(100000, 80000, 30000) == pytest.approx(0.10)
    assert abs_return(0, 100, 0) is None


# -------------------------------------------------------------------- model returns
@pytest.fixture(scope="module")
def l4(tmp_path_factory):
    bundle, _clean, model, conn = fixture_model(tmp_path_factory.mktemp("l5r"))
    yield bundle, model
    conn.close()


def test_fund_returns_shape_and_types(l4) -> None:
    _, model = l4
    for key in model.holdings["fund_key"]:
        r = fund_returns(model, key)
        assert set(r) == {"xirr", "xirr_flag", "ledger_xirr", "ledger_xirr_flag", "abs_return",
                          "holding_days", "cagr_lumpsum"}  # fmt: skip
        for k in ("xirr", "ledger_xirr", "abs_return", "cagr_lumpsum"):
            assert r[k] is None or (isinstance(r[k], float) and r[k] == r[k])


def test_single_lumpsum_cagr_equals_its_xirr(l4) -> None:
    bundle, model = l4
    key = bundle["keys"]["a_pre_stamp"]
    r = fund_returns(model, key)
    assert r["cagr_lumpsum"] is not None
    assert r["cagr_lumpsum"] == pytest.approx(r["xirr"], abs=1e-9)


def test_cagr_lumpsum_is_none_for_more_than_one_purchase(l4) -> None:
    bundle, model = l4
    assert fund_returns(model, bundle["keys"]["b_fifo_spans"])["cagr_lumpsum"] is None


def test_ledger_flows_end_with_the_valuation_row(l4) -> None:
    bundle, model = l4
    flows = ledger_flows(model.transactions, bundle["keys"]["a_pre_stamp"])
    vals = model.transactions[(model.transactions["fund_key"] == bundle["keys"]["a_pre_stamp"])
                              & (model.transactions["type"] == "VALUATION")]  # fmt: skip
    assert flows[-1] == (vals["date"].max(), float(vals["amount"].iloc[-1]))


def test_group_returns_of_one_fund_equals_its_xirr(l4) -> None:
    bundle, model = l4
    key = bundle["keys"]["b_fifo_spans"]
    assert group_returns(model, [key]) == pytest.approx(fund_returns(model, key)["xirr"])
    assert group_returns(model, []) is None


def test_portfolio_returns_are_floats(l4) -> None:
    _, model = l4
    p = portfolio_returns(model)
    assert isinstance(p["xirr"], float) and isinstance(p["twr"], float)
    assert isinstance(p["twr_annualised"], float) and p["twr_days"] > 365


# --------------------------------------------------- TWR equals NAV growth (one fund)
def _one_fund_model(tmp_path, code, buys, as_on):
    rows = [txn("k__1", day, "BUY", -amt, fx.nav(code, day), i + 2) for i, (day, amt) in
            enumerate(buys)]  # fmt: skip
    units = sum(round(amt / fx.nav(code, day), 3) for day, amt in buys)
    value_nav = fx.nav(code, as_on)
    rows.append(txn("k__1", as_on, "VALUATION", round(units * value_nav, 2), value_nav, 99))
    conn = navs_db(tmp_path / "c.db", {code: list(fx.series(code))})
    model = build_portfolio(
        stand_in(frame(rows)),
        matches({"k__1": code}),
        db=conn,
        as_on="sheet",
        offline=True,
        current_navs_path=tmp_path / "cn.json",
    )
    return model, conn


def test_twr_of_a_single_fund_equals_its_nav_growth(tmp_path) -> None:
    buys = [(date(2017, m, 3) if date(2017, m, 3).weekday() < 5 else date(2017, m, 5), 10000.0)
            for m in range(1, 13)]  # fmt: skip
    as_on = date(2019, 12, 31)
    model, conn = _one_fund_model(tmp_path, fx.FIX_REGULAR12, buys, as_on)
    try:
        tw = twr_series(model)
        growth = fx.nav(fx.FIX_REGULAR12, as_on) / fx.nav(fx.FIX_REGULAR12, buys[0][0]) - 1
        assert float(tw["index"].iloc[-1]) - 1 == pytest.approx(growth, abs=5e-4)
        p = portfolio_returns(model)
        assert p["twr"] == pytest.approx(growth, abs=5e-4)
    finally:
        conn.close()


# --------------------------------------------------------------- period / rolling
AS_ON = date(2024, 6, 14)  # every period start is a weekday


def test_period_returns_point_to_point_and_annualised() -> None:
    nav = fx.as_frame(fx.FIX_REGULAR12)
    out = period_returns(nav, AS_ON, ["1M", "6M", "1Y", "3Y", "5Y", "10Y"])
    end = fx.nav(fx.FIX_REGULAR12, AS_ON)
    assert out["1M"] == pytest.approx(end / fx.nav(fx.FIX_REGULAR12, date(2024, 5, 14)) - 1)
    assert out["6M"] == pytest.approx(end / fx.nav(fx.FIX_REGULAR12, date(2023, 12, 14)) - 1)
    assert out["1Y"] == pytest.approx(end / fx.nav(fx.FIX_REGULAR12, date(2023, 6, 14)) - 1)
    three = (end / fx.nav(fx.FIX_REGULAR12, date(2021, 6, 14))) ** (1 / 3) - 1
    assert out["3Y"] == pytest.approx(three) and out["3Y"] == pytest.approx(0.12, abs=1e-3)
    assert out["5Y"] == pytest.approx(0.12, abs=1e-3)
    assert out["10Y"] is None  # longer than the history


def test_period_returns_default_periods_from_settings() -> None:
    out = period_returns(fx.as_frame(fx.FIX_REGULAR12), AS_ON)
    assert list(out) == ["1M", "3M", "6M", "1Y", "3Y", "5Y"]


def test_period_returns_of_an_empty_series_are_none() -> None:
    assert set(period_returns(pd.DataFrame(columns=["date", "nav"]), AS_ON).values()) == {None}


def test_rolling_returns_of_a_steady_series() -> None:
    df, summary = rolling_returns(fx.as_frame(fx.FIX_REGULAR12), 1)
    assert summary["n"] == len(df) > 2000
    assert summary["min"] == pytest.approx(0.12, abs=2e-3)
    assert summary["max"] == pytest.approx(0.12, abs=2e-3)
    assert summary["pct_positive"] == 1.0 and summary["pct_above_8"] == 1.0


def test_rolling_returns_too_short_is_empty() -> None:
    df, summary = rolling_returns(fx.as_frame(fx.FIX_REGULAR12, end=date(2016, 6, 1)), 3)
    assert df.empty and summary["n"] == 0 and summary["median"] is None
