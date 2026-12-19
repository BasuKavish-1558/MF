"""Display formatting for the app (L7): Indian money, percentages, DD-MMM-YYYY dates, masks.

Money goes through ``core.utils.fmt_inr`` (hard rule 5); analytics rates are decimals and are
shown as percentages with 2 decimals. No streamlit here.
"""

from __future__ import annotations

import math
from datetime import date, datetime
from typing import Any

import pandas as pd

from core.utils import fmt_inr, fmt_pct, to_date

DASH = "—"


def _missing(x: Any) -> bool:
    if x is None:
        return True
    try:
        return bool(pd.isna(x))
    except (TypeError, ValueError):
        return False


def inr(x: Any, decimals: int = 0) -> str:
    """₹ in Indian grouping (``₹12,34,567``); missing -> "—"."""
    if _missing(x):
        return DASH
    return fmt_inr(float(x), decimals=decimals)


def inr_compact(x: Any) -> str:
    return DASH if _missing(x) else fmt_inr(float(x), compact=True)


def pct(x: Any, decimals: int = 2) -> str:
    """A decimal rate as a percentage (``0.1234`` -> ``12.34%``); missing -> "—"."""
    if _missing(x):
        return DASH
    v = float(x)
    return DASH if math.isinf(v) else fmt_pct(v, decimals)


def pp(x: Any) -> str:
    """A difference of two rates, in percentage points (``0.012`` -> ``+1.20 pp``)."""
    if _missing(x):
        return DASH
    return f"{float(x) * 100:+.2f} pp"


def num(x: Any, decimals: int = 2) -> str:
    return DASH if _missing(x) else f"{float(x):,.{decimals}f}"


def day(x: Any) -> str:
    """DD-MMM-YYYY (``05-Mar-2025``); missing or unparseable -> "—"."""
    if _missing(x):
        return DASH
    if isinstance(x, pd.Timestamp):
        x = x.date()
    if isinstance(x, datetime):
        x = x.date()
    if not isinstance(x, date):
        x = to_date(x)
    return DASH if x is None else x.strftime("%d-%b-%Y")


def days_text(n: Any) -> str:
    if _missing(n):
        return DASH
    n = int(n)
    years, rest = divmod(n, 365)
    return f"{n:,} days" + (f" ({years} y {rest} d)" if years else "")


def mask_folio(folio: Any) -> str:
    """Only the last 4 digits of a folio are ever shown: ``••••1234``."""
    if _missing(folio):
        return DASH
    digits = "".join(ch for ch in str(folio) if ch.isdigit())
    return "••••" + digits[-4:] if digits else "••••"


def money_frame(df: pd.DataFrame, money: list[str] = (), rates: list[str] = (),
                dates: list[str] = (), decimals: int = 0) -> pd.DataFrame:  # fmt: skip
    """A display copy of ``df`` with money / rate / date columns turned into strings."""
    out = df.copy()
    for c in money:
        if c in out:
            out[c] = out[c].map(lambda v: inr(v, decimals))
    for c in rates:
        if c in out:
            out[c] = out[c].map(pct)
    for c in dates:
        if c in out:
            out[c] = out[c].map(day)
    return out
