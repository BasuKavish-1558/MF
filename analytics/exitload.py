"""Exit loads (L5): parse the sheet's exit-load text, then the load on each lot today.

:func:`parse_exit_load` never guesses: every percentage in the text must be explained by a
tier ("1% within 1 year") or a free-units clause ("Nil for 10% of units", "in excess of 10% of
the investment"); otherwise it returns None and records EXIT_LOAD_UNPARSED (L6 AI may read
those later). Periods are normalised to days: 1 month = 30, 1 year = 365 (12 months = 1 year). Rates are decimals.

A tier (days, rate) applies while the lot has been held fewer than ``days`` days; a lot is
load-free from open_date + the longest tier. A free fraction exempts that share of each lot
(for "of the investment" the share is applied to units: an approximation, noted on the rule).
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from datetime import date, timedelta
from typing import TYPE_CHECKING, Any

import pandas as pd

from analytics.common import AnalyticsWarning, awarn, rate
from core.utils import to_date

if TYPE_CHECKING:  # pragma: no cover
    from core.model import PortfolioModel

UNIT_DAYS = {"day": 1, "month": 30, "year": 365, "yr": 365}
_NUM = r"(\d+(?:\.\d+)?)"
_NIL = re.compile(r"^(?:nil|none|no(?:\s+exit)?\s+load|not applicable|0+(?:\.0+)?\s*%?)\W*$")
_WITHIN = r"\b(?:within|before|on or before|upto|up to|less than|prior to|in|till|until|under)\s+"
_PERIOD = _NUM + r"\s*(day|month|year|yr)s?\b"
_TIER = re.compile(_NUM + r"\s*%[^%]*?" + _WITHIN + _PERIOD)
# "within 1 year: 1%" (the rate after the period)
_TIER_AFTER = re.compile(_WITHIN + _PERIOD + r"[^%]{0,80}?" + _NUM + r"\s*%")
# "1% ...; nil after 1 year" (one rate, the load-free period given with "after")
_AFTER = re.compile(r"\bafter\s+(?:a period of\s+|completion of\s+)?" + _PERIOD)
_FREE = re.compile(_NUM + r"\s*%\s*of\s*(?:the\s+|their\s+|such\s+)?(?:total\s+|original\s+)?"
                   r"(units?|investments?|amount)")  # fmt: skip
_WORD_NUMBERS = {"one": "1", "two": "2", "three": "3", "four": "4", "six": "6", "twelve": "12",
                 "eighteen": "18", "twenty four": "24", "thirty": "30", "ninety": "90"}  # fmt: skip
_FREE_CONTEXT = ("nil", "no load", "no exit load", "free", "without", "exempt", "in excess of",
                 "exceeding", "beyond", "upto", "up to", "more than")  # fmt: skip
_PCT = re.compile(_NUM + r"\s*%")


@dataclass(frozen=True)
class ExitLoadRule:
    tiers: tuple[tuple[int, float], ...]  # (days, rate), ascending days
    free_fraction: float = 0.0
    free_basis: str | None = None  # units | investment
    text: str = ""

    @property
    def is_nil(self) -> bool:
        return not self.tiers

    @property
    def free_after_days(self) -> int:
        return max((d for d, _ in self.tiers), default=0)

    def rate_for(self, held_days: int) -> float:
        for days, r in self.tiers:
            if held_days < days:
                return r
        return 0.0


def _days(n: float, unit: str) -> int:
    """Days in "n unit": 1 month = 30 days, 1 year = 365; whole years written in months
    (12, 24 ...) are those years (12 months = 365 days, not 360)."""
    if unit == "month" and n >= 12 and n % 12 == 0:
        return int(n // 12 * 365)
    return int(n * UNIT_DAYS[unit])


def _clean(text: str) -> str:
    t = str(text).lower().replace("–", "-").replace("—", "-").replace("’", "'")
    t = re.sub(r"\s+", " ", t).strip()
    t = re.sub(r"\s*(?:per\s*cent|percent)\b", "%", t)
    t = re.sub(r"\s*\([a-z ]+\)(?=\s*(?:day|month|year|yr))", "", t)  # "1 (one) year"
    for word, digits in _WORD_NUMBERS.items():
        t = re.sub(rf"\b{word}\b(?=\s*(?:\(\d+\)\s*)?(?:day|month|year|yr))", digits, t)
    return re.sub(r"\b(\d+) \((\d+)\)", r"\1", t)  # "1 (one) year" written as "1 (1) year"


def parse_exit_load(text: Any, warnings: list[AnalyticsWarning] | None = None,
                    fund_key: str | None = None) -> ExitLoadRule | None:  # fmt: skip
    """The rule in ``text`` (None when it cannot be read; see the module docstring)."""
    raw = "" if text is None or (isinstance(text, float) and math.isnan(text)) else str(text)
    t = _clean(raw)
    if t == "" or _NIL.match(t):
        return ExitLoadRule((), 0.0, None, raw)
    if not _PCT.search(t) and any(w in t for w in ("nil", "no exit load", "no load",
                                                   "not applicable")):  # fmt: skip
        return ExitLoadRule((), 0.0, None, raw)  # a nil statement with no rate anywhere
    used: list[tuple[int, int]] = []
    free, basis = 0.0, None
    for m in _FREE.finditer(t):
        context = t[max(0, m.start() - 25) : m.end() + 25]
        if any(word in context for word in _FREE_CONTEXT):
            free = float(m.group(1)) / 100.0
            basis = "units" if m.group(2).startswith("unit") else "investment"
            used.append(m.span(1))

    def _is_used(pos: int) -> bool:
        return any(a <= pos < b for a, b in used)

    tiers: dict[int, float] = {}
    for m in _TIER.finditer(t):
        if _is_used(m.start(1)):
            continue
        tiers[_days(float(m.group(2)), m.group(3))] = float(m.group(1)) / 100.0
        used.append(m.span(1))
    for m in _TIER_AFTER.finditer(t):
        if _is_used(m.start(3)):
            continue
        days = _days(float(m.group(1)), m.group(2))
        tiers.setdefault(days, float(m.group(3)) / 100.0)
        used.append(m.span(3))
    zero = [m.span(1) for m in _PCT.finditer(t) if float(m.group(1)) == 0.0]  # "0%" = no load
    used.extend(zero)
    unexplained = [m for m in _PCT.finditer(t) if not _is_used(m.start(1))]
    after = _AFTER.search(t)
    if not tiers and len(unexplained) == 1 and after and "nil" in t:
        tiers[_days(float(after.group(1)), after.group(2))] = float(unexplained[0].group(1)) / 100
        unexplained = []
    stated = bool(tiers or zero)
    tiers = {d: r for d, r in tiers.items() if r > 0}
    if stated and not tiers and not unexplained:
        return ExitLoadRule((), 0.0, None, raw)  # only zero rates: no load
    if not tiers or unexplained:
        if warnings is not None:
            warnings.append(
                awarn(
                    "EXIT_LOAD_UNPARSED",
                    fund_key,
                    f"Exit-load text not understood: {raw!r}.",
                    text=raw,
                )
            )
        return None
    return ExitLoadRule(tuple(sorted(tiers.items())), free, basis, raw)


# ---------------------------------------------------------------------- per lot
LOT_COLUMNS = ["fund_key", "lot_id", "open_date", "units", "held_days", "rate", "load_units",
               "load_value", "free_date"]  # fmt: skip


def lot_loads(lots: pd.DataFrame, rule: ExitLoadRule | None, nav: Any, as_on: date
              ) -> pd.DataFrame:  # fmt: skip
    """Per open lot: the rate today, the rupee load if sold at ``nav``, the load-free date."""
    rows = []
    price = rate(nav)
    for lot in lots.sort_values(["open_date", "lot_id"], kind="stable").to_dict("records"):
        units = float(lot["remaining_units"])
        if units <= 1e-9:
            continue
        held = (as_on - lot["open_date"]).days
        r = rule.rate_for(held) if rule is not None else None
        charged = units * (1.0 - rule.free_fraction) if rule is not None else None
        load = None if r is None or price is None else r * charged * price
        free = (lot["open_date"] + timedelta(days=rule.free_after_days)
                if rule is not None and rule.tiers else lot["open_date"])  # fmt: skip
        rows.append({"fund_key": lot["fund_key"], "lot_id": lot["lot_id"],
                     "open_date": lot["open_date"], "units": units, "held_days": held, "rate": r,
                     "load_units": charged, "load_value": load, "free_date": free})  # fmt: skip
    return pd.DataFrame(rows, columns=LOT_COLUMNS)


def exit_load_now(model: PortfolioModel, fund_key: str, as_on: Any = None,
                  warnings: list[AnalyticsWarning] | None = None) -> dict[str, Any]:  # fmt: skip
    """rule, lots (:data:`LOT_COLUMNS`), total (rupees; None when the text is unreadable),
    free_date (when the last lot becomes load-free)."""
    day = to_date(as_on) or model.as_on
    row = model.holdings[model.holdings["fund_key"] == fund_key].iloc[0]
    rule = parse_exit_load(row.get("exit_load_text"), warnings, fund_key)
    lots = model.lots_df[model.lots_df["fund_key"] == fund_key]
    df = lot_loads(lots, rule, row["nav_as_on"], day)
    total = None
    if rule is not None:
        total = float(pd.to_numeric(df["load_value"], errors="coerce").fillna(0.0).sum())
    charged = df[pd.to_numeric(df["rate"], errors="coerce").fillna(0) > 0]
    free = max(charged["free_date"]) if len(charged) else None
    return {"rule": rule, "lots": df, "total": total, "free_date": free}


def exit_load_timeline(model: PortfolioModel) -> pd.DataFrame:
    """Gantt rows DataFrame[fund_key, lot_id, start, end, rate]: each open lot's load window
    (funds with a readable, non-nil rule only)."""
    rows = []
    for _, h in model.holdings.iterrows():
        rule = parse_exit_load(h.get("exit_load_text"))
        if rule is None or rule.is_nil:
            continue
        lots = model.lots_df[(model.lots_df["fund_key"] == h["fund_key"])
                             & (model.lots_df["remaining_units"] > 1e-9)]  # fmt: skip
        for lot in lots.sort_values(["open_date", "lot_id"], kind="stable").to_dict("records"):
            rows.append({"fund_key": h["fund_key"], "lot_id": lot["lot_id"],
                         "start": lot["open_date"],
                         "end": lot["open_date"] + timedelta(days=rule.free_after_days),
                         "rate": rule.tiers[0][1]})  # fmt: skip
    return pd.DataFrame(rows, columns=["fund_key", "lot_id", "start", "end", "rate"])


def under_exit_load(rule: ExitLoadRule | None, open_date: date, as_on: date) -> bool:
    """True when a lot would pay a load today (an unreadable rule counts as under load)."""
    if rule is None:
        return True
    return rule.rate_for((as_on - open_date).days) > 0
