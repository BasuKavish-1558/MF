"""Synthetic L5 fixture: a two-sheet workbook (Summary with fake credentials + Txns ledger) on
the FIX NAV series, plus a cache database. Everything is generated; nothing is real data.

Funds (label: scheme, category, what it exercises):
- eq_sales: FIX_NOISY12, Large Cap; two buys, sales before and after 2024-07-23 (tax regimes).
- debt_new: FIX_DIP, Short Duration debt bought after 2023-04-01 (slab), part-redeemed.
- elss: FIX_NOISY_INDEX12, ELSS bought 2023-03-10 (locked until 2026-03-09).
- exitload: FIX_SMALL12, Small Cap bought 2024-09-02, inside its 1-year exit-load window.
- regular: FIX_REGULAR12, Large Cap Regular plan with a Direct counterpart (FIX_DIRECT13).
- sip: FIX_SMOOTH12, Mid Cap SIP of 5,000 on the 5th from 2023-01, one missed month
  (2024-03) and one extra instalment (2024-07-20).
- unparsed: FIX_INDEX12, Large Cap (the third: REDUNDANT_CATEGORY), exit-load text unreadable.
- loss: FIX_LOSS, Thematic, small and losing (LOSS_MAKING, SMALL_HOLDING, UNDERPERFORMER).
- exited: FIX_SMOOTH12, Mid Cap, fully redeemed.

``build_l5(directory, db_path)`` returns path, db_path, matches, as_on, keys, today, secrets.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import pandas as pd
from openpyxl import Workbook

from core.model import model_settings
from core.units import units_for
from ingest.ledger import fund_slug
from refdata.db import connect, store_nav_history
from tests.fixtures import l5_navs as fx
from tests.fixtures.make_messy_workbook import SECRETS, SUMMARY_HEADERS

AS_ON = date(2025, 3, 3)  # Monday: the VALUATION date
TODAY = date(2026, 12, 15)  # "today" for STALE_DATA / upcoming debits (via cfg)
SIP_MISSED = date(2024, 3, 5)
SIP_EXTRA = date(2024, 7, 22)  # a Monday, 17 days after the 5th


def _next_weekday(d: date) -> date:
    while d.weekday() >= 5:
        d += timedelta(days=1)
    return d


def _sip_events() -> list[tuple[date, str, float]]:
    out, y, m = [], 2023, 1
    while date(y, m, 5) <= AS_ON:
        day = _next_weekday(date(y, m, 5))
        if (y, m) != (SIP_MISSED.year, SIP_MISSED.month) and day <= AS_ON:
            out.append((day, "BUY", 5000.0))
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    out.append((SIP_EXTRA, "BUY", 5000.0))
    return sorted(out)


# label, name, folio, code, plan, (asset_class, sebi_category), amc, agent, exit-load text,
# (sip amount, sip day, start), events
FUNDS: list[dict[str, Any]] = [
    {"label": "eq_sales", "name": "Alpha Bluechip Fund Direct Growth", "folio": "5001",
     "code": fx.FIX_NOISY12, "plan": "Direct", "cat": ("Equity", "Large Cap Fund"),
     "amc": "Alpha Mutual Fund", "agent": "KB", "load": "Nil", "sip": (100000, "One time", None),
     "events": [(date(2022, 1, 3), "BUY", 100000.0), (date(2023, 1, 2), "BUY", 50000.0),
                (date(2024, 6, 20), "REDEEM", 40000.0), (date(2024, 9, 2), "REDEEM", 30000.0)]},
    {"label": "debt_new", "name": "Bravo Short Duration Fund Direct Growth", "folio": "5002",
     "code": fx.FIX_DIP, "plan": "Direct", "cat": ("Debt", "Short Duration Fund"),
     "amc": "Bravo Mutual Fund", "agent": "KB", "load": "0.25% if redeemed within 15 days",
     "sip": (80000, "One time", None),
     "events": [(date(2023, 5, 2), "BUY", 80000.0), (date(2024, 10, 1), "REDEEM", 20000.0)]},
    {"label": "elss", "name": "Charlie Tax Saver Fund Direct Growth", "folio": "5003",
     "code": fx.FIX_NOISY_INDEX12, "plan": "Direct", "cat": ("Equity", "ELSS"),
     "amc": "Charlie Mutual Fund", "agent": "KB", "load": "Nil", "sip": (60000, "One time", None),
     "events": [(date(2023, 3, 10), "BUY", 60000.0)]},
    {"label": "exitload", "name": "Delta Small Cap Fund Direct Growth", "folio": "5004",
     "code": fx.FIX_SMALL12, "plan": "Direct", "cat": ("Equity", "Small Cap Fund"),
     "amc": "Delta Mutual Fund", "agent": "KB", "load": "1% if redeemed within 1 year",
     "sip": (70000, "One time", None), "events": [(date(2024, 9, 2), "BUY", 70000.0)]},
    {"label": "regular", "name": "Echo Large Cap Fund Regular Growth", "folio": "5005",
     "code": fx.FIX_REGULAR12, "plan": "Regular", "cat": ("Equity", "Large Cap Fund"),
     "amc": "Echo Mutual Fund", "agent": "BM", "load": "1% within 1 year, 0.5% within 2 years",
     "sip": (50000, "One time", None),
     "events": [(date(2019, 3, 1), "BUY", 50000.0), (date(2021, 3, 1), "BUY", 50000.0)]},
    {"label": "sip", "name": "Foxtrot Midcap Fund Direct Growth", "folio": "5006",
     "code": fx.FIX_SMOOTH12, "plan": "Direct", "cat": ("Equity", "Mid Cap Fund"),
     "amc": "Foxtrot Mutual Fund", "agent": "BM",
     "load": "Nil for 10% of units, 1% for rest within 1 year",
     "sip": (5000, "5th", date(2023, 1, 5)), "events": _sip_events()},
    {"label": "unparsed", "name": "Golf Nifty 50 Index Fund Direct Growth", "folio": "5007",
     "code": fx.FIX_INDEX12, "plan": "Direct", "cat": ("Equity", "Large Cap Fund"),
     "amc": "Golf Mutual Fund", "agent": "KB", "load": "As per SID",
     "sip": (40000, "One time", None), "events": [(date(2021, 6, 1), "BUY", 40000.0)]},
    {"label": "loss", "name": "Hotel Thematic Fund Direct Growth", "folio": "5008",
     "code": fx.FIX_LOSS, "plan": "Direct", "cat": ("Equity", "Thematic Fund"),
     "amc": "Hotel Mutual Fund", "agent": "KB", "load": "Nil", "sip": (2000, "One time", None),
     "events": [(date(2022, 1, 3), "BUY", 2000.0)]},
    {"label": "exited", "name": "India Midcap Opportunities Fund Direct Growth", "folio": "5009",
     "code": fx.FIX_SMOOTH12, "plan": "Direct", "cat": ("Equity", "Mid Cap Fund"),
     "amc": "India Mutual Fund", "agent": "KB", "load": "Nil", "sip": (30000, "One time", None),
     "events": [(date(2020, 1, 1), "BUY", 30000.0)], "exit_all": date(2022, 1, 3)},
]  # fmt: skip
BENCH = {"large_cap": fx.FIX_INDEX12, "mid_cap": fx.FIX_INDEX12, "small_cap": fx.FIX_INDEX12,
         "large_and_mid": fx.FIX_INDEX12, "flexi_cap": fx.FIX_INDEX12, "focused": fx.FIX_INDEX12,
         "value": fx.FIX_INDEX12, "elss": fx.FIX_INDEX12, "thematic": fx.FIX_INDEX12,
         "sectoral": fx.FIX_INDEX12, "default": fx.FIX_INDEX12}  # fmt: skip


def key_of(f: dict[str, Any]) -> str:
    return f"{fund_slug(f['name'])}__{f['folio']}"


def _nav(code: str, day: date) -> float:
    return fx.nav(code, _next_weekday(day))


def _rows(f: dict[str, Any]) -> tuple[list[tuple[date, float, float]], float]:
    """(date, signed amount, nav) ledger rows and the units held after them."""
    cfg = model_settings(offline=True)
    rows, units = [], 0.0
    for day, kind, amount in f["events"]:
        nav = _nav(f["code"], day)
        units += units_for(kind, amount, nav, day, cfg)
        rows.append((day, -amount if kind == "BUY" else amount, nav))
    if f.get("exit_all"):
        day = f["exit_all"]
        nav = _nav(f["code"], day)
        rows.append((day, round(units * nav, 2), nav))
        units = 0.0
    if units > 1e-9:
        nav = fx.nav(f["code"], AS_ON)
        rows.append((AS_ON, round(units * nav, 2), nav))
    return rows, units


def _write(path: Path) -> None:
    wb = Workbook()
    summary = wb.active
    summary.title = "Summary"
    summary.cell(row=1, column=1, value="Autopay Options")
    for c, h in enumerate(SUMMARY_HEADERS, start=1):
        if h is not None:
            summary.cell(row=2, column=c, value=h)
    url, user, pwd, pin = SECRETS[3], SECRETS[5], SECRETS[0], SECRETS[1]
    ledger = wb.create_sheet("Txns")
    ledger.cell(row=1, column=1, value="My Mutual Fund Tracker")
    ledger.cell(row=2, column=1, value="Updated on 03-Mar-2025 (do not edit)")
    for c, h in enumerate(["MF Name", "Folio No.", "Date", "Amount", "NAV", "MF Code", "XIRR"], 1):
        ledger.cell(row=3, column=c, value=h)
    r = 3
    for i, f in enumerate(FUNDS):
        rows, _ = _rows(f)
        invested = sum(-a for _, a, _ in rows if a < 0)
        value = rows[-1][1] if rows[-1][0] == AS_ON else 0.0
        amount, day, start = f["sip"]
        values = [f["name"], f"URN{i:04d}", f["folio"], amount, day,
                  datetime.combine(start or f["events"][0][0], datetime.min.time()),
                  len([a for _, a, _ in rows if a < 0]), invested, value, value - invested,
                  0.12, f["agent"], f["cat"][1], url, user, pwd, pin, None, f["load"]]  # fmt: skip
        for c, v in enumerate(values, start=1):
            if v is not None:
                summary.cell(row=3 + i, column=c, value=v)
        for j, (d, a, nav) in enumerate(rows):
            r += 1
            cells = [f["name"] if j == 0 else None, f["folio"] if j == 0 else None,
                     datetime(d.year, d.month, d.day), a, round(nav, 4), f["code"], None]  # fmt: skip
            for c, v in enumerate(cells, 1):
                if v is not None:
                    ledger.cell(row=r, column=c, value=v)
        r += 1
    wb.save(path)


def _db(db_path: Path) -> None:
    conn = connect(db_path)
    try:
        for code in fx.ALL_CODES:
            store_nav_history(conn, code, list(fx.series(code)), "fixture")
        schemes = [(f["code"], f["amc"], f["name"].replace(" Direct Growth", " - Direct Plan - Growth")
                    .replace(" Regular Growth", " - Regular Plan - Growth"), f["plan"],
                    f["cat"][0], f["cat"][1]) for f in FUNDS if f["label"] != "exited"]  # fmt: skip
        schemes.append((fx.FIX_DIRECT13, "Echo Mutual Fund",
                        "Echo Large Cap Fund - Direct Plan - Growth", "Direct", "Equity",
                        "Large Cap Fund"))  # fmt: skip
        with conn:
            conn.executemany(
                "INSERT OR REPLACE INTO schemes (code, amc, name, plan, option, asset_class, "
                "sebi_category, active, source) VALUES (?,?,?,?,'Growth',?,?,1,'amfi')",
                schemes,
            )
            conn.executemany(
                "INSERT OR REPLACE INTO benchmarks (category, code, scheme_name, resolved_at) "
                "VALUES (?,?,?,?)",
                [(k, c, f"Index {c}", "2026-01-01") for k, c in BENCH.items()],
            )
    finally:
        conn.close()


def build_l5(directory: Path, db_path: Path) -> dict[str, Any]:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / "l5_portfolio.xlsx"
    _write(path)
    _db(db_path)
    matches = pd.DataFrame([{
        "fund_key": key_of(f), "status": "MATCHED", "code": f["code"],
        "scheme_name": f["name"], "plan": f["plan"], "option": "Growth",
    } for f in FUNDS])  # fmt: skip
    return {"path": path, "db_path": db_path, "matches": matches, "as_on": AS_ON, "today": TODAY,
            "keys": {f["label"]: key_of(f) for f in FUNDS}, "secrets": SECRETS}  # fmt: skip


def l5_model(base: Path):
    """(bundle, model, conn): the fixture through ingest -> validate -> build_portfolio."""
    from core.model import build_portfolio
    from ingest.pipeline import ingest
    from quality.run import validate

    bundle = build_l5(base / "wb", base / "cache.db")
    clean = validate(ingest(bundle["path"]), overrides_path=base / "ov.json")
    conn = connect(bundle["db_path"])
    model = build_portfolio(clean, bundle["matches"], db=conn, as_on="sheet", offline=True,
                            current_navs_path=base / "cn.json")  # fmt: skip
    return bundle, model, conn
