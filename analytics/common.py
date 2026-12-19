"""Shared helpers for L5 analytics: settings, warnings, cache-only NAV access, number hygiene.

Rates are decimals everywhere (0.1234 = 12.34%). ``None`` means "not computable"; analytics
never returns NaN in a rate field (:func:`rate`).
"""

from __future__ import annotations

import copy
import math
import weakref
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date
from typing import Any

import numpy as np
import pandas as pd

from core.models import ModelError
from core.navbook import NavBook
from core.utils import load_config, to_date
from refdata import RefDataError

INFO, WARNING = "INFO", "WARNING"

# Every analytics warning code and its severity.
SEVERITY: dict[str, str] = {
    "NAV_UNAVAILABLE": WARNING,  # a scheme's NAV history is not cached (offline) or failed
    "NO_BENCHMARK": INFO,  # the fund's category has no benchmark proxy
    "BENCH_FALLBACK": INFO,  # the category proxy's history is too short; a broader one is used
    "BENCH_HISTORY_SHORT": WARNING,  # no proxy covers the fund's first purchase
    "NO_DIRECT_COUNTERPART": INFO,  # a Regular plan without a Direct counterpart
    "UNKNOWN_TAX_CLASS": WARNING,
    "GRANDFATHERING_NOT_MODELLED": WARNING,
    "INDEXATION_NOT_MODELLED": WARNING,
    "SLAB_RATE_ASSUMED": INFO,
    "EXIT_LOAD_UNPARSED": WARNING,
    "SIP_DAY_UNKNOWN": INFO,
    "ANALYTICS_ERROR": WARNING,  # one fund's metric failed; the run continues
}


@dataclass(frozen=True)
class AnalyticsWarning:
    """One analytics finding about data or method limits (never advice)."""

    code: str
    fund_key: str | None
    message: str
    details: dict[str, Any] = field(default_factory=dict, compare=False, hash=False)

    @property
    def severity(self) -> str:
        return SEVERITY.get(self.code, WARNING)


def awarn(warning_code: str, fund_key: str | None, message: str, **details: Any
          ) -> AnalyticsWarning:  # fmt: skip
    if warning_code not in SEVERITY:
        raise KeyError(f"unknown analytics warning code {warning_code!r}")
    return AnalyticsWarning(warning_code, fund_key, message, dict(details))


def warnings_frame(warnings: list[AnalyticsWarning]) -> pd.DataFrame:
    rows = [{"code": w.code, "severity": w.severity, "fund_key": w.fund_key,
             "message": w.message} for w in warnings]  # fmt: skip
    return pd.DataFrame(rows, columns=["code", "severity", "fund_key", "message"])


def _merge(base: dict[str, Any], extra: Mapping[str, Any]) -> dict[str, Any]:
    out = copy.deepcopy(base)
    for key, value in extra.items():
        if isinstance(value, Mapping) and isinstance(out.get(key), dict):
            out[key] = _merge(out[key], value)
        else:
            out[key] = copy.deepcopy(value)
    return out


