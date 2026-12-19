"""The fact set (L6): the only data an LLM may see, built from the L5 AnalyticsResult.

Rates are given in percent (12.34 = 12.34%), money in rupees rounded to 2 decimals, so the
numbers an LLM repeats can be checked (:mod:`ai.verify`). Funds are named by display name
(a repeated name gets " #2"); fund keys, folios, codes and transaction dates are never
included.
"""

from __future__ import annotations

import math
from typing import Any

import pandas as pd

from analytics.common import rate

SPLIT_DIMS = ("sebi_category", "asset_class", "amc", "plan", "user_category")


def money(x: Any) -> float | None:
    v = rate(x)
    return None if v is None else round(v, 2)


def pct(x: Any) -> float | None:
    v = rate(x)
    return None if v is None else round(v * 100, 2)


def display_names(holdings: pd.DataFrame | None) -> dict[str, str]:
    """fund_key -> display name (unique)."""
    if holdings is None or holdings.empty:
        return {}
    out: dict[str, str] = {}
    seen: dict[str, int] = {}
    for r in holdings.sort_values("fund_key", kind="stable").to_dict("records"):
        name = str(r.get("name") or "Fund").strip()
        seen[name] = seen.get(name, 0) + 1
        out[r["fund_key"]] = name if seen[name] == 1 else f"{name} #{seen[name]}"
    return out


def _flag_codes(res: Any) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for r in res.flags.to_dict("records"):
        key = r.get("fund_key")
        if isinstance(key, str):
            out.setdefault(key, []).append(r["code"])
    return out


def fund_rows(res: Any, names: dict[str, str] | None = None) -> list[dict[str, Any]]:
    """One row per holding: allowed fields only."""
    names = names or display_names(res.holdings)
    hold = res.holdings.set_index("fund_key") if res.holdings is not None else pd.DataFrame()
    flags = _flag_codes(res)
    leak = {}
    if len(res.cost_df):
        leak = dict(zip(res.cost_df["fund_key"], res.cost_df["leak_so_far"], strict=True))
    rows = []
    for m in res.fund_metrics.to_dict("records"):
        key = m["fund_key"]
        h = hold.loc[key] if key in hold.index else {}
        rows.append({
            "name": names.get(key, str(m.get("name"))),
            "sebi_category": h.get("sebi_category") if len(h) else None,
            "user_category": h.get("user_category") if len(h) else None,
            "amc": h.get("amc") if len(h) else None,
            "plan": h.get("plan") if len(h) else None,
            "status": m.get("status"),
            "invested": money(m.get("invested_gross")),
            "value": money(m.get("current_value")),
            "gain": money(m.get("total_gain")),
            "xirr_pct": pct(m.get("xirr")),
            "bench_xirr_pct": pct(m.get("bench_xirr")),
            "alpha_pct": pct(m.get("alpha_pp")),
            "volatility_pct": pct(m.get("volatility")),
            "max_drawdown_pct": pct(m.get("max_drawdown")),
            "holding_days": int(m["holding_days"]) if rate(m.get("holding_days")) else None,
            "cost_leak": money(leak.get(key)),
            "flags": sorted(flags.get(key, [])),
        })  # fmt: skip
    for r in rows:
        for k, v in list(r.items()):
            if isinstance(v, float) and math.isnan(v):
                r[k] = None
    return rows


def _splits(res: Any) -> dict[str, list[dict[str, Any]]]:
    out = {}
    for dim in SPLIT_DIMS:
        df = res.splits.get(dim)
        if df is None or df.empty:
            continue
        out[dim] = [{"group": str(r[dim]), "funds": int(r["n_funds"]),
                     "value": money(r["current_value"]), "weight_pct": pct(r["weight"]),
                     "gain": money(r["gain"])} for r in df.to_dict("records")]  # fmt: skip
    return out


def _tax(res: Any) -> dict[str, Any]:
    out: dict[str, Any] = {"rules_version": res.rules_version, "is_estimate": True}
    for fy, t in res.tax_realised.items():
        out[f"realised_{fy}"] = {"stcg": money(t["stcg"]), "ltcg": money(t["ltcg"]),
                                 "est_tax": money(t["est_tax"])}  # fmt: skip
    ut = res.tax_unrealised or {}
    out["unrealised"] = {"st_gain": money(ut.get("st_gain")), "lt_gain": money(ut.get("lt_gain")),
                         "est_tax": money(ut.get("est_tax"))}  # fmt: skip
    h = res.harvest or {}
    out["ltcg_headroom"] = money(h.get("headroom"))
    return out


def portfolio_facts(res: Any) -> dict[str, Any]:
    p = res.portfolio
    vs = p.get("vs_nifty50") or {}
    flagged = res.flags["fund_key"].dropna().nunique() if len(res.flags) else 0
    missed = int(res.sip_report["missed"].sum()) if len(res.sip_report) else 0
    hold = getattr(res, "holdings", None)
    withdrawn = (
        float(hold["withdrawn_gross"].sum())
        if hold is not None and "withdrawn_gross" in hold
        else None
    )
    return {
        "as_on": str(res.as_on), "current_value": money(p.get("current_value")),
        "invested": money(p.get("invested_gross")), "total_gain": money(p.get("total_gain")),
        "withdrawn": money(withdrawn),
        "xirr_pct": pct(p.get("xirr")), "twr_annualised_pct": pct(p.get("twr_annualised")),
        "abs_return_pct": pct(p.get("abs_return")),
        "nifty50_xirr_pct": pct(vs.get("bench_xirr")), "vs_nifty50_pct": pct(vs.get("alpha_pp")),
        "active_funds": int(p.get("n_active") or 0), "exited_funds": int(p.get("n_exited") or 0),
        "cost_leak_total": money(p.get("cost_leak_total")),
        "cost_leak_10y_estimate": money(p.get("cost_leak_10y")),
        "monthly_sip_outflow": money(p.get("monthly_sip_outflow")),
        "sip_instalments_missed": missed, "flagged_funds": int(flagged),
        "flag_counts": {k: int(v) for k, v in res.flags["code"].value_counts().items()}
        if len(res.flags) else {},
    }  # fmt: skip


def build_facts(res: Any, scope: str = "full") -> dict[str, Any]:
    """``scope``: "portfolio" (totals, splits, tax) or "full" (+ one row per fund)."""
    if scope not in ("portfolio", "full"):
        raise ValueError("scope must be 'portfolio' or 'full'")
    facts: dict[str, Any] = {"portfolio": portfolio_facts(res), "splits": _splits(res),
                             "tax": _tax(res), "units": {"rates": "percent",
                                                        "money": "INR"}}  # fmt: skip
    if scope == "full":
        facts["funds"] = fund_rows(res)
    return facts


def facts_index(facts: Any) -> set[float]:
    """Every number in ``facts`` (nested dicts / lists), for the number verifier."""
    out: set[float] = set()

    def walk(x: Any) -> None:
        if isinstance(x, bool) or x is None:
            return
        if isinstance(x, (int, float)):
            if math.isfinite(float(x)):
                out.add(float(x))
        elif isinstance(x, dict):
            for v in x.values():
                walk(v)
        elif isinstance(x, (list, tuple)):
            for v in x:
                walk(v)

    walk(facts)
    return out
