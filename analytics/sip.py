"""SIP calendar analysis (L5): expected instalments vs actual purchases.

The expected schedule comes from the holding's SIP amount and day (summary sheet), starting
at the SIP start date (else the first purchase), one instalment a month on that day (the last
day of a shorter month), moved forward to the next NAV date (weekend / holiday), up to as-on.
A SIP that has stopped (no purchase within ``sip.stopped_grace_days`` of as-on) is expected
only until its last purchase + that grace period.

Matching: each expected instalment takes the closest unmatched BUY within
``sip.match_window_days``; the same amount (within ``sip.amount_tolerance``) -> ``paid``,
another amount -> ``amount_changed``, none -> ``missed``. Purchases left over are ``extra``;
an extra purchase with the same date and amount as another purchase is a ``duplicate``.
"""

from __future__ import annotations

import calendar
import math
import re
from bisect import bisect_left
from collections.abc import Mapping
from datetime import date, timedelta
from typing import TYPE_CHECKING, Any

import pandas as pd

from analytics.common import AnalyticsWarning, as_series, awarn, rate, settings, today
from core.utils import to_date

if TYPE_CHECKING:  # pragma: no cover
    from core.model import PortfolioModel

RECON_COLUMNS = ["fund_key", "month", "expected_date", "status", "expected_amount",
                 "actual_date", "actual_amount", "txn_id", "duplicate"]  # fmt: skip
REPORT_COLUMNS = ["fund_key", "name", "sip_amount", "sip_day", "n_expected", "paid", "missed",
                  "amount_changed", "extra", "duplicates", "current_sip"]  # fmt: skip


def sip_day_of(value: Any) -> int | None:
    """Day of month from "5", "5th", 5.0 ...; None when there is none (e.g. "One time")."""
    if value is None or (isinstance(value, float) and math.isnan(value)):
        return None
    m = re.search(r"\d+", str(value))
    if not m:
        return None
    day = int(m.group(0))
    return day if 1 <= day <= 31 else None


def _on_day(year: int, month: int, day: int) -> date:
    return date(year, month, min(day, calendar.monthrange(year, month)[1]))


def roll_forward(day: date, trading: list[date] | None = None) -> date:
    """The first NAV date on or after ``day`` (weekdays when no calendar is known)."""
    if trading:
        i = bisect_left(trading, day)
        if i < len(trading):
            return trading[i]
    while day.weekday() >= 5:
        day += timedelta(days=1)
    return day


def is_sip(holding: Mapping[str, Any]) -> bool:
    """A SIP holding: a positive SIP amount and a mode other than LUMPSUM ("One time")."""
    amount = rate(holding.get("sip_amount"))
    return bool(amount and amount > 0) and str(holding.get("mode") or "SIP").upper() != "LUMPSUM"


def _buys(model: PortfolioModel, fund_key: str) -> pd.DataFrame:
    tx = model.transactions
    b = tx[(tx["fund_key"] == fund_key) & (tx["type"] == "BUY") & tx["date"].notna()]
    return b.sort_values(["date", "src_row"], kind="stable")


def _trading(model: PortfolioModel, fund_key: str) -> list[date]:
    s = as_series(model.histories.get(fund_key))
    return [d.date() for d in s.index]


def expected_schedule(holding: Mapping[str, Any], buys: pd.DataFrame, as_on: date,
                      trading: list[date] | None = None,
                      cfg: Mapping[str, Any] | None = None) -> list[date]:  # fmt: skip
    """Expected instalment dates (see the module docstring); [] without a SIP amount / day."""
    s = settings(cfg)["sip"]
    amount, day = rate(holding.get("sip_amount")), sip_day_of(holding.get("sip_day"))
    if not amount or amount <= 0 or day is None or buys.empty:
        return []
    tol = float(s["amount_tolerance"])
    start = to_date(holding.get("sip_start"))
    if start is None:
        sized = buys[(buys["amount"].abs() - amount).abs() <= amount * tol]
        start = (sized if len(sized) else buys)["date"].min()
    last_buy = buys["date"].max()
    end = as_on
    if last_buy + timedelta(days=int(s["stopped_grace_days"])) < as_on:
        end = last_buy + timedelta(days=int(s["stopped_grace_days"]))
    window = int(s["match_window_days"])
    out, y, m = [], start.year, start.month
    while True:
        due = roll_forward(_on_day(y, m, day), trading)
        if _on_day(y, m, day) > end:
            break
        if due >= start - timedelta(days=window) and due <= end:
            out.append(due)
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return out


