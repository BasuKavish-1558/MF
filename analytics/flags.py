"""Portfolio flags (L5): factual observations with the number and threshold behind each.

Flags state facts only ("XIRR 4.1% vs benchmark 12.0%"); they never recommend an action.
Thresholds come from the ``flags`` block of settings.yaml (rates are decimals).

Codes: UNDERPERFORMER, REDUNDANT_CATEGORY, HIGH_CORRELATION_PAIR, CONCENTRATION_FUND,
CONCENTRATION_AMC, REGULAR_PLAN, LOSS_MAKING, SMALL_HOLDING, SIP_MISSED, SIP_DUPLICATE,
ELSS_LOCKED, EXIT_LOAD_ACTIVE, STALE_DATA.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import asdict, dataclass
from datetime import date
from itertools import combinations
from typing import Any

import numpy as np
import pandas as pd

from analytics.common import INFO, WARNING, as_series, rate, settings, today
from core.utils import fmt_inr, fmt_pct

FLAG_SEVERITY: dict[str, str] = {
    "UNDERPERFORMER": WARNING, "REDUNDANT_CATEGORY": INFO, "HIGH_CORRELATION_PAIR": INFO,
    "CONCENTRATION_FUND": WARNING, "CONCENTRATION_AMC": WARNING, "REGULAR_PLAN": INFO,
    "LOSS_MAKING": WARNING, "SMALL_HOLDING": INFO, "SIP_MISSED": WARNING,
    "SIP_DUPLICATE": WARNING, "ELSS_LOCKED": INFO, "EXIT_LOAD_ACTIVE": INFO,
    "STALE_DATA": WARNING,
}  # fmt: skip
FLAG_COLUMNS = ["code", "severity", "fund_key", "title", "detail", "metric", "threshold"]


@dataclass(frozen=True)
class Flag:
    code: str
    severity: str
    fund_key: str | None
    title: str
    detail: str
    metric: float | None = None
    threshold: float | None = None


def _flag(code: str, fund_key: str | None, title: str, detail: str, metric: Any = None,
          threshold: Any = None) -> Flag:  # fmt: skip
    return Flag(code, FLAG_SEVERITY[code], fund_key, title, detail, rate(metric), rate(threshold))


def flags_frame(flags: list[Flag]) -> pd.DataFrame:
    return pd.DataFrame([asdict(f) for f in flags], columns=FLAG_COLUMNS)


def _active(holdings: pd.DataFrame) -> pd.DataFrame:
    h = holdings[holdings["status"] == "ACTIVE"].copy()
    h["_value"] = pd.to_numeric(h["current_value"], errors="coerce")
    return h


def _label(h: Mapping[str, Any]) -> str:
    return str(h.get("short_name") or h.get("name") or h.get("fund_key"))


# ------------------------------------------------------------------------ individual rules
def underperformers(metrics: pd.DataFrame, cfg: Mapping[str, Any]) -> list[Flag]:
    """XIRR below the benchmark replay's XIRR by more than ``underperform_pp``, held at least
    ``underperform_min_days``."""
    f = cfg["flags"]
    out = []
    for m in metrics.to_dict("records"):
        alpha, days = rate(m.get("alpha_pp")), rate(m.get("holding_days"))
        if alpha is None or days is None or days < f["underperform_min_days"]:
            continue
        if alpha < -float(f["underperform_pp"]):
            out.append(_flag("UNDERPERFORMER", m["fund_key"], f"{_label(m)} trails its benchmark",
                             f"XIRR {fmt_pct(m['xirr'])} vs benchmark {fmt_pct(m['bench_xirr'])} "
                             f"({m.get('proxy_key')}) over {days / 365:.1f} years.",
                             alpha, -float(f["underperform_pp"])))  # fmt: skip
    return out


def redundant_categories(holdings: pd.DataFrame, cfg: Mapping[str, Any]) -> list[Flag]:
    n_min = int(cfg["flags"]["redundancy_min_funds"])
    h = _active(holdings)
    out = []
    for cat, grp in h[h["sebi_category"].notna()].groupby("sebi_category", sort=True):
        if len(grp) >= n_min:
            out.append(_flag("REDUNDANT_CATEGORY", None, f"{len(grp)} funds in {cat}",
                             f"{len(grp)} active holdings share the SEBI category {cat}: "
                             + ", ".join(sorted(_label(r) for r in grp.to_dict("records"))) + ".",
                             len(grp), n_min))  # fmt: skip
    return out


def correlation_pairs(holdings: pd.DataFrame, navs: Mapping[str, Any], as_on: date,
                      cfg: Mapping[str, Any]) -> list[Flag]:  # fmt: skip
    """Pairs of active holdings (different scheme codes) whose daily NAV returns over the
    common part of the risk window correlate at ``redundancy_corr`` or more."""
    a, f = cfg["analytics"], cfg["flags"]
    end = pd.Timestamp(as_on)
    start = end - pd.DateOffset(years=int(a["risk_window_years"]))
    rets: dict[str, pd.Series] = {}
    codes: dict[str, str] = {}
    labels: dict[str, str] = {}  # display names: a fund key embeds the folio
    for h in _active(holdings).to_dict("records"):
        s = as_series(navs.get(h["fund_key"]))
        s = s[(s.index >= start) & (s.index <= end)]
        if len(s) > int(a["min_risk_points"]):
            rets[h["fund_key"]] = s.pct_change().dropna()
            codes[h["fund_key"]] = str(h.get("code"))
            labels[h["fund_key"]] = _label(h)
    out: list[Flag] = []
    keys = sorted(rets)
    if len(keys) < 2:
        return out
    # Align once; each pair then uses the days both funds have (as an inner join would), so the
    # row order is irrelevant: sort=False (pandas 4's default) and no Pandas4Warning.
    wide = pd.concat([rets[k] for k in keys], axis=1, keys=keys, sort=False).to_numpy(dtype=float)
    col = {k: i for i, k in enumerate(keys)}
    for k1, k2 in combinations(keys, 2):
        if codes[k1] == codes[k2]:
            continue
        x, y = wide[:, col[k1]], wide[:, col[k2]]
        both = ~(np.isnan(x) | np.isnan(y))
        n = int(both.sum())
        x, y = x[both], y[both]
        if n < int(a["min_risk_points"]) or min(x.std(ddof=1), y.std(ddof=1)) < 1e-12:
            continue
        corr = float(np.corrcoef(x, y)[0, 1])
        if corr >= float(f["redundancy_corr"]):
            out.append(_flag("HIGH_CORRELATION_PAIR", k1, "Two holdings move together",
                             f"Daily returns of {labels[k1]} and {labels[k2]} correlate at "
                             f"{corr:.2f} over {n} common days.", corr,
                             f["redundancy_corr"]))  # fmt: skip
    return out


def concentration(holdings: pd.DataFrame, cfg: Mapping[str, Any]) -> list[Flag]:
    f = cfg["flags"]
    h = _active(holdings)
    total = float(h["_value"].fillna(0).sum())
    if total <= 0:
        return []
    out = []
    for r in h.sort_values("fund_key").to_dict("records"):
        share = (r["_value"] or 0.0) / total
        if share > float(f["concentration_fund"]):
            out.append(_flag("CONCENTRATION_FUND", r["fund_key"], f"{_label(r)} is a large share",
                             f"{fmt_pct(share)} of the portfolio value "
                             f"({fmt_inr(r['_value'])}).", share, f["concentration_fund"]))  # fmt: skip
    for amc, grp in h.groupby(h["amc"].fillna("Unknown"), sort=True):
        share = float(grp["_value"].fillna(0).sum()) / total
        if share > float(f["concentration_amc"]):
            out.append(_flag("CONCENTRATION_AMC", None, f"{amc} is a large share",
                             f"{fmt_pct(share)} of the portfolio value is with {amc}.",
                             share, f["concentration_amc"]))  # fmt: skip
    return out


def holding_rules(holdings: pd.DataFrame, cfg: Mapping[str, Any]) -> list[Flag]:
    """REGULAR_PLAN, LOSS_MAKING and SMALL_HOLDING on active holdings."""
    h = _active(holdings)
    total = float(h["_value"].fillna(0).sum())
    small = float(cfg["flags"]["small_holding"])
    out = []
    for r in h.sort_values("fund_key").to_dict("records"):
        key = r["fund_key"]
        if r.get("plan") == "Regular":
            out.append(_flag("REGULAR_PLAN", key, f"{_label(r)} is a Regular plan",
                             "The matched scheme is the Regular plan (it carries distributor "
                             "commission in its expense ratio)."))  # fmt: skip
        gain = rate(r.get("total_gain"))
        if gain is not None and gain < 0:
            out.append(
                _flag(
                    "LOSS_MAKING",
                    key,
                    f"{_label(r)} is below cost",
                    f"Total gain {fmt_inr(gain)}.",
                    gain,
                    0.0,
                )
            )
        if total > 0 and r["_value"] == r["_value"]:
            share = r["_value"] / total
            if share < small:
                out.append(_flag("SMALL_HOLDING", key, f"{_label(r)} is a small holding",
                                 f"{fmt_pct(share)} of the portfolio value "
                                 f"({fmt_inr(r['_value'])}).", share, small))  # fmt: skip
    return out


def sip_rules(recon: pd.DataFrame) -> list[Flag]:
    out = []
    if recon is None or recon.empty:
        return out
    for key, grp in recon.groupby("fund_key", sort=True):
        missed = grp[grp["status"] == "missed"]
        if len(missed):
            months = ", ".join(missed["month"])
            out.append(
                _flag(
                    "SIP_MISSED",
                    key,
                    f"{len(missed)} SIP instalment(s) not found",
                    f"No purchase near the SIP date in: {months}.",
                    len(missed),
                    0,
                )
            )
        dups = grp[grp["duplicate"].astype(bool)]
        if len(dups):
            days = ", ".join(str(d) for d in dups["actual_date"])
            out.append(_flag("SIP_DUPLICATE", key, "Possible duplicate purchase rows",
                             f"Purchases with the same date and amount on: {days}.",
                             len(dups), 0))  # fmt: skip
    return out


def elss_rules(elss: pd.DataFrame) -> list[Flag]:
    out = []
    if elss is None or elss.empty:
        return out
    for key, grp in elss.groupby("fund_key", sort=True):
        locked = grp[grp["locked_units"] > 0]
        if len(locked):
            out.append(_flag("ELSS_LOCKED", key, "ELSS units in lock-in",
                             f"{fmt_inr(locked['locked_value'].sum())} locked; the last lot "
                             f"unlocks on {max(locked['unlock_date'])}.",
                             float(locked["locked_value"].sum())))  # fmt: skip
    return out


def exit_load_rules(exit_df: pd.DataFrame) -> list[Flag]:
    out = []
    if exit_df is None or exit_df.empty:
        return out
    for key, grp in exit_df.groupby("fund_key", sort=True):
        r = pd.to_numeric(grp["rate"], errors="coerce").fillna(0)
        charged = grp[r > 0]
        if len(charged):
            load = pd.to_numeric(charged["load_value"], errors="coerce").fillna(0).sum()
            out.append(_flag("EXIT_LOAD_ACTIVE", key, "Units inside an exit-load period",
                             f"{len(charged)} lot(s); load if redeemed at the sheet date "
                             f"{fmt_inr(load)}; load-free from {max(charged['free_date'])}.",
                             float(load)))  # fmt: skip
    return out


def stale_data(as_on: date, cfg: Mapping[str, Any]) -> list[Flag]:
    days = (today(cfg) - as_on).days
    limit = int(cfg["flags"]["stale_data_days"])
    if days <= limit:
        return []
    return [_flag("STALE_DATA", None, "The sheet data is old",
                  f"The workbook's latest date is {as_on} ({days} days before today).",
                  days, limit)]  # fmt: skip


def compute_flags(holdings: pd.DataFrame, metrics: pd.DataFrame, navs: Mapping[str, Any],
                  as_on: date, sip_recon: pd.DataFrame | None = None,
                  elss: pd.DataFrame | None = None, exit_df: pd.DataFrame | None = None,
                  cfg: Mapping[str, Any] | None = None) -> list[Flag]:  # fmt: skip
    """Every flag, in a stable order (rule, then fund_key)."""
    c = settings(cfg)
    return [*underperformers(metrics, c), *redundant_categories(holdings, c),
            *correlation_pairs(holdings, navs, as_on, c), *concentration(holdings, c),
            *holding_rules(holdings, c), *sip_rules(sip_recon), *elss_rules(elss),
            *exit_load_rules(exit_df), *stale_data(as_on, c)]  # fmt: skip
