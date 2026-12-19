"""Benchmark replay (L5): what the same money would have done in an index proxy (PME).

PME rule (:func:`replay`), applied to a fund's own flows in ledger order:
- every BUY / SWITCH_IN buys the proxy with the same rupees on the same date (proxy NAV
  ``on_or_after`` the date; no stamp duty on the proxy side);
- every REDEEM / SWITCH_OUT sells the SAME FRACTION of the proxy units as the fraction of the
  fund's units it sold, the proceeds at the proxy NAV of that date;
- the terminal value is the remaining proxy units x the proxy NAV on or before as-on.

Proxies: ``config/benchmarks.yaml`` resolved by :mod:`refdata.benchmarks` (category key ->
index fund code). A holding's SEBI category picks the key (:func:`proxy_key`); a category with
no proxy (debt, hybrid, FoF, gold) gets None and NO_BENCHMARK. When the proxy's history starts
after the fund's first purchase, the broader Nifty 500 and then Nifty 50 proxies are tried
(BENCH_FALLBACK); if none covers it: BENCH_HISTORY_SHORT.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date
from typing import TYPE_CHECKING, Any

import pandas as pd

from analytics.common import AnalyticsWarning, NavSource, as_series, awarn, nav_at, rate
from analytics.returns import xirr
from core.cashflows import FUND_FLOW_TYPES, fund_rows, group_cashflows, portfolio_cashflows
from core.models import PURCHASE_TYPES, REDEMPTION_TYPES
from core.utils import to_date

if TYPE_CHECKING:  # pragma: no cover
    from core.model import PortfolioModel

COVER_DAYS = 7  # a proxy must have a NAV within this many days after the first purchase
FALLBACK_KEYS = ("default", "large_cap")

# (substring of "asset_class category" in lower case, proxy key); first match wins.
_CATEGORY_KEYS = (
    ("large & mid", "large_and_mid"), ("large and mid", "large_and_mid"),
    ("largemid", "large_and_mid"), ("mid cap", "mid_cap"), ("midcap", "mid_cap"),
    ("small cap", "small_cap"), ("smallcap", "small_cap"), ("large cap", "large_cap"),
    ("flexi", "flexi_cap"), ("multi cap", "default"), ("multicap", "default"),
    ("focused", "focused"), ("value", "value"), ("contra", "value"),
    ("dividend yield", "value"), ("elss", "elss"), ("sectoral", "sectoral"),
    ("thematic", "thematic"),
)  # fmt: skip
# Index funds: the tracked index in the scheme name decides (first match wins; the name is
# normalised so "Nifty50" reads "nifty 50"). Factor indices follow their universe.
_INDEX_KEYS = (
    (r"large\s*mid\s*cap|largemidcap", "large_and_mid"), (r"mid\s*cap", "mid_cap"),
    (r"small\s*cap", "small_cap"),
    (r"\bnifty 500\b|\bbse 500\b|total market|multi\s*cap", "default"),
    (r"\bnifty 200\b|\bbse 200\b", "large_and_mid"),
    (r"\bnifty 50\b|\bnifty 100\b|\bbse 100\b|sensex|top 100", "large_cap"),
)  # fmt: skip
_NON_EQUITY = ("debt", "gilt", "g-sec", "gsec", "sdl", "bond", "gold", "silver", "liquid",
               "overnight", "money market", "fof", "fund of funds", "hybrid", "arbitrage",
               "international", "overseas", "nasdaq", "s&p")  # fmt: skip


class ReplayError(ValueError):
    """The proxy cannot replay these flows (no NAV for a date)."""


@dataclass(frozen=True)
class ReplayResult:
    flows: list[tuple[date, float]]
    bench_value: float
    bench_xirr: float | None
    bench_series: pd.DataFrame
    proceeds: float = 0.0  # proxy money received before as-on (sales)
    invested: float = 0.0
    events: list[dict[str, Any]] = field(default_factory=list)


def proxy_key(sebi_category: Any, asset_class: Any = None, scheme_name: Any = None) -> str | None:
    """The benchmarks.yaml key for a holding, or None (no proxy for its category)."""
    cat = f"{asset_class or ''} {sebi_category or ''}".lower()
    name = str(scheme_name or "").lower()
    if not cat.strip():
        return None
    if "index" in cat or "etf" in cat or "exchange traded" in cat:
        if any(w in name for w in _NON_EQUITY):
            return None
        norm = re.sub(r"\b(nifty|bse)\s*(\d)", r"\1 \2", name)
        for pattern, key in _INDEX_KEYS:
            if re.search(pattern, norm):
                return key
        return "default"
    if any(w in cat for w in _NON_EQUITY) or not ("equity" in cat or "elss" in cat):
        return None
    for needle, key in _CATEGORY_KEYS:
        if needle in cat:
            return key
    return "default"


def benchmark_codes(db: Any) -> dict[str, str | None]:
    """category key -> proxy scheme code, from the L3 ``benchmarks`` table (resolved from the
    local scheme master when the table is empty; no network)."""
    if db is None:
        return {}
    rows = db.execute("SELECT category, code FROM benchmarks").fetchall()
    if not rows:
        from refdata.benchmarks import resolve_benchmarks

        try:
            return resolve_benchmarks(db)
        except Exception:  # noqa: BLE001 - an empty master: no proxies
            return {}
    return {str(c): (str(code) if code else None) for c, code in rows}


# ------------------------------------------------------------------------------ replay
def fund_flow_rows(model: PortfolioModel, fund_key: str) -> list[dict[str, Any]]:
    """The fund's cash-flow rows in ledger (FIFO) order: date, purchases first, src_row."""
    tx = fund_rows(model.transactions, fund_key)
    cols = [tx[c].tolist() for c in ("date", "type", "amount", "units", "src_row")]
    recs = [r for r in zip(*cols, strict=True)
            if isinstance(r[1], str) and r[1] in FUND_FLOW_TYPES and pd.notna(r[0])]  # fmt: skip
    recs.sort(key=lambda r: (r[0], 0 if r[1] in PURCHASE_TYPES else 1, r[4]))
    return [{"date": d, "type": t, "amount": float(a), "units": float(u)}
            for d, t, a, u, _ in recs]  # fmt: skip


