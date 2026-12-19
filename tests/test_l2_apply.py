"""L2 apply_fixes: decisions, row drops, block sorting, flags, no mutation."""

from __future__ import annotations

from datetime import date

import pandas as pd

from quality.apply import apply_fixes, effective_decision
from quality.issues import FixAction, Severity, make_issue
from tests.l2_helpers import AS_ON, txn, txns


def _issue(fix: FixAction, safe: bool, txn_ids=(), fund_key: str = "", code: str = "X", **details):
    return make_issue(
        code, Severity.INFO, fix, safe, fund_key=fund_key, fund_name="F", src_rows=[1],
        txn_ids=txn_ids, message="m", key_values=(code, fix.value), details=details,
    )  # fmt: skip


def _df() -> pd.DataFrame:
    return txns(
        [
            txn(name="Axis A", d=date(2024, 3, 1)),
            txn(name="Axis A", d=date(2024, 1, 1)),
            txn(name="Axis A", d=None),
            txn(name="Axis A", d=AS_ON, t="VALUATION", amount=500.0),
            txn(name="Axis B", d=date(2024, 2, 1)),
            txn(name="Axis B", d=date(2024, 2, 1)),
        ]
    )


def test_effective_decision() -> None:
    safe, unsafe = _issue(FixAction.KEEP, True), _issue(FixAction.DROP_ROW, False)
    assert effective_decision(safe, {}) == "accept"
    assert effective_decision(unsafe, {}) == "pending"
    assert effective_decision(unsafe, {unsafe.issue_id: {"decision": "accept"}}) == "accept"
    assert effective_decision(safe, {safe.issue_id: {"decision": "reject"}}) == "reject"
    assert effective_decision(safe, {safe.issue_id: {"decision": "bogus"}}) == "accept"


def test_drop_only_when_accepted() -> None:
    df = _df()
    dup = _issue(
        FixAction.DROP_ROW,
        False,
        ("T00006",),
        code="DUPLICATE_TXN",
        related_txn_ids=["T00005", "T00006"],
    )
    clean, applied, pending = apply_fixes(df, [dup], {})
    assert len(clean) == 6 and pending == [dup] and applied == []
    clean, applied, pending = apply_fixes(df, [dup], {dup.issue_id: {"decision": "accept"}})
    assert len(clean) == 5 and "T00006" not in set(clean["txn_id"]) and applied == [dup]
    clean, applied, pending = apply_fixes(df, [dup], {dup.issue_id: {"decision": "reject"}})
    assert len(clean) == 6 and applied == [] and pending == []


def test_sort_block_keeps_valuation_last_and_other_positions() -> None:
    df = _df()
    sort = _issue(FixAction.SORT_BLOCK, True, tuple(df["txn_id"][:4]), fund_key="axis-a__111")
    clean, applied, _ = apply_fixes(df, [sort], {})
    assert applied == [sort]
    block = clean[clean["fund_key"] == "axis-a__111"]
    assert block["txn_id"].tolist() == ["T00002", "T00001", "T00003", "T00004"]
    assert clean["txn_id"].tolist()[4:] == ["T00005", "T00006"]
    rejected, _, _ = apply_fixes(df, [sort], {sort.issue_id: {"decision": "reject"}})
    assert rejected["txn_id"].tolist() == df["txn_id"].tolist()


def test_quality_flags_and_record_only_fixes() -> None:
    df = _df()
    issues = [
        _issue(FixAction.KEEP, True, ("T00001",), code="CODE_MISMATCH"),
        _issue(FixAction.USE_LEDGER_VALUE, True, code="SUMMARY_TOTAL_MISMATCH"),
        _issue(
            FixAction.CONFIRM,
            False,
            (),
            code="SAME_DAY_MULTIPLE",
            related_txn_ids=["T00001", "T00005"],
        ),
    ]
    clean, applied, pending = apply_fixes(df, issues, {})
    assert len(clean) == len(df)
    assert (
        clean.loc[clean["txn_id"] == "T00001", "quality_flags"].iloc[0]
        == "CODE_MISMATCH,SAME_DAY_MULTIPLE"
    )
    assert clean.loc[clean["txn_id"] == "T00002", "quality_flags"].iloc[0] == ""
    assert len(applied) == 2 and len(pending) == 1


def test_input_never_mutated() -> None:
    df = _df()
    df.attrs["as_on_date"] = AS_ON
    before = df.copy(deep=True)
    issues = [
        _issue(FixAction.DROP_ROW, True, ("T00001",)),
        _issue(FixAction.SORT_BLOCK, True, fund_key="axis-a__111"),
    ]
    clean, _, _ = apply_fixes(df, issues, {})
    pd.testing.assert_frame_equal(df, before)
    assert "quality_flags" not in df.columns
    assert clean.attrs["as_on_date"] == AS_ON
