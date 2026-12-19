"""Portfolio valuation (L4): Current Value = Units Held x User-Entered Current NAV.

Valuation is separate from scheme identification: it never reads AMFI / refdata NAVs. A
holding without a user-entered NAV is reported as MISSING_NAV with no value, never filled in
from another source. Units held come from the L4 core model (passed in by the caller).
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from typing import Any

import pandas as pd

from core.current_nav import CURRENT_NAV_COLUMNS, object_frame

VALUED, MISSING_NAV, NO_UNITS = "VALUED", "MISSING_NAV", "NO_UNITS"
VALUATION_COLUMNS = [
    "fund_key", "units", "current_nav", "nav_source", "nav_as_of", "current_value", "status",
]  # fmt: skip


def current_value(units: Any, nav: Any) -> float | None:
    """``units * nav``; None when either is missing (no substitution).

    Raises:
        ValueError: negative units, or a NAV that is not positive.
    """
    if units is None or nav is None or _isnan(units) or _isnan(nav):
        return None
    units, nav = float(units), float(nav)
    if units < 0:
        raise ValueError(f"units held cannot be negative ({units})")
    if nav <= 0:
        raise ValueError(f"current NAV must be greater than 0 ({nav})")
    return units * nav


def _isnan(x: Any) -> bool:
    return isinstance(x, float) and math.isnan(x)


def value_holdings(units: Mapping[str, float] | pd.Series, navs: pd.DataFrame) -> pd.DataFrame:
    """Value every holding in ``units`` with the user-entered NAVs from
    :func:`core.current_nav.current_navs`.

    Returns ``VALUATION_COLUMNS``; status VALUED, MISSING_NAV (units but no user NAV: value
    None) or NO_UNITS (zero units: value 0). ``attrs``: ``total`` (sum of known values),
    ``missing`` (fund_keys without a NAV), ``complete`` (no MISSING_NAV).
    """
    missing_cols = set(CURRENT_NAV_COLUMNS) - set(navs.columns)
    if missing_cols:
        raise ValueError(f"navs is missing columns: {sorted(missing_cols)}")
    by_key = navs.set_index("fund_key")
    rows = []
    for key, qty in dict(units).items():
        qty = float(qty)
        has = key in by_key.index and by_key.at[key, "current_nav"] is not None
        has = has and not _isnan(by_key.at[key, "current_nav"])
        nav = float(by_key.at[key, "current_nav"]) if has else None
        source = by_key.at[key, "nav_source"] if has else None
        as_of = by_key.at[key, "nav_as_of"] if has else None
        if abs(qty) < 1e-9:
            rows.append([key, 0.0, nav, source, as_of, 0.0, NO_UNITS])
        elif nav is None:
            rows.append([key, qty, None, None, None, None, MISSING_NAV])
        else:
            rows.append([key, qty, nav, source, as_of, current_value(qty, nav), VALUED])
    df = object_frame(rows, VALUATION_COLUMNS)
    known = [v for v in df["current_value"] if v is not None]
    df.attrs.update(
        total=float(sum(known)),
        missing=df.loc[df["status"] == MISSING_NAV, "fund_key"].tolist(),
        complete=bool((df["status"] != MISSING_NAV).all()),
    )
    return df
