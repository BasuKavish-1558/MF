"""Ledger sheet parser (L1): vertical per-holding blocks -> ``transactions_df``.

Parses and classifies only. Every real row is kept (duplicates and out-of-order rows too) with
its source sheet and row, so L2 can validate. Parse statistics are stored in ``df.attrs``:
``rows_read``, ``rows_skipped`` (reason -> count), ``blocks``, ``as_on_date``, ``warnings``.
"""

from __future__ import annotations

import re
from collections import Counter
from datetime import date
from typing import Any

import pandas as pd

from core.utils import parse_money, to_date
from ingest import IngestError
from ingest.columns import ColumnMap

TRANSACTION_COLUMNS: list[str] = [
    "txn_id",
    "fund_key",
    "fund_name_raw",
    "folio",
    "date",
    "type",
    "amount",
    "nav",
    "src_sheet",
    "src_row",
    "code_raw",
    "block_id",
    "link_id",
    "parse_note",
]
TXN_TYPES = ("BUY", "REDEEM", "SWITCH_IN", "SWITCH_OUT", "VALUATION")
JUNK_MIN_GAP_CELLS = 3
JUNK_GAP_FRACTION = 0.5

_SELL_RE = re.compile(r"redem|redeem|sell|sold|sale|switch\s*-?\s*out|withdraw|swp")
_BUY_RE = re.compile(r"purchase|sip|buy|switch\s*-?\s*in|invest|lump|additional")


def _blank(value: Any) -> bool:
    return value is None or (isinstance(value, str) and not value.strip())


def _cell(row: list, col: int | None) -> Any:
    return row[col] if col is not None and 0 <= col < len(row) else None


def _text(value: Any) -> str | None:
    """Trimmed string form of an id-like cell; whole floats lose their '.0'."""
    if _blank(value):
        return None
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    return str(value).strip()


def normalise_name(name: Any) -> str:
    """Lower-case, collapse whitespace and punctuation into single spaces."""
    return " ".join(re.sub(r"[^a-z0-9]+", " ", str(name).lower()).split())


def fund_slug(name: Any) -> str:
    """URL-style slug of a fund name: ``'Axis Bluechip Fund - Growth'`` -> ``'axis-bluechip-fund-growth'``."""
    return normalise_name(name).replace(" ", "-") or "unnamed"


def fund_house(name: Any) -> str:
    """Fund house = first word of the normalised name (``'axis'``)."""
    words = normalise_name(name).split()
    return words[0] if words else ""


def _row_is_blank(row: list) -> bool:
    return all(_blank(v) for v in row)


def _is_junk_wide_row(row: list, header: list, first: int, last: int) -> bool:
    """True for a row copied across the sheet: it fills most columns whose header is empty.

    Helper copies of the table (to the right, under their own headers) do not count, because
    they sit under non-empty header cells; a junk row also fills the empty-header gaps.
    """
    gaps = [
        c
        for c in range(len(row))
        if not first <= c <= last and (c >= len(header) or _blank(header[c]))
    ]
    filled = sum(1 for c in gaps if not _blank(row[c]))
    return filled >= JUNK_MIN_GAP_CELLS and filled >= JUNK_GAP_FRACTION * len(gaps)


def _infer_as_on(blocks: list[dict]) -> date | None:
    lasts = [
        b["rows"][-1]["date"]
        for b in blocks
        if b["rows"]
        and b["rows"][-1]["amount"] is not None
        and b["rows"][-1]["amount"] > 0
        and b["rows"][-1]["date"] is not None
    ]
    if not lasts:
        return None
    counts = Counter(lasts)
    return max(counts, key=lambda d: (counts[d], d))


def _apply_txn_type_signs(blocks: list[dict]) -> None:
    """If every amount is positive, sign amounts from the transaction-type text."""
    rows = [r for b in blocks for r in b["rows"]]
    amounts = [r["amount"] for r in rows if r["amount"] is not None]
    if not amounts or any(a <= 0 for a in amounts):
        return
    for r in rows:
        if r["amount"] is None:
            continue
        text = str(r["txn_type"] or "").lower()
        if _SELL_RE.search(text):
            r["amount"] = abs(r["amount"])
        elif _BUY_RE.search(text):
            r["amount"] = -abs(r["amount"])
        else:
            r["notes"].append("unknown transaction type")


