"""Apply accepted fixes (L2). Only accepted DROP_ROW and SORT_BLOCK change data."""

from __future__ import annotations

from collections.abc import Iterable, Mapping

import pandas as pd

from quality.issues import FixAction, Issue

PENDING = "pending"


def effective_decision(issue: Issue, overrides: Mapping[str, Mapping[str, str]]) -> str:
    """The user's override if any, else ``accept`` for safe issues and ``pending`` for unsafe."""
    entry = overrides.get(issue.issue_id)
    if entry and entry.get("decision") in ("accept", "reject"):
        return str(entry["decision"])
    return "accept" if issue.safe else PENDING


def _sort_block(df: pd.DataFrame, fund_key: str) -> pd.DataFrame:
    """Sort one holding by date (blank dates after dated rows, VALUATION last) in place of its
    original rows; other holdings keep their positions."""
    mask = (df["fund_key"] == fund_key).to_numpy()
    block = df[mask]
    ordered = block.assign(
        _val=(block["type"] == "VALUATION").astype(int),
        _nodate=block["date"].isna().astype(int),
        _date=block["date"].map(lambda d: d.toordinal() if hasattr(d, "toordinal") else 0),
    ).sort_values(["_val", "_nodate", "_date", "src_row"], kind="stable")
    positions = [i for i, m in enumerate(mask) if m]
    order = list(range(len(df)))
    for pos, label in zip(positions, ordered.index, strict=True):
        order[pos] = df.index.get_loc(label)
    return df.iloc[order]


def apply_fixes(
    transactions: pd.DataFrame,
    issues: Iterable[Issue],
    overrides: Mapping[str, Mapping[str, str]],
) -> tuple[pd.DataFrame, list[Issue], list[Issue]]:
    """Return ``(clean_df, applied, pending)``; the input DataFrame is never modified.

    ``applied`` = issues whose effective decision is accept (KEEP / USE_LEDGER_VALUE / CONFIRM
    are recorded only). ``pending`` = unsafe issues without a decision. Rejected issues are in
    neither list. ``clean_df`` gains a ``quality_flags`` column: comma-joined codes of every
    issue that touches the row.
    """
    issues = list(issues)
    applied = [i for i in issues if effective_decision(i, overrides) == "accept"]
    pending = [i for i in issues if effective_decision(i, overrides) == PENDING]

    flags: dict[str, set[str]] = {}
    for issue in issues:
        related = set(issue.txn_ids) | set(issue.details.get("related_txn_ids", []))
        for txn in related:
            flags.setdefault(txn, set()).add(issue.code)

    clean = transactions.copy(deep=True)
    clean.attrs = dict(transactions.attrs)
    drop = {t for i in applied if i.fix is FixAction.DROP_ROW for t in i.txn_ids}
    if drop:
        clean = clean[~clean["txn_id"].isin(drop)]
    for issue in applied:
        if issue.fix is FixAction.SORT_BLOCK and issue.fund_key:
            clean = _sort_block(clean, issue.fund_key)
    clean = clean.reset_index(drop=True)
    clean["quality_flags"] = clean["txn_id"].map(lambda t: ",".join(sorted(flags.get(t, ()))))
    return clean, applied, pending
