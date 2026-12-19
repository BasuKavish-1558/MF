"""Small builders for L2 unit tests (synthetic rows only)."""

from __future__ import annotations

from datetime import date
from typing import Any

import pandas as pd

from ingest.ledger import TRANSACTION_COLUMNS
from ingest.summary import SUMMARY_COLUMNS
from quality.checks import CheckContext
from quality.link import LINK_COLUMNS

AS_ON = date(2025, 4, 6)


def txn(
    name: str = "Axis Alpha Fund",
    d: date | None = date(2024, 1, 5),
    t: str | None = "BUY",
    amount: float | None = -1000.0,
    nav: float | None = 10.0,
    code: str | None = "C1",
    folio: str = "111",
    note: str | None = None,
    key: str | None = None,
) -> dict[str, Any]:
    """One transaction row (txn_id, src_row and block_id are filled by :func:`txns`)."""
    return {
        "fund_key": key or f"{name.lower().replace(' ', '-')}__{folio}",
        "fund_name_raw": name, "folio": folio, "date": d, "type": t, "amount": amount,
        "nav": nav, "src_sheet": "S", "code_raw": code, "link_id": pd.NA, "parse_note": note,
    }  # fmt: skip


def txns(rows: list[dict[str, Any]]) -> pd.DataFrame:
    """Rows -> a transactions_df with sequential txn_id / src_row and per-key block ids."""
    blocks: dict[str, int] = {}
    out = []
    for i, r in enumerate(rows):
        r = dict(r)
        r["txn_id"] = f"T{i + 1:05d}"
        r["src_row"] = i + 2
        r["block_id"] = blocks.setdefault(r["fund_key"], len(blocks) + 1)
        out.append(r)
    df = pd.DataFrame(out, columns=TRANSACTION_COLUMNS)
    df["date"] = df["date"].astype(object)
    df["amount"] = df["amount"].astype("float64")
    df["nav"] = df["nav"].astype("float64")
    df["link_id"] = pd.array([pd.NA] * len(df), dtype="Int64")
    return df


def meta(rows: list[dict[str, Any]]) -> pd.DataFrame:
    """Summary rows -> funds_meta_df (missing columns are None)."""
    df = pd.DataFrame(
        [{c: r.get(c) for c in SUMMARY_COLUMNS} for r in rows], columns=SUMMARY_COLUMNS
    )
    df["start_date"] = df["start_date"].astype(object)
    return df


def ctx(
    transactions: pd.DataFrame,
    funds_meta: pd.DataFrame | None = None,
    links: dict[str, int] | None = None,
    as_on: date | None = AS_ON,
) -> CheckContext:
    """CheckContext with explicit links ``{fund_key: summary src_row}``."""
    link_df = pd.DataFrame(
        [{"fund_key": k, "summary_src_row": v, "name_score": 100.0, "folio_match": True,
          "fund_house_match": True} for k, v in (links or {}).items()],
        columns=LINK_COLUMNS,
    )  # fmt: skip
    return CheckContext(transactions, funds_meta, link_df, as_on)
