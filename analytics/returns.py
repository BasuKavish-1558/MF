"""Returns (L5): XIRR, CAGR, absolute, period, rolling and time-weighted returns.

Every rate is a decimal. Definitions:
- ``xirr``: money-weighted, actual/365 day count, on the model's cash flows (invested negative,
  received positive, the value at as-on as the final inflow).
- ``ledger_xirr``: the same on the RAW sheet ledger, the sheet's own amounts with its latest
  VALUATION row as the terminal inflow (audit: reproduces the sheet's XIRR).
- ``twr``: time-weighted, chained daily from the portfolio series:
  r_t = (V_t - F_t) / V_{t-1} - 1, F_t = the net external flow on day t.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from datetime import date
from typing import TYPE_CHECKING, Any

import numpy as np
import pandas as pd
from scipy.optimize import brentq, newton

from analytics.common import as_series, nav_at, rate, settings
from core.cashflows import (
    FUND_FLOW_TYPES,
    fund_cashflows,
    fund_rows,
    fund_tuples,
    group_cashflows,
    portfolio_cashflows,
)
from core.utils import load_config, to_date

if TYPE_CHECKING:  # pragma: no cover
    from core.model import PortfolioModel

XIRR_FLAGS = ("ok", "annualised_short", "insufficient", "no_root")


# ------------------------------------------------------------------------------ XIRR
def _aggregate(flows: Any) -> list[tuple[date, float]]:
    """Same-date flows summed; zero sums dropped; oldest first."""
    sums: dict[date, float] = {}
    for day, amount in flows:
        d = to_date(day)
        if d is None or amount is None or not math.isfinite(float(amount)):
            continue
        sums[d] = sums.get(d, 0.0) + float(amount)
    return [(d, a) for d, a in sorted(sums.items()) if abs(a) > 1e-9]


def _npv_fn(times: np.ndarray, amounts: np.ndarray):
    def npv(r: float) -> float:
        with np.errstate(over="ignore", divide="ignore", invalid="ignore"):
            return float(np.sum(amounts * np.power(1.0 + r, -times)))

    return npv


def npv(rate_: float, flows: Any) -> float:
    """Net present value at ``rate_`` (actual/365, discounted to the first flow's date)."""
    agg = _aggregate(flows)
    if not agg:
        return 0.0
    t0 = agg[0][0]
    times = np.array([(d - t0).days / 365.0 for d, _ in agg])
    return _npv_fn(times, np.array([a for _, a in agg]))(rate_)


def _solve(f: Any) -> float | None:
    lo, hi = -0.9999, 10.0
    flo = f(lo)
    while not math.isfinite(flo) and lo < -0.5:
        lo = lo / 2 - 0.5  # step towards -0.5 until NPV is finite
        flo = f(lo)
    fhi = f(hi)
    while math.isfinite(flo) and math.isfinite(fhi) and flo * fhi > 0 and hi < 1e6:
        hi *= 4.0
        fhi = f(hi)
    if math.isfinite(flo) and math.isfinite(fhi) and flo * fhi <= 0:
        return float(brentq(f, lo, hi, xtol=1e-14, rtol=1e-15, maxiter=500))
    try:
        root = float(newton(f, 0.1, maxiter=200, tol=1e-12))
    except (RuntimeError, OverflowError, ZeroDivisionError, FloatingPointError):
        return None
    if not math.isfinite(root) or root <= -1.0 or abs(f(root)) > 1e-6:
        return None
    return root


def xirr_detail(flows: Any, cfg: Mapping[str, Any] | None = None) -> tuple[float | None, str]:
    """(XIRR, flag). Flags: ``ok``, ``annualised_short`` (span < short_xirr_days),
    ``insufficient`` (fewer than 2 flows, no sign change, or span < min_days_for_xirr),
    ``no_root``.
    """
    min_days, short_days = _xirr_days(cfg)
    agg = _aggregate(flows)
    if len(agg) < 2:
        return None, "insufficient"
    amounts = np.array([x for _, x in agg])
    if not ((amounts > 0).any() and (amounts < 0).any()):
        return None, "insufficient"
    span = (agg[-1][0] - agg[0][0]).days
    if span < min_days:
        return None, "insufficient"
    times = np.array([(d - agg[0][0]).days / 365.0 for d, _ in agg])
    root = _solve(_npv_fn(times, amounts))
    if root is None:
        return None, "no_root"
    return root, ("annualised_short" if span < short_days else "ok")


_XIRR_DAYS = ("min_days_for_xirr", "short_xirr_days")


def _xirr_days(cfg: Mapping[str, Any] | None) -> tuple[int, int]:
    """The two XIRR day limits, as ``settings(cfg)["analytics"]`` gives them, without its deep
    copy when ``cfg`` is None or already holds both (XIRR runs hundreds of times per run)."""
    if cfg is None:
        a = load_config("settings")["analytics"]
    else:
        block = cfg.get("analytics")
        has_both = isinstance(block, Mapping) and all(k in block for k in _XIRR_DAYS)
        a = block if has_both else settings(cfg)["analytics"]
    return int(a[_XIRR_DAYS[0]]), int(a[_XIRR_DAYS[1]])


def xirr(flows: Any, cfg: Mapping[str, Any] | None = None) -> float | None:
    """XIRR of dated flows (see :func:`xirr_detail`); None when it cannot be computed."""
    return xirr_detail(flows, cfg)[0]


# ------------------------------------------------------------------- simple returns
def cagr(start_value: Any, end_value: Any, days: Any) -> float | None:
    """(end / start) ^ (365 / days) - 1; None for a non-positive start, end or span."""
    s, e, n = rate(start_value), rate(end_value), rate(days)
    if s is None or e is None or n is None or s <= 0 or e < 0 or n <= 0:
        return None
    return (e / s) ** (365.0 / n) - 1.0


def abs_return(invested: Any, value: Any, withdrawn: Any = 0.0) -> float | None:
    """(value + withdrawn - invested) / invested; None when nothing was invested."""
    inv = rate(invested)
    if inv is None or inv <= 0:
        return None
    return ((rate(value) or 0.0) + (rate(withdrawn) or 0.0) - inv) / inv


# ----------------------------------------------------------------------- per fund
def _holding(model: PortfolioModel, fund_key: str) -> pd.Series:
    keys = model.holdings["fund_key"].tolist()
    if fund_key not in keys:
        raise KeyError(f"No holding {fund_key!r} in the model.")
    return model.holdings.iloc[keys.index(fund_key)]


def ledger_flows(transactions: pd.DataFrame, fund_key: str) -> list[tuple[date, float]]:
    """The sheet's own flows of one fund: every cash-flow row as typed, plus the latest
    VALUATION row as the terminal inflow."""
    rows = fund_rows(transactions, fund_key)
    recs = [r for r in zip(rows["date"].tolist(), rows["type"].tolist(), rows["amount"].tolist(),
                           rows["src_row"].tolist(), strict=True) if pd.notna(r[0])]  # fmt: skip
    flows = [(d, float(a)) for d, t, a, _ in recs if t in FUND_FLOW_TYPES and pd.notna(a)]
    vals = [(d, r, a) for d, t, a, r in recs if t == "VALUATION"]
    if vals:
        d, _, a = max(vals, key=lambda v: (v[0], v[1]))  # latest by (date, src_row)
        if pd.notna(a):
            flows.append((d, float(a)))
    return sorted(flows, key=lambda x: x[0])


def fund_returns(
    model: PortfolioModel, fund_key: str, as_on: Any = None, cfg: Mapping[str, Any] | None = None
) -> dict[str, Any]:
    """xirr, xirr_flag, ledger_xirr, ledger_xirr_flag, abs_return, holding_days, cagr_lumpsum."""
    row = _holding(model, fund_key)
    day = to_date(as_on) or model.as_on
    x, flag = xirr_detail(fund_cashflows(fund_key, model, day), cfg)
    lx, lflag = xirr_detail(ledger_flows(model.transactions, fund_key), cfg)
    # (type, date, amount) of the typed, dated rows; plain tuples, no pandas per fund
    flows = [f for f in fund_tuples(model.transactions, fund_key) if f[0] in FUND_FLOW_TYPES]
    first = min(d for _, d, _ in flows) if flows else None
    days = (day - first).days if first else None
    value = rate(row["current_value"]) or 0.0
    lump = None
    if len(flows) == 1 and flows[0][0] == "BUY" and days:
        lump = cagr(abs(float(flows[0][2])), value, days)
    return {
        "xirr": rate(x), "xirr_flag": flag, "ledger_xirr": rate(lx), "ledger_xirr_flag": lflag,
        "abs_return": rate(abs_return(row["invested_gross"], value, row["withdrawn_gross"])),
        "holding_days": days, "cagr_lumpsum": rate(lump),
    }  # fmt: skip


def group_returns(
    model: PortfolioModel, fund_keys: list[str], cfg: Mapping[str, Any] | None = None
) -> float | None:
    """XIRR of several funds' merged flows (switches between them included as flows)."""
    if not fund_keys:
        return None
    return rate(xirr(group_cashflows(model, list(fund_keys)), cfg))


# ------------------------------------------------------------------------ portfolio
def twr_series(model: PortfolioModel) -> pd.DataFrame:
    """Daily time-weighted returns: DataFrame[date, ret, index] (index = growth of 1).

    Uses the portfolio series (model-valued holdings, external flows). Days without a full
    value (a NAV not yet published) are skipped; their flows roll into the next valid day.
    """
    from core.timeseries import portfolio_series

    ps = portfolio_series(model)
    v = ps["value"].to_numpy(float)
    c = ps["external_invested_cum"].to_numpy(float)
    out: list[tuple[date, float]] = []
    prev_v = prev_c = None
    for i, day in enumerate(ps["date"]):
        if not math.isfinite(v[i]):
            continue
        if prev_v is not None and prev_v > 1e-9:
            flow = c[i] - prev_c
            out.append((day, (v[i] - flow) / prev_v - 1.0))
        prev_v, prev_c = v[i], c[i]
    df = pd.DataFrame(out, columns=["date", "ret"])
    df["index"] = (1.0 + df["ret"]).cumprod() if len(df) else pd.Series(dtype=float)
    return df


def portfolio_returns(
    model: PortfolioModel, cfg: Mapping[str, Any] | None = None
) -> dict[str, Any]:
    """xirr (external flows only), xirr_flag, twr, twr_annualised, twr_days, abs_return."""
    x, flag = xirr_detail(portfolio_cashflows(model), cfg)
    t = model.totals
    tw = twr_series(model)
    twr = twr_ann = None
    days = 0
    if len(tw):
        twr = float(tw["index"].iloc[-1]) - 1.0
        start = tw["date"].iloc[0]
        days = (tw["date"].iloc[-1] - start).days + 1
        if days > 0 and twr > -1:
            twr_ann = (1.0 + twr) ** (365.0 / days) - 1.0
    return {
        "xirr": rate(x), "xirr_flag": flag, "twr": rate(twr), "twr_annualised": rate(twr_ann),
        "twr_days": days,
        "abs_return": rate(abs_return(t["external_invested"], t["current_value"],
                                      t["external_withdrawn"])),
    }  # fmt: skip


# ------------------------------------------------------------------- NAV-based returns
def _offset(period: str) -> tuple[pd.DateOffset, float]:
    n, unit = int(period[:-1]), period[-1].upper()
    if unit == "M":
        return pd.DateOffset(months=n), n / 12.0
    if unit == "Y":
        return pd.DateOffset(years=n), float(n)
    raise ValueError(f"bad period {period!r} (use e.g. 3M or 1Y)")


def period_returns(
    nav_series: Any, as_on: Any, periods: list[str] | None = None,
    cfg: Mapping[str, Any] | None = None,
) -> dict[str, float | None]:  # fmt: skip
    """Point-to-point NAV returns ending at ``as_on``; CAGR for periods of 1Y or more.
    A period longer than the history is None."""
    periods = list(periods or settings(cfg)["analytics"]["period_returns"])
    s = as_series(nav_series)
    end = pd.Timestamp(to_date(as_on))
    s = s[s.index <= end]
    out: dict[str, float | None] = {}
    for p in periods:
        offset, years = _offset(p)
        start = end - offset
        if s.empty or start < s.index[0]:
            out[p] = None
            continue
        a, b = nav_at(s, start), float(s.iloc[-1])
        if a is None:  # pragma: no cover - guarded by the start check
            out[p] = None
            continue
        out[p] = rate((b / a) ** (1.0 / years) - 1.0 if years >= 1 else b / a - 1.0)
    return out


def rolling_returns(nav_series: Any, years: float) -> tuple[pd.DataFrame, dict[str, Any]]:
    """Daily rolling CAGR over ``years`` (DataFrame[date, cagr]) and a summary dict
    (n, min, median, max, pct_positive, pct_above_8, pct_above_12); empty when too short."""
    s = as_series(nav_series)
    empty = {"n": 0, "min": None, "median": None, "max": None, "pct_positive": None,
             "pct_above_8": None, "pct_above_12": None}  # fmt: skip
    if s.empty:
        return pd.DataFrame(columns=["date", "cagr"]), empty
    offset = pd.DateOffset(years=int(years)) if float(years).is_integer() else pd.DateOffset(
        days=round(years * 365))  # fmt: skip
    starts = s.index - offset
    ok = starts >= s.index[0]
    if not ok.any():
        return pd.DataFrame(columns=["date", "cagr"]), empty
    lag = s.reindex(starts[ok], method="ffill").to_numpy(float)
    cur = s[ok].to_numpy(float)
    vals = (cur / lag) ** (1.0 / float(years)) - 1.0
    df = pd.DataFrame({"date": [d.date() for d in s.index[ok]], "cagr": vals})
    summary = {
        "n": len(vals), "min": float(vals.min()), "median": float(np.median(vals)),
        "max": float(vals.max()), "pct_positive": float((vals > 0).mean()),
        "pct_above_8": float((vals > 0.08).mean()), "pct_above_12": float((vals > 0.12).mean()),
    }  # fmt: skip
    return df, summary
