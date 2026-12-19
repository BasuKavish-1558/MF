"""Risk (L5) on daily NAV returns. Rates are decimals.

- volatility: std of daily returns (ddof=1) x sqrt(trading_days)
- max_drawdown: largest fall from a running peak, with peak / trough / recovery dates
- sharpe: (mean daily return x trading_days - rf) / volatility
- sortino: the same over the downside deviation (returns below rf / trading_days)
- beta, correlation: against a benchmark proxy, on aligned dates only

A fund is measured over the last ``risk_window_years`` of its scheme's NAV, or since its first
purchase when that is shorter. Fewer than ``min_risk_points`` returns -> every metric None and
``flag = "insufficient_history"``. The portfolio is measured on its time-weighted daily returns
(its value jumps with every SIP, so value-based returns would be wrong).
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from datetime import date
from typing import TYPE_CHECKING, Any

import numpy as np
import pandas as pd

from analytics.common import as_series, settings
from core.utils import to_date

if TYPE_CHECKING:  # pragma: no cover
    from core.model import PortfolioModel

TINY = 1e-12  # a standard deviation below this is "no variation"


@dataclass(frozen=True)
class RiskMetrics:
    volatility: float | None = None
    max_drawdown: float | None = None
    peak_date: date | None = None
    trough_date: date | None = None
    recovery_date: date | None = None
    sharpe: float | None = None
    sortino: float | None = None
    beta: float | None = None
    correlation: float | None = None
    n_points: int = 0
    flag: str = "no_data"  # ok | insufficient_history | no_data

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def daily_returns(nav: Any) -> pd.Series:
    s = as_series(nav)
    return s.pct_change().dropna()


def volatility(returns: pd.Series, trading_days: int = 252) -> float | None:
    r = returns.dropna()
    if len(r) < 2:
        return None
    return float(r.std(ddof=1) * math.sqrt(trading_days))


def max_drawdown(nav: Any) -> dict[str, Any]:
    """value (a positive decimal), peak_date, trough_date, recovery_date (None if not yet)."""
    s = as_series(nav)
    none = {"value": None, "peak_date": None, "trough_date": None, "recovery_date": None}
    if len(s) < 2:
        return none
    peak = s.cummax()
    dd = s / peak - 1.0
    trough_i = int(np.argmin(dd.to_numpy()))
    value = float(-dd.iloc[trough_i])
    if value <= 0:
        return {**none, "value": 0.0}
    peak_value = float(peak.iloc[trough_i])
    before = s.iloc[: trough_i + 1]
    peak_ts = before[before >= peak_value].index[-1]
    after = s.iloc[trough_i + 1 :]
    rec = after[after >= peak_value]
    return {"value": value, "peak_date": peak_ts.date(), "trough_date": s.index[trough_i].date(),
            "recovery_date": rec.index[0].date() if len(rec) else None}  # fmt: skip


def sharpe(returns: pd.Series, rf: float, trading_days: int = 252) -> float | None:
    vol = volatility(returns, trading_days)
    if vol is None or vol < TINY:
        return None
    return float((returns.mean() * trading_days - rf) / vol)


def sortino(returns: pd.Series, rf: float, trading_days: int = 252) -> float | None:
    r = returns.dropna()
    if len(r) < 2:
        return None
    below = np.minimum(r.to_numpy() - rf / trading_days, 0.0)
    down = math.sqrt(float(np.mean(below**2))) * math.sqrt(trading_days)
    if down < TINY:
        return None
    return float((r.mean() * trading_days - rf) / down)


def beta_correlation(
    fund_returns: pd.Series, bench_returns: pd.Series, min_points: int = 60
) -> tuple[float | None, float | None]:
    """(beta, correlation) on aligned dates; None when too few points or no variation."""
    both = pd.concat([fund_returns, bench_returns], axis=1, join="inner").dropna()
    if len(both) < min_points:
        return None, None
    f, b = both.iloc[:, 0].to_numpy(), both.iloc[:, 1].to_numpy()
    sf, sb = f.std(ddof=1), b.std(ddof=1)
    if sf < TINY or sb < TINY:
        return None, None
    cov = float(np.cov(f, b, ddof=1)[0, 1])
    return cov / float(sb**2), float(cov / (sf * sb))


def _metrics(
    returns: pd.Series, growth: pd.Series, bench_returns: pd.Series | None, a: Mapping[str, Any]
) -> RiskMetrics:
    td, rf, need = int(a["trading_days"]), float(a["risk_free_rate"]), int(a["min_risk_points"])
    if len(returns) < need:
        return RiskMetrics(n_points=len(returns), flag="insufficient_history")
    mdd = max_drawdown(growth)
    beta = corr = None
    if bench_returns is not None and len(bench_returns):
        beta, corr = beta_correlation(returns, bench_returns, need)
    return RiskMetrics(
        volatility=volatility(returns, td), max_drawdown=mdd["value"],
        peak_date=mdd["peak_date"], trough_date=mdd["trough_date"],
        recovery_date=mdd["recovery_date"], sharpe=sharpe(returns, rf, td),
        sortino=sortino(returns, rf, td), beta=beta, correlation=corr,
        n_points=len(returns), flag="ok",
    )  # fmt: skip


def risk_window(nav: Any, as_on: Any, first_buy: Any = None, cfg: Mapping[str, Any] | None = None
                ) -> pd.Series:  # fmt: skip
    """The NAV slice risk is measured on: the last risk_window_years (or since first_buy)."""
    a = settings(cfg)["analytics"]
    s = as_series(nav)
    end = pd.Timestamp(to_date(as_on))
    start = end - pd.DateOffset(years=int(a["risk_window_years"]))
    if first_buy is not None:
        start = max(start, pd.Timestamp(to_date(first_buy)))
    return s[(s.index >= start) & (s.index <= end)]


def fund_risk(
    nav: Any, as_on: Any, first_buy: Any = None, bench_nav: Any = None,
    cfg: Mapping[str, Any] | None = None,
) -> RiskMetrics:  # fmt: skip
    """Risk of one scheme's NAV over the risk window (see the module docstring)."""
    a = settings(cfg)["analytics"]
    window = risk_window(nav, as_on, first_buy, cfg)
    if window.empty:
        return RiskMetrics()
    bench = None
    if bench_nav is not None:
        b = as_series(bench_nav)
        bench = (
            b[(b.index >= window.index[0]) & (b.index <= window.index[-1])].pct_change().dropna()
        )
    return _metrics(window.pct_change().dropna(), window, bench, a)


def portfolio_risk(
    model: PortfolioModel, bench_nav: Any = None, cfg: Mapping[str, Any] | None = None,
    twr: pd.DataFrame | None = None,
) -> RiskMetrics:  # fmt: skip
    """Risk on the portfolio's time-weighted daily returns over the risk window."""
    from analytics.returns import twr_series

    a = settings(cfg)["analytics"]
    tw = twr_series(model) if twr is None else twr
    if tw.empty:
        return RiskMetrics()
    idx = pd.Series(tw["index"].to_numpy(float), index=pd.to_datetime(tw["date"]))
    end = idx.index[-1]
    start = end - pd.DateOffset(years=int(a["risk_window_years"]))
    idx = idx[idx.index >= start]
    rets = idx.pct_change().dropna()
    bench = None
    if bench_nav is not None:
        bench = as_series(bench_nav).pct_change().dropna()
    return _metrics(rets, idx, bench, a)
