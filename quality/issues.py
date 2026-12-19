"""Issue model (L2): what is wrong, where, and how it would be fixed."""

from __future__ import annotations

import hashlib
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from enum import Enum
from typing import Any

import pandas as pd


class Severity(str, Enum):
    """How serious an issue is."""

    ERROR = "ERROR"
    WARNING = "WARNING"
    INFO = "INFO"


class FixAction(str, Enum):
    """What accepting an issue does."""

    KEEP = "KEEP"  # acknowledge, no change
    DROP_ROW = "DROP_ROW"  # remove the issue's txn_ids
    SORT_BLOCK = "SORT_BLOCK"  # sort the holding's rows by date, VALUATION last
    USE_LEDGER_VALUE = "USE_LEDGER_VALUE"  # ignore the sheet's summary figure (later layers)
    CONFIRM = "CONFIRM"  # the user must look; no automatic change


SEVERITY_ORDER = {Severity.ERROR: 0, Severity.WARNING: 1, Severity.INFO: 2}

ISSUE_COLUMNS = [
    "issue_id",
    "severity",
    "code",
    "fund_key",
    "fund_name",
    "src_rows",
    "txn_ids",
    "message",
    "fix",
    "safe",
    "details",
]


@dataclass(frozen=True)
class Issue:
    """One detected data problem.

    ``issue_id`` is stable across runs (see :func:`make_issue_id`), so user decisions keyed by it
    survive re-ingestion of the same workbook. ``details`` holds machine-readable values (sheet
    value, ledger value, difference, ...); it is excluded from hashing and equality.
    """

    issue_id: str
    code: str
    severity: Severity
    fund_key: str
    fund_name: str
    src_rows: tuple[int, ...]
    txn_ids: tuple[str, ...]
    message: str
    fix: FixAction
    safe: bool
    details: dict[str, Any] = field(default_factory=dict, compare=False, hash=False)


def make_issue_id(
    code: str, fund_key: str, src_rows: Iterable[int], key_values: Sequence[Any] = ()
) -> str:
    """First 12 hex chars of sha1(code | fund_key | sorted src_rows | key values)."""
    rows = ",".join(str(r) for r in sorted(int(r) for r in src_rows))
    keys = "|".join(str(v) for v in key_values)
    raw = f"{code}|{fund_key}|{rows}|{keys}"
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:12]


def make_issue(
    code: str,
    severity: Severity,
    fix: FixAction,
    safe: bool,
    *,
    fund_key: str,
    fund_name: str,
    src_rows: Iterable[int],
    message: str,
    txn_ids: Iterable[str] = (),
    key_values: Sequence[Any] = (),
    details: dict[str, Any] | None = None,
) -> Issue:
    """Build an :class:`Issue`, computing its stable ``issue_id``."""
    rows = tuple(sorted(int(r) for r in src_rows))
    return Issue(
        issue_id=make_issue_id(code, fund_key, rows, key_values),
        code=code,
        severity=severity,
        fund_key=fund_key,
        fund_name=fund_name,
        src_rows=rows,
        txn_ids=tuple(txn_ids),
        message=message,
        fix=fix,
        safe=safe,
        details=dict(details or {}),
    )


def sort_issues(issues: Iterable[Issue]) -> list[Issue]:
    """Severity first (ERROR..INFO), then code, fund_key and rows."""
    return sorted(
        issues, key=lambda i: (SEVERITY_ORDER[i.severity], i.code, i.fund_key, i.src_rows)
    )


def issues_to_df(issues: Iterable[Issue]) -> pd.DataFrame:
    """Issues as a DataFrame (enums as their string values)."""
    records = [
        {
            "issue_id": i.issue_id,
            "severity": i.severity.value,
            "code": i.code,
            "fund_key": i.fund_key,
            "fund_name": i.fund_name,
            "src_rows": i.src_rows,
            "txn_ids": i.txn_ids,
            "message": i.message,
            "fix": i.fix.value,
            "safe": i.safe,
            "details": i.details,
        }
        for i in issues
    ]
    return pd.DataFrame.from_records(records, columns=ISSUE_COLUMNS)