def _grid(start: date, end: date) -> pd.DatetimeIndex:
    idx = pd.date_range(pd.Timestamp(start), pd.Timestamp(end), freq="B")
    if len(idx) == 0 or idx[-1] < pd.Timestamp(end):
        idx = idx.append(pd.DatetimeIndex([pd.Timestamp(end)]))
    return idx


def replay(flows: list[dict[str, Any]], proxy_nav: Any, as_on: Any,
           grid: Any = None, series: bool = True) -> ReplayResult:  # fmt: skip
    """Replay ``flows`` (dicts: date, type, amount, units) into ``proxy_nav`` (PME rule).

    ``series=False`` leaves ``bench_series`` empty (callers that need only the money)."""
    nav = as_series(proxy_nav)
    end = to_date(as_on)
    flows = [f for f in flows if to_date(f["date"]) <= end]
    if nav.empty:
        raise ReplayError("the proxy has no NAV history")
    if not flows:
        raise ReplayError("no flows to replay")
    first = to_date(flows[0]["date"])
    if (nav.index[0].date() - first).days > COVER_DAYS:
        raise ReplayError(f"proxy history starts {nav.index[0].date()}, after {first}")
    held_fund = held_proxy = 0.0
    out: list[tuple[date, float]] = []
    events: list[dict[str, Any]] = []
    proceeds = invested = 0.0
    for f in flows:
        day, kind = to_date(f["date"]), f["type"]
        price = nav_at(nav, day, "on_or_after") or nav_at(nav, day, "on_or_before")
        if price is None:  # pragma: no cover - guarded by the cover check
            raise ReplayError(f"no proxy NAV for {day}")
        if kind in PURCHASE_TYPES:
            money = abs(float(f["amount"]))
            held_proxy += money / price
            held_fund += abs(float(f["units"]))
            invested += money
            out.append((day, -money))
        elif kind in REDEMPTION_TYPES:
            sold_units = abs(float(f["units"]))
            frac = 1.0 if held_fund <= 1e-12 else min(1.0, sold_units / held_fund)
            sold = held_proxy * frac
            held_proxy -= sold
            held_fund = max(0.0, held_fund - sold_units)
            money = sold * price
            proceeds += money
            out.append((day, money))
        events.append({"date": day, "proxy_units": held_proxy})
    end_nav = nav_at(nav, end, "on_or_before")
    value = held_proxy * end_nav if end_nav else 0.0
    if value > 0:
        out.append((end, value))
    frame = _replay_series(events, nav, first, end, grid) if series else pd.DataFrame(
        columns=["date", "units", "nav", "value"])  # fmt: skip
    return ReplayResult(flows=sorted(out, key=lambda x: x[0]), bench_value=float(value),
                        bench_xirr=rate(xirr(out)), bench_series=frame, proceeds=proceeds,
                        invested=invested, events=events)  # fmt: skip


