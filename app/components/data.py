"""Data plumbing for the app (L7), with no streamlit: the pipeline, views, display frames.

Every number comes from the lower layers' facades (``ingest``, ``quality.validate``, the L3
matcher, ``core.model.build_portfolio``, ``analytics.run.analyze``, the L5 helpers and the L6
facades). This module only selects, joins, sums for display and renames. Fund keys (which
embed the folio) never leave it in a display frame: display frames use ``display_names``.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any

import pandas as pd

from ai.facts import display_names
from analytics.allocation import DIMENSIONS, FilterSpec, apply_filters, hierarchy, split
from analytics.returns import group_returns
from analytics.run import AnalyticsResult, analyze
from core.model import build_portfolio
from core.utils import PROJECT_ROOT, get_logger, load_config, to_date
from ingest.pipeline import IngestResult, ingest
from quality.run import ValidationResult, validate
from refdata import http as refdata_http
from refdata.db import connect
from refdata.matcher import match_all
from refdata.queries import queries_from_frames

_log = get_logger("app.data")
CREDENTIAL_RE = re.compile(r"(?<![a-z])(url|user[\s_]*id|login|password|pin|otp)(?![a-z])",
                           re.IGNORECASE)  # fmt: skip
METRIC_COLUMNS = ["xirr", "xirr_flag", "abs_return", "holding_days", "cagr_lumpsum",
                  "bench_xirr", "alpha_pp", "volatility", "max_drawdown", "sharpe", "beta",
                  "risk_flag"]  # fmt: skip
SPLIT_DIMS = ["asset_class", "sebi_category", "user_category", "amc", "plan", "account", "mode",
              "fund"]  # fmt: skip
DIM_LABELS = {"asset_class": "Asset class", "sebi_category": "SEBI category",
              "user_category": "Type (your category)", "amc": "AMC", "plan": "Plan",
              "account": "Account", "mode": "Mode", "status": "Status", "fund": "Fund"}  # fmt: skip


# ----------------------------------------------------------------------------- settings
def app_settings() -> dict[str, Any]:
    defaults = {"title": "MF Analyzer", "default_as_on": "sheet", "max_table_rows": 500,
                "chart_height": 420, "palette": "placeholder", "show_debug": False}  # fmt: skip
    return {**defaults, **(load_config("settings").get("app") or {})}


def settings_version() -> str:
    """Hash of the config files that change results (part of every cache key)."""
    h = hashlib.sha256()
    for name in sorted((PROJECT_ROOT / "config").glob("*.yaml")):
        h.update(name.name.encode())
        h.update(name.read_bytes())
    return h.hexdigest()[:12]


def file_hash(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()[:16]


def path_state(path: str | Path | None) -> str:
    """A cheap fingerprint of a small file (overrides): its content hash, or "none"."""
    if path is None:
        return "none"
    p = Path(path)
    return file_hash(p.read_bytes()) if p.is_file() else "none"


def check_local_path(text: str) -> tuple[Path | None, str | None]:
    """(path, None) for an existing workbook outside the repository, else (None, reason)."""
    raw = (text or "").strip().strip('"')
    if not raw:
        return None, "Enter a path."
    p = Path(raw).expanduser()
    try:
        p = p.resolve()
    except OSError:
        return None, "That path cannot be resolved."
    if p.suffix.lower() not in (".xlsx", ".xlsm", ".csv"):
        return None, "Use a .xlsx, .xlsm or .csv file."
    if not p.is_file():
        return None, "No file at that path."
    root = PROJECT_ROOT.resolve()
    if p == root or root in p.parents:
        return None, "Keep your workbook outside the project folder."
    return p, None


# ----------------------------------------------------------------------------- pipeline
@dataclass(frozen=True)
class Bundle:
    """Everything one workbook + as-on choice produces. Shared by the cache: read-only."""

    key: str
    ingest_report: dict[str, Any]
    ingest_warnings: tuple[str, ...]
    validation: ValidationResult
    matches: pd.DataFrame
    model: Any
    res: AnalyticsResult
    view: pd.DataFrame
    names: dict[str, str]
    db_path: str | None
    offline: bool
    extras: dict[str, Any] = field(default_factory=dict)


def safe_report(report: dict[str, Any]) -> dict[str, Any]:
    """The ingestion report minus anything column-name-like (counts and sheet roles only)."""
    keep = ("ledger_sheet", "summary_sheet", "dropped_credential_columns",
            "dropped_unnamed_columns", "rows_read", "rows_kept", "rows_skipped", "blocks",
            "holdings", "counts_by_type", "switch_pairs", "summary_rows", "as_on_date")  # fmt: skip
    return {k: report.get(k) for k in keep}


def read_source(source: str | Path | bytes) -> IngestResult:
    """L1: read a workbook (path, bytes or Google Sheets link)."""
    return ingest(source if isinstance(source, bytes) else str(source))


_NOTE_RE = re.compile(r"\s*\bswitch", re.IGNORECASE)


def clean_fund_name(name: Any) -> str:
    """The ledger fund name without a trailing switch note ("... switched from X on ... amount
    Rs ..."), the same cut L3 applies before matching. Falls back to the name as typed."""
    raw = str(name or "").strip()
    cut = _NOTE_RE.split(raw, maxsplit=1)[0].strip(" -–(,")
    return cut or raw or "Fund"


def fund_names(holdings: pd.DataFrame | None) -> dict[str, str]:
    """fund_key -> unique display name (switch notes trimmed, then " #2" for repeats)."""
    if holdings is None or holdings.empty:
        return {}
    h = holdings.copy()
    h["name"] = h["name"].map(clean_fund_name)
    return display_names(h)


def run_pipeline(ingested: IngestResult, key: str, as_on: Any = "sheet",
                 overrides_path: str | Path | None = None, db_path: str | None = None,
                 offline: bool = True) -> Bundle:  # fmt: skip
    """L2 -> L3 -> L4 -> L5 for one ingested workbook (the heavy, cached step)."""
    refdata_http.set_offline(bool(offline))
    conn = connect(db_path)
    try:
        val = validate(ingested, overrides_path=overrides_path)
        queries = queries_from_frames(val.clean_transactions, val.funds_meta, val.links)
        matches = match_all(queries, conn)
        model = build_portfolio(val, matches, db=conn, as_on=as_on, offline=offline)
        res = analyze(model, db=conn, offline=offline)
    finally:
        conn.close()
    view = view_frame(res)
    return Bundle(key=key, ingest_report=safe_report(ingested.report),
                  ingest_warnings=tuple(ingested.warnings), validation=val, matches=matches,
                  model=model, res=res, view=view, names=fund_names(res.holdings),
                  db_path=db_path, offline=bool(offline))  # fmt: skip


def view_frame(res: AnalyticsResult) -> pd.DataFrame:
    """Holdings + per-fund metrics + display name + flag codes: the frame filters run on."""
    h = res.holdings.copy()
    fm = res.fund_metrics.set_index("fund_key")
    for c in METRIC_COLUMNS:
        h[c] = h["fund_key"].map(fm[c]) if c in fm else None
    names = fund_names(res.holdings)
    h["display_name"] = h["fund_key"].map(names)
    flags = res.flags.dropna(subset=["fund_key"]).groupby("fund_key")["code"].agg(
        lambda s: ", ".join(sorted(set(s))))  # fmt: skip
    h["flag_codes"] = h["fund_key"].map(flags).fillna("")
    return h


# ----------------------------------------------------------------------------- filters
def filter_options(view: pd.DataFrame) -> dict[str, Any]:
    """Choices for every sidebar filter, from the unfiltered view."""

    def values(col: str) -> list[str]:
        return sorted({str(v) for v in view[col].dropna() if str(v).strip()})

    x = pd.to_numeric(view["xirr"], errors="coerce").dropna()
    firsts = [d for d in view["first_date"] if d is not None and not pd.isna(d)]
    lasts = [d for d in view["last_txn_date"] if d is not None and not pd.isna(d)]
    return {
        "amc": values("amc"), "user_category": values("user_category"),
        "sebi_category": values("sebi_category"), "plan": values("plan"),
        "account": values("account"), "mode": values("mode"), "status": values("status"),
        "xirr_pct": (float(x.min()) * 100, float(x.max()) * 100) if len(x) else (0.0, 0.0),
        "dates": (min(firsts), max(lasts)) if firsts and lasts else None,
    }  # fmt: skip


def spec_from_values(v: dict[str, Any], options: dict[str, Any]) -> FilterSpec:
    """The ``FilterSpec`` for the sidebar's widget values (a default value filters nothing)."""

    def many(name: str) -> Any:
        chosen = list(v.get(name) or [])
        return chosen or None

    def one(name: str) -> Any:
        val = v.get(name)
        return None if val in (None, "", "All") else val

    profit = {"Gain": "gain", "Loss": "loss"}.get(v.get("profit") or "All")
    lo, hi = options["xirr_pct"]
    rng = v.get("xirr_pct")
    xmin = xmax = None
    if rng is not None:
        a, b = float(rng[0]), float(rng[1])
        if a > lo + 1e-9:
            xmin = a / 100.0
        if b < hi - 1e-9:
            xmax = b / 100.0
    d_from = d_to = None
    dates = v.get("dates")
    if dates and options.get("dates") and len(dates) == 2:
        if to_date(dates[0]) > options["dates"][0]:
            d_from = to_date(dates[0])
        if to_date(dates[1]) < options["dates"][1]:
            d_to = to_date(dates[1])
    text = (v.get("text") or "").strip() or None
    return FilterSpec(amc=many("amc"), user_category=one("user_category"),
                      sebi_category=one("sebi_category"), plan=one("plan"),
                      account=one("account"), mode=one("mode"), status=one("status"),
                      profit=profit, xirr_min=xmin, xirr_max=xmax, date_from=d_from,
                      date_to=d_to, text=text)  # fmt: skip


def filtered(view: pd.DataFrame, spec: FilterSpec | None) -> pd.DataFrame:
    """The filtered view. A text search never matches on the fund key (it embeds the folio)."""
    if spec is not None and spec.text:
        from dataclasses import replace

        needle = spec.text.strip().lower()
        hay = (view["display_name"].fillna("") + " " + view["scheme_name"].fillna("")).str.lower()
        keys = list(view.loc[hay.str.contains(needle, regex=False), "fund_key"])
        spec = replace(spec, text=None, fund_keys=keys)
    return apply_filters(view, spec)


# ----------------------------------------------------------------------------- totals
def totals(fview: pd.DataFrame, bundle: Bundle) -> dict[str, Any]:
    """Headline figures for the filtered funds (portfolio figures when nothing is filtered)."""
    full = len(fview) == len(bundle.view)
    p = bundle.res.portfolio
    invested = float(pd.to_numeric(fview["invested_gross"], errors="coerce").fillna(0).sum())
    value = float(pd.to_numeric(fview["current_value"], errors="coerce").fillna(0).sum())
    gain = float(pd.to_numeric(fview["total_gain"], errors="coerce").fillna(0).sum())
    withdrawn = float(pd.to_numeric(fview["withdrawn_gross"], errors="coerce").fillna(0).sum())
    if full:
        xirr, twr = p.get("xirr"), p.get("twr_annualised")
        value, invested, gain = p["current_value"], p["invested_gross"], p["total_gain"]
    else:
        xirr = group_returns(bundle.model, list(fview["fund_key"])) if len(fview) else None
        twr = None
    return {"n": len(fview), "n_all": len(bundle.view), "invested": invested, "value": value,
            "gain": gain, "withdrawn": withdrawn,
            "abs_return": gain / invested if invested > 0 else None, "xirr": xirr, "twr": twr,
            "full": full}  # fmt: skip


def waterfall_parts(fview: pd.DataFrame) -> list[tuple[str, float]]:
    """Invested -> withdrawn -> realised gain -> unrealised gain -> current value (closes)."""

    def s(col: str) -> float:
        return float(pd.to_numeric(fview[col], errors="coerce").fillna(0).sum())

    invested, withdrawn = s("invested_gross"), s("withdrawn_gross")
    realised, unrealised, value = s("realised_gain"), s("unrealised_gain"), s("current_value")
    parts = [("Invested", invested), ("Withdrawn", -withdrawn), ("Realised gain", realised),
             ("Unrealised gain", unrealised)]  # fmt: skip
    rest = value - sum(v for _, v in parts)
    if abs(rest) >= 1.0:
        parts.append(("Written off / not modelled", rest))
    parts.append(("Current value", value))
    return parts


def top_bottom_frame(fview: pd.DataFrame, n: int = 5) -> pd.DataFrame:
    """Top and bottom ``n`` funds by total gain: DataFrame[name, gain, group]."""
    from analytics.allocation import top_bottom

    if fview.empty:
        return pd.DataFrame(columns=["name", "gain", "group"])
    top, bottom = top_bottom(fview, n, "total_gain")
    rows = [{"name": r["display_name"], "gain": float(r["total_gain"]), "group": "Top"}
            for r in top.to_dict("records")]  # fmt: skip
    seen = {r["name"] for r in rows}
    rows += [{"name": r["display_name"], "gain": float(r["total_gain"]), "group": "Bottom"}
             for r in bottom.to_dict("records") if r["display_name"] not in seen]  # fmt: skip
    return pd.DataFrame(rows).sort_values("gain", ascending=True, kind="stable")


def portfolio_area(bundle: Bundle, fview: pd.DataFrame) -> pd.DataFrame:
    """Value and net invested over time: the L4 portfolio series (all funds only)."""
    if fview.empty or len(fview) != len(bundle.view):
        return pd.DataFrame(columns=["date", "value", "invested"])
    s = bundle.extras.get("portfolio_series")
    if s is None:
        s = bundle.model.series()
        bundle.extras["portfolio_series"] = s
    return pd.DataFrame({"date": s["date"], "value": s["value"],
                         "invested": s["external_invested_cum"]})  # fmt: skip


# ----------------------------------------------------------------------------- splits
def split_frame(bundle: Bundle, fview: pd.DataFrame, by: str) -> pd.DataFrame:
    """L5 split of the filtered funds; the fund dimension shows display names."""
    out = split(fview, by, model=bundle.model)
    if by == "fund" and len(out):
        out["fund"] = out["fund"].map(bundle.names).fillna("Fund")
    return out.rename(columns={by: "group"})


def hierarchy_frame(bundle: Bundle, fview: pd.DataFrame, path: list[str],
                    value: str = "current_value") -> pd.DataFrame:  # fmt: skip
    """L5 hierarchy with fund keys replaced by display names in ids, labels and parents."""
    h = hierarchy(fview, path, value=value)
    if "fund" not in path or h.empty:
        return h
    names = bundle.names

    def swap(text: str) -> str:
        return "/".join(names.get(part, part) for part in str(text).split("/")) if text else text

    for c in ("ids", "labels", "parents"):
        h[c] = h[c].map(swap)
    return h


def dims_available(fview: pd.DataFrame) -> list[str]:
    return [d for d in SPLIT_DIMS if d == "fund" or DIMENSIONS[d] in fview]


# Picker measure -> the holdings column ``hierarchy`` sizes by (weight = share of value).
PICK_VALUE = {"current_value": "current_value", "invested": "invested_gross",
              "total_gain": "total_gain", "weight": "current_value"}  # fmt: skip


def fund_xirr_frame(bundle: Bundle, fview: pd.DataFrame) -> pd.DataFrame:
    """DataFrame[fund, xirr]: the L5 XIRR of each filtered fund, by display name, highest
    first (funds without a rate are left out)."""
    if fview.empty or "xirr" not in fview:
        return pd.DataFrame(columns=["fund", "xirr"])
    x = pd.to_numeric(fview["xirr"], errors="coerce")
    out = pd.DataFrame({"fund": fview["fund_key"].map(bundle.names).fillna("Fund"), "xirr": x})
    return out.dropna(subset=["xirr"]).sort_values("xirr", ascending=False,
                                                   kind="stable").reset_index(drop=True)  # fmt: skip


# ----------------------------------------------------------------------------- fund detail
def fund_ledger(bundle: Bundle, key: str) -> pd.DataFrame:
    """The fund's ledger: date, type, amount, NAV, units, running units, average NAV and value
    at the valuation NAV. No folio, URN, code or raw-row column."""
    t = bundle.model.transactions
    t = t[(t["fund_key"] == key) & (t["type"] != "VALUATION")].copy()
    if t.empty:
        return pd.DataFrame(columns=["date", "type", "amount", "nav", "units", "running_units",
                                     "avg_nav", "value_now"])  # fmt: skip
    t = t.sort_values(["date", "src_row"], kind="stable")
    ev = bundle.model.events_df
    ev = ev[ev["fund_key"] == key].sort_values("seq")
    t["units"] = pd.to_numeric(t["units"], errors="coerce")
    t["running_units"] = t["units"].fillna(0).cumsum().round(3)
    t["avg_nav"] = None
    if len(ev) == len(t):
        u = ev["units_after"].to_numpy(float)
        c = ev["cost_after"].to_numpy(float)
        t["avg_nav"] = [cc / uu if uu > 1e-9 else None for cc, uu in zip(c, u, strict=True)]
        t["running_units"] = ev["units_after"].to_numpy(float).round(3)
    nav_now = bundle.view.set_index("fund_key").at[key, "nav_as_on"]
    t["value_now"] = [ru * float(nav_now) if nav_now is not None and not pd.isna(nav_now) else None
                      for ru in t["running_units"]]  # fmt: skip
    return t[["date", "type", "amount", "nav_used", "units", "running_units", "avg_nav",
              "value_now"]].rename(columns={"nav_used": "nav"}).reset_index(drop=True)  # fmt: skip


def fund_lots(bundle: Bundle, key: str) -> pd.DataFrame:
    """FIFO lots of the fund (L4): opened date, units, cost, NAV, what remains."""
    lots = bundle.model.lots_df
    lots = lots[lots["fund_key"] == key]
    cols = ["open_date", "units", "cost", "nav", "remaining_units", "remaining_cost", "source"]
    return lots[cols].sort_values("open_date", kind="stable").reset_index(drop=True)


def fund_series(bundle: Bundle, key: str) -> pd.DataFrame:
    """L4 holding series (value, net invested), or empty when the fund is not modelled."""
    try:
        s = bundle.model.series(key)
    except Exception:  # noqa: BLE001 - a fund valued from the sheet has no series
        return pd.DataFrame(columns=["date", "value", "invested"])
    return pd.DataFrame({"date": s["date"], "value": s["value"],
                         "invested": s["net_invested_cum"]})  # fmt: skip


def fund_nav(bundle: Bundle, key: str) -> pd.DataFrame:
    h = bundle.model.histories.get(key)
    if h is None or len(h) == 0:
        return pd.DataFrame(columns=["date", "nav"])
    return h[["date", "nav"]].copy()


def fund_trades(bundle: Bundle, key: str) -> pd.DataFrame:
    """Dated purchases and redemptions with the NAV used (for the NAV chart markers)."""
    t = bundle.model.transactions
    t = t[(t["fund_key"] == key) & t["type"].isin(["BUY", "SWITCH_IN", "REDEEM", "SWITCH_OUT"])]
    t = t[t["date"].notna()]
    return pd.DataFrame({"date": t["date"], "nav": t["nav_used"], "amount": t["amount"],
                         "side": t["type"].map(lambda x: "buy" if x in ("BUY", "SWITCH_IN")
                                               else "sell")})  # fmt: skip


def fund_bench_series(bundle: Bundle, key: str) -> pd.DataFrame:
    """The fund's own flows replayed into its index proxy (L5 PME): DataFrame[date, value]."""
    from analytics.benchmark import BenchContext, benchmark_codes, fund_vs_benchmark
    from analytics.common import NavSource

    cache = bundle.extras.setdefault("bench_series", {})
    if key in cache:
        return cache[key]
    out = pd.DataFrame(columns=["date", "value"])
    conn = connect(bundle.db_path)
    try:
        ctx = BenchContext(NavSource(conn, offline=True), benchmark_codes(conn))
        res = fund_vs_benchmark(bundle.model, key, ctx)
        s = res.get("bench_series")
        if isinstance(s, pd.DataFrame) and len(s):
            out = s[["date", "value"]].copy()
    except Exception:  # noqa: BLE001 - shown as "No data"
        _log.info("no benchmark series for one fund", exc_info=True)
    finally:
        conn.close()
    cache[key] = out
    return out


def portfolio_bench_series(bundle: Bundle) -> pd.DataFrame:
    """Portfolio external flows replayed into the Nifty 50 proxy (L5): DataFrame[date, value]."""
    from analytics.benchmark import ReplayError, _portfolio_flows, benchmark_codes, replay
    from analytics.common import NavSource

    if "portfolio_bench" in bundle.extras:
        return bundle.extras["portfolio_bench"]
    out = pd.DataFrame(columns=["date", "value"])
    conn = connect(bundle.db_path)
    try:
        code = benchmark_codes(conn).get("large_cap")
        nav = NavSource(conn, offline=True).series(code) if code else None
        if nav is not None:
            res = replay(_portfolio_flows(bundle.model), nav, bundle.model.as_on)
            out = res.bench_series[["date", "value"]].copy()
    except (ReplayError, Exception):  # noqa: BLE001 - shown as "No data"
        _log.info("no portfolio benchmark series", exc_info=True)
    finally:
        conn.close()
    bundle.extras["portfolio_bench"] = out
    return out


def holding_row(bundle: Bundle, key: str) -> dict[str, Any]:
    return bundle.view.set_index("fund_key").loc[key].to_dict()


def fund_flags(bundle: Bundle, key: str) -> pd.DataFrame:
    f = bundle.res.flags
    return f[f["fund_key"] == key][["code", "severity", "title", "detail"]].reset_index(drop=True)


def sip_health(bundle: Bundle, key: str) -> dict[str, Any] | None:
    r = bundle.res.sip_report
    r = r[r["fund_key"] == key]
    return None if r.empty else r.iloc[0].to_dict()


def exit_load_status(bundle: Bundle, key: str) -> dict[str, Any]:
    """Current exit load over open lots: % (value-weighted), ₹ if sold today, the free date."""
    df = bundle.res.exit_load_df
    df = df[df["fund_key"] == key]
    if df.empty:
        return {"rate": 0.0, "load_value": 0.0, "free_date": None, "lots_under_load": 0}
    under = df[pd.to_numeric(df["rate"], errors="coerce").fillna(0) > 0]
    value = float(pd.to_numeric(df["load_value"], errors="coerce").fillna(0).sum())
    hv = holding_row(bundle, key).get("current_value") or 0.0
    frees = [d for d in under["free_date"] if d is not None and not pd.isna(d)]
    return {"rate": value / float(hv) if hv else 0.0, "load_value": value,
            "free_date": max(frees) if frees else None,
            "lots_under_load": len(under)}  # fmt: skip


def elss_status(bundle: Bundle, key: str) -> pd.DataFrame:
    e = bundle.res.elss
    return e[e["fund_key"] == key].reset_index(drop=True)


def find_fund(bundle: Bundle, text: str) -> str | None:
    """The fund key whose display name contains ``text`` (case ignored), if exactly one."""
    t = text.strip().lower()
    hits = [k for k, n in bundle.names.items() if t in n.lower()]
    return hits[0] if len(hits) == 1 else None


def identifiers(bundle: Bundle) -> set[str]:
    """The L5 identifiers plus the summary sheet's folios and URNs (L2 issue messages quote the
    summary folio, which the ledger-based L5 set does not hold). Values with no digit (labels
    such as "Total") are not identifiers."""
    out = {str(i) for i in bundle.res.identifiers}
    fm = bundle.validation.funds_meta
    extra: set[str] = set()
    if fm is not None:
        for col in ("folio", "urn"):
            if col in fm.columns:
                extra |= {str(v).strip() for v in fm[col].dropna() if str(v).strip()}
    extra = {v for v in extra if any(ch.isdigit() for ch in v)}
    digits = {"".join(ch for ch in v if ch.isdigit()) for v in extra}
    return out | extra | {d for d in digits if len(d) >= 5}


def scrub(text: Any, bundle: Bundle) -> str:
    """``text`` with every identifier (folio, MF Code, fund key) masked to its last 4 digits."""
    if text is None or (not isinstance(text, str) and pd.isna(text)):
        return ""
    rx = bundle.extras.get("_ident_rx")
    if rx is None:
        idents = sorted({i for i in identifiers(bundle) if len(i) >= 4}, key=len, reverse=True)
        rx = (re.compile(r"(?<![\w.])(" + "|".join(map(re.escape, idents)) + r")(?![\w]|\.\d)")
              if idents else False)  # fmt: skip
        bundle.extras["_ident_rx"] = rx
    if not rx:
        return str(text)

    def mask(m: re.Match) -> str:
        digits = "".join(ch for ch in m.group(0) if ch.isdigit())
        return "••••" + digits[-4:] if digits else "••••"

    return rx.sub(mask, str(text))


def issues_frame(bundle: Bundle, severity: list[str] | None = None,
                 codes: list[str] | None = None, masked: bool = True) -> pd.DataFrame:  # fmt: skip
    """L2 issues for display: id, severity, code, fund, sheet rows, message, fix, decision.
    Messages are scrubbed of identifiers (``masked=False`` leaves that to the L8 exporter,
    which masks with its own ``XXXX1234`` style); no cell value outside the schema is shown."""
    df = bundle.validation.issues_df
    if severity:
        df = df[df["severity"].astype(str).isin(severity)]
    if codes:
        df = df[df["code"].isin(codes)]

    def clean(text: Any) -> str:
        return scrub(text, bundle) if masked else ("" if text is None else str(text))

    out = pd.DataFrame({
        "issue_id": df["issue_id"], "severity": df["severity"].astype(str), "code": df["code"],
        "fund": [clean(bundle.names.get(k) or n) for k, n in
                 zip(df["fund_key"], df["fund_name"], strict=True)],
        "sheet_rows": [", ".join(str(r) for r in (rows or [])) for rows in df["src_rows"]],
        "message": [clean(m) for m in df["message"]],
        "fix": df["fix"].astype(str), "decision": df["decision"].astype(str),
    })  # fmt: skip
    return out.reset_index(drop=True)


def match_review(bundle: Bundle) -> pd.DataFrame:
    """L3 match table for display: fund, status, matched scheme, method, scores (no codes)."""
    m = bundle.matches

    def col(name: str) -> pd.Series:
        return m[name] if name in m else pd.Series([None] * len(m), index=m.index)

    return pd.DataFrame({
        "fund": [bundle.names.get(k, "Fund") for k in m["fund_key"]], "status": col("status"),
        "scheme": col("scheme_name"), "method": col("method"),
        "name_score": pd.to_numeric(col("name_score"), errors="coerce").round(0),
        "nav_error_pct": (pd.to_numeric(col("mape"), errors="coerce") * 100).round(2),
    }).reset_index(drop=True)  # fmt: skip


def candidates_of(bundle: Bundle, key: str) -> list[dict[str, Any]]:
    """The L3 candidates (top 3) of one holding."""
    import json

    row = bundle.matches[bundle.matches["fund_key"] == key]
    if row.empty or "candidates" not in row:
        return []
    c = row.iloc[0]["candidates"]
    if isinstance(c, str):
        try:
            c = json.loads(c)
        except ValueError:
            return []
    return [x for x in (c or []) if isinstance(x, dict) and x.get("code")]


def health_counts(bundle: Bundle) -> dict[str, Any]:
    rep = bundle.ingest_report
    sev = bundle.validation.counts.get("by_severity", {})
    st_counts = bundle.matches["status"].value_counts().to_dict()
    t = bundle.validation.clean_transactions
    return {
        "rows_read": rep.get("rows_read"), "rows_kept": rep.get("rows_kept"),
        "rows_fixed": int(t["parse_note"].notna().sum()) if "parse_note" in t else 0,
        "holdings_read": rep.get("holdings"),
        "errors": int(sev.get("ERROR", 0)), "warnings": int(sev.get("WARNING", 0)),
        "infos": int(sev.get("INFO", 0)), "issues": int(bundle.validation.counts.get("total", 0)),
        "matched": int(st_counts.get("MATCHED", 0)),
        "needs_confirmation": int(st_counts.get("NEEDS_CONFIRMATION", 0)),
        "unmatched": int(st_counts.get("UNMATCHED", 0)),
        "in_model": len(bundle.model.holdings),
        "credential_columns": int(rep.get("dropped_credential_columns") or 0),
        "as_on": bundle.res.as_on,
    }  # fmt: skip


def as_on_choice(value: Any) -> Any:
    """``sheet`` | ``latest`` | a date (ISO text from session state)."""
    if value in (None, "sheet", "latest"):
        return value or "sheet"
    d = to_date(value)
    return d if isinstance(d, date) else "sheet"


# ----------------------------------------------------------------------------- explorer
def nav_points(bundle: Bundle, key: str, n: int = 52) -> list[float]:
    """The last year of the fund's NAV, weekly (for a sparkline cell)."""
    h = bundle.model.histories.get(key)
    if h is None or len(h) == 0:
        return []
    s = pd.Series(h["nav"].to_numpy(float), index=pd.to_datetime(h["date"]))
    s = s[s.index >= s.index.max() - pd.Timedelta(days=365)].resample("W").last().dropna()
    return [round(float(v), 4) for v in s.tail(n)]


SORTS = {"Current value": ("current_value", False), "Total gain": ("total_gain", False),
         "XIRR": ("xirr", False), "Volatility": ("volatility", False),
         "Fund name": ("display_name", True)}  # fmt: skip


def explorer_rows(bundle: Bundle, fview: pd.DataFrame, sort: str = "Current value"
                  ) -> tuple[pd.DataFrame, list[str]]:  # fmt: skip
    """(display table, fund keys in the same row order). No key, folio or code columns."""
    col, asc = SORTS.get(sort, SORTS["Current value"])
    v = fview.copy()
    v["_k"] = pd.to_numeric(v[col], errors="coerce") if col != "display_name" else v[col]
    v = v.sort_values(["_k", "display_name"], ascending=[asc, True], na_position="last",
                      kind="stable")  # fmt: skip
    from app.components.fmt import inr, pct

    table = pd.DataFrame({
        "Fund": v["display_name"].to_numpy(), "SEBI category": v["sebi_category"].to_numpy(),
        "AMC": v["amc"].to_numpy(), "Plan": v["plan"].to_numpy(),
        "Status": v["status"].to_numpy(),
        "Invested": [inr(x) for x in v["invested_gross"]],
        "Value": [inr(x) for x in v["current_value"]],
        "Gain": [inr(x) for x in v["total_gain"]],
        "XIRR": [pct(x) for x in v["xirr"]], "Volatility": [pct(x) for x in v["volatility"]],
        "NAV, last year": [nav_points(bundle, k) for k in v["fund_key"]],
        "Flags": v["flag_codes"].to_numpy(),
    })  # fmt: skip
    return table, list(v["fund_key"])


def bubble_frame(fview: pd.DataFrame) -> pd.DataFrame:
    return pd.DataFrame({"name": fview["display_name"], "xirr": fview["xirr"],
                         "volatility": fview["volatility"], "value": fview["current_value"],
                         "category": fview["sebi_category"]})  # fmt: skip


# ----------------------------------------------------------------------------- allocation
def split_display(split_df: pd.DataFrame) -> pd.DataFrame:
    """A split table for display: money in ₹, weight / gain / XIRR in %."""
    from app.components.fmt import money_frame

    out = split_df.rename(columns={"group": "Group", "n_funds": "Funds", "invested": "Invested",
                                   "current_value": "Value", "gain": "Gain",
                                   "gain_pct": "Gain %", "weight": "Weight", "xirr": "XIRR"})  # fmt: skip
    return money_frame(out, money=["Invested", "Value", "Gain"], rates=["Gain %", "Weight",
                                                                       "XIRR"])  # fmt: skip


def sankey_links(fview: pd.DataFrame) -> pd.DataFrame:
    from analytics.allocation import flow_links

    return flow_links(fview)


def money_table(df: pd.DataFrame) -> pd.DataFrame:
    """Sankey / flow rows for display (value in ₹)."""
    from app.components.fmt import money_frame

    return money_frame(df.rename(columns={"source": "From", "target": "To", "value": "Value"}),
                       money=["Value"])  # fmt: skip


# ----------------------------------------------------------------------------- benchmark & costs
def _keys(fview: pd.DataFrame) -> set[str]:
    return set(fview["fund_key"])


def bench_frame(bundle: Bundle, fview: pd.DataFrame) -> pd.DataFrame:
    """L5 fund-vs-index rows of the filtered funds: name, fund_xirr, bench_xirr, alpha_pp."""
    b = bundle.res.benchmark_df
    b = b[b["fund_key"].isin(_keys(fview))]
    return pd.DataFrame({"name": b["fund_key"].map(bundle.names), "fund_xirr": b["fund_xirr"],
                         "bench_xirr": b["bench_xirr"], "alpha_pp": b["alpha_pp"],
                         "proxy": b["proxy_key"]}).reset_index(drop=True)  # fmt: skip


def cost_frame(bundle: Bundle, fview: pd.DataFrame) -> pd.DataFrame:
    c = bundle.res.cost_df
    c = c[c["fund_key"].isin(_keys(fview))]
    return pd.DataFrame({"name": c["fund_key"].map(bundle.names), "account": c["account"],
                         "leak_so_far": c["leak_so_far"], "annual_gap": c["annual_gap"],
                         "leak_10y": c["leak_10y"]}).reset_index(drop=True)  # fmt: skip


def leak_path(bundle: Bundle, fview: pd.DataFrame) -> pd.DataFrame:
    """Year-by-year cumulative leak of the filtered Regular funds (L5 formula, years 0..N):
    value grown at the assumed return minus value grown at that return less the NAV gap,
    SIP included (a blank SIP amount counts as no SIP, as in L5). Year N equals the sum of L5's
    ``leak_10y``."""
    from analytics.common import rate
    from analytics.projections import lumpsum_fv, sip_fv

    a = load_config("settings")["analytics"]
    r, years = float(a["cost_leak_assumed_return"]), int(a["cost_leak_years"])
    c = bundle.res.cost_df
    c = c[c["fund_key"].isin(_keys(fview)) & c["annual_gap"].notna()]
    if c.empty:
        return pd.DataFrame(columns=["year", "leak"])
    h = bundle.model.holdings.set_index("fund_key")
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


def agent_crosstab(bundle: Bundle, fview: pd.DataFrame) -> pd.DataFrame:
    """Account (BM / KB) x plan (Direct / Regular) counts; the L5 table when nothing is
    filtered."""
    if len(fview) == len(bundle.view):
        ct = bundle.res.cost_summary.get("agent_vs_plan")
        if isinstance(ct, pd.DataFrame):
            return ct
    return pd.crosstab(fview["account"].fillna("Unknown"), fview["plan"].fillna("Unknown"))


# ----------------------------------------------------------------------------- tax
def tax_years(bundle: Bundle) -> list[str]:
    return sorted(bundle.res.tax_realised, reverse=True)


def realised_by_fund(bundle: Bundle, fview: pd.DataFrame, fy: str) -> pd.DataFrame:
    """Realised short / long-term gain per fund in ``fy`` (L5 realised_tax rows)."""
    rows = bundle.res.tax_realised[fy]["rows"]
    rows = rows[rows["fund_key"].isin(_keys(fview))]
    if rows.empty:
        return pd.DataFrame(columns=["name", "stcg", "ltcg"])
    g = rows.assign(st=rows["gain"].where(rows["term"] == "ST", 0.0),
                    lt=rows["gain"].where(rows["term"] == "LT", 0.0))  # fmt: skip
    out = g.groupby("fund_key", as_index=False)[["st", "lt"]].sum()
    return pd.DataFrame({"name": out["fund_key"].map(bundle.names), "stcg": out["st"],
                         "ltcg": out["lt"]})  # fmt: skip


def gantt_frame(bundle: Bundle, fview: pd.DataFrame) -> pd.DataFrame:
    t = bundle.res.exit_timeline
    t = t[t["fund_key"].isin(_keys(fview)) & (pd.to_numeric(t["rate"], errors="coerce") > 0)]
    return pd.DataFrame({"name": t["fund_key"].map(bundle.names), "start": t["start"],
                         "end": t["end"], "rate": t["rate"]}).reset_index(drop=True)  # fmt: skip


def elss_table(bundle: Bundle, fview: pd.DataFrame) -> pd.DataFrame:
    e = bundle.res.elss
    e = e[e["fund_key"].isin(_keys(fview))]
    return pd.DataFrame({"Fund": e["fund_key"].map(bundle.names), "Bought": e["open_date"],
                         "Unlocks": e["unlock_date"], "Locked units": e["locked_units"],
                         "Locked value": e["locked_value"]}).reset_index(drop=True)  # fmt: skip


# ----------------------------------------------------------------------------- projections
def scenario_paths(bundle: Bundle, fview: pd.DataFrame, sip: float, years: int,
                   step_up: float) -> tuple[pd.DataFrame, dict[str, Any]]:  # fmt: skip
    """L5 scenario fan for the filtered value: fixed 8 / 12 / 15% and the portfolio's
    historical p10 / p50 / p90 (labelled "from past returns, not a prediction")."""
    from analytics.projections import historical_scenarios, scenario_fan

    value = float(pd.to_numeric(fview["current_value"], errors="coerce").fillna(0).sum())
    rates: list[tuple[str, float]] = [("8% a year", 0.08), ("12% a year", 0.12),
                                      ("15% a year", 0.15)]  # fmt: skip
    twr = bundle.res.portfolio.get("twr_series")
    hist: dict[str, Any] = {}
    if isinstance(twr, pd.DataFrame) and len(twr):
        hist = historical_scenarios(pd.DataFrame({"date": twr["date"], "nav": twr["index"]}), 3)
        for p in ("p10", "p50", "p90"):
            if hist.get(p) is not None:
                rates.append((f"Past {p} ({hist[p] * 100:.1f}%, {hist['label']})", hist[p]))
    frames = []
    for label, r in rates:
        f = scenario_fan(value, sip, years, [r], step_up)
        frames.append(f.assign(label=label))
    return pd.concat(frames, ignore_index=True), {**hist, "value": value}


# ----------------------------------------------------------------------------- SIP calendar
def sip_calendar(bundle: Bundle, fview: pd.DataFrame) -> pd.DataFrame:
    """L5 ``calendar_heatmap`` on the filtered funds' ledger."""
    from types import SimpleNamespace

    from analytics.sip import calendar_heatmap

    if len(fview) == len(bundle.view):
        return bundle.res.sip_calendar
    tx = bundle.model.transactions
    return calendar_heatmap(SimpleNamespace(transactions=tx[tx["fund_key"].isin(_keys(fview))]))


def l2_duplicate_rows(bundle: Bundle) -> list[tuple[str, date]]:
    """(fund_key, date) of every L2 ``DUPLICATE_TXN`` row still in the clean ledger (an accepted
    drop or an undated row has none), in issue order. Shared by the calendar and the export."""
    out: list[tuple[str, date]] = []
    iss = bundle.validation.issues_df
    tx = bundle.validation.clean_transactions
    if iss is None or iss.empty or "txn_id" not in tx.columns:
        return out
    when = dict(zip(tx["txn_id"], tx["date"], strict=True))
    for x in iss[iss["code"] == "DUPLICATE_TXN"].to_dict("records"):
        for t in x["txn_ids"] or []:
            if when.get(t) is not None:
                out.append((x["fund_key"], to_date(when[t])))
    return out


def sip_markers(bundle: Bundle, fview: pd.DataFrame) -> pd.DataFrame:
    """Missed (expected date) and duplicate (actual date) instalments: month, day, kind.

    Duplicates come from L5's SIP reconciliation and from L2 ``DUPLICATE_TXN`` purchase rows
    still in the clean ledger (a holding the summary calls LUMPSUM has no L5 SIP schedule);
    one marker per fund and date."""
    keys = _keys(fview)
    r = bundle.res.sip_recon
    r = r[r["fund_key"].isin(keys)]
    rows = []
    seen: set[tuple[str, date]] = set()
    for key, d in l2_duplicate_rows(bundle):
        if key not in keys or (key, d) in seen:
            continue
        seen.add((key, d))
        rows.append({"month": f"{d:%Y-%m}", "day": d.day, "kind": "duplicate",
                     "date": d, "name": bundle.names.get(key, "Fund")})  # fmt: skip
    for x in r.to_dict("records"):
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
                     "name": bundle.names.get(x["fund_key"], "Fund")})  # fmt: skip
    return pd.DataFrame(rows, columns=["month", "day", "kind", "date", "name"])


