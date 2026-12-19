"""Layer-by-layer inspection commands (run from the project root, venv active).

Usage::

    python -m scripts.inspect l0
    python -m scripts.inspect l1 <workbook> [--fund "<name substring>"]
    python -m scripts.inspect l2 <workbook> [--overrides PATH] [--accept ID | --reject ID]
                                 [--offline]
    python -m scripts.inspect l3 <workbook> [--db PATH] [--refresh] [--offline] [--fund TEXT]
    python -m scripts.inspect l3 --scheme "<text>" [--db PATH]
    python -m scripts.inspect nav <workbook> [--store PATH] [--set FUND_KEY NAV [--as-of DATE]]
                                  [--clear FUND_KEY | --clear-all]
    python -m scripts.inspect l4 <workbook> [--as-on latest|sheet|DATE] [--offline] ...
    python -m scripts.inspect l5 <workbook> [--as-on latest|sheet|DATE] [--offline] ...
    python -m scripts.inspect l6 <workbook> [--offline] [--ask "QUESTION"] [--summary] ...

``python -m scripts.inspect <layer> -h`` lists a layer's options. Each subcommand runs one
layer end to end on the workbook you name (a path outside this project folder) and prints a
short report to your terminal; nothing is written except the NAV cache and the files the
options name (decisions, current NAVs, CSV). Without ``--offline``, l3-l6 may download
AMFI / mfapi.in reference data (scheme codes and scheme-name search text only are sent).
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

import pandas as pd

from core.current_nav import (
    clear_manual_nav,
    current_navs,
    default_current_navs_path,
    set_manual_nav,
)
from core.holdings import HOLDING_COLUMNS
from core.utils import (
    PROJECT_ROOT,
    fmt_inr,
    fmt_pct,
    load_config,
    parse_money,
    to_date,
)
from ingest import IngestError
from ingest.pipeline import IngestResult, ingest
from quality.overrides import clear as clear_overrides
from quality.overrides import default_overrides_path, load_overrides, set_decision
from quality.run import ValidationResult, validate
from refdata import RefDataError
from refdata import http as refdata_http
from refdata.amfi import refresh_master
from refdata.benchmarks import resolve_benchmarks, unresolved
from refdata.db import connect
from refdata.matcher import clear_match, load_schemes, match_all, set_match
from refdata.normalize import base_name
from refdata.queries import queries_from_frames

_CONFIG_NAMES: tuple[str, ...] = ("settings", "tax_rules", "benchmarks")
_SAMPLE_DATES: tuple[object, ...] = ("06/04/2025", "6-Apr-25", "2025-04-06", 45753, "n/a")
_SAMPLE_MONEY: tuple[object, ...] = ("₹1,00,000", "Rs. 5,000", "(2,500)", "1.5 cr", "-")
_SAMPLE_INR: tuple[float, ...] = (4930389.51, -1794.91, 12345678.0)


def _cmd_l0(_args: argparse.Namespace) -> int:
    """Demo L0: project root, config loading and the shared parsing/formatting helpers."""
    print("== L0 Foundation ==")
    print(f"Project root : {PROJECT_ROOT}")

    print("\nConfig files:")
    for name in _CONFIG_NAMES:
        cfg = load_config(name)
        keys = ", ".join(list(cfg)[:5])
        print(
            f"  {name:<11} OK  ({len(cfg)} top-level keys: {keys}{', ...' if len(cfg) > 5 else ''})"
        )

    print("\nto_date (day-first, Excel serials):")
    for raw in _SAMPLE_DATES:
        print(f"  {raw!r:<14} -> {to_date(raw)}")

    print("\nparse_money:")
    for raw in _SAMPLE_MONEY:
        print(f"  {raw!r:<14} -> {parse_money(raw)}")

    print("\nfmt_inr / fmt_pct:")
    for amount in _SAMPLE_INR:
        print(f"  {amount:<14} -> {fmt_inr(amount):<18} compact {fmt_inr(amount, compact=True)}")
    print(f"  {0.1407!r:<14} -> {fmt_pct(0.1407)}")

    print("\nL0 OK")
    return 0


def _fmt_date(value: object) -> str:
    return value.strftime("%d-%b-%Y") if hasattr(value, "strftime") else "—"


def _print_switches(df: pd.DataFrame) -> None:
    links = df[df["link_id"].notna()]
    print(f"\nSwitch pairs: {links['link_id'].nunique()}")
    for _link, pair in links.groupby("link_id", sort=True):
        out = pair[pair["type"] == "SWITCH_OUT"].iloc[0]
        into = pair[pair["type"] == "SWITCH_IN"].iloc[0]
        print(
            f"  {out['fund_name_raw'].strip()} -> {into['fund_name_raw'].strip()}: "
            f"{fmt_inr(out['amount'])} ({_fmt_date(out['date'])} -> {_fmt_date(into['date'])})"
        )


def _print_top_invested(df: pd.DataFrame, n: int = 5) -> None:
    flows = df[df["type"].isin(["BUY", "SWITCH_IN"])]
    invested = (-flows.groupby("fund_key")["amount"].sum()).sort_values(ascending=False)
    names = df.groupby("fund_key")["fund_name_raw"].first().str.strip()
    print(f"\nTop {n} holdings by total invested:")
    for key, amount in invested.head(n).items():
        print(f"  {fmt_inr(amount):>16}  {names[key]}")


def _print_fund(df: pd.DataFrame, needle: str) -> None:
    """Drill into one holding; ``needle`` matches the name, the folio or the fund_key."""
    low = needle.lower()
    mask = (
        df["fund_name_raw"].str.lower().str.contains(low, regex=False)
        | df["folio"].fillna("").str.lower().str.contains(low, regex=False)
        | df["fund_key"].str.contains(low, regex=False)
    )
    if not mask.any():
        print(f"\nNo holding matches {needle!r}.")
        return
    keys = df.loc[mask, "fund_key"].unique()
    if len(keys) > 1:
        print(f"\n{len(keys)} holdings match {needle!r}; re-run with a more specific --fund:")
        for key in keys:
            first = df[df["fund_key"] == key].iloc[0]
            print(f"  {first['fund_name_raw'].strip()} | folio {first['folio']} | {key}")
        return
    for key, rows in df[mask].groupby("fund_key", sort=False):
        print(f"\n== {rows['fund_name_raw'].iloc[0].strip()} | folio {rows['folio'].iloc[0]} ==")
        print(f"   fund_key: {key}")
        print(f"   {'date':<12} {'type':<10} {'amount':>16} {'NAV':>9}  {'code_raw':<8} parse_note")
        for _, r in rows.iterrows():
            nav = "—" if pd.isna(r["nav"]) else f"{r['nav']:.2f}"
            kind = r["type"] if isinstance(r["type"], str) else "—"
            code = r["code_raw"] if isinstance(r["code_raw"], str) else "—"
            note = r["parse_note"] if isinstance(r["parse_note"], str) else ""
            print(
                f"   {_fmt_date(r['date']):<12} {kind:<10} {fmt_inr(r['amount']):>16} "
                f"{nav:>9}  {code:<8} {note}"
            )
        buys = rows.loc[rows["type"] == "BUY", "amount"].sum()
        val = rows.loc[rows["type"] == "VALUATION", "amount"]
        print(f"   BUY total : {fmt_inr(-buys)}")
        print(f"   Valuation : {fmt_inr(val.iloc[-1]) if len(val) else '— (no valuation row)'}")


def _print_l1_report(res: IngestResult, source: str) -> None:
    rep, df = res.report, res.transactions
    print("== L1 Ingestion ==")
    print(f"Source       : {Path(source).name}")
    print("Sheets:")
    for name in rep["sheets_seen"]:
        info = rep["sheets"].get(name)
        if info:
            print(
                f"  {name!r:<14} {info['role']:<8} header row {info['header_row']}, "
                f"columns {info['columns']}"
            )
        else:
            print(f"  {name!r:<14} ignored")
    print(f"As-on date   : {_fmt_date(res.as_on_date)}")
    print(f"Holdings     : {rep['holdings']}")
    print(f"Transactions : {rep['rows_kept']} kept of {rep['rows_read']} rows read")
    print("Counts by type: " + ", ".join(f"{k} {v}" for k, v in rep["counts_by_type"].items()))
    _print_switches(df)
    skipped = rep["rows_skipped"]
    print("\nRows skipped : " + (", ".join(f"{k} {v}" for k, v in skipped.items()) or "none"))
    print(
        f"Dropped columns: {rep['dropped_credential_columns']} credential, "
        f"{rep['dropped_unnamed_columns']} unnamed"
    )
    _print_top_invested(df)
    for warning in res.warnings:
        print(f"Warning: {warning}")


def _cmd_l1(args: argparse.Namespace) -> int:
    """Demo L1: ingest a workbook and print detection, counts, switches and top holdings."""
    try:
        res = ingest(args.path)
    except IngestError as exc:
        print(f"Ingestion failed: {exc}")
        return 1
    _print_l1_report(res, args.path)
    if args.fund:
        _print_fund(res.transactions, args.fund)
    return 0


def _short(text: object, width: int = 44) -> str:
    s = " ".join(str(text).split())
    return s if len(s) <= width else s[: width - 1] + "…"


def _invested(df: pd.DataFrame, fund_key: str) -> float:
    rows = df[(df["fund_key"] == fund_key) & df["type"].isin(["BUY", "SWITCH_IN"])]
    return float(-rows["amount"].sum())


def _print_links(res: ValidationResult, txns: pd.DataFrame) -> None:
    names = txns.groupby("fund_key")["fund_name_raw"].first()
    holdings = txns["fund_key"].nunique()
    meta = res.funds_meta
    n_summary = 0 if meta is None else len(meta)
    linked = len(res.links)
    print(
        f"\nLinks: {linked} of {holdings} holdings linked; {holdings - linked} unlinked "
        f"holding(s), {n_summary - linked} unlinked summary row(s)"
    )
    if res.links.empty or meta is None:
        return
    summary_names = meta.set_index("src_row")["name_raw"]
    print("Lowest name scores:")
    for r in res.links.sort_values(["name_score", "fund_key"]).head(5).itertuples(index=False):
        folio = "folio ok" if r.folio_match else "folio differs"
        print(
            f"  {r.name_score:5.1f}  {folio:<13}  {_short(names[r.fund_key], 40)}  <->  "
            f"{_short(summary_names[r.summary_src_row], 40)} (summary row {r.summary_src_row})"
        )


def _print_issues(res: ValidationResult, args: argparse.Namespace) -> None:
    df = res.issues_df
    if args.severity:
        df = df[df["severity"] == args.severity.upper()]
    if args.code:
        df = df[df["code"] == args.code.upper()]
    if args.fund:
        needle = args.fund.lower()
        df = df[
            df["fund_name"].str.lower().str.contains(needle, regex=False)
            | df["fund_key"].str.contains(needle, regex=False)
        ]
    print(f"\nIssues: {len(df)} shown")
    print(f"  {'id':<12}  {'severity':<8}  {'code':<26}  {'fund':<44}  {'fix':<16}  safe  decision")
    for r in df.itertuples(index=False):
        safe = "yes" if r.safe else "no"
        print(
            f"  {r.issue_id:<12}  {r.severity:<8}  {r.code:<26}  {_short(r.fund_name):<44}  "
            f"{r.fix:<16}  {safe:<4}  {r.decision}"
        )
        print(f"      {r.message}")


def _print_l2_report(res: ValidationResult, txns: pd.DataFrame, args: argparse.Namespace) -> None:
    by_sev = res.counts["by_severity"]
    sev = ", ".join(f"{s} {by_sev.get(s, 0)}" for s in ("ERROR", "WARNING", "INFO"))
    print(f"Issues total : {res.counts['total']} ({sev})")
    print("By code:")
    for code, n in res.counts["by_code"].items():
        print(f"  {code:<28} {n}")
    _print_links(res, txns)
    _print_issues(res, args)
    rejected = int((res.issues_df["decision"] == "reject").sum())
    print(
        f"\nDecisions: applied {len(res.applied)}, pending {len(res.pending)}, rejected {rejected}"
    )
    print(f"Clean transactions: {len(res.clean_transactions)} of {len(txns)} rows")


def _cmd_l2(args: argparse.Namespace) -> int:
    """Demo L2: validate a workbook, show issues and links; optionally record a decision."""
    if args.offline and str(args.path).strip().lower().startswith(("http://", "https://")):
        print("Offline: a Google Sheets link needs the network; use a local .xlsx/.xlsm/.csv.")
        return 1
    try:
        ingested = ingest(args.path)
    except IngestError as exc:
        print(f"Ingestion failed: {exc}")
        return 1
    path = Path(args.overrides) if args.overrides else default_overrides_path()
    print("== L2 Validation ==")
    print(f"Source       : {Path(args.path).name}  (as-on {_fmt_date(ingested.as_on_date)})")
    if args.clear:
        clear_overrides(path)
        print(f"Cleared all decisions in {path}")
    print(f"Overrides    : {path} ({len(load_overrides(path))} decision(s))")
    res = validate(ingested, overrides_path=path)
    issue_id = args.accept or args.reject
    if issue_id:
        decision = "accept" if args.accept else "reject"
        issue = next((i for i in res.issues if i.issue_id == issue_id), None)
        if issue is None:
            print(f"Unknown issue id {issue_id!r}; run without --accept/--reject to list ids.")
            return 2
        before = res
        set_decision(path, issue_id, decision)
        res = validate(ingested, overrides_path=path)
        old = before.issues_df.set_index("issue_id").at[issue_id, "decision"]
        new = res.issues_df.set_index("issue_id").at[issue_id, "decision"]
        print(f"\nDecision {issue_id} ({issue.code}, {_short(issue.fund_name)}): {old} -> {new}")
        print(
            f"  clean rows {len(before.clean_transactions)} -> {len(res.clean_transactions)}; "
            f"applied {len(before.applied)} -> {len(res.applied)}; "
            f"pending {len(before.pending)} -> {len(res.pending)}"
        )
        if issue.fund_key:
            print(
                f"  ledger invested of this holding "
                f"{fmt_inr(_invested(before.clean_transactions, issue.fund_key))} -> "
                f"{fmt_inr(_invested(res.clean_transactions, issue.fund_key))}"
            )
        print()
    _print_l2_report(res, ingested.transactions, args)
    return 0


def _master_line(stats: dict) -> str:
    age = stats.get("age_hours")
    age_text = "never" if age is None else f"{age:.1f} h"
    flag = "  ** STALE (offline / download failed): using cached data **" if stats["stale"] else ""
    bad = stats.get("malformed") or 0
    return (
        f"Master       : {stats['schemes']:,} active schemes, {stats['amcs']} AMCs, latest NAV "
        f"{_fmt_date(stats['latest_nav_date'])}, cache age {age_text}, "
        f"{'downloaded' if stats['downloaded'] else 'from cache'}"
        f"{f', {bad} malformed lines skipped' if bad else ''}{flag}"
    )


def _txt(value: object) -> str:
    return "—" if value is None or (isinstance(value, float) and pd.isna(value)) else str(value)


def _mape_text(value: object) -> str:
    return "—" if value is None or pd.isna(value) else f"{float(value) * 100:.3f}"


def _print_scheme_search(conn: object, text: str) -> None:
    from rapidfuzz import fuzz

    schemes = load_schemes(conn)
    target = base_name(text)
    schemes["score"] = [fuzz.token_set_ratio(target, b) for b in schemes["base"]]
    top = schemes.sort_values(["score", "active"], ascending=False).head(10)
    print(f"\nTop {len(top)} master matches for {text!r}:")
    print(f"  {'Score':>5}  {'Code':<7} {'Plan':<7} {'Option':<6} {'Act':<3} Name")
    for r in top.itertuples():
        print(f"  {r.score:>5.0f}  {r.code:<7} {r.plan:<7} {r.option:<6} {r.active:<3} {r.name}")


def _print_l3_matches(df: pd.DataFrame, names: dict[str, str], needle: str | None) -> None:
    view = df
    if needle:
        low = needle.lower()
        view = df[[low in k.lower() or low in names.get(k, "").lower() for k in df["fund_key"]]]
    print(f"\nHoldings ({len(view)} of {len(df)}):")
    print(f"  {'Fund':<34} {'Code':<7} {'AMFI name':<46} {'Plan':<7} {'Option':<6} "
          f"{'SEBI category':<22} {'Method':<20} {'MAPE %':>7} {'Pts':>3}  Status")  # fmt: skip
    for r in view.itertuples():
        print(
            f"  {_short(names.get(r.fund_key, r.fund_key), 34):<34} {_txt(r.code):<7} "
            f"{_short(_txt(r.scheme_name), 46):<46} {_txt(r.plan):<7} {_txt(r.option):<6} "
            f"{_short(_txt(r.sebi_category), 22):<22} {r.method:<20} {_mape_text(r.mape):>7} "
            f"{int(r.n_points or 0):>3}  {r.status}"
        )


def _print_l3_summary(df: pd.DataFrame, names: dict[str, str], bench: dict) -> None:
    print("\nBy status : " + ", ".join(f"{k} {v}" for k, v in df["status"].value_counts().items()))
    print("By method : " + ", ".join(f"{k} {v}" for k, v in df["method"].value_counts().items()))
    print("\nBenchmarks:")
    for cat, code in bench.items():
        print(f"  {cat:<14} {code or 'UNRESOLVED'}")
    if unresolved(bench):
        print(f"  Unresolved: {', '.join(unresolved(bench))}")
    worst = df[df["mape"].notna()].sort_values("mape", ascending=False).head(5)
    print("\nWorst NAV fit (MAPE %):")
    for r in worst.itertuples():
        print(f"  {_mape_text(r.mape):>7}  {_short(names.get(r.fund_key, r.fund_key), 50)}"
              f"  -> {_txt(r.code)}")  # fmt: skip
    pending = df[df["status"] != "MATCHED"]
    print(f"\nNeeds confirmation / unmatched: {len(pending)}")
    for r in pending.itertuples():
        print(f"  {r.status} ({r.method}): {names.get(r.fund_key, r.fund_key)}")
        print(f"    fund_key {r.fund_key}")
        for c in r.candidates or []:
            print(f"    candidate {c['code']:<7} score {c['name_score']:>5.1f}  MAPE "
                  f"{_mape_text(c['mape']):>7}  {c['scheme_name']}")  # fmt: skip


def _cmd_l3(args: argparse.Namespace) -> int:
    """Demo L3: scheme master, NAV cache, scheme matching and benchmarks."""
    started = time.perf_counter()
    refdata_http.set_offline(bool(args.offline))
    try:
        conn = connect(args.db)
    except Exception as exc:  # noqa: BLE001 - shown to the user
        print(f"Cannot open the cache database: {exc}")
        return 1
    try:
        print("== L3 Reference data ==")
        print(f"Cache        : {Path(args.db) if args.db else 'settings cache_db_path'}"
              f"{'  (offline mode)' if args.offline else ''}")  # fmt: skip
        try:
            stats = refresh_master(conn, force=args.refresh)
        except RefDataError as exc:
            print(f"Reference data unavailable: {exc}")
            return 1
        print(_master_line(stats))
        if args.scheme:
            _print_scheme_search(conn, args.scheme)
            return 0
        if not args.path:
            print("Give a workbook path (or --scheme TEXT).")
            return 2
        try:
            ingested = ingest(args.path)
        except IngestError as exc:
            print(f"Ingestion failed: {exc}")
            return 1
        ov = Path(args.overrides) if args.overrides else default_overrides_path()
        val = validate(ingested, overrides_path=ov)
        queries = queries_from_frames(val.clean_transactions, val.funds_meta, val.links)
        names = {q.fund_key: q.name for q in queries}
        if args.clear_match:
            print(f"Cleared match for {args.clear_match}: {clear_match(args.clear_match, conn)}")
        if args.set_match:
            key, code = args.set_match
            if key not in names:
                print(f"Unknown fund_key {key!r}.")
                return 2
            try:
                res = set_match(key, code, conn)
            except RefDataError as exc:
                print(str(exc))
                return 2
            print(f"Set match {key} -> {res.code} ({res.scheme_name})")
        print(f"Source       : {Path(args.path).name}  (as-on {_fmt_date(ingested.as_on_date)}), "
              f"{len(queries)} holdings queried")  # fmt: skip
        df = match_all(queries, conn, refresh=args.refresh)
        bench = resolve_benchmarks(conn)
        stale, missing = df.attrs.get("stale_codes", []), df.attrs.get("unavailable", [])
        print(f"NAV downloads: {df.attrs.get('downloaded', 0)}")
        if stale:
            print(f"  ** STALE: refresh failed, cached NAVs used for {len(stale)} scheme(s) **")
        if missing:
            print(f"  NAV history unavailable (not cached, download failed): {', '.join(missing)}")
        if df.attrs.get("searched"):
            print(f"  Scheme search used for: {', '.join(df.attrs['searched'])}")
        _print_l3_matches(df, names, args.fund)
        _print_l3_summary(df, names, bench)
        print(f"\nElapsed {time.perf_counter() - started:.1f} s")
        return 0
    finally:
        conn.close()
        refdata_http.set_offline(False)


def _cmd_nav(args: argparse.Namespace) -> int:
    """Current NAVs entered by the user (manual store, else the workbook's valuation row).

    No NAV is fetched from AMFI. Current Value = Units Held x this NAV (units: L4 core model).
    """
    try:
        ingested = ingest(args.path)
    except IngestError as exc:
        print(f"Ingestion failed: {exc}")
        return 1
    store = Path(args.store) if args.store else default_current_navs_path()
    keys = set(ingested.transactions["fund_key"])
    try:
        if args.set:
            key, nav = args.set
            if key not in keys:
                print(f"Unknown fund_key {key!r}.")
                return 2
            set_manual_nav(store, key, nav, args.as_of)
            print(f"Set current NAV of {key} to {nav}")
    except ValueError as exc:
        print(f"Not saved: {exc}")
        return 2
    if args.clear:
        print(f"Cleared manual NAV of {args.clear}: {clear_manual_nav(store, args.clear)}")
    if args.clear_all:
        print(f"Cleared all manual NAVs: {clear_manual_nav(store)}")
    navs = current_navs(ingested.transactions, store)
    names = ingested.transactions.groupby("fund_key", sort=False)["fund_name_raw"].first()
    print("== Current NAVs (entered by you; never fetched or checked against AMFI) ==")
    print(f"Store        : {store}")
    print(f"  {'Fund':<44} {'Current NAV':>12}  {'As of':<11} Source")
    for r in navs.itertuples():
        nav = "—" if r.current_nav is None else f"{r.current_nav:,.4f}"
        print(f"  {_short(names.get(r.fund_key, r.fund_key), 44):<44} {nav:>12}  "
              f"{_fmt_date(r.nav_as_of):<11} {r.nav_source or 'MISSING: enter with --set'}")  # fmt: skip
    counts = navs["nav_source"].fillna("missing").value_counts().to_dict()
    print("\nBy source: " + ", ".join(f"{k} {v}" for k, v in counts.items()))
    print("Current Value = Units Held x Current NAV (units held come from the L4 core model).")
    return 0


_COMMANDS: dict[str, tuple[Callable[[argparse.Namespace], int], str]] = {
    "l0": (_cmd_l0, "Foundation: config loading and shared utilities"),
    "l1": (_cmd_l1, "Ingestion: workbook -> transactions, funds meta and report"),
    "l2": (_cmd_l2, "Validation: issues, links and decisions"),
    "l3": (_cmd_l3, "Reference data: AMFI master, NAV cache, scheme matching, benchmarks"),
    "nav": (_cmd_nav, "Current NAVs entered by the user (view, set, clear)"),
}


def _as_on_arg(text: str | None) -> Any:
    """``latest`` (default), ``sheet``, or a date. Raises ValueError on a bad date."""
    if text in (None, "latest", "sheet"):
        return text or "latest"
    parsed = to_date(text)
    if parsed is None:
        raise ValueError(f"not a date: {text!r}")
    return parsed


def _print_totals(model: Any) -> None:
    t = model.totals
    rows = [
        ("Invested (gross, external)", t["external_invested"]),
        ("Withdrawn (gross, external)", t["external_withdrawn"]),
        ("Switched in (sum)", t["switched_in"]),
        ("Switched out (sum)", t["switched_out"]),
        ("Cost of holdings", t["cost_of_holding"]),
        ("Current value", t["current_value"]),
        ("Realised gain", t["realised"]),
        ("Unrealised gain", t["unrealised"]),
        ("Total gain", t["total_gain"]),
    ]
    for label, value in rows:
        print(f"  {label:<28}{fmt_inr(value):>20}")
    print(f"  Holdings: {t['n_active']} active, {t['n_exited']} exited; "
          f"sheet-valued {t['n_sheet_valued']}, no value {t['n_missing_value']}")  # fmt: skip


def _print_holdings(model: Any) -> None:
    cols = ["short_name", "status", "units_held", "cost_of_holding", "current_value",
            "total_gain", "nav_source", "value_source"]  # fmt: skip
    df = model.holdings[cols].copy()
    print(df.to_string(index=False, float_format=lambda x: f"{x:,.2f}",
                       max_colwidth=34))  # fmt: skip


def _select(model: Any, text: str | None) -> list[str]:
    """Fund keys whose key or short name contains ``text`` (case ignored); all when None."""
    if not text:
        return list(model.holdings["fund_key"])
    needle = text.lower()
    hold = model.holdings
    mask = hold["fund_key"].str.lower().str.contains(needle, regex=False) | hold[
        "short_name"].fillna("").str.lower().str.contains(needle, regex=False)  # fmt: skip
    return list(hold.loc[mask, "fund_key"])


def _write_csv(model: Any, outdir: Path) -> int:
    """Write the model tables as CSV. Refuses a folder inside the repo unless it is under data/."""
    from core.timeseries import portfolio_series

    root = PROJECT_ROOT.resolve()
    out = outdir.resolve()
    data_dir = (root / "data").resolve()
    inside_repo = out == root or root in out.parents
    if inside_repo and not (out == data_dir or data_dir in out.parents):
        print("Refusing to write CSV files inside the repository (only under data/).")
        return 2
    out.mkdir(parents=True, exist_ok=True)
    tables = {
        "holdings.csv": model.holdings,
        "lots.csv": model.lots_df,
        "sales.csv": model.sales_df,
        "transactions.csv": model.transactions,
        "portfolio_series.csv": portfolio_series(model),
        "warnings.csv": model.warnings_df,
    }
    for name, df in tables.items():
        df.to_csv(out / name, index=False)
        print(f"  wrote {out / name} ({len(df)} rows)")
    return 0


def _cmd_l4(args: argparse.Namespace) -> int:
    """Demo L4: units, FIFO lots, holdings, cash flows and the daily series (see CLAUDE.md)."""
    from core.model import build_portfolio
    from core.models import ModelError
    from core.timeseries import holding_series, portfolio_series

    started = time.perf_counter()
    refdata_http.set_offline(bool(args.offline))
    try:
        as_on = _as_on_arg(args.as_on)
    except ValueError as exc:
        print(f"Bad --as-on: {exc}")
        return 2
    try:
        conn = connect()
    except Exception as exc:  # noqa: BLE001 - shown to the user
        print(f"Cannot open the cache database: {exc}")
        return 1
    try:
        try:
            ingested = ingest(args.path)
        except IngestError as exc:
            print(f"Ingestion failed: {exc}")
            return 1
        ov = Path(args.overrides) if args.overrides else default_overrides_path()
        val = validate(ingested, overrides_path=ov)
        queries = queries_from_frames(val.clean_transactions, val.funds_meta, val.links)
        try:
            matches = match_all(queries, conn)
            model = build_portfolio(val, matches, db=conn, as_on=as_on, offline=args.offline)
        except (RefDataError, ModelError) as exc:
            print(f"Model failed: {exc}")
            return 1
        print("== L4 Core model ==")
        print(f"As on        : {model.as_on.isoformat()} ({model.as_on_mode})"
              f"{'  (offline)' if args.offline else ''}")  # fmt: skip
        for note in model.notes:
            print(f"Note         : {note}")
        _print_totals(model)
        if args.fund or not (args.lots or args.sales or args.series or args.warnings or args.csv):
            if args.fund:
                _print_fund_detail(model, _select(model, args.fund))
            else:
                print("\nHoldings:")
                _print_holdings(model)
        if args.lots:
            cols = ["fund_key", "lot_id", "open_date", "units", "cost", "nav", "source",
                    "remaining_units", "remaining_cost"]  # fmt: skip
            _print_table(model.lots_df, cols, _select(model, args.fund), "Lots")
        if args.sales:
            cols = ["fund_key", "lot_id", "open_date", "sale_date", "units", "cost", "proceeds",
                    "gain", "holding_days", "kind"]  # fmt: skip
            _print_table(model.sales_df, cols, _select(model, args.fund), "Sales")
        if args.series:
            _print_series(model, args.fund, holding_series, portfolio_series)
        if args.warnings:
            print(f"\nWarnings ({len(model.warnings_df)}):")
            print(model.warnings_df.to_string(index=False, max_colwidth=90)
                  if len(model.warnings_df) else "  none")  # fmt: skip
        if args.csv:
            print("\nCSV export:")
            if _write_csv(model, Path(args.csv)) != 0:
                return 2
        print(f"\nDone in {time.perf_counter() - started:.1f}s")
        return 0
    finally:
        conn.close()


def _print_fund_detail(model: Any, keys: list[str]) -> None:
    for key in keys:
        row = model.holdings.loc[model.holdings["fund_key"] == key].iloc[0]
        print(f"\n{row['name']}  [{row['code']}]")
        for col in HOLDING_COLUMNS:
            print(f"  {col:<20} {row[col]}")


def _print_table(df: Any, cols: list[str], keys: list[str], title: str) -> None:
    part = df.loc[df["fund_key"].isin(keys), cols] if len(df) else df
    print(f"\n{title} ({len(part)} rows):")
    print(
        part.to_string(index=False, float_format=lambda x: f"{x:,.3f}") if len(part) else "  none"
    )


def _print_series(model: Any, text: str | None, holding_fn: Any, portfolio_fn: Any) -> None:
    keys = _select(model, text)
    if text and len(keys) == 1:
        try:
            df = holding_fn(model, keys[0])
        except Exception as exc:  # noqa: BLE001 - a holding without a model has no series
            print(f"\nSeries: {exc}")
            return
        print("\nHolding series (last 5 business days):")
    else:
        df = portfolio_fn(model)
        print("\nPortfolio series (last 5 business days):")
    print(df.tail(5).to_string(index=False, float_format=lambda x: f"{x:,.2f}"))


_COMMANDS["l4"] = (_cmd_l4, "Core model: units, FIFO lots, holdings, cash flows, time series")


def _pct(v: Any) -> str:
    return fmt_pct(v) if v is not None else "—"


def _write_l5_csv(res: Any, outdir: Path) -> int:
    """Write the L5 tables as CSV (same folder rule as the L4 export)."""
    root = PROJECT_ROOT.resolve()
    out = outdir.resolve()
    data_dir = (root / "data").resolve()
    inside_repo = out == root or root in out.parents
    if inside_repo and not (out == data_dir or data_dir in out.parents):
        print("Refusing to write CSV files inside the repository (only under data/).")
        return 2
    out.mkdir(parents=True, exist_ok=True)
    tables = {"fund_metrics.csv": res.fund_metrics, "benchmark.csv": res.benchmark_df,
              "costs.csv": res.cost_df, "exit_loads.csv": res.exit_load_df,
              "elss.csv": res.elss, "sip_report.csv": res.sip_report,
              "sip_recon.csv": res.sip_recon, "upcoming.csv": res.upcoming,
              "flags.csv": res.flags, "warnings.csv": res.warnings,
              "tax_unrealised_buckets.csv": res.tax_unrealised.get("buckets"),
              "harvest.csv": res.harvest.get("rows")}  # fmt: skip
    for fy, t in res.tax_realised.items():
        tables[f"tax_realised_{fy}.csv"] = t["buckets"]
    for dim, df in res.splits.items():
        tables[f"split_{dim}.csv"] = df
    for name, df in tables.items():
        if df is None:
            continue
        df.to_csv(out / name, index=False)
        print(f"  wrote {out / name} ({len(df)} rows)")
    return 0


def _cmd_l5(args: argparse.Namespace) -> int:
    """Demo L5: analytics on the L4 model (returns, risk, benchmark, costs, tax, flags, SIP)."""
    from analytics.run import analyze
    from core.model import build_portfolio
    from core.models import ModelError

    started = time.perf_counter()
    refdata_http.set_offline(bool(args.offline))
    try:
        as_on = _as_on_arg(args.as_on)
    except ValueError as exc:
        print(f"Bad --as-on: {exc}")
        return 2
    try:
        conn = connect()
    except Exception as exc:  # noqa: BLE001 - shown to the user
        print(f"Cannot open the cache database: {exc}")
        return 1
    try:
        try:
            ingested = ingest(args.path)
        except IngestError as exc:
            print(f"Ingestion failed: {exc}")
            return 1
        ov = Path(args.overrides) if args.overrides else default_overrides_path()
        val = validate(ingested, overrides_path=ov)
        queries = queries_from_frames(val.clean_transactions, val.funds_meta, val.links)
        try:
            matches = match_all(queries, conn)
            model = build_portfolio(val, matches, db=conn, as_on=as_on, offline=args.offline)
        except (RefDataError, ModelError) as exc:
            print(f"Model failed: {exc}")
            return 1
        res = analyze(model, db=conn, offline=args.offline)
        p = res.portfolio
        print("== L5 Analytics ==")
        print(
            f"As on        : {res.as_on.isoformat()} ({model.as_on_mode})"
            f"{'  (offline)' if args.offline else ''}   tax rules {res.rules_version}"
        )
        print(f"Value        : {fmt_inr(p['current_value'])}   gain {fmt_inr(p['total_gain'])}")
        print(f"XIRR         : {_pct(p['xirr'])}   TWR (ann.) {_pct(p['twr_annualised'])}")
        vs = p.get("vs_nifty50") or {}
        print(
            f"vs Nifty 50  : bench XIRR {_pct(vs.get('bench_xirr'))}   "
            f"difference {_pct(vs.get('alpha_pp'))}"
        )
        risk = p.get("risk") or {}
        print(
            f"Risk (3y)    : vol {_pct(risk.get('volatility'))}   "
            f"max drawdown {_pct(risk.get('max_drawdown'))}"
        )
        print(
            f"Cost leak    : {fmt_inr(p['cost_leak_total'])} so far (estimate)   "
            f"SIP outflow {fmt_inr(p['monthly_sip_outflow'])}/month"
        )
        keys = _select(model, args.fund)
        fm = res.fund_metrics[res.fund_metrics["fund_key"].isin(keys)]
        show_all = not (args.flags or args.tax or args.sip or args.costs or args.warnings
                        or args.split or args.csv)  # fmt: skip
        if show_all or args.fund:
            print(f"\nFunds ({len(fm)}):")
            for r in fm.to_dict("records"):
                print(
                    f"  {str(r['name'])[:38]:<38} xirr {_pct(r['xirr']):>8}  "
                    f"bench {_pct(r['bench_xirr']):>8}  vol {_pct(r['volatility']):>7}  "
                    f"{r['proxy_key'] or '-'}"
                )
        if show_all or args.flags:
            print(f"\nFlags ({len(res.flags)}):")
            for r in res.flags.to_dict("records"):
                print(f"  [{r['severity'][0]}] {r['code']:<22} {r['title']}: {r['detail']}")
        if args.tax:
            for fy, t in res.tax_realised.items():
                print(f"\nRealised FY {fy} (estimate): tax {fmt_inr(t['est_tax'])}")
                print(t["buckets"].to_string(index=False) if len(t["buckets"]) else "  none")
            ut = res.tax_unrealised
            print(
                f"\nIf all sold at as-on (estimate): ST {fmt_inr(ut.get('st_gain'))}  "
                f"LT {fmt_inr(ut.get('lt_gain'))}  tax {fmt_inr(ut.get('est_tax'))}"
            )
            h = res.harvest
            print(
                f"LTCG headroom FY {h.get('fy')}: {fmt_inr(h.get('headroom'))} ({h.get('label')})"
            )
        if args.sip:
            print("\nSIP report:")
            print(res.sip_report.to_string(index=False) if len(res.sip_report) else "  none")
            print("\nUpcoming (projected):")
            print(res.upcoming.to_string(index=False) if len(res.upcoming) else "  none")
        if args.costs:
            print("\nRegular-plan cost leak (estimate):")
            cols = ["name", "regular_code", "direct_code", "leak_so_far", "annual_gap", "leak_10y"]
            print(res.cost_df[cols].to_string(index=False) if len(res.cost_df) else "  none")
        if args.split:
            df = res.splits.get(args.split)
            print(f"\nSplit by {args.split}:")
            print(df.to_string(index=False) if df is not None and len(df) else "  none")
        if args.warnings:
            print(f"\nWarnings ({len(res.warnings)}):")
            print(res.warnings.to_string(index=False, max_colwidth=90)
                  if len(res.warnings) else "  none")  # fmt: skip
        if args.csv:
            print("\nCSV export:")
            if _write_l5_csv(res, Path(args.csv)) != 0:
                return 2
        print(f"\nDone in {time.perf_counter() - started:.1f}s")
        return 0
    finally:
        conn.close()


_COMMANDS["l5"] = (_cmd_l5, "Analytics: returns, risk, benchmark, costs, tax, flags, SIP")


def _write_l6_csv(rows: dict[str, Any], outdir: Path) -> int:
    """Write the L6 tables as CSV (same folder rule as the L4 / L5 exports)."""
    root = PROJECT_ROOT.resolve()
    out = outdir.resolve()
    data_dir = (root / "data").resolve()
    inside_repo = out == root or root in out.parents
    if inside_repo and not (out == data_dir or data_dir in out.parents):
        print("Refusing to write CSV files inside the repository (only under data/).")
        return 2
    out.mkdir(parents=True, exist_ok=True)
    for name, df in rows.items():
        df.to_csv(out / name, index=False)
        print(f"  wrote {out / name} ({len(df)} rows)")
    return 0


def _cmd_l6(args: argparse.Namespace) -> int:
    """Demo L6: AI features (provider status, Q&A, summary, clustering, cleanup, payload)."""
    from ai.cleanup import propose_exit_load_parses, propose_name_matches
    from ai.clustering import cluster_funds
    from ai.facts import build_facts, display_names
    from ai.privacy import assert_no_identifiers, preview_payload
    from ai.provider import get_provider
    from ai.qa import answer_question
    from ai.summary import monthly_summary
    from ai.tools import TOOL_NAMES, ToolContext
    from analytics.run import analyze
    from core.model import build_portfolio
    from core.models import ModelError

    started = time.perf_counter()
    refdata_http.set_offline(bool(args.offline))
    try:
        as_on = _as_on_arg(args.as_on)
    except ValueError as exc:
        print(f"Bad --as-on: {exc}")
        return 2
    try:
        conn = connect()
    except Exception as exc:  # noqa: BLE001 - shown to the user
        print(f"Cannot open the cache database: {exc}")
        return 1
    try:
        try:
            ingested = ingest(args.path)
        except IngestError as exc:
            print(f"Ingestion failed: {exc}")
            return 1
        ov = Path(args.overrides) if args.overrides else default_overrides_path()
        val = validate(ingested, overrides_path=ov)
        queries = queries_from_frames(val.clean_transactions, val.funds_meta, val.links)
        try:
            matches = match_all(queries, conn)
            model = build_portfolio(val, matches, db=conn, as_on=as_on, offline=args.offline)
        except (RefDataError, ModelError) as exc:
            print(f"Model failed: {exc}")
            return 1
        res = analyze(model, db=conn, offline=args.offline)
        cfg = {"ai": {"provider": args.provider}} if args.provider else None
        provider = get_provider(cfg)
        names = display_names(res.holdings)
        print("== L6 AI ==")
        print(f"As on        : {res.as_on.isoformat()} ({model.as_on_mode})")
        print(f"Provider     : {provider.name} ({provider.reason})")
        print(f"Tools        : {len(TOOL_NAMES)} ({', '.join(TOOL_NAMES)})")
        clusters = cluster_funds(res, cfg)
        ctx = ToolContext(res, clusters, cfg)
        tables: dict[str, Any] = {}
        default = not (args.ask or args.summary is not None or args.cluster or args.cleanup
                       or args.preview_payload or args.csv)  # fmt: skip
        if default or args.cluster or args.csv:
            sil = "—" if clusters.silhouette is None else f"{clusters.silhouette:.3f}"
            print(
                f"\nClusters     : {clusters.n_clusters} (silhouette {sil}), "
                f"{len(clusters.labels)} funds clustered, {len(clusters.excluded)} excluded"
            )
            for note in clusters.notes:
                print(f"  note: {note}")
            if args.cluster:
                for key, label in sorted(
                    clusters.labels.items(), key=lambda x: (x[1], names[x[0]])
                ):
                    print(f"  {label:<36} {names[key][:60]}")
                for key, why in clusters.excluded.items():
                    print(f"  {'(excluded)':<36} {names.get(key, '?')[:60]}: {why}")
                if len(clusters.medians):
                    print("\nCluster medians (rates as decimals):")
                    print(
                        clusters.medians.to_string(index=False, float_format=lambda x: f"{x:.4f}")
                    )
            tables["clusters.csv"] = pd.DataFrame(
                [{"fund": names[k], "cluster": v} for k, v in clusters.labels.items()]
            )
        if args.ask:
            ans = answer_question(args.ask, res, provider, cfg, ctx)
            print(f"\nQ: {args.ask}\nA: {ans.text}")
            print(
                f"source={ans.source} verified={ans.verified}{f' note={ans.note}' if ans.note else ''}"
            )
            for t in ans.tool_trace:
                print(f"  tool {t['tool']} {json.dumps(t.get('args'), default=str)}")
        if args.summary is not None:
            open_issues = len(val.pending)
            s = monthly_summary(res, provider, cfg, args.summary or None, open_issues=open_issues)
            print(
                f"\n{s.text}\n(source={s.source} verified={s.verified}"
                f"{f' note={s.note}' if s.note else ''})"
            )
            tables["summary.csv"] = pd.DataFrame([{"section": k, "text": v}
                                                  for k, v in s.sections.items()])  # fmt: skip
        if args.cleanup:
            schemes = pd.read_sql_query("SELECT code, name FROM schemes", conn)
            props = propose_name_matches(matches, schemes, provider, cfg, names, res)
            unparsed = res.warnings.loc[res.warnings["code"] == "EXIT_LOAD_UNPARSED", "fund_key"]
            hold = res.holdings.set_index("fund_key")
            texts = [(k, str(hold.at[k, "exit_load_text"])) for k in unparsed if k in hold.index]
            props += propose_exit_load_parses(texts, provider, res)
            print(f"\nCleanup proposals ({len(props)}); none applied:")
            for p in props:
                target = p.candidate_name or json.dumps(p.rule)
                print(
                    f"  [{p.kind}/{p.source}] {names.get(p.fund_key, '?')[:50]} -> {target} "
                    f"({p.reason})"
                )
            print(
                f"  name matches needing a decision: "
                f"{int(matches['status'].isin(['NEEDS_CONFIRMATION', 'UNMATCHED']).sum())}; "
                f"unread exit-load texts: {len(texts)}"
            )
            print("  not applied: use ai.cleanup.apply_proposal to accept one")
        if args.preview_payload:
            facts = build_facts(res, "full")
            text = preview_payload(facts)
            assert_no_identifiers(text, res)
            print(f"\nPayload preview ({len(text.encode('utf-8'))} bytes; no call made):")
            print(text)
        if args.csv:
            print("\nCSV export:")
            if _write_l6_csv(tables, Path(args.csv)) != 0:
                return 2
        print(f"\nDone in {time.perf_counter() - started:.1f}s")
        return 0
    finally:
        conn.close()


_COMMANDS["l6"] = (_cmd_l6, "AI: provider status, Q&A, monthly summary, clusters, cleanup")


def build_parser() -> argparse.ArgumentParser:
    """Build the argument parser with one subcommand per implemented layer."""
    parser = argparse.ArgumentParser(prog="python -m scripts.inspect", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True, metavar="LAYER")
    for name, (func, help_text) in _COMMANDS.items():
        cmd = sub.add_parser(name, help=help_text)
        cmd.set_defaults(func=func)
        if name == "l1":
            cmd.add_argument("path", help="workbook path (.xlsx/.xlsm/.csv) or Google Sheets URL")
            cmd.add_argument("--fund", help="show the rows of holdings whose name contains this")
        if name == "l2":
            cmd.add_argument("path", help="workbook path (.xlsx/.xlsm/.csv) or Google Sheets URL")
            cmd.add_argument("--severity", choices=["error", "warning", "info"], type=str.lower)
            cmd.add_argument("--code", help="show only this issue code")
            cmd.add_argument("--fund", help="show only issues whose fund name/key contains this")
            cmd.add_argument(
                "--overrides", help="decisions file (default: settings overrides_path)"
            )
            group = cmd.add_mutually_exclusive_group()
            group.add_argument("--accept", metavar="ISSUE_ID", help="accept an issue's fix")
            group.add_argument("--reject", metavar="ISSUE_ID", help="reject an issue's fix")
            cmd.add_argument("--clear", action="store_true", help="forget all decisions first")
            cmd.add_argument(
                "--offline",
                action="store_true",
                help="no network: refuse a Google Sheets link (L2 itself never downloads)",
            )
        if name == "l3":
            cmd.add_argument("path", nargs="?", help="workbook path (omit with --scheme)")
            cmd.add_argument("--db", help="cache database (default: settings cache_db_path)")
            cmd.add_argument("--overrides", help="L2 decisions file (read only)")
            cmd.add_argument("--refresh", action="store_true", help="re-download everything")
            cmd.add_argument("--offline", action="store_true", help="no network; cache only")
            cmd.add_argument("--fund", help="show only holdings whose name/key contains this")
            cmd.add_argument("--scheme", help="search the scheme master for this text")
            cmd.add_argument("--set-match", nargs=2, metavar=("FUND_KEY", "CODE"))
            cmd.add_argument("--clear-match", metavar="FUND_KEY")
        if name == "nav":
            cmd.add_argument("path", help="workbook path (.xlsx/.xlsm/.csv) or Google Sheets URL")
            cmd.add_argument(
                "--store", help="current-NAV file (default: settings current_navs_path)"
            )
            cmd.add_argument("--set", nargs=2, metavar=("FUND_KEY", "NAV"))
            cmd.add_argument("--as-of", help="date of the NAV you enter (default today)")
            group = cmd.add_mutually_exclusive_group()
            group.add_argument("--clear", metavar="FUND_KEY", help="forget one manual NAV")
            group.add_argument("--clear-all", action="store_true", help="forget all manual NAVs")
        if name == "l4":
            cmd.add_argument("path", help="workbook path (.xlsx/.xlsm/.csv) or Google Sheets URL")
            cmd.add_argument("--as-on", help="latest (default), sheet, or a date YYYY-MM-DD")
            cmd.add_argument("--fund", help="only this holding (key or name text)")
            cmd.add_argument("--lots", action="store_true", help="show FIFO lots")
            cmd.add_argument("--sales", action="store_true", help="show sales")
            cmd.add_argument("--series", action="store_true", help="show the last daily rows")
            cmd.add_argument("--warnings", action="store_true", help="list every model warning")
            cmd.add_argument("--offline", action="store_true", help="cache only, no downloads")
            cmd.add_argument("--overrides", help="L2 overrides file (default: data/overrides.json)")
            cmd.add_argument("--csv", metavar="OUTDIR", help="write the model tables as CSV")
        if name == "l5":
            cmd.add_argument("path", help="workbook path (.xlsx/.xlsm/.csv) or Google Sheets URL")
            cmd.add_argument("--as-on", help="latest (default), sheet, or a date YYYY-MM-DD")
            cmd.add_argument("--fund", help="only this holding (key or name text)")
            cmd.add_argument("--flags", action="store_true", help="show the flags")
            cmd.add_argument("--tax", action="store_true", help="show tax estimates")
            cmd.add_argument("--sip", action="store_true", help="show the SIP report")
            cmd.add_argument("--costs", action="store_true", help="show the Regular-plan leak")
            cmd.add_argument("--split", choices=["asset_class", "sebi_category", "user_category",
                                                 "amc", "plan", "account", "mode", "status",
                                                 "fund", "hierarchy", "sankey"])  # fmt: skip
            cmd.add_argument("--warnings", action="store_true", help="list analytics warnings")
            cmd.add_argument("--offline", action="store_true", help="cache only, no downloads")
            cmd.add_argument("--overrides", help="L2 overrides file (default: data/overrides.json)")
            cmd.add_argument("--csv", metavar="OUTDIR", help="write the analytics tables as CSV")
        if name == "l6":
            cmd.add_argument("path", help="workbook path (.xlsx/.xlsm/.csv) or Google Sheets URL")
            cmd.add_argument("--as-on", help="latest (default), sheet, or a date YYYY-MM-DD")
            cmd.add_argument("--offline", action="store_true", help="cache only, no downloads")
            cmd.add_argument("--overrides", help="L2 overrides file (default: data/overrides.json)")
            cmd.add_argument("--ask", metavar="QUESTION", help="answer a question")
            cmd.add_argument(
                "--summary",
                nargs="?",
                const="",
                metavar="YYYY-MM",
                help="print the monthly summary",
            )
            cmd.add_argument("--cluster", action="store_true", help="show the fund clusters")
            cmd.add_argument("--cleanup", action="store_true", help="show cleanup proposals")
            cmd.add_argument(
                "--preview-payload",
                action="store_true",
                help="print the JSON an LLM would receive; no call is made",
            )
            cmd.add_argument(
                "--provider",
                choices=["disabled", "claude"],
                help="override ai.provider for this run",
            )
            cmd.add_argument("--csv", metavar="OUTDIR", help="write the L6 tables as CSV")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Entry point: parse ``argv`` and run the chosen layer demo. Returns an exit code."""
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")  # ₹ on the Windows console
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
