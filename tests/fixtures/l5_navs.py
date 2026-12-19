"""Deterministic NAV series for the L5 tests (generated, never real data).

Calendar: weekdays from 2016-01-01 to 2026-12-31 (no holidays, so the arithmetic stays exact).

- FIX_SMOOTH12 / FIX_INDEX12: 100 x 1.12 ^ (i / 252) on business day i (a constant daily
  return: exactly 12% per 252 trading days). Identical, so a replay of one into the other
  has zero alpha. ``noisy=True`` multiplies by 1 + 1e-4 x sin(0.7 i) (the same for both).
- FIX_REGULAR12 / FIX_DIRECT13: 100 x 1.12 (1.13) ^ (calendar days / 365) since 2016-01-01,
  so a window of exactly 1095 days grows by exactly 1.12^3 (1.13^3).
- FIX_DIP: FIX_SMOOTH12 until DIP_DAY, a one-day 20% fall on DIP_DAY, then the same growth.
- FIX_ALT: daily returns alternating +1% / -1%.
- FIX_SMALL12: the same numbers as FIX_SMOOTH12 under another code (a second scheme).
- FIX_LOSS: 100 x 0.90 ^ (i / 252) (falls 10% a year).
"""

from __future__ import annotations

import math
from datetime import date, timedelta
from functools import cache

START = date(2016, 1, 1)
END = date(2026, 12, 31)
DIP_DAY = date(2021, 6, 1)  # Tuesday

FIX_SMOOTH12, FIX_INDEX12 = "910001", "910002"
FIX_REGULAR12, FIX_DIRECT13 = "910003", "910004"
FIX_DIP, FIX_ALT = "910005", "910006"
FIX_NOISY12, FIX_NOISY_INDEX12 = "910007", "910008"
FIX_SMALL12, FIX_LOSS = "910009", "910010"
ALL_CODES = (FIX_SMOOTH12, FIX_INDEX12, FIX_REGULAR12, FIX_DIRECT13, FIX_DIP, FIX_ALT,
             FIX_NOISY12, FIX_NOISY_INDEX12, FIX_SMALL12, FIX_LOSS)  # fmt: skip


@cache
def business_days() -> tuple[date, ...]:
    out, d = [], START
    while d <= END:
        if d.weekday() < 5:
            out.append(d)
        d += timedelta(days=1)
    return tuple(out)


def _smooth(i: int) -> float:
    return 100.0 * 1.12 ** (i / 252.0)


def _noise(i: int) -> float:
    return 1.0 + 1e-4 * math.sin(0.7 * i)


@cache
def series(code: str) -> tuple[tuple[date, float], ...]:
    """(date, nav) points of a FIX code, oldest first."""
    days = business_days()
    if code in (FIX_SMOOTH12, FIX_INDEX12, FIX_SMALL12):
        return tuple((d, _smooth(i)) for i, d in enumerate(days))
    if code in (FIX_NOISY12, FIX_NOISY_INDEX12):
        return tuple((d, _smooth(i) * _noise(i)) for i, d in enumerate(days))
    if code in (FIX_REGULAR12, FIX_DIRECT13):
        g = 1.12 if code == FIX_REGULAR12 else 1.13
        return tuple((d, 100.0 * g ** ((d - START).days / 365.0)) for d in days)
    if code == FIX_DIP:
        k = days.index(DIP_DAY)
        return tuple((d, _smooth(i) if i < k else 0.8 * _smooth(i - 1)) for i, d in enumerate(days))
    if code == FIX_LOSS:
        return tuple((d, 100.0 * 0.90 ** (i / 252.0)) for i, d in enumerate(days))
    if code == FIX_ALT:
        out, nav = [], 100.0
        for i, d in enumerate(days):
            if i:
                nav *= 1.01 if i % 2 else 0.99
            out.append((d, nav))
        return tuple(out)
    raise KeyError(code)


def nav(code: str, day: date) -> float:
    """NAV on or before ``day``."""
    pts = [p for p in series(code) if p[0] <= day]
    return pts[-1][1]


def as_frame(code: str, start: date | None = None, end: date | None = None):
    import pandas as pd

    pts = [p for p in series(code) if (start is None or p[0] >= start)
           and (end is None or p[0] <= end)]  # fmt: skip
    return pd.DataFrame(pts, columns=["date", "nav"])
