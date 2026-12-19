"""L1 pipeline: source -> :class:`IngestResult` (transactions, funds meta, as-on date, report)."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any

import pandas as pd

from core.utils import get_logger
from ingest import IngestError
from ingest.columns import LEDGER, SUMMARY, ColumnMap
from ingest.detect import build_column_map, classify_sheets, find_header_row
from ingest.ledger import TXN_TYPES, parse_ledger
from ingest.reader import load_workbook
from ingest.summary import parse_summary
from ingest.switches import pair_switches

_log = get_logger(__name__)


@dataclass
class IngestResult:
    """Output of :func:`ingest`.

    Attributes:
        transactions: ``transactions_df`` (CLAUDE.md data contract + L1 extra columns).
        funds_meta: ``funds_meta_df`` from the summary sheet, or ``None`` if there is none.
        as_on_date: portfolio as-on date inferred from the valuation rows.
        report: counts and detection details (never any discarded header text or value).
        warnings: plain-English notes for the user.
    """

    transactions: pd.DataFrame
    funds_meta: pd.DataFrame | None
    as_on_date: date
    report: dict[str, Any] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)


def _col_letter(index: int) -> str:
    """0-based column index -> Excel letters (0 -> 'A', 24 -> 'Y')."""
    letters = ""
    index += 1
    while index:
        index, rem = divmod(index - 1, 26)
        letters = chr(65 + rem) + letters
    return letters


def _redact(grid: list[list], colmap: ColumnMap) -> None:
    """Blank out discarded (credential / unnamed) columns in place so they cannot leak."""
    for row in grid:
        for c in colmap.discarded_indices:
            if c < len(row):
                row[c] = None


def _locate(grid: list[list], kind: str, sheet: str) -> tuple[int, ColumnMap]:
    header = find_header_row(grid, kind)
    if header is None:  # pragma: no cover - classify_sheets already found it
        raise IngestError(f"Could not find the header row on sheet {sheet!r}.")
    colmap = build_column_map(grid, header, kind)
    _redact(grid, colmap)
    return header, colmap


def _sheet_info(header: int, colmap: ColumnMap, role: str) -> dict[str, Any]:
    first, last = colmap.bounds or (0, 0)
    return {
        "role": role,
        "header_row": header + 1,
        "columns": f"{_col_letter(first)}:{_col_letter(last)}",
        "mapped_columns": dict(colmap.headers),
    }


def ingest(source: str | Path | bytes) -> IngestResult:
    """Read a workbook and return clean transactions, fund metadata and an ingestion report.

    Raises:
        IngestError: if the source cannot be read or holds no usable ledger.
    """
    workbook = load_workbook(source)
    roles = classify_sheets(workbook)
    ledger_name, summary_name = roles["ledger"], roles["summary"]
    warnings: list[str] = []

    ledger_grid = workbook[ledger_name]
    l_header, l_map = _locate(ledger_grid, LEDGER, str(ledger_name))
    txns = parse_ledger(ledger_grid, l_header, l_map, sheet_name=str(ledger_name))
    if txns.empty:
        raise IngestError(f"The ledger sheet {ledger_name!r} contains no transactions.")
    stats = dict(txns.attrs)
    txns = pair_switches(txns)
    warnings.extend(stats["warnings"])

    sheets_info = {str(ledger_name): _sheet_info(l_header, l_map, "ledger")}
    cred, unnamed = l_map.dropped_credential, l_map.dropped_unnamed
    funds_meta: pd.DataFrame | None = None
    if summary_name is not None:
        s_grid = workbook[summary_name]
        s_header, s_map = _locate(s_grid, SUMMARY, str(summary_name))
        funds_meta = parse_summary(s_grid, s_header, s_map, sheet_name=str(summary_name))
        sheets_info[str(summary_name)] = _sheet_info(s_header, s_map, "summary")
        cred += s_map.dropped_credential
        unnamed += s_map.dropped_unnamed
    else:
        warnings.append("No summary (SIP) sheet found; fund metadata is unavailable.")

    noted = int(txns["parse_note"].notna().sum())
    if noted:
        warnings.append(f"{noted} ledger row(s) kept with a parse note; review them in L2.")
    untyped = int(txns["type"].isna().sum())
    if untyped:
        warnings.append(f"{untyped} ledger row(s) have no usable amount and no type.")

    type_counts = Counter(txns["type"].dropna())
    report: dict[str, Any] = {
        "sheets_seen": [str(n) for n in workbook],
        "ledger_sheet": str(ledger_name),
        "summary_sheet": None if summary_name is None else str(summary_name),
        "sheets": sheets_info,
        "header_rows": {name: info["header_row"] for name, info in sheets_info.items()},
        "mapped_columns": {name: info["mapped_columns"] for name, info in sheets_info.items()},
        "dropped_credential_columns": cred,
        "dropped_unnamed_columns": unnamed,
        "rows_read": stats["rows_read"],
        "rows_kept": len(txns),
        "rows_skipped": stats["rows_skipped"],
        "blocks": stats["blocks"],
        "holdings": int(txns["fund_key"].nunique()),
        "counts_by_type": {t: int(type_counts.get(t, 0)) for t in TXN_TYPES},
        "switch_pairs": int(txns["link_id"].nunique()),
        "summary_rows": 0 if funds_meta is None else len(funds_meta),
        "as_on_date": stats["as_on_date"],
    }
    _log.info(
        "Ingested %d transactions in %d holdings (dropped %d credential, %d unnamed columns)",
        report["rows_kept"],
        report["holdings"],
        cred,
        unnamed,
    )
    return IngestResult(
        transactions=txns,
        funds_meta=funds_meta,
        as_on_date=stats["as_on_date"],
        report=report,
        warnings=warnings,
    )
