"""Summary sheet parser (L1): SIP / autopay overview -> ``funds_meta_df``.

Only whitelisted canonical columns are read; credential and unnamed columns are never touched.
The sheet's own totals are kept in ``sheet_*`` columns for L2 to compare. Not joined to the
ledger here.
"""

from __future__ import annotations

import re
from typing import Any

import pandas as pd

from core.utils import parse_money, to_date
from ingest import IngestError
from ingest.columns import ColumnMap

SUMMARY_COLUMNS: list[str] = [
    "name_raw",
    "urn",
    "folio",
    "sip_amount",
    "sip_day",
    "mode",
    "start_date",
    "agent",
    "category",
    "target",
    "exit_load_text",
    "sheet_installments",
    "sheet_invested",
    "sheet_value",
    "sheet_interest",
    "sheet_xirr",
    "src_row",
]
_DAY_RE = re.compile(r"^\s*(\d{1,2})\s*(st|nd|rd|th)?\s*$", re.IGNORECASE)
_LUMPSUM_RE = re.compile(r"one\s*-?\s*time|lump\s*-?\s*sum|onetime", re.IGNORECASE)


def _blank(value: Any) -> bool:
    return value is None or (isinstance(value, str) and not value.strip())


def _text(value: Any) -> str | None:
    if _blank(value):
        return None
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    return str(value).strip()


def parse_sip_day(value: Any) -> tuple[int | None, str]:
    """``'2nd'`` -> ``(2, 'SIP')``; ``'One time'``/``'Lumpsum'`` -> ``(None, 'LUMPSUM')``."""
    if _blank(value):
        return None, "SIP"
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        day = int(value)
        return (day if 1 <= day <= 31 and day == value else None), "SIP"
    text = str(value)
    if _LUMPSUM_RE.search(text):
        return None, "LUMPSUM"
    match = _DAY_RE.match(text)
    if match and 1 <= int(match.group(1)) <= 31:
        return int(match.group(1)), "SIP"
    return None, "SIP"


def parse_rate(value: Any) -> float | None:
    """A rate cell as a fraction: ``0.142`` -> 0.142, ``'14.2%'`` -> 0.142."""
    if isinstance(value, str) and value.strip().endswith("%"):
        number = parse_money(value.strip()[:-1])
        return None if number is None else number / 100
    return parse_money(value)


def _target(value: Any) -> float | str | None:
    number = parse_money(value)
    return number if number is not None else _text(value)


def parse_summary(
    grid: list[list], header_row: int, colmap: ColumnMap, sheet_name: str = ""
) -> pd.DataFrame:
    """Parse summary rows below ``header_row`` until the first fully blank row.

    Rows without a fund name are dropped. ``sheet_name`` is accepted for symmetry with
    :func:`ingest.ledger.parse_ledger` and is not stored.

    Raises:
        IngestError: if the fund name column is not mapped.
    """
    if "name" not in colmap:
        raise IngestError("Summary sheet has no fund name column.")

    def cell(row: list, canon: str) -> Any:
        col = colmap.get(canon)
        return row[col] if col is not None and col < len(row) else None

    records: list[dict] = []
    for r in range(header_row + 1, len(grid)):
        row = grid[r]
        if all(_blank(v) for v in row):
            break
        name = cell(row, "name")
        if _blank(name):
            continue
        sip_day, mode = parse_sip_day(cell(row, "sip_day"))
        records.append(
            {
                "name_raw": str(name),
                "urn": _text(cell(row, "urn")),
                "folio": _text(cell(row, "folio")),
                "sip_amount": parse_money(cell(row, "sip_amount")),
                "sip_day": sip_day,
                "mode": mode,
                "start_date": to_date(cell(row, "start_date")),
                "agent": _text(cell(row, "agent")),
                "category": _text(cell(row, "category")),
                "target": _target(cell(row, "target")),
                "exit_load_text": _text(cell(row, "exit_load_text")),
                "sheet_installments": parse_money(cell(row, "sheet_installments")),
                "sheet_invested": parse_money(cell(row, "sheet_invested")),
                "sheet_value": parse_money(cell(row, "sheet_value")),
                "sheet_interest": parse_money(cell(row, "sheet_interest")),
                "sheet_xirr": parse_rate(cell(row, "sheet_xirr")),
                "src_row": r + 1,
            }
        )
    df = pd.DataFrame.from_records(records, columns=SUMMARY_COLUMNS)
    df["sip_day"] = pd.array(df["sip_day"].tolist(), dtype="Int64")
    for col in ("sip_amount", "sheet_installments", "sheet_invested", "sheet_value"):
        df[col] = pd.to_numeric(df[col], errors="coerce").astype("float64")
    for col in ("sheet_interest", "sheet_xirr"):
        df[col] = pd.to_numeric(df[col], errors="coerce").astype("float64")
    df["start_date"] = df["start_date"].astype(object)
    df["target"] = df["target"].astype(object)
    return df
