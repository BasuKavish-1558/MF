"""L2 issue model: stable ids, frozen dataclass, DataFrame view, ordering."""

from __future__ import annotations

import dataclasses

import pytest

from quality.issues import (
    ISSUE_COLUMNS,
    FixAction,
    Issue,
    Severity,
    issues_to_df,
    make_issue,
    make_issue_id,
    sort_issues,
)


def _issue(code: str = "X", severity: Severity = Severity.INFO, rows=(3, 1), keys=("a",)) -> Issue:
    return make_issue(
        code, severity, FixAction.KEEP, True, fund_key="k", fund_name="Fund K",
        src_rows=rows, txn_ids=("T1",), key_values=keys, message="msg", details={"v": 1},
    )  # fmt: skip


def test_issue_id_is_12_hex_and_deterministic() -> None:
    a, b = _issue(), _issue()
    assert a.issue_id == b.issue_id
    assert len(a.issue_id) == 12 and int(a.issue_id, 16) >= 0


def test_issue_id_ignores_row_order_but_not_content() -> None:
    assert make_issue_id("C", "k", [3, 1], ["x"]) == make_issue_id("C", "k", [1, 3], ["x"])
    base = make_issue_id("C", "k", [1, 3], ["x"])
    assert make_issue_id("D", "k", [1, 3], ["x"]) != base
    assert make_issue_id("C", "j", [1, 3], ["x"]) != base
    assert make_issue_id("C", "k", [1, 4], ["x"]) != base
    assert make_issue_id("C", "k", [1, 3], ["y"]) != base


def test_issue_is_frozen_and_hashable() -> None:
    issue = _issue()
    with pytest.raises(dataclasses.FrozenInstanceError):
        issue.code = "Y"  # type: ignore[misc]
    assert hash(issue) == hash(_issue())
    assert issue.src_rows == (1, 3)


def test_issues_to_df() -> None:
    df = issues_to_df([_issue(), _issue("Y", Severity.ERROR)])
    assert list(df.columns) == ISSUE_COLUMNS
    assert df["severity"].tolist() == ["INFO", "ERROR"]
    assert df["fix"].tolist() == ["KEEP", "KEEP"]
    assert issues_to_df([]).empty


def test_sort_issues_by_severity_then_code() -> None:
    issues = [
        _issue("B", Severity.INFO),
        _issue("A", Severity.WARNING),
        _issue("Z", Severity.ERROR),
    ]
    assert [i.code for i in sort_issues(issues)] == ["Z", "A", "B"]