def settings(cfg: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """``{"analytics", "flags", "sip"}`` blocks of settings.yaml, overridden by ``cfg``.

    ``cfg`` may also carry ``today`` (a date) for anything that compares with today.
    """
    raw = load_config("settings")
    base = {"analytics": dict(raw["analytics"]), "flags": dict(raw["flags"]),
            "sip": dict(raw["sip"]), "today": None}  # fmt: skip
    return _merge(base, cfg or {})


def today(cfg: Mapping[str, Any]) -> date:
    return to_date(cfg.get("today")) or date.today()


def rate(value: Any) -> float | None:
    """A finite float, or None (None, NaN, inf, text)."""
    try:
        x = float(value)
    except (TypeError, ValueError):
        return None
    return x if math.isfinite(x) else None


def _empty() -> pd.Series:
    return pd.Series(dtype=float, index=pd.DatetimeIndex([]))


_FRAME_SERIES: dict[int, tuple[Any, tuple, pd.Series]] = {}  # id -> (weakref, fingerprint, s)
_FRAME_SERIES_MAX = 512


def _clean(s: pd.Series) -> pd.Series:
    s = s[~s.index.duplicated(keep="last")].sort_index()
    return s[s.notna() & (s > 0)]


def _is_clean(nav: pd.Series) -> bool:
    """Already what :func:`as_series` returns: float, sorted unique DatetimeIndex, all > 0."""
    idx = nav.index
    return (isinstance(idx, pd.DatetimeIndex) and nav.dtype == np.float64 and idx.freq is None
            and idx.is_monotonic_increasing and idx.is_unique
            and bool((nav.to_numpy() > 0).all()))  # fmt: skip


def _frame_series(nav: pd.DataFrame) -> pd.Series:
    """A NAV history frame as a series, memoised per frame (the same history is read by risk,
    period returns, flags and SIP checks). The memo is checked against the frame's row count,
    first and last date and NAV sum, and each caller gets its own copy."""
    values = nav["nav"].to_numpy(float)
    dates = nav["date"]
    fingerprint = (len(nav), dates.iloc[0], dates.iloc[-1], float(np.nansum(values)))
    hit = _FRAME_SERIES.get(id(nav))
    if hit is not None and hit[0]() is nav and hit[1] == fingerprint:
        return hit[2].copy()
    s = _clean(pd.Series(values, index=pd.to_datetime(dates)))
    if len(_FRAME_SERIES) >= _FRAME_SERIES_MAX:
        for k, v in list(_FRAME_SERIES.items()):
            if v[0]() is None:
                _FRAME_SERIES.pop(k, None)
        while len(_FRAME_SERIES) >= _FRAME_SERIES_MAX:
            _FRAME_SERIES.pop(next(iter(_FRAME_SERIES)), None)
    _FRAME_SERIES[id(nav)] = (weakref.ref(nav), fingerprint, s)
    return s.copy()


def as_series(nav: Any) -> pd.Series:
    """NAV data as a float Series on a sorted DatetimeIndex (NaN dropped).

    Accepts a Series (any date-like index) or a DataFrame with ``date`` and ``nav`` columns.
    A frame's result is memoised (:func:`_frame_series`); a series that is already clean is
    copied as it is.
    """
    if nav is None:
        return _empty()
    if isinstance(nav, pd.DataFrame):
        if nav.empty:
            return _empty()
        return _frame_series(nav)
    if _is_clean(nav):
        return pd.Series(nav.to_numpy(float, copy=True), index=nav.index.copy())
    return _clean(pd.Series(nav.to_numpy(float), index=pd.to_datetime(nav.index)))


class NavSource:
    """NAV histories by scheme code from the L3 cache (no download when ``offline``).

    A scheme that cannot be had returns None and records NAV_UNAVAILABLE once.
    """

    def __init__(self, db: Any, offline: bool = False) -> None:
        self.db = db
        self.offline = bool(offline)
        self.book = NavBook(db, offline=offline) if db is not None else None
        self._cache: dict[str, pd.Series | None] = {}
        self.warnings: list[AnalyticsWarning] = []
        self.memo: dict[Any, Any] = {}  # per-run results derived from these NAVs

    def series(self, code: str | None, fund_key: str | None = None) -> pd.Series | None:
        if not code:
            return None
        code = str(code)
        if code not in self._cache:
            self._cache[code] = self._load(code, fund_key)
        return self._cache[code]

    def _load(self, code: str, fund_key: str | None) -> pd.Series | None:
        if self.book is None:
            self.warnings.append(
                awarn(
                    "NAV_UNAVAILABLE", fund_key, f"No NAV cache to read scheme {code}.", code=code
                )
            )
            return None
        try:
            s = as_series(self.book.history(code))
        except (ModelError, RefDataError) as exc:
            mode = "offline: not cached" if self.offline else str(exc)
            self.warnings.append(awarn("NAV_UNAVAILABLE", fund_key,
                                       f"NAV history of scheme {code} unavailable ({mode}).",
                                       code=code))  # fmt: skip
            return None
        return s if len(s) else None


def nav_at(series: pd.Series | None, day: Any, policy: str = "on_or_before") -> float | None:
    """NAV on ``day`` (on_or_before / on_or_after), or None."""
    if series is None or series.empty:
        return None
    ts = pd.Timestamp(to_date(day))
    if policy == "on_or_after":
        i = series.index.searchsorted(ts, side="left")
        return float(series.iloc[i]) if i < len(series) else None
    i = series.index.searchsorted(ts, side="right") - 1
    return float(series.iloc[i]) if i >= 0 else None


def fy_bounds(fy: str) -> tuple[date, date]:
    """Indian financial year "2024-25" -> (2024-04-01, 2025-03-31)."""
    start = int(str(fy)[:4])
    return date(start, 4, 1), date(start + 1, 3, 31)


def fy_of(day: date) -> str:
    start = day.year if day.month >= 4 else day.year - 1
    return f"{start}-{str(start + 1)[2:]}"
