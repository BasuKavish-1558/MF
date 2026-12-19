"""L5 entry point: :func:`analyze` turns a :class:`core.model.PortfolioModel` into one frozen
:class:`AnalyticsResult` of tidy DataFrames and dicts.

No network unless ``offline=False`` and a needed NAV history is not cached. A metric that fails
for one fund becomes ANALYTICS_ERROR (that fund's metric is None) and the run continues. Rate
columns in ``fund_metrics`` are object dtype holding floats or None (never NaN).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date
from typing import TYPE_CHECKING, Any

import pandas as pd

from analytics.allocation import DIMENSIONS, flow_links, hierarchy, split
from analytics.benchmark import (
    BenchContext,
    benchmark_codes,
    fund_vs_benchmark,
    portfolio_vs_benchmark,
    proxy_key,
)
from analytics.common import (
    AnalyticsWarning,
    NavSource,
    as_series,
    awarn,
    fy_bounds,
    fy_of,
    rate,
    settings,
    warnings_frame,
)
from analytics.costs import cost_leak, portfolio_cost_summary
from analytics.exitload import LOT_COLUMNS as EXIT_COLUMNS
from analytics.exitload import exit_load_now, exit_load_timeline
from analytics.flags import compute_flags, flags_frame
from analytics.returns import fund_returns, period_returns, portfolio_returns, twr_series
from analytics.risk import fund_risk, portfolio_risk
from analytics.sip import calendar_heatmap, sip_report, upcoming_debits
from analytics.tax import (
    classes_for,
    elss_lock_in,
    harvest_headroom,
    realised_tax,
    rules_version,
    unrealised_tax,
)

if TYPE_CHECKING:  # pragma: no cover
    from core.model import PortfolioModel

RATE_COLUMNS = ["xirr", "ledger_xirr", "abs_return", "cagr_lumpsum", "bench_xirr", "alpha_pp",
                "bench_value", "value_diff",
                "volatility", "max_drawdown", "sharpe", "sortino", "beta", "correlation",
                "ret_1Y", "ret_3Y", "ret_5Y"]  # fmt: skip
METRIC_COLUMNS = ["fund_key", "name", "code", "status", "value_source", "current_value",
                  "invested_gross", "total_gain", "xirr", "xirr_flag", "ledger_xirr",
                  "abs_return", "holding_days", "cagr_lumpsum", "bench_xirr", "alpha_pp",
                  "proxy_key", "proxy_code", "bench_value", "value_diff", "volatility",
                  "max_drawdown", "sharpe", "sortino", "beta", "correlation", "risk_flag",
                  "ret_1Y", "ret_3Y", "ret_5Y"]  # fmt: skip
HIERARCHY_PATH = ["asset_class", "sebi_category", "fund"]
NOTES = (
    "Rates are decimals (0.12 = 12%). Fund XIRR uses ledger flows and the valuation at as-on.",
    "Benchmarks are index-fund proxies replayed with the fund's own cash flows (PME).",
    "Tax, cost-leak and projection figures are estimates; nothing here is advice.",
)


@dataclass(frozen=True)
class AnalyticsResult:
    as_on: date
    rules_version: str
    fund_metrics: pd.DataFrame
    portfolio: dict[str, Any]
    splits: dict[str, pd.DataFrame]
    benchmark_df: pd.DataFrame
    cost_df: pd.DataFrame
    cost_summary: dict[str, Any]
    tax_realised: dict[str, dict[str, Any]]
    tax_unrealised: dict[str, Any]
    harvest: dict[str, Any]
    elss: pd.DataFrame
    exit_load_df: pd.DataFrame
    exit_timeline: pd.DataFrame
    sip_report: pd.DataFrame
    sip_recon: pd.DataFrame
    sip_calendar: pd.DataFrame
    upcoming: pd.DataFrame
    flags: pd.DataFrame
    warnings: pd.DataFrame
    notes: tuple[str, ...] = field(default=NOTES)
    holdings: pd.DataFrame | None = None  # the L4 holdings the analytics were computed on
    histories: Mapping[str, Any] = field(default_factory=dict)  # fund_key -> NAV history
    identifiers: frozenset[str] = frozenset()  # folios, MF Codes, fund keys: never sent out


def identifiers_of(model: PortfolioModel) -> frozenset[str]:
    """Strings that identify the user's accounts (folio numbers with and without
    punctuation, the sheet's MF Code column, fund keys). L6 refuses any payload holding one."""
    out: set[str] = set()
    tx = model.transactions
    for col in ("folio", "code_raw"):
        if col in tx.columns:
            out.update(str(v).strip() for v in tx[col] if v is not None and str(v).strip())
    if "folio" in model.holdings.columns:
        out.update(str(v).strip() for v in model.holdings["folio"] if v and str(v).strip())
    out.update(str(k) for k in model.holdings["fund_key"])
    digits = {"".join(ch for ch in v if ch.isdigit()) for v in out}
    out |= {d for d in digits if len(d) >= 5}
    return frozenset(v for v in out if len(v) >= 4 and v.lower() not in ("nan", "none"))