def parse_ledger(
    grid: list[list], header_row: int, colmap: ColumnMap, sheet_name: str = ""
) -> pd.DataFrame:
    """Parse the ledger grid below ``header_row`` into a ``transactions_df``.

    Columns follow the CLAUDE.md data contract plus ``code_raw``, ``block_id``, ``link_id``
    (always null here; filled by :func:`ingest.switches.pair_switches`) and ``parse_note``.

    Rules: a block starts at a row with a non-empty fund name (name and folio fill down);
    rows with neither date nor amount are skipped; rows with only one of them are kept with a
    ``parse_note``; negative amount -> BUY; positive amount on the block's last row dated on
    the inferred as-on date -> VALUATION; any other positive amount -> REDEEM.

    Raises:
        IngestError: if name, date or amount columns are not mapped.
    """
    missing = [c for c in ("name", "date", "amount") if c not in colmap]
    if missing:
        raise IngestError(f"Ledger sheet is missing required column(s): {', '.join(missing)}.")
    first, last = colmap.bounds or (min(colmap.columns.values()), max(colmap.columns.values()))
    header = grid[header_row]
    c_name, c_folio = colmap.get("name"), colmap.get("folio")
    c_date, c_amount = colmap.get("date"), colmap.get("amount")
    c_nav, c_code, c_type = colmap.get("nav"), colmap.get("code"), colmap.get("txn_type")

    end = len(grid)
    while end > header_row + 1 and _row_is_blank(grid[end - 1]):
        end -= 1

    skipped: Counter[str] = Counter()
    blocks: list[dict] = []
    current: dict | None = None
    rows_read = 0
    for r in range(header_row + 1, end):
        row = grid[r]
        rows_read += 1
        if _row_is_blank(row):
            skipped["blank"] += 1
            continue
        inside = row[first : last + 1]
        if _is_junk_wide_row(row, header, first, last):
            skipped["junk_wide_row"] += 1
            continue
        if all(_blank(v) for v in inside):
            skipped["outside_table"] += 1
            continue

        name = _cell(row, c_name)
        if not _blank(name):
            current = {"name_raw": str(name), "folio": _text(_cell(row, c_folio)), "rows": []}
            blocks.append(current)

        d_raw, a_raw = _cell(row, c_date), _cell(row, c_amount)
        if _blank(d_raw) and _blank(a_raw):
            skipped["no_date_or_amount"] += 1
            continue
        if current is None:
            skipped["before_first_block"] += 1
            continue

        d, amount = to_date(d_raw), parse_money(a_raw)
        notes: list[str] = []
        if d is None:
            notes.append("missing date" if _blank(d_raw) else "unparseable date")
        if amount is None:
            notes.append("missing amount" if _blank(a_raw) else "unparseable amount")
        current["rows"].append(
            {
                "date": d,
                "amount": amount,
                "nav": parse_money(_cell(row, c_nav)),
                "code_raw": _text(_cell(row, c_code)),
                "txn_type": _cell(row, c_type),
                "src_row": r + 1,
                "notes": notes,
            }
        )

    if c_type is not None:
        _apply_txn_type_signs(blocks)

    warnings: list[str] = []
    as_on = _infer_as_on(blocks)
    if as_on is None:
        dates = [x["date"] for b in blocks for x in b["rows"] if x["date"] is not None]
        as_on = max(dates) if dates else None
        if as_on is not None:
            warnings.append(
                f"No valuation rows found; as-on date set to the latest transaction date {as_on}."
            )

    records: list[dict] = []
    key_counts: Counter[str] = Counter()
    holding_blocks = [b for b in blocks if b["rows"]]
    for block_id, block in enumerate(holding_blocks, start=1):
        folio_digits = re.sub(r"\D", "", block["folio"] or "")
        base = f"{fund_slug(block['name_raw'])}__{folio_digits or 'nofolio'}"
        key_counts[base] += 1
        key = base if key_counts[base] == 1 else f"{base}-{key_counts[base]}"
        last_index = len(block["rows"]) - 1
        for i, x in enumerate(block["rows"]):
            amount = x["amount"]
            if amount is None:
                kind = None
            elif amount < 0:
                kind = "BUY"
            elif amount == 0:
                kind = None
                x["notes"].append("zero amount")
            elif i == last_index and x["date"] is not None and x["date"] == as_on:
                kind = "VALUATION"
            else:
                kind = "REDEEM"
            records.append(
                {
                    "txn_id": f"T{len(records) + 1:05d}",
                    "fund_key": key,
                    "fund_name_raw": block["name_raw"],
                    "folio": block["folio"],
                    "date": x["date"],
                    "type": kind,
                    "amount": amount,
                    "nav": x["nav"],
                    "src_sheet": sheet_name,
                    "src_row": x["src_row"],
                    "code_raw": x["code_raw"],
                    "block_id": block_id,
                    "link_id": None,
                    "parse_note": "; ".join(x["notes"]) or None,
                }
            )

    df = pd.DataFrame.from_records(records, columns=TRANSACTION_COLUMNS)
    df["amount"] = pd.to_numeric(df["amount"], errors="coerce").astype("float64")
    df["nav"] = pd.to_numeric(df["nav"], errors="coerce").astype("float64")
    df["src_row"] = df["src_row"].astype("int64")
    df["block_id"] = df["block_id"].astype("int64")
    df["link_id"] = pd.array([pd.NA] * len(df), dtype="Int64")
    df["date"] = df["date"].astype(object)
    df.attrs.update(
        {
            "rows_read": rows_read,
            "rows_skipped": dict(skipped),
            "blocks": len(blocks),
            "as_on_date": as_on,
            "warnings": warnings,
        }
    )
    return df
