"""Regular -> Direct cost leak (L5). Facts about expense drag, never advice.

Only holdings whose L3-matched plan is ``Regular`` (the matched scheme's plan, not the BM/KB
agent guess). The Direct counterpart comes from :func:`refdata.counterparts.direct_counterpart`
(none -> NO_DIRECT_COUNTERPART).

- ``leak_so_far``: the fund's exact flows replayed (benchmark PME rule) into the Regular and the
  Direct NAV series; Direct minus Regular of everything the flows got back (sale proceeds plus
  the value at as-on). Both sides use AMFI NAVs, so the user's typed valuation does not enter.
- ``annual_gap``: (ln(Direct end/start) - ln(Regular end/start)) / years over the common window
  (first purchase to as-on).
- ``leak_10y`` (estimate): the current value plus the current SIP for ``cost_leak_years`` at
  ``cost_leak_assumed_return`` (Direct) vs that rate minus annual_gap (Regular).
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

import pandas as pd

from analytics.benchmark import ReplayError, fund_flow_rows, replay
from analytics.common import AnalyticsWarning, NavSource, as_series, awarn, nav_at, rate, settings
from analytics.projections import lumpsum_fv, sip_fv
from core.utils import to_date

if TYPE_CHECKING:  # pragma: no cover
    from core.model import PortfolioModel

AGENT_PLAN = {"BM": "Regular", "KB": "Direct"}  # the open question the crosstab answers
COST_COLUMNS = ["fund_key", "name", "regular_code", "direct_code", "regular_value",
                "direct_value", "leak_so_far", "annual_gap", "leak_10y", "account",
                "agent_plan_guess", "agent_agrees", "is_estimate"]  # fmt: skip


def annual_gap(regular_nav: Any, direct_nav: Any, start: Any, end: Any) -> float | None:
    """Annualised log-growth difference, Direct minus Regular, over [start, end]."""
    r, d = as_series(regular_nav), as_series(direct_nav)
    if r.empty or d.empty:
        return None
    s = max(pd.Timestamp(to_date(start)), r.index[0], d.index[0])
    e = min(pd.Timestamp(to_date(end)), r.index[-1], d.index[-1])
    days = (e - s).days
    if days <= 0:
        return None
    r0, r1 = nav_at(r, s, "on_or_after"), nav_at(r, e)
    d0, d1 = nav_at(d, s, "on_or_after"), nav_at(d, e)
    if None in (r0, r1, d0, d1):
        return None
    return (math.log(d1 / d0) - math.log(r1 / r0)) / (days / 365.0)


def leak_from_series(
    flows: list[dict[str, Any]], regular_nav: Any, direct_nav: Any, as_on: Any,
    current_value: float | None = None, monthly_sip: float = 0.0,
    cfg: Mapping[str, Any] | None = None,
) -> dict[str, Any]:  # fmt: skip
    """leak_so_far, annual_gap, leak_10y, regular_value, direct_value for ``flows``."""
    a = settings(cfg)["analytics"]
    reg = replay(flows, regular_nav, as_on, series=False)  # the money only, no daily series
    dire = replay(flows, direct_nav, as_on, series=False)
    got_reg = reg.proceeds + reg.bench_value
    got_dir = dire.proceeds + dire.bench_value
    gap = annual_gap(regular_nav, direct_nav, flows[0]["date"], as_on)
    leak10 = None
    if gap is not None:
        r, years = float(a["cost_leak_assumed_return"]), int(a["cost_leak_years"])
        value = reg.bench_value if current_value is None else float(current_value)
        direct_fv = lumpsum_fv(value, r, years) + sip_fv(monthly_sip, r, years)
        regular_fv = lumpsum_fv(value, r - gap, years) + sip_fv(monthly_sip, r - gap, years)
        leak10 = float(direct_fv - regular_fv)
    return {"leak_so_far": got_dir - got_reg, "annual_gap": gap, "leak_10y": leak10,
            "regular_value": reg.bench_value, "direct_value": dire.bench_value,
            "is_estimate": True}  # fmt: skip


def cost_leak(model: PortfolioModel, fund_key: str, navs: NavSource, db: Any,
              warnings: list[AnalyticsWarning], cfg: Mapping[str, Any] | None = None
              ) -> dict[str, Any] | None:  # fmt: skip
    """One Regular holding's cost leak row (:data:`COST_COLUMNS`), or None when not Regular."""
    from refdata.counterparts import direct_counterpart

    row = model.holdings[model.holdings["fund_key"] == fund_key].iloc[0]
    if row["plan"] != "Regular" or not row["code"]:
        return None
    account = str(row["account"] or "").strip().upper() or None
    guess = AGENT_PLAN.get(account or "")
    base = {"fund_key": fund_key, "name": row["name"], "regular_code": str(row["code"]),
            "direct_code": None, "regular_value": None, "direct_value": None,
            "leak_so_far": None, "annual_gap": None, "leak_10y": None, "account": account,
            "agent_plan_guess": guess, "agent_agrees": None if guess is None else guess == "Regular",
            "is_estimate": True}  # fmt: skip
    direct = direct_counterpart(str(row["code"]), db) if db is not None else None
    if not direct or direct == str(row["code"]):
        warnings.append(
            awarn(
                "NO_DIRECT_COUNTERPART",
                fund_key,
                f"No Direct plan found for Regular scheme {row['code']}.",
            )
        )
        return base
    base["direct_code"] = direct
    reg_nav, dir_nav = navs.series(str(row["code"]), fund_key), navs.series(direct, fund_key)
    flows = fund_flow_rows(model, fund_key)
    if reg_nav is None or dir_nav is None or not flows or row["value_source"] != "model":
        return base
    sip = float(row["sip_amount"]) if row["sip_active"] and rate(row["sip_amount"]) else 0.0
    try:
        out = leak_from_series(
            flows,
            reg_nav,
            dir_nav,
            model.as_on,
            current_value=rate(row["current_value"]),
            monthly_sip=sip,
            cfg=cfg,
        )
    except ReplayError as exc:
        warnings.append(awarn("NAV_UNAVAILABLE", fund_key, f"Cost leak not computed: {exc}."))
        return base
    base.update({k: out[k] for k in ("leak_so_far", "annual_gap", "leak_10y", "regular_value",
                                     "direct_value")})  # fmt: skip
    return base


def portfolio_cost_summary(rows: list[dict[str, Any]], holdings: pd.DataFrame) -> dict[str, Any]:
    """total_leak, total_leak_10y, n_regular, rows (sorted by leak, largest first) and
    agent_vs_plan: a crosstab of the account column (BM / KB / ...) x matched plan."""
    df = pd.DataFrame(rows, columns=COST_COLUMNS)
    if len(df):
        df = df.sort_values(["leak_so_far", "fund_key"], ascending=[False, True],
                            na_position="last", kind="stable").reset_index(drop=True)  # fmt: skip
    acc = holdings["account"].fillna("?").astype(str).str.strip().str.upper().replace("", "?")
    plan = holdings["plan"].fillna("?")
    cross = pd.crosstab(acc.rename("account"), plan.rename("plan"))
    return {
        "total_leak": float(pd.to_numeric(df["leak_so_far"], errors="coerce").fillna(0).sum()),
        "total_leak_10y": float(pd.to_numeric(df["leak_10y"], errors="coerce").fillna(0).sum()),
        "n_regular": int((holdings["plan"] == "Regular").sum()), "rows": df,
        "agent_vs_plan": cross, "is_estimate": True,
    }  # fmt: skip