class _Guard:
    """Collects per-fund failures as ANALYTICS_ERROR warnings."""

    def __init__(self, warnings: list[AnalyticsWarning]) -> None:
        self.warnings = warnings

    def run(self, what: str, fund_key: str | None, fn: Any, default: Any) -> Any:
        try:
            return fn()
        except Exception as exc:  # noqa: BLE001 - one fund's failure must not stop the run
            self.warnings.append(
                awarn("ANALYTICS_ERROR", fund_key, f"{what} failed: {type(exc).__name__}: {exc}")
            )
            return default


def _none_rates(df: pd.DataFrame, columns: list[str]) -> pd.DataFrame:
    out = df.copy()
    for col in columns:
        if col in out.columns:
            out[col] = pd.Series([rate(v) for v in out[col]], index=out.index, dtype=object)
    return out


def _prev_fy(fy: str) -> str:
    start, _ = fy_bounds(fy)
    return fy_of(date(start.year - 1, 6, 1))


def _fund_metrics(model: PortfolioModel, ctx: BenchContext, navs: NavSource,
                  guard: _Guard, cfg: dict[str, Any]) -> tuple[pd.DataFrame, pd.DataFrame]:  # fmt: skip
    rows, bench_rows = [], []
    for h in model.holdings.to_dict("records"):
        key = h["fund_key"]
        row = {c: h.get(c) for c in ("fund_key", "name", "code", "status", "value_source",
                                     "current_value", "invested_gross", "total_gain")}  # fmt: skip
        fr = guard.run("Returns", key, lambda k=key: fund_returns(model, k, cfg=cfg), {})
        row.update({k: fr.get(k) for k in ("xirr", "xirr_flag", "ledger_xirr", "abs_return",
                                           "holding_days", "cagr_lumpsum")})  # fmt: skip
        bm = guard.run("Benchmark", key, lambda k=key: fund_vs_benchmark(model, k, ctx), {})
        row.update({k: bm.get(k) for k in ("bench_xirr", "alpha_pp", "proxy_key", "proxy_code",
                                           "bench_value", "value_diff")})  # fmt: skip
        bench_rows.append({"fund_key": key, **{k: bm.get(k) for k in (
            "fund_xirr", "bench_xirr", "alpha_pp", "bench_value", "value_diff", "years",
            "proxy_key", "proxy_code")}})  # fmt: skip
        nav = model.histories.get(key)
        risk: dict[str, Any] = {}
        periods: dict[str, Any] = {}
        if nav is not None and len(as_series(nav)) and h["status"] == "ACTIVE":
            pk = bm.get("proxy_key") or proxy_key(h.get("sebi_category"), h.get("asset_class"),
                                                  h.get("scheme_name"))  # fmt: skip
            code = ctx.codes.get(pk) if pk else None
            bench_nav = navs.series(code, key) if code else None
            risk = guard.run("Risk", key, lambda n=nav, b=bench_nav, f=h["first_date"]: fund_risk(
                n, model.as_on, f, b, cfg).as_dict(), {})  # fmt: skip
            periods = guard.run("Period returns", key, lambda n=nav: period_returns(
                n, model.as_on, ["1Y", "3Y", "5Y"], cfg), {})  # fmt: skip
        row.update({k: risk.get(k) for k in ("volatility", "max_drawdown", "sharpe", "sortino",
                                             "beta", "correlation")})  # fmt: skip
        row["risk_flag"] = risk.get("flag")
        row.update({f"ret_{p}": periods.get(p) for p in ("1Y", "3Y", "5Y")})
        rows.append(row)
    metrics = _none_rates(pd.DataFrame(rows, columns=METRIC_COLUMNS), RATE_COLUMNS)
    bench = _none_rates(pd.DataFrame(bench_rows), ["fund_xirr", "bench_xirr", "alpha_pp"])
    return metrics, bench


def _splits(
    model: PortfolioModel, holdings: pd.DataFrame, guard: _Guard
) -> dict[str, pd.DataFrame]:
    out: dict[str, pd.DataFrame] = {}
    for dim in DIMENSIONS:
        out[dim] = guard.run(f"Split by {dim}", None, lambda d=dim: _none_rates(
            split(holdings, d, model=model), ["gain_pct", "weight", "xirr"]), pd.DataFrame())  # fmt: skip
    out["hierarchy"] = guard.run("Hierarchy", None, lambda: hierarchy(holdings, HIERARCHY_PATH),
                                 pd.DataFrame())  # fmt: skip
    out["sankey"] = guard.run("Sankey", None, lambda: flow_links(holdings), pd.DataFrame())
    return out


def _dedupe(warnings: list[AnalyticsWarning]) -> list[AnalyticsWarning]:
    seen, out = set(), []
    for w in warnings:
        k = (w.code, w.fund_key, w.message)
        if k not in seen:
            seen.add(k)
            out.append(w)
    return out


