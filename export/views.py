"""Export views (L8): one builder per app page -> :class:`export.common.ExportView`.

``build_view(page, spec, result, model, cfg)`` filters the holdings with the page's
``FilterSpec`` and shapes the same data the page shows, through the same lower-layer facades
(``analytics.allocation``, ``analytics.returns.group_returns``, ``analytics.projections``,
``analytics.sip``, the L4 model's series, lots and ledger) and the same ``viz`` figure builders.
Tables hold raw numbers (formats are applied by the writers) and display names (never fund keys).

Inputs that need layers export may not import are passed in ``cfg`` by the app bridge
(``app/components/exports.py``): ``names`` (display names; a fallback with the same rule is
built here), ``identifiers`` (extra values to mask, e.g. summary folios / URNs), page state
(``fund_key``, ``group_by``, ``fy``, ``sort``, ``projection``), cached series
(``portfolio_series``, ``bench_series``, ``portfolio_bench``), the L6 cluster result
(``clusters``), Q&A answers (``qa`` with ``include_ai_answers``), the Home page's L1-L3 frames
(``health``, ``issues``, ``matches``, ``ingest_notes``) and ``duplicate_txns`` (L2 duplicate
purchase rows for the SIP calendar). ``now`` fixes the timestamp.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from datetime import date, datetime
from types import SimpleNamespace
from typing import Any

import pandas as pd

from analytics.allocation import DIMENSIONS, FilterSpec, apply_filters, flow_links, hierarchy, split
from analytics.allocation import top_bottom as _top_bottom
from analytics.projections import (
    historical_scenarios,
    lumpsum_fv,
    required_sip,
    scenario_fan,
    sip_fv,
)
from analytics.returns import group_returns
from analytics.sip import calendar_heatmap
from core.utils import get_logger, load_config, to_date
from export.common import (
    AMFI_CODE_COLUMN,
    PAGES,
    ChartSpec,
    ExportError,
    ExportView,
    day_text,
    footer_text,
    format_value,
    mask_folio,
    money_text,
    privacy_scrub,
    scrub_text,
)
from viz import charts as C

_log = get_logger("export.views")

METRIC_COLUMNS = ["xirr", "xirr_flag", "abs_return", "holding_days", "cagr_lumpsum",
                  "bench_xirr", "alpha_pp", "volatility", "max_drawdown", "sharpe", "beta",
                  "risk_flag"]  # fmt: skip
SPLIT_DIMS = ["asset_class", "sebi_category", "user_category", "amc", "plan", "account", "mode",
              "fund"]  # fmt: skip
DIM_LABELS = {"asset_class": "Asset class", "sebi_category": "SEBI category",
              "user_category": "Type (your category)", "amc": "AMC", "plan": "Plan",
              "account": "Account", "mode": "Mode", "status": "Status", "fund": "Fund"}  # fmt: skip
SORTS = {"Current value": ("current_value", False), "Total gain": ("total_gain", False),
         "XIRR": ("xirr", False), "Volatility": ("volatility", False),
         "Fund name": ("display_name", True)}  # fmt: skip
PROJECTION_DEFAULTS = {"sip": 10000.0, "years": 10, "rate": 12.0, "step_up": 0.0,
                       "goal": 5000000.0}  # fmt: skip
AI_FLAG_CODES = ("UNDERPERFORMER", "REDUNDANT_CATEGORY")
TAX_BANNER = "Estimates under config/tax_rules.yaml {version}. Not tax advice."
PROJECTION_BANNER = "Projections are estimates, not predictions."
BENCH_CAPTION = "Estimates from cached NAVs."
NO_MATCH_NOTE = "No fund matches this filter."
# Pages that show only "No data for this filter" (after their banner) when nothing matches.
STOP_WHEN_EMPTY = frozenset({"overview", "explorer", "fund_detail", "allocation", "benchmark",
                             "tax", "projections", "sip_calendar"})  # fmt: skip

# Format kind of every column / KPI label the views use (``money2`` = rupees with paise).
# fmt: off
BASE_KINDS: dict[str, str] = {
    **dict.fromkeys(["Invested", "Value", "Gain", "Current value", "Total gain", "Amount",
                     "Leak so far", "Leak, next 10 years", "Leak", "Short-term gain",
                     "Long-term gain", "Locked value", "Exemption", "Used", "Headroom",
                     "Your portfolio", "Net invested",
                     "Index replay", "Exemption used", "Estimated tax", "Monthly SIP",
                     "Goal", "Future value of the SIP", "Monthly SIP needed for the goal",
                     "Today's value", "Monthly SIP outflow", "Upcoming amount",
                     "Estimated leak so far", "Estimated leak, next 10 years", "SIP amount",
                     "Exit load in ₹ if sold today", "Unrealised short-term gain",
                     "Unrealised long-term gain", "Unrealised estimated tax", "LTCG headroom",
                     "Withdrawn"], "money"),
    **dict.fromkeys(["XIRR", "Volatility", "Gain %", "Weight", "Your XIRR", "Index replay XIRR",
                     "Difference", "Annual gap", "Rate", "Absolute return", "TWR (annualised)",
                     "Portfolio XIRR", "CAGR (single purchase)", "Max drawdown",
                     "Load if sold today", "Return a year", "Yearly step-up",
                     "Load rate", "Same flows in Nifty 50"], "rate"),
    **dict.fromkeys(["Date", "Opened", "Bought", "Unlocks", "Start", "End", "Free of load from",
                     "Next unlock", "As on"], "date"),
    **dict.fromkeys(["Units", "Units after", "Units bought", "Units left", "Locked units",
                     "Units held"], "units"),
    **dict.fromkeys(["NAV", "Average cost NAV"], "nav"),
    **dict.fromkeys(["Funds", "Day", "Year", "Years", "Groups", "Regular plans", "Issues",
                     "Errors", "Warnings", "Info", "Matched", "Needs confirmation", "Unmatched",
                     "Holdings in model", "Holdings read", "Rows read", "Rows kept",
                     "Rows fixed (parse notes)", "Missed instalments", "Duplicate instalments",
                     "Upcoming debits", "Expected instalments", "Missed", "Extra",
                     "Amount changed", "Lots under load", "Funds clustered", "Flags",
                     "Name score", "Direct", "Regular", "Unknown"], "count"),
    **dict.fromkeys(["Holding period (days)"], "days"),
    **dict.fromkeys(["Sharpe", "Beta", "Silhouette", "NAV error %"], "number"),
}
# fmt: on


# ----------------------------------------------------------------------------- names, view
_NOTE_RE = re.compile(r"\s*\bswitch", re.IGNORECASE)


def clean_fund_name(name: Any) -> str:
    """The ledger fund name without a trailing switch note (the app's rule)."""
    raw = str(name or "").strip()
    cut = _NOTE_RE.split(raw, maxsplit=1)[0].strip(" -–(,")
    return cut or raw or "Fund"


def fund_names(holdings: pd.DataFrame | None) -> dict[str, str]:
    """fund_key -> unique display name: switch note trimmed, " #2" for a repeated name (the
    rule of ``app.components.data.fund_names``; the app passes its own names in ``cfg``)."""
    if holdings is None or holdings.empty:
        return {}
    out: dict[str, str] = {}
    seen: dict[str, int] = {}
    for r in holdings.sort_values("fund_key", kind="stable").to_dict("records"):
        name = clean_fund_name(r.get("name"))
        seen[name] = seen.get(name, 0) + 1
        out[r["fund_key"]] = name if seen[name] == 1 else f"{name} #{seen[name]}"
    return out


def view_frame(result: Any, model: Any, names: Mapping[str, str]) -> pd.DataFrame:
    """Holdings + per-fund metrics + display name + flag codes (the frame filters run on)."""
    h = (result.holdings if result.holdings is not None else model.holdings).copy()
    fm = result.fund_metrics.set_index("fund_key")
    for c in METRIC_COLUMNS:
        h[c] = h["fund_key"].map(fm[c]) if c in fm else None
    h["display_name"] = h["fund_key"].map(lambda k: names.get(k, "Fund"))
    f = result.flags.dropna(subset=["fund_key"])
    codes = f.groupby("fund_key")["code"].agg(lambda s: ", ".join(sorted(set(s))))
    h["flag_codes"] = h["fund_key"].map(codes).fillna("")
    return h


def filter_view(view: pd.DataFrame, spec: FilterSpec | None) -> pd.DataFrame:
    """``apply_filters`` with the app's name-only text search (fund keys embed the folio)."""
    if spec is not None and spec.text:
        needle = spec.text.strip().lower()
        hay = (view["display_name"].fillna("") + " " + view["scheme_name"].fillna("")).str.lower()
        keys = list(view.loc[hay.str.contains(needle, regex=False), "fund_key"])
        spec = replace(spec, text=None, fund_keys=keys)
    return apply_filters(view, spec)


def describe_filter(spec: FilterSpec | None) -> str:
    """The filter in words ("AMC: Axis; Status: ACTIVE"), or "All funds (no filter)"."""
    if spec is None:
        return "All funds (no filter)"
    parts: list[str] = []
    for name, label in (("amc", "AMC"), ("user_category", "Type"),
                        ("sebi_category", "SEBI category"), ("asset_class", "Asset class"),
                        ("plan", "Plan"), ("account", "Account"), ("mode", "Mode"),
                        ("status", "Status")):  # fmt: skip
        v = getattr(spec, name)
        if v is not None:
            vals = [v] if isinstance(v, str) else list(v)
            parts.append(f"{label}: {', '.join(str(x) for x in vals)}")
    if spec.profit in ("gain", "loss"):
        parts.append(f"Profit: {spec.profit}")
    if spec.xirr_min is not None:
        parts.append(f"XIRR from {format_value(spec.xirr_min, 'rate')}")
    if spec.xirr_max is not None:
        parts.append(f"XIRR up to {format_value(spec.xirr_max, 'rate')}")
    if spec.date_from is not None or spec.date_to is not None:
        a = day_text(spec.date_from) if spec.date_from is not None else "start"
        b = day_text(spec.date_to) if spec.date_to is not None else "today"
        parts.append(f"Invested between {a} and {b}")
    if spec.text:
        parts.append(f'Name contains "{spec.text.strip()}"')
    elif spec.fund_keys is not None:
        parts.append(f"{len(list(spec.fund_keys))} chosen funds")
    return "; ".join(parts) or "All funds (no filter)"


def _num(s: Any) -> pd.Series:
    return pd.to_numeric(pd.Series(s), errors="coerce")


def _sum(df: pd.DataFrame, col: str) -> float:
    return float(pd.to_numeric(df[col], errors="coerce").fillna(0).sum()) if col in df else 0.0


def _keys(fview: pd.DataFrame) -> set[str]:
    return set(fview["fund_key"])


def _dates(s: Any) -> list[Any]:
    """Dates as ``datetime.date`` (None for missing) for the writers."""
    out = []
    for v in s:
        if v is None or (not isinstance(v, (date, datetime)) and pd.isna(v)):
            out.append(None)
        elif isinstance(v, (pd.Timestamp, datetime)):
            out.append(v.date())
        elif isinstance(v, date):
            out.append(v)
        else:
            out.append(to_date(v))
    return out


@dataclass
class _Ctx:
    page: str
    spec: FilterSpec | None
    result: Any
    model: Any
    cfg: dict[str, Any]
    names: dict[str, str]
    view: pd.DataFrame
    fview: pd.DataFrame

    @property
    def full(self) -> bool:
        return len(self.fview) == len(self.view)

    def name(self, key: Any) -> str:
        return self.names.get(key, "Fund")


@dataclass
class _Parts:
    title: str
    tables: dict[str, pd.DataFrame]
    kpis: dict[str, Any]
    charts: list[ChartSpec]
    kinds: dict[str, str]
    totals: dict[str, dict[str, Any]]
    notes: list[str]
    excel_only: set[str]
    kpi_kinds: dict[str, str]  # a KPI whose kind differs from the same-named column


def _parts(title: str) -> _Parts:
    return _Parts(title, {}, {}, [], dict(BASE_KINDS), {}, [], set(), {})


# ----------------------------------------------------------------------------- shared shaping
def totals(ctx: _Ctx) -> dict[str, Any]:
    """Headline figures of the filtered funds (portfolio figures when nothing is filtered)."""
    fv, p = ctx.fview, ctx.result.portfolio
    invested, value = _sum(fv, "invested_gross"), _sum(fv, "current_value")
    gain, withdrawn = _sum(fv, "total_gain"), _sum(fv, "withdrawn_gross")
    if ctx.full:
        xirr, twr = p.get("xirr"), p.get("twr_annualised")
        value, invested, gain = p["current_value"], p["invested_gross"], p["total_gain"]
    else:
        xirr = group_returns(ctx.model, list(fv["fund_key"])) if len(fv) else None
        twr = None
    return {"n": len(fv), "n_all": len(ctx.view), "invested": float(invested),
            "value": float(value), "gain": float(gain), "withdrawn": withdrawn,
            "abs_return": gain / invested if invested > 0 else None, "xirr": xirr, "twr": twr,
            "full": ctx.full}  # fmt: skip


def funds_table(fview: pd.DataFrame) -> pd.DataFrame:
    v = fview.sort_values(["current_value", "display_name"], ascending=[False, True],
                          na_position="last", kind="stable")  # fmt: skip
    return pd.DataFrame({
        "Fund": v["display_name"].to_numpy(), "SEBI category": v["sebi_category"].to_numpy(),
        "AMC": v["amc"].to_numpy(), "Plan": v["plan"].to_numpy(),
        "Status": v["status"].to_numpy(), "Invested": _num(v["invested_gross"]).to_numpy(),
        "Value": _num(v["current_value"]).to_numpy(), "Gain": _num(v["total_gain"]).to_numpy(),
        "XIRR": _num(v["xirr"]).to_numpy(),
    })  # fmt: skip


def waterfall_parts(fview: pd.DataFrame) -> list[tuple[str, float]]:
    """Invested -> withdrawn -> realised -> unrealised -> current value (the app's steps)."""
    invested, withdrawn = _sum(fview, "invested_gross"), _sum(fview, "withdrawn_gross")
    realised, unrealised = _sum(fview, "realised_gain"), _sum(fview, "unrealised_gain")
    value = _sum(fview, "current_value")
    parts = [("Invested", invested), ("Withdrawn", -withdrawn), ("Realised gain", realised),
             ("Unrealised gain", unrealised)]  # fmt: skip
    rest = value - sum(v for _, v in parts)
    if abs(rest) >= 1.0:
        parts.append(("Written off / not modelled", rest))
    parts.append(("Current value", value))
    return parts


def top_bottom_frame(fview: pd.DataFrame, n: int = 5) -> pd.DataFrame:
    if fview.empty:
        return pd.DataFrame(columns=["name", "gain", "group"])
    top, bottom = _top_bottom(fview, n, "total_gain")
    rows = [{"name": r["display_name"], "gain": float(r["total_gain"]), "group": "Top"}
            for r in top.to_dict("records")]  # fmt: skip
    seen = {r["name"] for r in rows}
    rows += [{"name": r["display_name"], "gain": float(r["total_gain"]), "group": "Bottom"}
             for r in bottom.to_dict("records") if r["display_name"] not in seen]  # fmt: skip
    return pd.DataFrame(rows).sort_values("gain", ascending=True, kind="stable")


def portfolio_area(ctx: _Ctx) -> pd.DataFrame:
    if ctx.fview.empty or not ctx.full:
        return pd.DataFrame(columns=["date", "value", "invested"])
    s = ctx.cfg.get("portfolio_series")
    if not isinstance(s, pd.DataFrame):
        s = ctx.model.series()
    return pd.DataFrame({"date": s["date"], "value": s["value"],
                         "invested": s["external_invested_cum"]})  # fmt: skip


def sheet_mf_codes(model: Any) -> frozenset[str]:
    """Every MF Code typed on the model's ledger rows. Never exported (L9): masked in every
    export like a folio (:func:`identifiers_for`), and in Home's issue messages as Home masks
    them."""
    tx = model.transactions
    if "code_raw" not in tx.columns:
        return frozenset()
    out = {str(v).strip() for v in tx["code_raw"]
           if v is not None and not (isinstance(v, float) and pd.isna(v))}  # fmt: skip
    return frozenset(v for v in out if v and v.lower() not in ("nan", "none"))


# ----------------------------------------------------------------------------- overview
def _overview(ctx: _Ctx) -> _Parts:
    out = _parts("Overview")
    t = totals(ctx)
    out.kpis = {"Invested": t["invested"], "Current value": t["value"], "Total gain": t["gain"],
                "Absolute return": t["abs_return"], "XIRR": t["xirr"],
                "TWR (annualised)": t["twr"]}  # fmt: skip
    out.notes.append("Invested counts purchases and switches in; total gain = value + withdrawn "
                     "− invested." + ("" if t["full"] else " TWR is shown for the whole "
                                      "portfolio only."))  # fmt: skip
    funds = funds_table(ctx.fview)
    out.tables["Funds"] = funds
    out.totals["Funds"] = {"Invested": "sum", "Value": "sum", "Gain": "sum",
                           "XIRR": ("analytics", t["xirr"])}  # fmt: skip
    area = portfolio_area(ctx)
    if len(area):
        out.tables["Value over time"] = pd.DataFrame({"Date": _dates(area["date"]),
                                                      "Value": _num(area["value"]).to_numpy(),
                                                      "Net invested": _num(area["invested"])
                                                      .to_numpy()})  # fmt: skip
        out.excel_only.add("Value over time")
    else:
        out.notes.append("Value over time is shown when no filter is set.")
    out.charts.append(ChartSpec("area", "Value and net invested over time",
                                C.invested_vs_value_area(area),
                                "Value over time" if len(area) else None))  # fmt: skip
    parts = waterfall_parts(ctx.fview)
    out.tables["Waterfall"] = pd.DataFrame(parts, columns=["Step", "Amount"])
    out.charts.append(ChartSpec("waterfall", "From money invested to value today",
                                C.waterfall(parts), "Waterfall"))  # fmt: skip
    tb = top_bottom_frame(ctx.fview, 5)
    out.tables["Top and bottom"] = pd.DataFrame({"Fund": tb["name"].to_numpy(),
                                                 "Gain": _num(tb["gain"]).to_numpy(),
                                                 "Group": tb["group"].to_numpy()})  # fmt: skip
    out.charts.append(ChartSpec("top_bottom", "Largest and smallest total gains",
                                C.top_bottom_bar(tb), "Top and bottom", native="barh", x="Fund",
                                y=("Gain",), sign_colours=True))  # fmt: skip
    return out


# ----------------------------------------------------------------------------- explorer
def explorer_table(ctx: _Ctx, sort: str = "Current value") -> pd.DataFrame:
    """The Explorer table with raw numbers (the app's columns minus the sparkline), sorted the
    same way, plus the public AMFI code (never the sheet's MF Code)."""
    col, asc = SORTS.get(sort, SORTS["Current value"])
    v = ctx.fview.copy()
    v["_k"] = pd.to_numeric(v[col], errors="coerce") if col != "display_name" else v[col]
    v = v.sort_values(["_k", "display_name"], ascending=[asc, True], na_position="last",
                      kind="stable")  # fmt: skip
    return pd.DataFrame({
        "Fund": v["display_name"].to_numpy(), "SEBI category": v["sebi_category"].to_numpy(),
        "AMC": v["amc"].to_numpy(), "Plan": v["plan"].to_numpy(),
        "Status": v["status"].to_numpy(), "Invested": _num(v["invested_gross"]).to_numpy(),
        "Value": _num(v["current_value"]).to_numpy(), "Gain": _num(v["total_gain"]).to_numpy(),
        "XIRR": _num(v["xirr"]).to_numpy(), "Volatility": _num(v["volatility"]).to_numpy(),
        "Flags": v["flag_codes"].to_numpy(),
        AMFI_CODE_COLUMN: [None if c is None or pd.isna(c) else str(c) for c in v["code"]],
    })  # fmt: skip


def bubble_frame(fview: pd.DataFrame) -> pd.DataFrame:
    return pd.DataFrame({"name": fview["display_name"], "xirr": fview["xirr"],
                         "volatility": fview["volatility"], "value": fview["current_value"],
                         "category": fview["sebi_category"]})  # fmt: skip


def _explorer(ctx: _Ctx) -> _Parts:
    sort = str(ctx.cfg.get("sort") or "Current value")
    out = _parts(f"Fund Explorer (sorted by {sort if sort in SORTS else 'Current value'})")
    t = totals(ctx)
    table = explorer_table(ctx, sort)
    out.kpis = {"Funds": len(table), "Invested": t["invested"], "Current value": t["value"],
                "Total gain": t["gain"], "XIRR": t["xirr"], "Flags": int((table["Flags"] != "")
                                                                         .sum())}  # fmt: skip
    out.tables["Funds"] = table
    out.totals["Funds"] = {"Invested": "sum", "Value": "sum", "Gain": "sum",
                           "XIRR": ("analytics", t["xirr"])}  # fmt: skip
    out.kinds["Flags"] = "text"
    out.kpi_kinds["Flags"] = "count"
    out.charts.append(ChartSpec("bubble", "XIRR against volatility (bubble size = value)",
                                C.xirr_vs_vol_bubble(bubble_frame(ctx.fview)), "Funds"))  # fmt: skip
    out.notes.append("Money in ₹, rates in % (XIRR annualised). The NAV sparkline column of the "
                     "app is not exported.")  # fmt: skip
    return out


# ----------------------------------------------------------------------------- fund detail
def fund_ledger(ctx: _Ctx, key: str) -> pd.DataFrame:
    """The fund's ledger (the app's columns): date, type, amount, NAV, units, running units,
    average cost NAV and value at the valuation NAV."""
    t = ctx.model.transactions
    t = t[(t["fund_key"] == key) & (t["type"] != "VALUATION")].copy()
    cols = ["date", "type", "amount", "nav", "units", "running_units", "avg_nav", "value_now"]
    if t.empty:
        return pd.DataFrame(columns=cols)
    t = t.sort_values(["date", "src_row"], kind="stable")
    ev = ctx.model.events_df
    ev = ev[ev["fund_key"] == key].sort_values("seq")
    t["units"] = pd.to_numeric(t["units"], errors="coerce")
    t["running_units"] = t["units"].fillna(0).cumsum().round(3)
    t["avg_nav"] = None
    if len(ev) == len(t):
        u = ev["units_after"].to_numpy(float)
        c = ev["cost_after"].to_numpy(float)
        t["avg_nav"] = [cc / uu if uu > 1e-9 else None for cc, uu in zip(c, u, strict=True)]
        t["running_units"] = ev["units_after"].to_numpy(float).round(3)
    nav_now = ctx.view.set_index("fund_key").at[key, "nav_as_on"]
    ok = nav_now is not None and not pd.isna(nav_now)
    t["value_now"] = [ru * float(nav_now) if ok else None for ru in t["running_units"]]
    return t[["date", "type", "amount", "nav_used", "units", "running_units", "avg_nav",
              "value_now"]].rename(columns={"nav_used": "nav"}).reset_index(drop=True)  # fmt: skip


def fund_lots(model: Any, key: str) -> pd.DataFrame:
    lots = model.lots_df
    lots = lots[lots["fund_key"] == key]
    cols = ["open_date", "units", "cost", "nav", "remaining_units", "remaining_cost", "source"]
    return lots[cols].sort_values("open_date", kind="stable").reset_index(drop=True)


def fund_series(model: Any, key: str) -> pd.DataFrame:
    try:
        s = model.series(key)
    except Exception:  # noqa: BLE001 - a fund valued from the sheet has no series
        return pd.DataFrame(columns=["date", "value", "invested"])
    return pd.DataFrame({"date": s["date"], "value": s["value"],
                         "invested": s["net_invested_cum"]})  # fmt: skip


def fund_nav(model: Any, key: str) -> pd.DataFrame:
    h = model.histories.get(key)
    if h is None or len(h) == 0:
        return pd.DataFrame(columns=["date", "nav"])
    return h[["date", "nav"]].copy()


def fund_trades(model: Any, key: str) -> pd.DataFrame:
    t = model.transactions
    t = t[(t["fund_key"] == key) & t["type"].isin(["BUY", "SWITCH_IN", "REDEEM", "SWITCH_OUT"])]
    t = t[t["date"].notna()]
    return pd.DataFrame({"date": t["date"], "nav": t["nav_used"], "amount": t["amount"],
                         "side": t["type"].map(lambda x: "buy" if x in ("BUY", "SWITCH_IN")
                                               else "sell")})  # fmt: skip


def _bench_series(ctx: _Ctx, key: str) -> pd.DataFrame:
    """The fund's flows replayed into its index proxy: ``cfg["bench_series"]`` (the app's cached
    series) or, given a cache connection in ``cfg["db"]``, L5's ``fund_vs_benchmark``."""
    empty = pd.DataFrame(columns=["date", "value"])
    s = ctx.cfg.get("bench_series")
    if isinstance(s, pd.DataFrame) and ctx.cfg.get("fund_key") == key:  # the app's series is
        return s[["date", "value"]].copy() if len(s) else empty  # for the fund it selected
    conn = ctx.cfg.get("db")
    if conn is None:
        return empty
    from analytics.benchmark import BenchContext, benchmark_codes, fund_vs_benchmark
    from analytics.common import NavSource

    try:
        res = fund_vs_benchmark(ctx.model, key, BenchContext(NavSource(conn, offline=True),
                                                             benchmark_codes(conn)))  # fmt: skip
        bs = res.get("bench_series")
        return bs[["date", "value"]].copy() if isinstance(bs, pd.DataFrame) and len(bs) else empty
    except Exception as exc:  # noqa: BLE001 - "No data" for this chart
        _log.info("no benchmark series for one fund (%s)", type(exc).__name__)  # no values
        return empty


def exit_load_status(ctx: _Ctx, key: str, current_value: Any) -> dict[str, Any]:
    df = ctx.result.exit_load_df
    df = df[df["fund_key"] == key]
    if df.empty:
        return {"rate": 0.0, "load_value": 0.0, "free_date": None, "lots_under_load": 0}
    under = df[pd.to_numeric(df["rate"], errors="coerce").fillna(0) > 0]
    value = float(pd.to_numeric(df["load_value"], errors="coerce").fillna(0).sum())
    hv = current_value or 0.0
    frees = [d for d in under["free_date"] if d is not None and not pd.isna(d)]
    return {"rate": value / float(hv) if hv else 0.0, "load_value": value,
            "free_date": max(frees) if frees else None,
            "lots_under_load": len(under)}  # fmt: skip


def _fund_detail(ctx: _Ctx) -> _Parts:
    keys = list(ctx.fview.sort_values("display_name", kind="stable")["fund_key"])
    if not keys:
        out = _parts("Fund Detail")
        out.notes.append(NO_MATCH_NOTE)
        return out
    want = ctx.cfg.get("fund_key")
    key = want if want in keys else keys[0]
    h = ctx.view.set_index("fund_key").loc[key].to_dict()
    name = ctx.name(key)
    out = _parts(f"Fund Detail: {name}")
    out.kpis = {"Invested": h.get("invested_gross"), "Current value": h.get("current_value"),
                "Total gain": h.get("total_gain"), "Units held": h.get("units_held"),
                "XIRR": h.get("xirr"), "CAGR (single purchase)": h.get("cagr_lumpsum"),
                "Absolute return": h.get("abs_return"),
                "Holding period (days)": h.get("holding_days"),
                "Volatility": h.get("volatility"), "Max drawdown": h.get("max_drawdown"),
                "Sharpe": h.get("sharpe"), "Beta": h.get("beta")}  # fmt: skip
    flag = h.get("xirr_flag")
    xnote = ("XIRR is annualised over less than a year of holding; short periods swing widely."
             if flag == "annualised_short" else
             (f"XIRR note: {flag}." if flag not in (None, "ok") and not pd.isna(flag) else ""))  # fmt: skip
    code = h.get("code")
    info = [("Fund", name), ("SEBI category", h.get("sebi_category")),
            ("Type", h.get("user_category")), ("AMC", h.get("amc")), ("Plan", h.get("plan")),
            ("Account", h.get("account")), ("Status", h.get("status")),
            ("Folio", mask_folio(h.get("folio"))),
            (AMFI_CODE_COLUMN, None if code is None or pd.isna(code) else str(code)),
            ("Exit-load rule on the sheet", h.get("exit_load_text")),
            ("XIRR note", xnote or None)]  # fmt: skip
    out.tables["Fund"] = pd.DataFrame(
        [(k, "" if v is None or (not isinstance(v, str) and pd.isna(v)) else str(v))
         for k, v in info], columns=["Field", "Detail"])  # fmt: skip
    ledger = fund_ledger(ctx, key)
    out.tables["Ledger"] = pd.DataFrame({
        "Date": _dates(ledger["date"]), "Type": ledger["type"].to_numpy(),
        "Amount": _num(ledger["amount"]).to_numpy(), "NAV": _num(ledger["nav"]).to_numpy(),
        "Units": _num(ledger["units"]).to_numpy(),
        "Units after": _num(ledger["running_units"]).to_numpy(),
        "Average cost NAV": _num(ledger["avg_nav"]).to_numpy(),
        "Value at today's NAV": _num(ledger["value_now"]).to_numpy(),
    })  # fmt: skip
    out.totals["Ledger"] = {"Amount": "sum"}
    out.notes.append("Amounts: negative = money invested, positive = money received. Units are "
                     "derived from the amount and the NAV used (stamp duty from July 2020).")  # fmt: skip
    lots = fund_lots(ctx.model, key)
    out.tables["Lots"] = pd.DataFrame({
        "Opened": _dates(lots["open_date"]), "Units bought": _num(lots["units"]).to_numpy(),
        "Cost": _num(lots["cost"]).to_numpy(), "NAV": _num(lots["nav"]).to_numpy(),
        "Units left": _num(lots["remaining_units"]).to_numpy(),
        "Cost left": _num(lots["remaining_cost"]).to_numpy(), "From": lots["source"].to_numpy(),
    })  # fmt: skip
    out.totals["Lots"] = {"Units bought": "sum", "Cost": "sum", "Units left": "sum",
                          "Cost left": "sum"}  # fmt: skip
    for c in ("Amount", "Cost", "Cost left", "Value at today's NAV"):
        out.kinds[c] = "money2"
    sip = ctx.result.sip_report
    sip = sip[sip["fund_key"] == key]
    if len(sip):
        r = sip.iloc[0].to_dict()
        out.tables["SIP health"] = pd.DataFrame([
            ("SIP amount", r.get("sip_amount")), ("Expected instalments", r.get("n_expected")),
            ("Missed", r.get("missed")), ("Extra", r.get("extra")),
            ("Amount changed", r.get("amount_changed"))], columns=["Measure", "Value"])  # fmt: skip
    else:
        out.notes.append("Not a SIP holding.")
    el = exit_load_status(ctx, key, h.get("current_value"))
    out.tables["Exit load"] = pd.DataFrame([
        ("Load if sold today", format_value(el["rate"], "rate")),
        ("Exit load in ₹ if sold today", money_text(el["load_value"])),
        ("Free of load from", day_text(el["free_date"]) if el["free_date"] else "—"),
        ("Lots under load", str(el["lots_under_load"]))], columns=["Measure", "Value"])  # fmt: skip
    e = ctx.result.elss
    e = e[e["fund_key"] == key]
    if len(e):
        out.tables["ELSS lock-in"] = pd.DataFrame({
            "Bought": _dates(e["open_date"]), "Unlocks": _dates(e["unlock_date"]),
            "Locked units": _num(e["locked_units"]).to_numpy(),
            "Locked value": _num(e["locked_value"]).to_numpy()})  # fmt: skip
        out.totals["ELSS lock-in"] = {"Locked units": "sum", "Locked value": "sum"}
    f = ctx.result.flags
    f = f[f["fund_key"] == key]
    out.tables["Flags"] = pd.DataFrame({"Code": f["code"].to_numpy(),
                                        "Severity": f["severity"].astype(str).to_numpy(),
                                        "Title": f["title"].to_numpy(),
                                        "Detail": f["detail"].to_numpy()})  # fmt: skip
    nav, trades = fund_nav(ctx.model, key), fund_trades(ctx.model, key)
    out.charts.append(ChartSpec("nav", "NAV with your purchases and redemptions",
                                C.nav_with_markers(nav, trades), "Ledger"))  # fmt: skip
    series = fund_series(ctx.model, key)
    if len(series):
        out.tables["Value over time"] = pd.DataFrame({
            "Date": _dates(series["date"]), "Value": _num(series["value"]).to_numpy(),
            "Net invested": _num(series["invested"]).to_numpy()})  # fmt: skip
        out.excel_only.add("Value over time")
    out.charts.append(ChartSpec("fund_area", "This fund: value and net invested",
                                C.invested_vs_value_area(series, "This fund: value and net "
                                                         "invested")))  # fmt: skip
    bench = _bench_series(ctx, key)
    out.charts.append(ChartSpec("fund_bench", "This fund against its index replay",
                                C.portfolio_vs_index_line(series, bench, "This fund against its "
                                                          "index replay")))  # fmt: skip
    if len(nav):
        out.tables["NAV history"] = pd.DataFrame({"Date": _dates(nav["date"]),
                                                  "NAV": _num(nav["nav"]).to_numpy()})  # fmt: skip
        out.excel_only.add("NAV history")
    return out


# ----------------------------------------------------------------------------- allocation
def dims_available(fview: pd.DataFrame) -> list[str]:
    return [d for d in SPLIT_DIMS if d == "fund" or DIMENSIONS[d] in fview]


def split_frame(ctx: _Ctx, by: str) -> pd.DataFrame:
    out = split(ctx.fview, by, model=ctx.model)
    if by == "fund" and len(out):
        out["fund"] = out["fund"].map(ctx.names).fillna("Fund")
    return out.rename(columns={by: "group"})


def split_table(split_df: pd.DataFrame) -> pd.DataFrame:
    return pd.DataFrame({
        "Group": split_df["group"].astype(str).to_numpy(),
        "Funds": _num(split_df["n_funds"]).to_numpy(),
        "Invested": _num(split_df["invested"]).to_numpy(),
        "Value": _num(split_df["current_value"]).to_numpy(),
        "Gain": _num(split_df["gain"]).to_numpy(), "Gain %": _num(split_df["gain_pct"]).to_numpy(),
        "Weight": _num(split_df["weight"]).to_numpy(), "XIRR": _num(split_df["xirr"]).to_numpy(),
    })  # fmt: skip


def hierarchy_frame(ctx: _Ctx, path: list[str]) -> pd.DataFrame:
    h = hierarchy(ctx.fview, path)
    if "fund" not in path or h.empty:
        return h
    names = ctx.names

    def swap(text: str) -> str:
        return "/".join(names.get(part, part) for part in str(text).split("/")) if text else text

    for c in ("ids", "labels", "parents"):
        h[c] = h[c].map(swap)
    return h


def _split_totals(xirr: Any) -> dict[str, Any]:
    """Split-table totals: live sums, and the XIRR of all the filtered funds from L5."""
    return {"Funds": "sum", "Invested": "sum", "Value": "sum", "Gain": "sum", "Weight": "sum",
            "XIRR": ("analytics", xirr)}  # fmt: skip


def _allocation(ctx: _Ctx) -> _Parts:
    dims = dims_available(ctx.fview) if len(ctx.fview) else SPLIT_DIMS
    by = ctx.cfg.get("group_by")
    by = by if by in dims else dims[0]
    label = DIM_LABELS.get(by, by)
    out = _parts(f"Allocation by {label.lower()}")
    t = totals(ctx)
    sp = split_frame(ctx, by)
    table = split_table(sp)
    name = f"Split by {label.lower()}"[:31]
    out.tables[name] = table
    out.totals[name] = _split_totals(t["xirr"])
    out.kpis = {"Funds": t["n"], "Groups": len(table), "Invested": t["invested"],
                "Current value": t["value"], "Total gain": t["gain"], "XIRR": t["xirr"]}  # fmt: skip
    out.notes.append("Weights are shares of current value and add up to 100%. XIRR is each "
                     "group's combined cash-flow return.")  # fmt: skip
    out.charts.append(ChartSpec("donut", f"Share of current value by {label.lower()}",
                                C.donut(sp, f"Share of current value by {label.lower()}"), name))  # fmt: skip
    out.charts.append(ChartSpec("grouped", f"Invested and current value by {label.lower()}",
                                C.grouped_invested_vs_current(sp, f"Invested and current value "
                                                              f"by {label.lower()}"), name,
                                native="bar", x="Group", y=("Invested", "Value")))  # fmt: skip
    for dim, chart, title in (("sebi_category", C.sunburst, "Value by category and fund"),
                              ("amc", C.treemap, "Value by AMC and fund (colour = gain %)")):  # fmt: skip
        tname = f"Split by {DIM_LABELS[dim].lower()}"[:31]
        if tname not in out.tables:
            out.tables[tname] = split_table(split_frame(ctx, dim))
            out.totals[tname] = _split_totals(t["xirr"])
        out.charts.append(ChartSpec(dim, title, chart(hierarchy_frame(ctx, [dim, "fund"])),
                                    tname))  # fmt: skip
    links = flow_links(ctx.fview)
    out.tables["Flows"] = pd.DataFrame({"From": links["source"].to_numpy(),
                                        "To": links["target"].to_numpy(),
                                        "Value": _num(links["value"]).to_numpy()})  # fmt: skip
    out.charts.append(ChartSpec("sankey", "Where the money sits: account → plan → asset class "
                                "→ AMC", C.sankey(links), "Flows"))  # fmt: skip
    return out


# ----------------------------------------------------------------------------- benchmark
def bench_frame(ctx: _Ctx) -> pd.DataFrame:
    b = ctx.result.benchmark_df
    b = b[b["fund_key"].isin(_keys(ctx.fview))]
    return pd.DataFrame({"name": b["fund_key"].map(ctx.names), "fund_xirr": b["fund_xirr"],
                         "bench_xirr": b["bench_xirr"], "alpha_pp": b["alpha_pp"],
                         "proxy": b["proxy_key"]}).reset_index(drop=True)  # fmt: skip


def cost_frame(ctx: _Ctx) -> pd.DataFrame:
    c = ctx.result.cost_df
    c = c[c["fund_key"].isin(_keys(ctx.fview))]
    return pd.DataFrame({"name": c["fund_key"].map(ctx.names), "account": c["account"],
                         "leak_so_far": c["leak_so_far"], "annual_gap": c["annual_gap"],
                         "leak_10y": c["leak_10y"]}).reset_index(drop=True)  # fmt: skip


def leak_path(ctx: _Ctx) -> pd.DataFrame:
    """Year-by-year cumulative leak of the filtered Regular funds (the app's L5 formula; a blank
    SIP amount counts as no SIP, as in L5, so year N equals the sum of L5's ``leak_10y``)."""
    from analytics.common import rate

    a = load_config("settings")["analytics"]
    r, years = float(a["cost_leak_assumed_return"]), int(a["cost_leak_years"])
    c = ctx.result.cost_df
    c = c[c["fund_key"].isin(_keys(ctx.fview)) & c["annual_gap"].notna()]
    if c.empty:
        return pd.DataFrame(columns=["year", "leak"])
    h = ctx.model.holdings.set_index("fund_key")
    rows = []
    for y in range(years + 1):
        total = 0.0
        for k, gap in zip(c["fund_key"], c["annual_gap"], strict=True):
            row = h.loc[k]
            value = float(row["current_value"] or 0.0)
            sip = float(row["sip_amount"]) if row["sip_active"] and rate(row["sip_amount"]) else 0.0
            direct = lumpsum_fv(value, r, y) + sip_fv(sip, r, y)
            regular = lumpsum_fv(value, r - float(gap), y) + sip_fv(sip, r - float(gap), y)
            total += float(direct - regular)
        rows.append({"year": y, "leak": total})
    return pd.DataFrame(rows)


def agent_crosstab(ctx: _Ctx) -> pd.DataFrame:
    if ctx.full:
        ct = ctx.result.cost_summary.get("agent_vs_plan")
        if isinstance(ct, pd.DataFrame):
            return ct
    fv = ctx.fview
    return pd.crosstab(fv["account"].fillna("Unknown"), fv["plan"].fillna("Unknown"))


def _portfolio_bench(ctx: _Ctx) -> pd.DataFrame:
    empty = pd.DataFrame(columns=["date", "value"])
    s = ctx.cfg.get("portfolio_bench")
    if isinstance(s, pd.DataFrame):
        return s[["date", "value"]].copy() if len(s) else empty
    conn = ctx.cfg.get("db")
    if conn is None:
        return empty
    from analytics.benchmark import _portfolio_flows, benchmark_codes, replay
    from analytics.common import NavSource

    try:
        code = benchmark_codes(conn).get("large_cap")
        nav = NavSource(conn, offline=True).series(code) if code else None
        if nav is None:
            return empty
        return replay(_portfolio_flows(ctx.model), nav, ctx.model.as_on).bench_series[
            ["date", "value"]].copy()  # fmt: skip
    except Exception as exc:  # noqa: BLE001 - "No data" for this chart
        _log.info("no portfolio benchmark series (%s)", type(exc).__name__)  # no values
        return empty


def _benchmark(ctx: _Ctx) -> _Parts:
    out = _parts("Benchmark & Costs")
    vs = ctx.result.portfolio.get("vs_nifty50") or {}
    cost = cost_frame(ctx)
    out.kpis = {"Portfolio XIRR": vs.get("portfolio_xirr"),
                "Same flows in Nifty 50": vs.get("bench_xirr"), "Difference": vs.get("alpha_pp"),
                "Regular plans": len(cost),
                "Estimated leak so far": float(_num(cost["leak_so_far"]).fillna(0).sum()),
                "Estimated leak, next 10 years": float(_num(cost["leak_10y"]).fillna(0).sum())}  # fmt: skip
    out.notes.append(BENCH_CAPTION)
    bench = bench_frame(ctx)
    out.tables["Fund vs index"] = pd.DataFrame({
        "Fund": bench["name"].to_numpy(), "Your XIRR": _num(bench["fund_xirr"]).to_numpy(),
        "Index replay XIRR": _num(bench["bench_xirr"]).to_numpy(),
        "Difference": _num(bench["alpha_pp"]).to_numpy(), "Index": bench["proxy"].to_numpy()})  # fmt: skip
    out.charts.append(ChartSpec("dumbbell", "Your XIRR against the index replay of the same "
                                "cash flows", C.dumbbell_xirr(bench), "Fund vs index"))  # fmt: skip
    if ctx.full:
        mine = portfolio_area(ctx)[["date", "value"]]
        pb = _portfolio_bench(ctx)
        out.charts.append(ChartSpec("pf_bench", "Portfolio value against the Nifty 50 replay",
                                    C.portfolio_vs_index_line(mine, pb), None))  # fmt: skip
        if len(mine) and len(pb):
            m = pd.DataFrame({"date": _dates(mine["date"]), "mine": _num(mine["value"])
                              .to_numpy()})  # fmt: skip
            b = pd.DataFrame({"date": _dates(pb["date"]), "bench": _num(pb["value"]).to_numpy()})
            j = m.merge(b, on="date", how="outer").sort_values("date", kind="stable")
            out.tables["Portfolio vs Nifty 50"] = pd.DataFrame({
                "Date": j["date"].to_numpy(), "Your portfolio": j["mine"].to_numpy(),
                "Index replay": j["bench"].to_numpy()})  # fmt: skip
            out.excel_only.add("Portfolio vs Nifty 50")
    else:
        out.notes.append("The portfolio-against-index line is shown when no filter is set.")
    out.tables["Cost of Regular plans"] = pd.DataFrame({
        "Fund": cost["name"].to_numpy(), "Account": cost["account"].to_numpy(),
        "Leak so far": _num(cost["leak_so_far"]).to_numpy(),
        "Annual gap": _num(cost["annual_gap"]).to_numpy(),
        "Leak, next 10 years": _num(cost["leak_10y"]).to_numpy()})  # fmt: skip
    out.totals["Cost of Regular plans"] = {"Leak so far": "sum", "Leak, next 10 years": "sum"}
    out.charts.append(ChartSpec("leak_bar", "Estimated cost of Regular plans so far",
                                C.leak_bar(cost), "Cost of Regular plans"))  # fmt: skip
    path = leak_path(ctx)
    out.tables["Leak path"] = pd.DataFrame({"Year": _num(path["year"]).to_numpy(),
                                            "Leak": _num(path["leak"]).to_numpy()})  # fmt: skip
    out.charts.append(ChartSpec("leak_line", "Estimated cumulative cost of Regular plans, next "
                                "10 years", C.leak_projection_line(path), "Leak path"))  # fmt: skip
    ct = agent_crosstab(ctx).reset_index()
    ct = ct.rename(columns={ct.columns[0]: "Account"})
    ct.columns = [str(c) for c in ct.columns]
    out.tables["Account and plan"] = ct
    out.totals["Account and plan"] = {c: "sum" for c in ct.columns[1:]}
    for c in ct.columns[1:]:
        out.kinds[c] = "count"
    return out


# ----------------------------------------------------------------------------- tax
def tax_years(result: Any) -> list[str]:
    return sorted(result.tax_realised, reverse=True)


def realised_by_fund(ctx: _Ctx, fy: str) -> pd.DataFrame:
    rows = ctx.result.tax_realised[fy]["rows"]
    rows = rows[rows["fund_key"].isin(_keys(ctx.fview))]
    if rows.empty:
        return pd.DataFrame(columns=["name", "stcg", "ltcg"])
    g = rows.assign(st=rows["gain"].where(rows["term"] == "ST", 0.0),
                    lt=rows["gain"].where(rows["term"] == "LT", 0.0))  # fmt: skip
    out = g.groupby("fund_key", as_index=False)[["st", "lt"]].sum()
    return pd.DataFrame({"name": out["fund_key"].map(ctx.names), "stcg": out["st"],
                         "ltcg": out["lt"]})  # fmt: skip


def gantt_frame(ctx: _Ctx) -> pd.DataFrame:
    t = ctx.result.exit_timeline
    t = t[t["fund_key"].isin(_keys(ctx.fview)) & (pd.to_numeric(t["rate"], errors="coerce") > 0)]
    return pd.DataFrame({"name": t["fund_key"].map(ctx.names), "start": t["start"],
                         "end": t["end"], "rate": t["rate"]}).reset_index(drop=True)  # fmt: skip


def _tax(ctx: _Ctx) -> _Parts:
    res = ctx.result
    years = tax_years(res)
    fy = ctx.cfg.get("fy")
    fy = fy if fy in years else (years[0] if years else None)
    out = _parts(f"Tax & Exit Load: FY {fy}" if fy else "Tax & Exit Load")
    banner = TAX_BANNER.format(version=res.rules_version)
    out.notes.append(banner)
    u, hv = res.tax_unrealised, res.harvest or {}
    if fy:
        t = res.tax_realised[fy]
        out.kpis = {f"Short-term gain (FY {fy})": t["stcg"], f"Long-term gain (FY {fy})": t["ltcg"],
                    "Exemption used": t["exemption_used"], "Estimated tax": t["est_tax"]}  # fmt: skip
        out.kinds[f"Short-term gain (FY {fy})"] = out.kinds[f"Long-term gain (FY {fy})"] = "money"
    out.kpis.update({"Unrealised short-term gain": u.get("st_gain"),
                     "Unrealised long-term gain": u.get("lt_gain"),
                     "Unrealised estimated tax": u.get("est_tax")})  # fmt: skip
    if fy:
        rows = realised_by_fund(ctx, fy)
        tname = f"Realised FY {fy}"[:31]
        out.tables[tname] = pd.DataFrame({"Fund": rows["name"].to_numpy(),
                                          "Short-term gain": _num(rows["stcg"]).to_numpy(),
                                          "Long-term gain": _num(rows["ltcg"]).to_numpy()})  # fmt: skip
        out.totals[tname] = {"Short-term gain": "sum", "Long-term gain": "sum"}
        out.charts.append(ChartSpec("stacked", f"Realised gains in FY {fy}, by fund",
                                    C.stacked_stcg_ltcg(rows, f"Realised gains in FY {fy}, by "
                                                        "fund"), tname))  # fmt: skip
    else:
        out.notes.append("No realised gains in any financial year.")
    out.tables["LTCG exemption"] = pd.DataFrame([
        ("Financial year", str(hv.get("fy") or "—")), ("Exemption", money_text(hv.get("exemption"))),
        ("Used", money_text(hv.get("realised_equity_ltcg"))),
        ("Headroom", money_text(hv.get("headroom"))), ("Note", str(hv.get("label") or ""))],
        columns=["Measure", "Value"])  # fmt: skip
    out.charts.append(ChartSpec("gauge", "Long-term gain exemption used this financial year",
                                C.headroom_gauge(hv), "LTCG exemption"))  # fmt: skip
    g = gantt_frame(ctx)
    out.tables["Exit-load windows"] = pd.DataFrame({"Fund": g["name"].to_numpy(),
                                                    "Start": _dates(g["start"]),
                                                    "End": _dates(g["end"]),
                                                    "Rate": _num(g["rate"]).to_numpy()})  # fmt: skip
    out.charts.append(ChartSpec("gantt", "Exit-load windows of open lots (bar ends on the free "
                                "date)", C.exit_load_gantt(g), "Exit-load windows"))  # fmt: skip
    e = res.elss
    e = e[e["fund_key"].isin(_keys(ctx.fview))]
    out.tables["ELSS lock-in"] = pd.DataFrame({
        "Fund": e["fund_key"].map(ctx.names).to_numpy(), "Bought": _dates(e["open_date"]),
        "Unlocks": _dates(e["unlock_date"]), "Locked units": _num(e["locked_units"]).to_numpy(),
        "Locked value": _num(e["locked_value"]).to_numpy()})  # fmt: skip
    out.totals["ELSS lock-in"] = {"Locked units": "sum", "Locked value": "sum"}
    return out


# ----------------------------------------------------------------------------- projections
def projection_inputs(cfg: Mapping[str, Any]) -> dict[str, Any]:
    p = {**PROJECTION_DEFAULTS, **(cfg.get("projection") or {})}
    return {"sip": float(p["sip"]), "years": int(p["years"]), "rate": float(p["rate"]),
            "step_up": float(p["step_up"]), "goal": float(p["goal"])}  # fmt: skip


def scenario_paths(ctx: _Ctx, sip: float, years: int, step_up: float
                   ) -> tuple[pd.DataFrame, dict[str, Any]]:  # fmt: skip
    """L5 scenario fan for the filtered value (fixed 8 / 12 / 15% and past p10 / p50 / p90)."""
    value = _sum(ctx.fview, "current_value")
    rates: list[tuple[str, float]] = [("8% a year", 0.08), ("12% a year", 0.12),
                                      ("15% a year", 0.15)]  # fmt: skip
    twr = ctx.result.portfolio.get("twr_series")
    hist: dict[str, Any] = {}
    if isinstance(twr, pd.DataFrame) and len(twr):
        hist = historical_scenarios(pd.DataFrame({"date": twr["date"], "nav": twr["index"]}), 3)
        for p in ("p10", "p50", "p90"):
            if hist.get(p) is not None:
                rates.append((f"Past {p} ({hist[p] * 100:.1f}%, {hist['label']})", hist[p]))
    frames = [scenario_fan(value, sip, years, [r], step_up).assign(label=label)
              for label, r in rates]  # fmt: skip
    return pd.concat(frames, ignore_index=True), {**hist, "value": value}


def _projections(ctx: _Ctx) -> _Parts:
    out = _parts("Projections")
    out.notes.append(PROJECTION_BANNER)
    p = projection_inputs(ctx.cfg)
    if p["sip"] <= 0 or not 1 <= p["years"] <= 40:
        out.notes.append("Enter a monthly SIP above ₹0 and between 1 and 40 years.")
        return out
    fv = float(sip_fv(p["sip"], p["rate"] / 100, p["years"], p["step_up"] / 100))
    need = (float(required_sip(p["goal"], p["rate"] / 100, p["years"], p["step_up"] / 100))
            if p["goal"] > 0 else None)  # fmt: skip
    paths, hist = scenario_paths(ctx, p["sip"], p["years"], p["step_up"] / 100)
    out.kpis = {"Monthly SIP": p["sip"], "Years": p["years"], "Return a year": p["rate"] / 100,
                "Future value of the SIP": fv, "Monthly SIP needed for the goal": need,
                "Today's value": hist["value"]}  # fmt: skip
    out.tables["Inputs"] = pd.DataFrame([
        ("Monthly SIP", money_text(p["sip"])), ("Years", str(p["years"])),
        ("Return a year", f"{p['rate']:.2f}%"), ("Yearly step-up", f"{p['step_up']:.2f}%"),
        ("Goal", money_text(p["goal"])), ("Instalments", "at the start of each month")],
        columns=["Input", "Value"])  # fmt: skip
    wide = paths.pivot_table(index="year", columns="label", values="value", sort=False)
    labels = list(dict.fromkeys(paths["label"]))
    wide = wide.reindex(columns=labels).reset_index().rename(columns={"year": "Year"})
    wide.columns = [str(c) for c in wide.columns]
    out.tables["Scenarios"] = wide
    for lab in labels:
        out.kinds[lab] = "money"
    out.notes.append(f"Monthly SIP of {money_text(p['sip'])} for {p['years']} years at "
                     f"{p['rate']:.2f}% a year (instalments at the start of each month). "
                     "Estimates only.")  # fmt: skip
    out.charts.append(ChartSpec("fan", "Projected value under fixed return rates (estimates, "
                                "not predictions)", C.scenario_fan(paths), "Scenarios"))  # fmt: skip
    return out


# ----------------------------------------------------------------------------- SIP calendar
def sip_calendar(ctx: _Ctx) -> pd.DataFrame:
    if ctx.full:
        return ctx.result.sip_calendar
    tx = ctx.model.transactions
    return calendar_heatmap(SimpleNamespace(transactions=tx[tx["fund_key"].isin(_keys(ctx.fview))]))


def _duplicate_txns(ctx: _Ctx) -> list[tuple[str, Any]]:
    """(fund_key, date) of L2 duplicate purchase rows still in the ledger: from the app
    (``cfg["duplicate_txns"]``, the same rule as its calendar) or the ``quality_flags`` column."""
    given = ctx.cfg.get("duplicate_txns")
    if given is not None:
        return [(k, to_date(d)) for k, d in given]
    tx = ctx.model.transactions
    if "quality_flags" not in tx.columns:
        return []
    hit = tx["quality_flags"].fillna("").str.split(",").map(lambda c: "DUPLICATE_TXN" in c)
    rows = tx[hit & tx["date"].notna()]
    return [(k, to_date(d)) for k, d in zip(rows["fund_key"], rows["date"], strict=True)]


def sip_markers(ctx: _Ctx) -> pd.DataFrame:
    """Missed (expected date) and duplicate (actual date) instalments, one per fund and date."""
    keys = _keys(ctx.fview)
    rows: list[dict[str, Any]] = []
    seen: set[tuple[str, Any]] = set()
    for k, d in _duplicate_txns(ctx):
        if k not in keys or d is None or (k, d) in seen:
            continue
        seen.add((k, d))
        rows.append({"month": f"{d:%Y-%m}", "day": d.day, "kind": "duplicate", "date": d,
                     "name": ctx.name(k)})  # fmt: skip
    r = ctx.result.sip_recon
    for x in r[r["fund_key"].isin(keys)].to_dict("records"):
        if x["status"] == "missed" and x.get("expected_date") is not None:
            d, kind = x["expected_date"], "missed"
        elif bool(x.get("duplicate")) and x.get("actual_date") is not None:
            d, kind = x["actual_date"], "duplicate"
        else:
            continue
        d = to_date(d)
        if kind == "duplicate":
            if (x["fund_key"], d) in seen:
                continue
            seen.add((x["fund_key"], d))
        rows.append({"month": f"{d:%Y-%m}", "day": d.day, "kind": kind, "date": d,
                     "name": ctx.name(x["fund_key"])})  # fmt: skip
    return pd.DataFrame(rows, columns=["month", "day", "kind", "date", "name"])


def monthly_outflow(cal: pd.DataFrame) -> pd.DataFrame:
    if cal.empty:
        return pd.DataFrame(columns=["month", "amount"])
    return cal.groupby("month", as_index=False)["amount"].sum()


def _sip_calendar(ctx: _Ctx) -> _Parts:
    out = _parts("SIP Calendar")
    cal = sip_calendar(ctx)
    markers = sip_markers(ctx)
    u = ctx.result.upcoming
    u = u[u["fund_key"].isin(_keys(ctx.fview))]
    out.kpis = {"Monthly SIP outflow": ctx.result.portfolio.get("monthly_sip_outflow"),
                "Missed instalments": int((markers["kind"] == "missed").sum()),
                "Duplicate instalments": int((markers["kind"] == "duplicate").sum()),
                "Upcoming debits": len(u), "Upcoming amount": _sum(u, "amount")}  # fmt: skip
    out.tables["Debits by day"] = pd.DataFrame({"Month": cal["month"].astype(str).to_numpy(),
                                                "Day": _num(cal["day"]).to_numpy(),
                                                "Amount": _num(cal["amount"]).to_numpy()})  # fmt: skip
    out.totals["Debits by day"] = {"Amount": "sum"}
    out.tables["Missed and duplicate"] = pd.DataFrame({
        "Kind": markers["kind"].str.capitalize().to_numpy(), "Date": _dates(markers["date"]),
        "Fund": markers["name"].to_numpy()})  # fmt: skip
    out.charts.append(ChartSpec("calendar", "SIP debits by day of month",
                                C.calendar_heatmap(cal, markers), "Missed and duplicate"))  # fmt: skip
    mo = monthly_outflow(cal)
    out.tables["Monthly outflow"] = pd.DataFrame({"Month": mo["month"].astype(str).to_numpy(),
                                                  "Amount": _num(mo["amount"]).to_numpy()})  # fmt: skip
    out.totals["Monthly outflow"] = {"Amount": "sum"}
    out.charts.append(ChartSpec("outflow", "Money invested per month",
                                C.monthly_outflow_bar(mo), "Monthly outflow", native="bar",
                                x="Month", y=("Amount",)))  # fmt: skip
    out.tables["Upcoming debits"] = pd.DataFrame({
        "Date": _dates(u["date"]), "Fund": u["fund_key"].map(ctx.names).to_numpy(),
        "Amount": _num(u["amount"]).to_numpy(), "Note": u["label"].to_numpy()})  # fmt: skip
    out.totals["Upcoming debits"] = {"Amount": "sum"}
    out.notes.append(f"Upcoming debits (projected, sheet data ends {day_text(ctx.result.as_on)}).")
    out.notes.append("Crosses mark missed SIP instalments, diamonds mark duplicates.")
    return out


# ----------------------------------------------------------------------------- AI insights
def _ai_insights(ctx: _Ctx) -> _Parts:
    out = _parts("AI Insights")
    cr = ctx.cfg.get("clusters")
    keys = _keys(ctx.fview)
    cards = ctx.result.flags
    cards = cards[cards["code"].isin(AI_FLAG_CODES) & (cards["fund_key"].isin(keys)
                                                       | cards["fund_key"].isna())]  # fmt: skip
    out.kpis = {"Funds": len(ctx.fview), "Flags": len(cards)}
    if ctx.fview.empty:  # the page shows "No data" for the groups; flags stay (portfolio ones)
        out.tables["Fund groups"] = pd.DataFrame(columns=["Fund", "Group"])
        out.notes.append(NO_MATCH_NOTE)
    elif cr is not None and getattr(cr, "labels", None):
        rows = [{"Fund": ctx.name(k), "Group": lab} for k, lab in cr.labels.items() if k in keys]
        table = pd.DataFrame(rows, columns=["Fund", "Group"]).sort_values(["Group", "Fund"])
        out.kpis = {"Groups": cr.n_clusters, "Funds clustered": len(cr.labels),
                    "Silhouette": cr.silhouette, **out.kpis}  # fmt: skip
        out.tables["Fund groups"] = table.reset_index(drop=True)
        out.notes.append(f"{cr.n_clusters} groups over {len(cr.labels)} funds; features: "
                         f"{', '.join(cr.features_used)}.")  # fmt: skip
        out.notes.extend(f"Note: {n}" for n in cr.notes)
        pts = cr.pca_2d
        pts = pts[pts["fund_key"].isin(keys)].reset_index(drop=True) if pts is not None and len(
            pts) else pd.DataFrame()  # fmt: skip
        out.charts.append(ChartSpec("cluster_scatter", "Funds by risk and return profile (2-D "
                                    "projection)", C.cluster_scatter(pts, cr.labels, ctx.names),
                                    "Fund groups"))  # fmt: skip
        corr = cr.correlation_matrix
        if corr is not None and not corr.empty:
            keep = [k for k in corr.columns if k in keys]
            named = corr.loc[keep, keep].rename(index=ctx.names, columns=ctx.names)
            out.charts.append(ChartSpec("corr", "Correlation of daily NAV returns",
                                        C.corr_heatmap(named), None))  # fmt: skip
            if len(named):
                wide = named.reset_index()
                wide = wide.rename(columns={wide.columns[0]: "Fund"})
                wide.columns = [str(c) for c in wide.columns]
                out.tables["Correlation"] = wide
                out.excel_only.add("Correlation")
                for c in wide.columns[1:]:
                    out.kinds[c] = "number"
            full = cr.correlation_matrix
            out.charts.append(ChartSpec("dendro", "Funds grouped by how their NAVs move "
                                        "(1 − correlation)",
                                        C.dendrogram(cr.linkage_matrix,
                                                     [ctx.name(k) for k in full.columns]),
                                        None))  # fmt: skip
    else:
        notes = " ".join(getattr(cr, "notes", ()) or ()) if cr is not None else ""
        out.notes.append(("Clustering needs more funds with risk figures. " + notes).strip()
                         if cr is not None else "Clustering was not run for this export.")  # fmt: skip
    out.tables["Flags"] = pd.DataFrame({
        "Code": cards["code"].to_numpy(),
        "Fund": cards["fund_key"].map(ctx.names).fillna("Portfolio").to_numpy(),
        "Title": cards["title"].to_numpy(), "Detail": cards["detail"].to_numpy()})  # fmt: skip
    if ctx.cfg.get("include_ai_answers"):
        qa = list(ctx.cfg.get("qa") or [])
        out.tables["Q&A"] = pd.DataFrame(
            [(str(x.get("question", "")), str(x.get("answer", "")), str(x.get("source", "")),
              "yes" if x.get("verified") else "no") for x in qa],
            columns=["Question", "Answer", "Source", "Verified"])  # fmt: skip
        if not qa:
            out.notes.append("No questions were asked in this session.")
    else:
        out.notes.append('AI answers are not included (tick "Include AI answers" to add them).')
    return out


# ----------------------------------------------------------------------------- home
def _home(ctx: _Ctx) -> _Parts:
    out = _parts("Import & data health")
    h = dict(ctx.cfg.get("health") or {})
    if not h:
        h = {"in_model": len(ctx.model.holdings), "as_on": ctx.result.as_on,
             "matched": int(pd.Series(ctx.model.holdings["code"]).notna().sum())}  # fmt: skip
        out.notes.append("Ingestion, issue and match counts come from the app; this export was "
                         "built from the model only.")  # fmt: skip
    labels = (("holdings_read", "Holdings read"), ("rows_read", "Rows read"),
              ("rows_kept", "Rows kept"), ("rows_fixed", "Rows fixed (parse notes)"),
              ("issues", "Issues"), ("errors", "Errors"), ("warnings", "Warnings"),
              ("infos", "Info"), ("matched", "Matched"),
              ("needs_confirmation", "Needs confirmation"), ("unmatched", "Unmatched"),
              ("in_model", "Holdings in model"))  # fmt: skip
    out.kpis = {label: h.get(k) for k, label in labels if k in h}
    out.kpis["As on"] = h.get("as_on", ctx.result.as_on)
    if "credential_columns" in h:
        out.notes.append(f"Login columns were detected and dropped on read: "
                         f"{int(h['credential_columns'] or 0)} columns.")  # fmt: skip
    out.notes.extend(str(n) for n in ctx.cfg.get("ingest_notes") or ())
    issues = ctx.cfg.get("issues")
    if isinstance(issues, pd.DataFrame):
        # A CODE_MISMATCH message quotes the sheet's MF Codes: masked here as on Home (L9 fix).
        codes = sheet_mf_codes(ctx.model)
        out.tables["Issues"] = pd.DataFrame({
            "Issue": issues["issue_id"].astype(str).to_numpy(),
            "Severity": issues["severity"].astype(str).to_numpy(),
            "Code": issues["code"].to_numpy(),
            "Fund": [scrub_text(f, codes) for f in issues["fund"]],
            "Sheet rows": issues["sheet_rows"].astype(str).to_numpy(),
            "Message": [scrub_text(m, codes) for m in issues["message"]],
            "Fix": issues["fix"].astype(str).to_numpy(),
            "Decision": issues["decision"].astype(str).to_numpy()})  # fmt: skip
        out.charts.append(ChartSpec("issues", "Data issues by code",
                                    C.issues_bar(pd.DataFrame({"code": issues["code"],
                                                               "severity": issues["severity"]})),
                                    "Issues"))  # fmt: skip
    matches = ctx.cfg.get("matches")
    if isinstance(matches, pd.DataFrame):
        out.tables["Scheme matches"] = pd.DataFrame({
            "Fund": matches["fund"].to_numpy(), "Status": matches["status"].to_numpy(),
            "Scheme": matches["scheme"].to_numpy(), "Method": matches["method"].to_numpy(),
            "Name score": _num(matches["name_score"]).to_numpy(),
            "NAV error %": _num(matches["nav_error_pct"]).to_numpy()})  # fmt: skip
    return out


BUILDERS: dict[str, Callable[[_Ctx], _Parts]] = {
    "home": _home, "overview": _overview, "explorer": _explorer, "fund_detail": _fund_detail,
    "allocation": _allocation, "benchmark": _benchmark, "tax": _tax,
    "projections": _projections, "sip_calendar": _sip_calendar, "ai_insights": _ai_insights,
}  # fmt: skip


def identifiers_for(result: Any, model: Any, extra: Any = ()) -> frozenset[str]:
    """Values masked in every export: folios (as typed and digits-only), fund keys, the sheet's
    MF Codes (L9) and the app's extra identifiers (summary folios / URNs). The public AMFI
    scheme codes are not masked (they are exported), so an MF Code typed as a fund's AMFI code
    stays readable."""
    out: set[str] = set()
    for frame in (model.transactions, model.holdings, result.holdings):
        if frame is not None and "folio" in frame.columns:
            out.update(str(v).strip() for v in frame["folio"]
                       if v is not None and not (isinstance(v, float) and pd.isna(v)))  # fmt: skip
    out.update(str(k) for k in model.holdings["fund_key"])
    out.update(str(x).strip() for x in extra or () if x is not None)
    out |= sheet_mf_codes(model)
    amfi = {str(c) for c in model.holdings["code"].dropna()}
    out -= amfi
    digits = {"".join(ch for ch in v if ch.isdigit()) for v in out}
    out |= {d for d in digits if len(d) >= 5 and d not in amfi}
    return frozenset(v for v in out if len(v) >= 4 and v.lower() not in ("nan", "none"))


def _is_banner(note: str) -> bool:
    """The page banners shown above "No data" (benchmark, tax, projections)."""
    head, tail = TAX_BANNER.split("{version}")
    return note in (BENCH_CAPTION, PROJECTION_BANNER) or (note.startswith(head)
                                                          and note.endswith(tail))  # fmt: skip


def _no_match(parts: _Parts) -> _Parts:
    """What a page shows when its filter selects no fund: the banner, then "No data". The
    export keeps the title, the banners and every table's columns (no rows), adds
    :data:`NO_MATCH_NOTE` and drops KPIs and charts."""
    out = _parts(parts.title)
    out.tables = {n: df.iloc[0:0] for n, df in parts.tables.items()}
    out.kinds = dict(parts.kinds)
    out.notes = [n for n in parts.notes if _is_banner(n)] + [NO_MATCH_NOTE]
    out.excel_only = set(parts.excel_only) & set(out.tables)
    return out


def build_view(page: str, spec: FilterSpec | None, result: Any, model: Any,
               cfg: Mapping[str, Any] | None = None) -> ExportView:  # fmt: skip
    """The export of ``page`` for ``spec``: tables, KPIs, charts, notes and the footer.
    Every table has passed :func:`privacy_scrub` and every text :func:`scrub_text`. A filter
    that selects no fund gives what the page shows then (:func:`_no_match`, and AI Insights'
    own empty case): empty tables and :data:`NO_MATCH_NOTE`, never an exception."""
    if page not in BUILDERS:
        raise ExportError(f"unknown export page {page!r}")
    cfg = dict(cfg or {})
    names = dict(cfg.get("names") or fund_names(result.holdings if result.holdings is not None
                                                else model.holdings))  # fmt: skip
    view = view_frame(result, model, names)
    fview = filter_view(view, spec)
    ctx = _Ctx(page, spec, result, model, cfg, names, view, fview)
    parts = BUILDERS[page](ctx)
    if fview.empty and page in STOP_WHEN_EMPTY:
        parts = _no_match(parts)
    idents = identifiers_for(result, model, cfg.get("identifiers"))
    now = cfg.get("now") or datetime.now()
    value = _sum(fview, "current_value")
    filter_text = scrub_text(f"{describe_filter(spec)} · {len(fview)} of {len(view)} funds · "
                             f"{money_text(value)} value", idents)  # fmt: skip
    kinds = {**parts.kinds, **{f"kpi:{k}": v for k, v in parts.kpi_kinds.items()}}
    tables = {n: privacy_scrub(df.reset_index(drop=True), idents)
              for n, df in parts.tables.items()}  # fmt: skip
    kpis = {scrub_text(k, idents): (scrub_text(v, idents) if isinstance(v, str) else v)
            for k, v in parts.kpis.items()}  # fmt: skip
    return ExportView(
        page=page, title=scrub_text(parts.title, idents), tables=tables, kpis=kpis,
        charts=tuple(parts.charts), filter_text=filter_text, as_on=result.as_on,
        rules_version=str(result.rules_version), kinds=kinds, totals=parts.totals,
        notes=tuple(scrub_text(n, idents) for n in parts.notes),
        excel_only=frozenset(parts.excel_only), footer=footer_text(result, page, now),
        generated=now, identifiers=idents,
    )  # fmt: skip


def page_title(page: str) -> str:
    return PAGES[page]
