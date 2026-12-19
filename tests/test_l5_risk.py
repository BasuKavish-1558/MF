"""L5 risk: volatility, drawdown, Sharpe / Sortino, beta / correlation, windows, portfolio."""

from __future__ import annotations

import math
from datetime import date

import numpy as np
import pytest

from analytics.risk import (
    RiskMetrics,
    beta_correlation,
    daily_returns,
    fund_risk,
    max_drawdown,
    portfolio_risk,
    risk_window,
    sharpe,
    sortino,
    volatility,
)
from tests.fixtures import l5_navs as fx
from tests.l4_helpers import fixture_model

AS_ON = date(2024, 6, 14)


def test_volatility_of_alternating_returns() -> None:
    nav = fx.as_frame(fx.FIX_ALT)
    n = len(nav) - 1
    expected = float(np.std([0.01 if i % 2 == 0 else -0.01 for i in range(n)], ddof=1)
                     * math.sqrt(252))  # fmt: skip
    assert volatility(daily_returns(nav)) == pytest.approx(expected, abs=1e-9)


def test_volatility_needs_two_points() -> None:
    assert volatility(daily_returns(fx.as_frame(fx.FIX_ALT).head(2))) is None


def _expected_recovery() -> date:
    pts = fx.series(fx.FIX_DIP)
    k = [p[0] for p in pts].index(fx.DIP_DAY)
    peak = pts[k - 1][1]
    return next(p[0] for p in pts[k:] if p[1] >= peak)


def test_max_drawdown_of_the_dip_series() -> None:
    mdd = max_drawdown(fx.as_frame(fx.FIX_DIP))
    pts = fx.series(fx.FIX_DIP)
    k = [p[0] for p in pts].index(fx.DIP_DAY)
    assert mdd["value"] == pytest.approx(0.20, abs=1e-6)
    assert mdd["peak_date"] == pts[k - 1][0] and mdd["trough_date"] == fx.DIP_DAY
    assert mdd["recovery_date"] == _expected_recovery()


def test_max_drawdown_without_recovery_and_without_a_fall() -> None:
    nav = fx.as_frame(fx.FIX_DIP, end=date(2021, 9, 1))
    assert max_drawdown(nav)["recovery_date"] is None
    flat = max_drawdown(fx.as_frame(fx.FIX_SMOOTH12, end=date(2017, 1, 1)))
    assert flat["value"] == 0.0 and flat["peak_date"] is None


def test_beta_and_correlation_against_an_identical_noisy_proxy() -> None:
    f = daily_returns(fx.as_frame(fx.FIX_NOISY12))
    b = daily_returns(fx.as_frame(fx.FIX_NOISY_INDEX12))
    beta, corr = beta_correlation(f, b)
    assert beta == pytest.approx(1.0, abs=1e-6) and corr == pytest.approx(1.0, abs=1e-6)


def test_correlation_is_undefined_without_noise() -> None:
    f = daily_returns(fx.as_frame(fx.FIX_SMOOTH12))
    b = daily_returns(fx.as_frame(fx.FIX_INDEX12))
    assert beta_correlation(f, b) == (None, None)  # constant returns: no variance


def test_beta_needs_enough_aligned_points() -> None:
    f = daily_returns(fx.as_frame(fx.FIX_NOISY12, end=date(2016, 2, 1)))
    b = daily_returns(fx.as_frame(fx.FIX_NOISY_INDEX12, end=date(2016, 2, 1)))
    assert beta_correlation(f, b) == (None, None)


def test_sharpe_and_sortino_positive_for_a_rising_series_with_a_fall() -> None:
    r = daily_returns(fx.as_frame(fx.FIX_DIP))  # one -20% day gives a downside deviation
    assert sharpe(r, 0.065) > 0 and sortino(r, 0.065) > 0


def test_sharpe_and_sortino_none_without_variation_or_downside() -> None:
    r = daily_returns(fx.as_frame(fx.FIX_SMOOTH12))
    assert sharpe(r, 0.065) is None  # no volatility
    assert sortino(r, 0.065) is None  # no return below the risk-free rate
    assert sortino(r.head(1), 0.065) is None


def test_sharpe_matches_its_definition() -> None:
    r = daily_returns(fx.as_frame(fx.FIX_ALT))
    expected = (r.mean() * 252 - 0.065) / (r.std(ddof=1) * math.sqrt(252))
    assert sharpe(r, 0.065) == pytest.approx(expected)


def test_risk_window_is_three_years_or_since_the_first_buy() -> None:
    nav = fx.as_frame(fx.FIX_SMOOTH12)
    w = risk_window(nav, AS_ON)
    assert w.index[0].date() >= date(2021, 6, 14) and w.index[-1].date() == AS_ON
    w2 = risk_window(nav, AS_ON, first_buy=date(2023, 1, 2))
    assert w2.index[0].date() == date(2023, 1, 2)


def test_fund_risk_full_metrics_with_a_benchmark() -> None:
    m = fund_risk(fx.as_frame(fx.FIX_NOISY12), AS_ON, bench_nav=fx.as_frame(fx.FIX_NOISY_INDEX12))
    assert m.flag == "ok" and m.n_points > 700
    assert m.beta == pytest.approx(1.0, abs=1e-6) and m.volatility > 0
    assert set(m.as_dict()) >= {"volatility", "max_drawdown", "sharpe", "beta", "flag"}


def test_fund_risk_with_too_little_history_is_flagged() -> None:
    m = fund_risk(fx.as_frame(fx.FIX_NOISY12), AS_ON, first_buy=date(2024, 5, 1))
    assert m.flag == "insufficient_history" and m.volatility is None and m.n_points < 60


def test_fund_risk_without_data() -> None:
    assert fund_risk(None, AS_ON) == RiskMetrics()


def test_portfolio_risk_runs_on_the_twr_series(tmp_path) -> None:
    _, _, model, conn = fixture_model(tmp_path)
    try:
        m = portfolio_risk(model)
        assert m.flag == "ok" and m.volatility is not None and m.max_drawdown is not None
        assert m.beta is None  # no benchmark given
    finally:
        conn.close()
