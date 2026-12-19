"""Content-based detection of the ledger and summary sheets and their header rows (L1)."""

from __future__ import annotations

from typing import Any

from ingest import IngestError
from ingest.columns import LEDGER, SUMMARY, ColumnMap, map_columns

HEADER_SCAN_ROWS = 20
MIN_MAPPED = 3
GAP_COLUMNS = 2
"""A run of this many empty header cells ends the table (one empty cell = unnamed column)."""

_LEDGER_REQUIRED = frozenset({"name", "date", "amount"})
_SUMMARY_ANY = frozenset({"sip_amount", "sip_day", "agent"})


def _blank(value: Any) -> bool:
    return value is None or (isinstance(value, str) and not value.strip())


def find_header_row(grid: list[list], kind: str) -> int | None:
    """0-based index of the header row for ``kind`` within the first 20 rows.

    Picks the row with the most cells mapping to ``kind``'s canonical names (ties -> the
    earliest). At least 3 mapped cells are required, otherwise ``None``.
    """
    best, best_count = None, 0
    for r, row in enumerate(grid[:HEADER_SCAN_ROWS]):
        count = len(map_columns(row, kind).columns)
        if count > best_count:
            best, best_count = r, count
    return best if best_count >= MIN_MAPPED else None


def table_bounds(grid: list[list], header_row: int, kind: str = LEDGER) -> tuple[int, int]:
    """Inclusive ``(first_col, last_col)`` of the table whose header is ``header_row``.

    Starts at the first header cell that maps to ``kind`` and extends right over non-empty
    header cells; a single empty cell is kept (an unnamed column), but a run of
    :data:`GAP_COLUMNS` empty cells ends the table. This excludes helper copies further right.

    Raises:
        IngestError: if no header cell on that row maps to ``kind``.
    """
    row = grid[header_row]
    mapped = map_columns(row, kind).columns
    if not mapped:
        raise IngestError(f"Row {header_row + 1} does not look like a {kind} header.")
    first = min(mapped.values())
    last, gap = first, 0
    for c in range(first + 1, len(row)):
        if _blank(row[c]):
            gap += 1
            if gap >= GAP_COLUMNS:
                break
        else:
            last, gap = c, 0
    return first, last


def build_column_map(grid: list[list], header_row: int, kind: str) -> ColumnMap:
    """Map only the header cells inside :func:`table_bounds`; record the bounds on the map."""
    first, last = table_bounds(grid, header_row, kind)
    colmap = map_columns(grid[header_row][first : last + 1], kind, start=first)
    colmap.bounds = (first, last)
    return colmap


def _candidate(grid: list[list], kind: str) -> ColumnMap | None:
    row = find_header_row(grid, kind)
    return None if row is None else build_column_map(grid, row, kind)


def classify_sheets(workbook: dict[str, list[list]]) -> dict[str, str | None]:
    """Find the ledger and (optional) summary sheet by content, not by name or position.

    ledger: header has name + date + amount. summary: header has name and one of
    sip_amount / sip_day / agent. Other sheets are ignored.

    Raises:
        IngestError: if no ledger sheet is found (the message lists the sheets seen).
    """
    ledgers: list[tuple[str, int]] = []
    summaries: list[tuple[str, int]] = []
    for name, grid in workbook.items():
        led = _candidate(grid, LEDGER)
        if led is not None and _LEDGER_REQUIRED <= led.columns.keys():
            ledgers.append((name, len(led.columns)))
        summ = _candidate(grid, SUMMARY)
        if summ is not None and "name" in summ and _SUMMARY_ANY & summ.columns.keys():
            summaries.append((name, len(summ.columns)))

    summary_names = {n for n, _ in summaries}
    pure = [c for c in ledgers if c[0] not in summary_names] or ledgers
    if not pure:
        seen = ", ".join(repr(n) for n in workbook) or "none"
        raise IngestError(
            "No ledger sheet found (it needs columns for fund name, date and amount). "
            f"Sheets seen: {seen}."
        )
    ledger = max(pure, key=lambda c: c[1])[0]
    rest = [c for c in summaries if c[0] != ledger]
    summary = max(rest, key=lambda c: c[1])[0] if rest else None
    return {"ledger": ledger, "summary": summary}