def reconcile_sip(model: PortfolioModel, fund_key: str, cfg: Mapping[str, Any] | None = None,
                  warnings: list[AnalyticsWarning] | None = None) -> pd.DataFrame:  # fmt: skip
    """One row per expected instalment and per extra purchase (:data:`RECON_COLUMNS`)."""
    s = settings(cfg)["sip"]
    hold = model.holdings[model.holdings["fund_key"] == fund_key].iloc[0]
    buys = _buys(model, fund_key)
    amount = rate(hold.get("sip_amount"))
    if not is_sip(hold):
        return pd.DataFrame(columns=RECON_COLUMNS)
    if amount and sip_day_of(hold.get("sip_day")) is None and warnings is not None:
        warnings.append(awarn("SIP_DAY_UNKNOWN", fund_key,
                              f"SIP amount {amount:,.0f} without a usable day "
                              f"({hold.get('sip_day')!r}); no schedule."))  # fmt: skip
    due = expected_schedule(hold, buys, model.as_on, _trading(model, fund_key), cfg)
    if not due:
        return pd.DataFrame(columns=RECON_COLUMNS)
    window, tol = int(s["match_window_days"]), float(s["amount_tolerance"])
    pool = [{"date": r["date"], "amount": abs(float(r["amount"])), "txn_id": r["txn_id"]}
            for r in buys.to_dict("records")]  # fmt: skip
    used: set[int] = set()
    rows = []
    for d in due:
        near = [(abs((p["date"] - d).days), i) for i, p in enumerate(pool)
                if i not in used and abs((p["date"] - d).days) <= window]  # fmt: skip
        same = [x for x in near if abs(pool[x[1]]["amount"] - amount) <= amount * tol]
        pick = min(same or near) if (same or near) else None
        row = {"fund_key": fund_key, "month": f"{d:%Y-%m}", "expected_date": d,
               "expected_amount": amount, "status": "missed", "actual_date": None,
               "actual_amount": None, "txn_id": None, "duplicate": False}  # fmt: skip
        if pick is not None:
            p = pool[pick[1]]
            used.add(pick[1])
            row.update(
                status="paid" if same else "amount_changed",
                actual_date=p["date"],
                actual_amount=p["amount"],
                txn_id=p["txn_id"],
            )
        rows.append(row)
    for i, p in enumerate(pool):
        if i in used:
            continue
        dup = any(j != i and q["date"] == p["date"] and abs(q["amount"] - p["amount"]) < 0.005
                  for j, q in enumerate(pool))  # fmt: skip
        rows.append({"fund_key": fund_key, "month": f"{p['date']:%Y-%m}", "expected_date": None,
                     "expected_amount": None, "status": "extra", "actual_date": p["date"],
                     "actual_amount": p["amount"], "txn_id": p["txn_id"], "duplicate": dup})  # fmt: skip
    df = pd.DataFrame(rows, columns=RECON_COLUMNS)
    key = df["expected_date"].fillna(df["actual_date"])
    df = df.assign(_k=key, _x=df["status"] == "extra")
    df = df.sort_values(["_k", "_x"], kind="stable").drop(columns=["_k", "_x"])
    return df.reset_index(drop=True)


def sip_report(model: PortfolioModel, cfg: Mapping[str, Any] | None = None,
               warnings: list[AnalyticsWarning] | None = None
               ) -> tuple[pd.DataFrame, pd.DataFrame, float]:  # fmt: skip
    """(per-fund report :data:`REPORT_COLUMNS`, all reconciliation rows, monthly outflow of the
    SIPs still active at the sheet date)."""
    rows, recon = [], []
    for h in model.holdings.to_dict("records"):
        if not is_sip(h):
            continue
        r = reconcile_sip(model, h["fund_key"], cfg, warnings)
        recon.append(r)
        counts = r["status"].value_counts()
        current = float(h["sip_amount"]) if h.get("sip_active") else 0.0
        rows.append({"fund_key": h["fund_key"], "name": h["name"], "sip_amount": h["sip_amount"],
                     "sip_day": sip_day_of(h.get("sip_day")),
                     "n_expected": int(r["expected_date"].notna().sum()),
                     "paid": int(counts.get("paid", 0)), "missed": int(counts.get("missed", 0)),
                     "amount_changed": int(counts.get("amount_changed", 0)),
                     "extra": int(counts.get("extra", 0)), "duplicates": int(r["duplicate"].sum()),
                     "current_sip": current})  # fmt: skip
    report = pd.DataFrame(rows, columns=REPORT_COLUMNS)
    all_recon = (
        pd.concat(recon, ignore_index=True) if recon else pd.DataFrame(columns=RECON_COLUMNS)
    )
    outflow = float(report["current_sip"].sum()) if len(report) else 0.0
    return report, all_recon, outflow


def calendar_heatmap(model: PortfolioModel) -> pd.DataFrame:
    """Purchases by month x day of month: DataFrame[month, day, amount] (rupees, positive)."""
    tx = model.transactions
    b = tx[(tx["type"] == "BUY") & tx["date"].notna()]
    if b.empty:
        return pd.DataFrame(columns=["month", "day", "amount"])
    df = pd.DataFrame(
        {
            "month": [f"{d:%Y-%m}" for d in b["date"]],
            "day": [d.day for d in b["date"]],
            "amount": b["amount"].abs().to_numpy(),
        }
    )
    return df.groupby(["month", "day"], sort=True)["amount"].sum().reset_index()


def upcoming_debits(model: PortfolioModel, start: Any = None, days: int | None = None,
                    cfg: Mapping[str, Any] | None = None) -> pd.DataFrame:  # fmt: skip
    """Projected SIP debits from ``start`` (today) for ``days`` (sip.upcoming_days), for SIPs
    active at the sheet date: DataFrame[date, fund_key, name, amount, label]."""
    c = settings(cfg)
    begin = to_date(start) or today(c)
    span = int(days if days is not None else c["sip"]["upcoming_days"])
    stop = begin + timedelta(days=span)
    label = f"projected — sheet data ends {model.as_on.isoformat()}"
    rows = []
    for h in model.holdings.to_dict("records"):
        amount, day = rate(h.get("sip_amount")), sip_day_of(h.get("sip_day"))
        if not h.get("sip_active") or not is_sip(h) or day is None:
            continue
        y, m = begin.year, begin.month
        while _on_day(y, m, day) <= stop:
            due = roll_forward(_on_day(y, m, day))
            if begin <= due <= stop:
                rows.append({"date": due, "fund_key": h["fund_key"], "name": h["name"],
                             "amount": amount, "label": label})  # fmt: skip
            y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    df = pd.DataFrame(rows, columns=["date", "fund_key", "name", "amount", "label"])
    return df.sort_values(["date", "fund_key"], kind="stable").reset_index(drop=True)