def analyze(model: PortfolioModel, db: Any = None, cfg: Mapping[str, Any] | None = None,
            offline: bool = False) -> AnalyticsResult:  # fmt: skip
    """Every L5 analytic for ``model`` (see the module docstring)."""
    c = settings(cfg)
    warnings: list[AnalyticsWarning] = []
    guard = _Guard(warnings)
    navs = NavSource(db, offline=offline)
    ctx = BenchContext(navs, benchmark_codes(db), warnings)
    holdings = model.holdings
    active = holdings[holdings["status"] == "ACTIVE"]

    metrics, bench_df = _fund_metrics(model, ctx, navs, guard, c)

    # portfolio
    twr = guard.run("Time-weighted return", None, lambda: twr_series(model), pd.DataFrame())
    pr = guard.run("Portfolio returns", None, lambda: portfolio_returns(model, c), {})
    large = ctx.codes.get("large_cap")
    large_nav = navs.series(large) if large else None
    prisk = guard.run("Portfolio risk", None, lambda: portfolio_risk(
        model, large_nav, c, twr if len(twr) else None).as_dict(), {})  # fmt: skip
    vs50 = guard.run(
        "Portfolio vs Nifty 50", None, lambda: portfolio_vs_benchmark(model, ctx, "nifty50"), {}
    )
    vscat = guard.run(
        "Portfolio vs category", None, lambda: portfolio_vs_benchmark(model, ctx, "by_category"), {}
    )

    # costs
    cost_rows = []
    for key in holdings["fund_key"]:
        r = guard.run("Cost leak", key, lambda k=key: cost_leak(model, k, navs, db, warnings, c),
                      None)  # fmt: skip
        if r is not None:
            cost_rows.append(r)
    cost_summary = portfolio_cost_summary(cost_rows, holdings)
    cost_df = _none_rates(cost_summary["rows"], ["annual_gap"])

    # tax
    classes = classes_for(model, warnings)
    fy = fy_of(model.as_on)
    tax_realised = {}
    for year in (fy, _prev_fy(fy)):
        t = guard.run(f"Realised tax {year}", None,
                      lambda y=year: realised_tax(model, y, classes), None)  # fmt: skip
        if t is not None:
            warnings.extend(t["warnings"])
            tax_realised[year] = t
    tax_unrealised = guard.run("Unrealised tax", None,
                               lambda: unrealised_tax(model, None, classes), {})  # fmt: skip
    warnings.extend(tax_unrealised.get("warnings", []))
    harvest = guard.run("Harvest headroom", None,
                        lambda: harvest_headroom(model, fy, classes, warnings), {})  # fmt: skip
    elss = guard.run("ELSS lock-in", None, lambda: elss_lock_in(model, None, classes),
                     pd.DataFrame())  # fmt: skip

    # exit loads
    parts = []
    for key in active["fund_key"]:
        r = guard.run("Exit load", key, lambda k=key: exit_load_now(model, k, warnings=warnings),
                      None)  # fmt: skip
        if r is not None and len(r["lots"]):
            parts.append(r["lots"])
    exit_df = (pd.concat(parts, ignore_index=True) if parts
               else pd.DataFrame(columns=EXIT_COLUMNS))  # fmt: skip
    exit_df = _none_rates(exit_df, ["rate"])
    timeline = guard.run("Exit-load timeline", None, lambda: exit_load_timeline(model),
                         pd.DataFrame())  # fmt: skip

    # SIP
    sip_df, recon, outflow = sip_report(model, c, warnings)
    calendar = calendar_heatmap(model)
    upcoming = upcoming_debits(model, cfg=c)

    flags = compute_flags(holdings, metrics, model.histories, model.as_on, recon, elss, exit_df, c)

    t = model.totals
    portfolio = {
        "as_on": model.as_on, "current_value": rate(t["current_value"]),
        "invested_gross": rate(t.get("invested_gross")),
        "external_invested": rate(t.get("external_invested")),
        "total_gain": rate(t.get("total_gain")), "n_active": len(active),
        "n_exited": int((holdings["status"] == "EXITED").sum()),
        **{k: rate(v) if k not in ("xirr_flag", "twr_days") else v for k, v in pr.items()},
        "risk": prisk, "vs_nifty50": vs50, "vs_category": vscat,
        "cost_leak_total": cost_summary["total_leak"],
        "cost_leak_10y": cost_summary["total_leak_10y"],
        "monthly_sip_outflow": outflow, "twr_series": twr,
    }  # fmt: skip
    warnings.extend(navs.warnings)
    return AnalyticsResult(
        as_on=model.as_on, rules_version=rules_version(), fund_metrics=metrics,
        portfolio=portfolio, splits=_splits(model, holdings, guard), benchmark_df=bench_df,
        cost_df=cost_df, cost_summary=cost_summary, tax_realised=tax_realised,
        tax_unrealised=tax_unrealised, harvest=harvest, elss=elss, exit_load_df=exit_df,
        exit_timeline=timeline, sip_report=sip_df, sip_recon=recon, sip_calendar=calendar,
        upcoming=upcoming, flags=flags_frame(flags), warnings=warnings_frame(_dedupe(warnings)),
        holdings=holdings.copy(), histories=dict(model.histories),
        identifiers=identifiers_of(model),
    )  # fmt: skip