def _replay_series(events: list[dict[str, Any]], nav: pd.Series, first: date, end: date,
                   grid: Any) -> pd.DataFrame:  # fmt: skip
    """The proxy holding's daily units, NAV and value over ``grid`` (business days)."""
    idx = pd.DatetimeIndex(pd.to_datetime(list(grid))) if grid is not None else _grid(first, end)
    ev_dates = pd.to_datetime([e["date"] for e in events]).to_numpy()
    ev_units = pd.Series([e["proxy_units"] for e in events]).to_numpy(float)
    pos = pd.Index(ev_dates).searchsorted(idx, side="right") - 1
    units = [float(ev_units[p]) if p >= 0 else 0.0 for p in pos]
    navs = nav.reindex(idx, method="ffill").to_numpy(float)
    frame = pd.DataFrame({"date": list(idx.date), "units": units, "nav": navs})
    frame["value"] = frame["units"] * frame["nav"]
    return frame


# ------------------------------------------------------------------------ per fund
@dataclass
class BenchContext:
    """NAV access and resolved proxy codes, shared across funds."""

    navs: NavSource
    codes: Mapping[str, str | None]
    warnings: list[AnalyticsWarning] = field(default_factory=list)


def _replay_with_fallback(ctx: BenchContext, key: str, flows: list[dict[str, Any]], as_on: date,
                          fund_key: str, grid: Any = None) -> tuple[ReplayResult | None, str | None,
                                                                    str | None]:  # fmt: skip
    tried = [key, *[k for k in FALLBACK_KEYS if k != key]]
    for i, k in enumerate(tried):
        code = ctx.codes.get(k)
        nav = ctx.navs.series(code, fund_key) if code else None
        if nav is None:
            continue
        try:
            res = replay(flows, nav, as_on, grid)
        except ReplayError:
            continue
        if i:
            ctx.warnings.append(
                awarn(
                    "BENCH_FALLBACK",
                    fund_key,
                    f"The {key} proxy's NAV history is too short; compared "
                    f"with the {k} proxy ({code}) instead.",
                    proxy=code,
                )
            )
        return res, k, code
    ctx.warnings.append(awarn("BENCH_HISTORY_SHORT", fund_key,
                              f"No benchmark proxy has NAVs from the first purchase "
                              f"({flows[0]['date']}).", category=key))  # fmt: skip
    return None, None, None


def _holding(model: PortfolioModel, fund_key: str) -> pd.Series:
    keys = model.holdings["fund_key"].tolist()
    if fund_key not in keys:
        raise IndexError(f"No holding {fund_key!r} in the model.")  # as .iloc[0] on no rows
    return model.holdings.iloc[keys.index(fund_key)]


def fund_vs_benchmark(model: PortfolioModel, fund_key: str, ctx: BenchContext) -> dict[str, Any]:
    """fund_xirr, bench_xirr, alpha_pp (decimal: fund - bench), bench_value, value_diff
    (fund value - bench value, rupees), years, proxy_key, proxy_code, bench_series.

    Memoised on ``ctx.navs`` for the same model, fund and proxy codes (``analyze`` asks twice:
    per fund and for the by-category portfolio replay); the warnings are re-emitted on a hit."""
    memo = getattr(ctx.navs, "memo", None)
    if memo is None:
        return _fund_vs_benchmark(model, fund_key, ctx)
    mkey = ("fund_vs_benchmark", id(model), fund_key, id(ctx.codes))
    hit = memo.get(mkey)
    if hit is not None and hit[0] is model and hit[1] is ctx.codes:
        ctx.warnings.extend(hit[3])
        return dict(hit[2])
    n = len(ctx.warnings)
    out = _fund_vs_benchmark(model, fund_key, ctx)
    memo[mkey] = (model, ctx.codes, dict(out), list(ctx.warnings[n:]))
    return out


def _fund_vs_benchmark(model: PortfolioModel, fund_key: str, ctx: BenchContext) -> dict[str, Any]:
    from analytics.returns import fund_returns

    row = _holding(model, fund_key)
    out: dict[str, Any] = {"fund_xirr": None, "bench_xirr": None, "alpha_pp": None,
                           "bench_value": None, "value_diff": None, "years": None,
                           "proxy_key": None, "proxy_code": None, "bench_series": None,
                           "bench_flows": None}  # fmt: skip
    key = proxy_key(row["sebi_category"], row["asset_class"], row["scheme_name"])
    if key is None:
        ctx.warnings.append(awarn("NO_BENCHMARK", fund_key,
                                  f"No benchmark proxy for category "
                                  f"{row['asset_class'] or '?'} / {row['sebi_category'] or '?'}.",
                                  category=row["sebi_category"]))  # fmt: skip
        return out
    if row["value_source"] != "model":
        return out  # not modelled: no units to replay
    flows = fund_flow_rows(model, fund_key)
    if not flows:
        return out
    res, used, code = _replay_with_fallback(ctx, key, flows, model.as_on, fund_key)
    fr = fund_returns(model, fund_key)
    out.update(fund_xirr=fr["xirr"], proxy_key=used, proxy_code=code,
               years=(model.as_on - flows[0]["date"]).days / 365.0)  # fmt: skip
    if res is None:
        return out
    value = rate(row["current_value"]) or 0.0
    out.update(
        bench_xirr=res.bench_xirr,
        bench_value=res.bench_value,
        value_diff=value - res.bench_value,
        bench_series=res.bench_series,
        bench_flows=res.flows,
    )
    if fr["xirr"] is not None and res.bench_xirr is not None:
        out["alpha_pp"] = fr["xirr"] - res.bench_xirr
    return out


