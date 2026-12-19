"""Helpers for the L5 tests: scheme rows in a cache, one-fund models on the FIX NAV series."""

from __future__ import annotations

import sqlite3
from datetime import date
from pathlib import Path
from typing import Any

import pandas as pd

from core.model import build_portfolio, model_settings
from core.units import units_for
from tests.fixtures import l5_navs as fx
from tests.l4_helpers import frame, navs_db, stand_in, txn

EQUITY_LARGE = ("Equity", "Large Cap Fund")
EQUITY_MID = ("Equity", "Mid Cap Fund")
DEBT_SHORT = ("Debt", "Short Duration Fund")


def add_schemes(conn: sqlite3.Connection, rows: list[dict[str, Any]]) -> None:
    """Insert scheme-master rows (code, name, plan, asset_class, sebi_category, amc, option)."""
    with conn:
        conn.executemany(
            "INSERT OR REPLACE INTO schemes (code, amc, name, plan, option, asset_class, "
            "sebi_category, active, source) VALUES (?,?,?,?,?,?,?,1,'amfi')",
            [(r["code"], r.get("amc", "Fix Mutual Fund"), r["name"], r.get("plan", "Direct"),
              r.get("option", "Growth"), r.get("asset_class"), r.get("sebi_category"))
             for r in rows],
        )  # fmt: skip


def match_frame(pairs: dict[str, tuple[str | None, str]]) -> pd.DataFrame:
    """fund_key -> (code, plan) as an L3 match table (every row MATCHED when a code is set)."""
    return pd.DataFrame([{
        "fund_key": key, "status": "MATCHED" if code else "NEEDS_CONFIRMATION", "code": code,
        "scheme_name": f"Scheme {code}", "plan": plan, "option": "Growth",
    } for key, (code, plan) in pairs.items()])  # fmt: skip


def ledger_rows(key: str, code: str, events: list[tuple[date, str, float]], as_on: date,
                start_row: int = 2) -> list[dict[str, Any]]:  # fmt: skip
    """Ledger rows on a FIX series: BUY / REDEEM amounts at the series NAV, plus a VALUATION
    at as-on whose amount is the model's own units x NAV (so the units reconcile)."""
    cfg = model_settings(offline=True)
    rows, units, row = [], 0.0, start_row
    for day, kind, amount in events:
        nav = fx.nav(code, day) if day.weekday() < 5 else next(
            p[1] for p in fx.series(code) if p[0] >= day)  # fmt: skip
        signed = -abs(amount) if kind == "BUY" else abs(amount)
        rows.append(txn(key, day, kind, signed, nav, row))
        units += units_for(kind, abs(amount), nav, day, cfg)
        row += 1
    if units > 1e-9:
        nav = fx.nav(code, as_on)
        rows.append(txn(key, as_on, "VALUATION", round(units * nav, 2), nav, row))
    return rows


def model_on(tmp_path: Path, funds: list[dict[str, Any]], schemes: list[dict[str, Any]],
             extra_codes: tuple[str, ...] = (), as_on: date = date(2024, 6, 14)):  # fmt: skip
    """A model of several one-scheme funds. ``funds``: dicts with key, code, plan, events.
    Returns (model, conn); every FIX code used is cached."""
    rows, pairs, codes = [], {}, set(extra_codes)
    for i, f in enumerate(funds):
        rows += ledger_rows(f["key"], f["code"], f["events"], as_on, start_row=2 + 100 * i)
        pairs[f["key"]] = (f["code"], f.get("plan", "Direct"))
        codes.add(f["code"])
    conn = navs_db(tmp_path / "l5.db", {c: list(fx.series(c)) for c in sorted(codes)})
    add_schemes(conn, schemes)
    model = build_portfolio(stand_in(frame(rows)), match_frame(pairs), db=conn, as_on="sheet",
                            offline=True, current_navs_path=tmp_path / "cn.json")  # fmt: skip
    return model, conn
