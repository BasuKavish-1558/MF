"""L2 entry point: ``validate(ingest_result) -> ValidationResult``."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pandas as pd

from ingest.pipeline import IngestResult
from quality.apply import apply_fixes, effective_decision
from quality.checks import CheckContext, run_checks
from quality.issues import Issue, issues_to_df, sort_issues
from quality.link import link_summary
from quality.overrides import load_overrides


@dataclass
class ValidationResult:
    """Output of :func:`validate`.

    Attributes:
        clean_transactions: transactions after accepted fixes, with ``quality_flags``.
        funds_meta: the summary table (unchanged), or None.
        links: summary-row links (see :func:`quality.link.link_summary`).
        issues: every detected issue, sorted by severity.
        issues_df: the same as a DataFrame, plus a ``decision`` column.
        applied: issues whose effective decision is accept.
        pending: unsafe issues awaiting a decision.
        counts: ``{"by_severity": {...}, "by_code": {...}, "total": n}``.
    """

    clean_transactions: pd.DataFrame
    funds_meta: pd.DataFrame | None
    links: pd.DataFrame
    issues: list[Issue]
    issues_df: pd.DataFrame
    applied: list[Issue]
    pending: list[Issue]
    counts: dict[str, Any] = field(default_factory=dict)


def validate(
    ingest_result: IngestResult, overrides_path: str | Path | None = None
) -> ValidationResult:
    """Link, check and apply decisions. ``overrides_path`` defaults to settings.overrides_path.

    Never modifies ``ingest_result``.
    """
    txns = ingest_result.transactions
    meta = ingest_result.funds_meta
    links = link_summary(txns, meta)
    ctx = CheckContext(
        transactions=txns, funds_meta=meta, links=links, as_on_date=ingest_result.as_on_date
    )
    issues = sort_issues(run_checks(ctx))
    overrides = load_overrides(overrides_path)
    clean, applied, pending = apply_fixes(txns, issues, overrides)
    issues_df = issues_to_df(issues)
    issues_df["decision"] = [effective_decision(i, overrides) for i in issues]
    counts = {
        "total": len(issues),
        "by_severity": dict(Counter(i.severity.value for i in issues)),
        "by_code": dict(sorted(Counter(i.code for i in issues).items())),
    }
    return ValidationResult(
        clean_transactions=clean,
        funds_meta=meta,
        links=links,
        issues=issues,
        issues_df=issues_df,
        applied=applied,
        pending=pending,
        counts=counts,
    )