# ----------------------------------------------------------------------- portfolio
def portfolio_vs_benchmark(model: PortfolioModel, ctx: BenchContext, proxy: str = "nifty50"
                           ) -> dict[str, Any]:  # fmt: skip
    """``nifty50``: the portfolio's external flows replayed into the Nifty 50 proxy (a
    redemption sells the fraction of the proxy equal to the fraction of portfolio value
    redeemed). ``by_category``: the per-fund category replays summed (switches included as
    flows on both sides). Returns portfolio_xirr, bench_xirr, alpha_pp, bench_value,
    value_diff, proxy."""
    from analytics.returns import xirr_detail

    out = {"proxy": proxy, "portfolio_xirr": None, "bench_xirr": None, "alpha_pp": None,
           "bench_value": None, "value_diff": None}  # fmt: skip
    if proxy == "nifty50":
        code = ctx.codes.get("large_cap")
        nav = ctx.navs.series(code) if code else None
        if nav is None:
            return out
        try:
            res = replay(_portfolio_flows(model), nav, model.as_on, series=False)
        except ReplayError as exc:
            ctx.warnings.append(
                awarn("BENCH_HISTORY_SHORT", None, f"Portfolio benchmark unavailable: {exc}.")
            )
            return out
        mine = rate(xirr_detail(portfolio_cashflows(model))[0])
        value = float(model.totals["current_value"])
    elif proxy == "by_category":
        flows: list[tuple[date, float]] = []
        bench_value = 0.0
        keys = []
        for key in model.holdings["fund_key"]:
            r = fund_vs_benchmark(model, key, BenchContext(ctx.navs, ctx.codes, []))
            if r["bench_flows"] is None:
                continue
            keys.append(key)
            flows.extend(r["bench_flows"])
            bench_value += r["bench_value"]
        if not keys:
            return out
        res = ReplayResult(
            flows=sorted(flows),
            bench_value=bench_value,
            bench_xirr=rate(xirr(flows)),
            bench_series=pd.DataFrame(),
        )
        mine = rate(xirr(group_cashflows(model, keys)))
        hold = model.holdings[model.holdings["fund_key"].isin(keys)]
        value = float(pd.to_numeric(hold["current_value"], errors="coerce").fillna(0).sum())
    else:
        raise ValueError("proxy must be 'nifty50' or 'by_category'")
    out.update(
        portfolio_xirr=mine,
        bench_xirr=res.bench_xirr,
        bench_value=res.bench_value,
        value_diff=value - res.bench_value,
    )
    if mine is not None and res.bench_xirr is not None:
        out["alpha_pp"] = mine - res.bench_xirr
    return out


def _portfolio_flows(model: PortfolioModel) -> list[dict[str, Any]]:
    """External flows as replay rows; a redemption's 'units' is its share of portfolio value
    (so the proxy sells the same fraction), against the value just before it."""
    from core.timeseries import portfolio_series

    ps = portfolio_series(model)
    value_by_day = dict(zip(ps["date"], ps["value"], strict=True))
    tx = model.transactions
    rows = tx[tx["type"].isin(("BUY", "REDEEM")) & tx["date"].notna()].sort_values(
        ["date", "src_row"], kind="stable")  # fmt: skip
    out = []
    for r in rows.to_dict("records"):
        amount = float(r["amount"])
        if r["type"] == "BUY":
            out.append({"date": r["date"], "type": "BUY", "amount": amount, "units": 1.0})
            continue
        after = value_by_day.get(r["date"])
        after = after if pd.notna(after) else 0.0
        before = float(after) + amount
        # express the sale as units of a "portfolio unit" held at 1.0 per purchase
        out.append({"date": r["date"], "type": "REDEEM", "amount": amount,
                    "units": -(amount / before if before > 0 else 1.0)})  # fmt: skip
    return _fraction_rows(out)


def _fraction_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Turn redemption fractions into unit counts on a running 'held' total, so that
    :func:`replay` sells exactly that fraction."""
    held = 0.0
    out = []
    for r in rows:
        if r["type"] == "BUY":
            held += 1.0
            out.append(r)
        else:
            frac = min(1.0, abs(r["units"]))
            sold = held * frac
            held -= sold
            out.append({**r, "units": -sold})
    return out