def monthly_outflow(cal: pd.DataFrame) -> pd.DataFrame:
    if cal.empty:
        return pd.DataFrame(columns=["month", "amount"])
    return cal.groupby("month", as_index=False)["amount"].sum()


def upcoming_table(bundle: Bundle, fview: pd.DataFrame) -> pd.DataFrame:
    u = bundle.res.upcoming
    u = u[u["fund_key"].isin(_keys(fview))]
    return pd.DataFrame({"Date": u["date"], "Fund": u["fund_key"].map(bundle.names),
                         "Amount": u["amount"], "Note": u["label"]}).reset_index(drop=True)  # fmt: skip


# ----------------------------------------------------------------------------- AI insights
def clusters(bundle: Bundle) -> Any:
    from ai.clustering import cluster_funds

    if "clusters" not in bundle.extras:
        bundle.extras["clusters"] = cluster_funds(bundle.res)
    return bundle.extras["clusters"]


def cluster_table(bundle: Bundle, cr: Any, fview: pd.DataFrame) -> pd.DataFrame:
    keys = _keys(fview)
    rows = [{"Fund": bundle.names.get(k, "Fund"), "Group": lab}
            for k, lab in cr.labels.items() if k in keys]  # fmt: skip
    return pd.DataFrame(rows, columns=["Fund", "Group"]).sort_values(["Group", "Fund"])


