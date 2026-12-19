"""Helpers for the L4 tests: hand-built transactions, a stand-in validation result, a NAV cache."""

from __future__ import annotations

import sqlite3
from datetime import date, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pandas as pd

from refdata.db import connect, store_nav_history

TXN_COLUMNS = ["txn_id", "fund_key", "fund_name_raw", "folio", "date", "type", "amount", "nav",
               "src_sheet", "src_row", "code_raw", "block_id", "link_id", "parse_note"]  # fmt: skip


def txn(
    fund: str,
    day: date | None,
    kind: str | None,
    amount: float | None,
    nav: float | None,
    row: int,
    code: str | None = None,
) -> dict[str, Any]:
    """One ledger row in the clean-transactions shape (CLAUDE.md data contract)."""
    return {"txn_id": f"T{row:05d}", "fund_key": fund, "fund_name_raw": fund.upper(),
            "folio": "1", "date": day, "type": kind, "amount": amount, "nav": nav,
            "src_sheet": "Txns", "src_row": row, "code_raw": code, "block_id": 1,
            "link_id": None, "parse_note": None}  # fmt: skip


def frame(rows: list[dict[str, Any]]) -> pd.DataFrame:
    df = pd.DataFrame(rows, columns=TXN_COLUMNS)
    df["amount"] = df["amount"].astype(float)
    df["nav"] = df["nav"].astype(float)
    return df


def stand_in(clean: pd.DataFrame, funds_meta: pd.DataFrame | None = None) -> SimpleNamespace:
    """Only the parts of a ValidationResult the model reads."""
    links = pd.DataFrame(columns=["fund_key", "summary_src_row", "name_score",
                                  "folio_match", "fund_house_match"])  # fmt: skip
    return SimpleNamespace(clean_transactions=clean, funds_meta=funds_meta, links=links)


def matches(pairs: dict[str, str | None]) -> pd.DataFrame:
    """fund_key -> code (None = not matched) as an L3 match table."""
    return pd.DataFrame([{
        "fund_key": key, "status": "MATCHED" if code else "NEEDS_CONFIRMATION",
        "code": code, "scheme_name": f"Scheme {code}" if code else None,
        "plan": "Direct" if code else None, "option": "Growth" if code else None,
    } for key, code in pairs.items()])  # fmt: skip


def navs_db(path: Path, histories: dict[str, list[tuple[date, float]]]) -> sqlite3.Connection:
    """A fresh cache database with the given NAV histories (fetched now, so never stale)."""
    conn = connect(path)
    for code, points in histories.items():
        store_nav_history(conn, code, points, "test")
    return conn


def d(text: str) -> date:
    return datetime.strptime(text, "%Y-%m-%d").date()


def fixture_model(base: Path):
    """The synthetic L4 fixture built end to end: (expectations, validation, model, conn)."""
    from core.model import build_portfolio
    from ingest.pipeline import ingest
    from quality.run import validate
    from tests.fixtures.l4_fixture import build_l4

    bundle = build_l4(base / "wb", base / "cache.db")
    clean = validate(ingest(bundle["path"]), overrides_path=base / "ov.json")
    conn = connect(bundle["db_path"])
    model = build_portfolio(clean, bundle["matches"], db=conn, as_on="sheet", offline=True,
                            current_navs_path=base / "cn.json")  # fmt: skip
    return bundle, clean, model, conn
