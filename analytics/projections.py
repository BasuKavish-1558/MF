"""Projections (L5). ESTIMATES ONLY: arithmetic on assumed rates, never a NAV prediction.

Scalar results are :class:`Estimate` (a float with ``is_estimate = True``); frames carry an
``is_estimate`` column. Rates are decimals.

SIP future value: monthly rate i = annual / 12 (``compounding="nominal"``, the default) or
(1 + annual) ^ (1/12) - 1 (``"effective"``). An instalment paid at the start of month m of n
grows for n - m months (``timing="begin"``), one month less when paid at the end. ``step_up``
raises the instalment by that fraction every 12 months.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

import numpy as np
import pandas as pd

from analytics.common import as_series
from analytics.returns import rolling_returns

HISTORICAL_LABEL = "from past returns, not a prediction"


class Estimate(float):
    """A float labelled as an estimate."""

    is_estimate = True

    def __repr__(self) -> str:  # pragma: no cover - cosmetic
        return f"Estimate({float(self)!r})"


def _monthly_rate(annual_rate: float, compounding: str) -> float:
    if compounding == "nominal":
        return annual_rate / 12.0
    if compounding == "effective":
        return (1.0 + annual_rate) ** (1.0 / 12.0) - 1.0
    raise ValueError("compounding must be 'nominal' or 'effective'")


def _sip_factor(annual_rate: float, years: float, step_up: float, timing: str,
                compounding: str) -> float:  # fmt: skip
    """Future value of an instalment of 1 (stepped up yearly)."""
    if timing not in ("begin", "end"):
        raise ValueError("timing must be 'begin' or 'end'")
    i = _monthly_rate(float(annual_rate), compounding)
    n = round(float(years) * 12)
    m = np.arange(n)
    amounts = (1.0 + float(step_up)) ** (m // 12)
    periods = n - m - (0 if timing == "begin" else 1)
    return float(np.sum(amounts * (1.0 + i) ** periods))


def sip_fv(monthly: float, annual_rate: float, years: float, step_up: float = 0.0,
           timing: str = "begin", compounding: str = "nominal") -> Estimate:  # fmt: skip
    """Future value of a monthly SIP (see the module docstring)."""
    return Estimate(float(monthly) * _sip_factor(annual_rate, years, step_up, timing, compounding))


def lumpsum_fv(amount: float, annual_rate: float, years: float) -> Estimate:
    """amount x (1 + rate) ^ years (annual compounding)."""
    return Estimate(float(amount) * (1.0 + float(annual_rate)) ** float(years))


def required_sip(goal: float, annual_rate: float, years: float, step_up: float = 0.0,
                 timing: str = "begin", compounding: str = "nominal") -> Estimate:  # fmt: skip
    """The starting monthly SIP that reaches ``goal`` (the inverse of :func:`sip_fv`)."""
    factor = _sip_factor(annual_rate, years, step_up, timing, compounding)
    return Estimate(float(goal) / factor if factor > 0 else float("nan"))


def required_lumpsum(goal: float, annual_rate: float, years: float) -> Estimate:
    return Estimate(float(goal) / (1.0 + float(annual_rate)) ** float(years))


def scenario_fan(current_value: float, monthly_sip: float, years: int,
                 rates: Iterable[float], step_up: float = 0.0) -> pd.DataFrame:  # fmt: skip
    """DataFrame[rate, year, value, is_estimate]: the current value grown at each rate plus the
    SIP's future value, for year 0..years."""
    rows = []
    for r in rates:
        for y in range(int(years) + 1):
            value = float(lumpsum_fv(current_value, r, y)) + (
                float(sip_fv(monthly_sip, r, y, step_up)) if y else 0.0)  # fmt: skip
            rows.append({"rate": float(r), "year": y, "value": value, "is_estimate": True})
    return pd.DataFrame(rows, columns=["rate", "year", "value", "is_estimate"])


def historical_scenarios(nav_or_index: Any, years: int = 3) -> dict[str, Any]:
    """The 10th / 50th / 90th percentile of the rolling ``years`` CAGR of a NAV (or TWR index)
    series, for use as scenario rates. Labelled "from past returns, not a prediction"."""
    df, summary = rolling_returns(as_series(nav_or_index), years)
    out = {"p10": None, "p50": None, "p90": None, "n_windows": int(summary["n"]),
           "years": years, "label": HISTORICAL_LABEL, "is_estimate": True}  # fmt: skip
    if len(df):
        vals = df["cagr"].to_numpy(float)
        out.update(p10=float(np.percentile(vals, 10)), p50=float(np.percentile(vals, 50)),
                   p90=float(np.percentile(vals, 90)))  # fmt: skip
    return out