def named_corr(bundle: Bundle, cr: Any, fview: pd.DataFrame) -> pd.DataFrame:
    corr = cr.correlation_matrix
    if corr is None or corr.empty:
        return pd.DataFrame()
    keep = [k for k in corr.columns if k in _keys(fview)]
    corr = corr.loc[keep, keep]
    return corr.rename(index=bundle.names, columns=bundle.names)


def flag_cards(bundle: Bundle, fview: pd.DataFrame, codes: tuple[str, ...]) -> pd.DataFrame:
    f = bundle.res.flags
    f = f[f["code"].isin(codes) & (f["fund_key"].isin(_keys(fview)) | f["fund_key"].isna())]
    return f.assign(fund=f["fund_key"].map(bundle.names).fillna("Portfolio"))


def scheme_master(bundle: Bundle) -> pd.DataFrame:
    conn = connect(bundle.db_path)
    try:
        return pd.read_sql_query("SELECT code, name FROM schemes", conn)
    finally:
        conn.close()


def cluster_points(cr: Any, fview: pd.DataFrame) -> pd.DataFrame:
    """The clustering's 2-D projection, restricted to the filtered funds."""
    pts = cr.pca_2d
    if pts is None or len(pts) == 0:
        return pd.DataFrame()
    return pts[pts["fund_key"].isin(_keys(fview))].reset_index(drop=True)


def sip_projection(sip: float, rate: float, years: int, step_up: float, goal: float
                   ) -> tuple[float, float | None]:  # fmt: skip
    """(future value of the SIP, monthly SIP needed for ``goal``) via the L5 projections."""
    from analytics.projections import required_sip, sip_fv

    fv = float(sip_fv(sip, rate, years, step_up))
    need = float(required_sip(goal, rate, years, step_up)) if goal > 0 else None
    return fv, need


def tool_context(bundle: Bundle, cr: Any) -> Any:
    from ai.tools import ToolContext

    return ToolContext(bundle.res, cr)
