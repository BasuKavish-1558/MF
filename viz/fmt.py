"""Display formats for figures (L8 ``viz``): Indian money, percentages, DD-MMM-YYYY dates.

``viz`` imports plotly, pandas and the standard library only, so this is a self-contained copy
of ``core.utils.fmt_inr`` / ``fmt_pct`` (hard rule 5's formats). ``tests/test_l8_viz.py`` proves
the outputs equal ``app.components.fmt`` (which calls ``core.utils``) value for value.
"""

from __future__ import annotations

import math
from datetime import date, datetime
from typing import Any

import pandas as pd

DASH = "—"


def _missing(x: Any) -> bool:
    if x is None:
        return True
    try:
        return bool(pd.isna(x))
    except (TypeError, ValueError):
        return False


def group_indian(int_digits: str) -> str:
    """Group a string of digits the Indian way: ``4930389`` -> ``49,30,389``."""
    if len(int_digits) <= 3:
        return int_digits
    head, tail = int_digits[:-3], int_digits[-3:]
    pairs: list[str] = []
    while len(head) > 2:
        pairs.insert(0, head[-2:])
        head = head[:-2]
    if head:
        pairs.insert(0, head)
    return ",".join([*pairs, tail])


def _plain(amount: float, decimals: int) -> str:
    text = f"{amount:.{decimals}f}"
    int_part, _, frac = text.partition(".")
    grouped = group_indian(int_part)
    return f"{grouped}.{frac}" if frac else grouped


def fmt_inr(amount: Any, decimals: int = 2, compact: bool = False) -> str:
    """``core.utils.fmt_inr``: ``₹49,30,389.51``; compact ``₹1.23 Cr`` / ``₹49.30 L``."""
    if _missing(amount):
        return DASH
    value = float(amount)
    if not math.isfinite(value):
        return DASH
    decimals = max(0, int(decimals))
    magnitude = abs(value)
    if compact:
        lakhs = round(magnitude / 1e5, decimals)
        if lakhs >= 100:
            body = f"{magnitude / 1e7:.{decimals}f} Cr"
        elif lakhs >= 1:
            body = f"{lakhs:.{decimals}f} L"
        else:
            body = _plain(magnitude, 0)
    else:
        body = _plain(magnitude, decimals)
    is_zero = not any(ch in "123456789" for ch in body)
    sign = "-" if value < 0 and not is_zero else ""
    return f"{sign}₹{body}"


def inr(x: Any, decimals: int = 0) -> str:
    """₹ in Indian grouping (``₹12,34,567``); missing -> "—"."""
    return DASH if _missing(x) else fmt_inr(float(x), decimals=decimals)


def inr_compact(x: Any) -> str:
    return DASH if _missing(x) else fmt_inr(float(x), compact=True)


def pct(x: Any, decimals: int = 2) -> str:
    """A decimal rate as a percentage (``0.1234`` -> ``12.34%``); missing -> "—"."""
    if _missing(x):
        return DASH
    v = float(x) * 100
    if not math.isfinite(v):
        return DASH
    text = f"{v:.{max(0, int(decimals))}f}"
    if text.startswith("-") and not any(ch in "123456789" for ch in text):
        text = text[1:]  # no "-0.00%"
    return f"{text}%"


def day(x: Any) -> str:
    """DD-MMM-YYYY (``05-Mar-2025``); missing or unparseable -> "—"."""
    if _missing(x):
        return DASH
    if isinstance(x, pd.Timestamp):
        x = x.date()
    if isinstance(x, datetime):
        x = x.date()
    if not isinstance(x, date):
        text = str(x).strip()
        iso = text[:4].isdigit() and text[4:5] == "-"  # 2024-06-20 is year first
        ts = pd.to_datetime(text, dayfirst=not iso, errors="coerce")
        if pd.isna(ts):
            return DASH
        x = ts.date()
    return x.strftime("%d-%b-%Y")
