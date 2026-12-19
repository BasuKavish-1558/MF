"""L2 checks: one positive and one negative case per issue code, on tiny synthetic data."""

from __future__ import annotations

from datetime import date
from typing import Any

import pytest

from ingest.pipeline import IngestResult
from quality import checks as C
from quality.issues import FixAction, Severity
from quality.link import link_summary
from tests.l2_helpers import AS_ON, ctx, meta, txn, txns

A = "Axis Alpha Fund"
KEY = "axis-alpha-fund__111"


def _codes(issues: list) -> list[str]:
    return [i.code for i in issues]


def _sip(dates: list[date], amounts: list[float] | None = None, **kw: Any) -> list[dict]:
    amounts = amounts or [-1000.0] * len(dates)
    return [txn(d=d, amount=a, **kw) for d, a in zip(dates, amounts, strict=True)]


def _val(amount: float = 5000.0, d: date = AS_ON) -> dict:
    return txn(d=d, t="VALUATION", amount=amount, nav=12.0)


def _summary(**fields: Any) -> Any:
    base = {"name_raw": A, "folio": "111", "mode": "SIP", "src_row": 3}
    base.update(fields)
    return meta([base])


# ---------------------------------------------------------------- DUPLICATE_TXN / SAME_DAY


def test_duplicate_positive_and_negative() -> None:
    rows = [txn(), txn(), txn(), _val(), _val()]
    issues = C.check_duplicates(ctx(txns(rows)))
    assert _codes(issues) == ["DUPLICATE_TXN"]
    i = issues[0]
    assert i.txn_ids == ("T00002", "T00003")  # every copy after the first
    assert i.details["keep_txn_id"] == "T00001"
    assert (i.severity, i.fix, i.safe) == (Severity.WARNING, FixAction.DROP_ROW, False)
    assert "₹" in i.message and "05-Jan-2024" in i.message
    assert C.check_duplicates(ctx(txns([txn(), txn(nav=11.0)]))) == []


def test_same_day_positive_and_negative() -> None:
    issues = C.check_same_day(ctx(txns([txn(), txn(amount=-500.0)])))
    assert _codes(issues) == ["SAME_DAY_MULTIPLE"]
    assert (issues[0].severity, issues[0].fix, issues[0].safe) == (
        Severity.INFO,
        FixAction.CONFIRM,
        False,
    )
    assert C.check_same_day(ctx(txns([txn(), txn()]))) == []  # exact duplicates only
    assert C.check_same_day(ctx(txns([txn(), _val(d=date(2024, 1, 5))]))) == []


# ---------------------------------------------------------------- CODE / ORDER / MISSING / NAV / FUTURE


def test_code_mismatch() -> None:
    issues = C.check_code_mismatch(ctx(txns([txn(), txn(), txn(code="C2"), txn(code=None)])))
    assert _codes(issues) == ["CODE_MISMATCH"]
    assert issues[0].txn_ids == ("T00003",) and issues[0].safe and issues[0].fix is FixAction.KEEP
    assert C.check_code_mismatch(ctx(txns([txn(), txn(code=None)]))) == []
    assert C.check_code_mismatch(ctx(txns([txn(code=None)]))) == []


def test_unsorted_block() -> None:
    rows = [txn(d=date(2024, 3, 1)), txn(d=date(2024, 1, 1)), _val()]
    issues = C.check_unsorted(ctx(txns(rows)))
    assert _codes(issues) == ["UNSORTED_BLOCK"]
    assert (issues[0].fix, issues[0].safe) == (FixAction.SORT_BLOCK, True)
    ok = [txn(d=date(2024, 1, 1)), txn(d=None), txn(d=date(2024, 3, 1)), _val()]
    assert C.check_unsorted(ctx(txns(ok))) == []


def test_missing_date_and_amount() -> None:
    rows = [txn(d=None, note="missing date"), txn(amount=None, t=None, note="missing amount"),
            txn(amount=0.0, t=None, note="zero amount"), txn()]  # fmt: skip
    issues = C.check_missing(ctx(txns(rows)))
    assert _codes(issues) == ["MISSING_DATE", "MISSING_AMOUNT", "MISSING_AMOUNT"]
    assert all(i.severity is Severity.ERROR and i.fix is FixAction.DROP_ROW for i in issues)
    both = C.check_missing(ctx(txns([txn(d=None, amount=None)])))
    assert _codes(both) == ["MISSING_DATE", "MISSING_AMOUNT"]
    assert C.check_missing(ctx(txns([txn()]))) == []


def test_zero_or_negative_nav() -> None:
    issues = C.check_nav(ctx(txns([txn(nav=0.0), txn(nav=-1.0), txn(nav=None), txn()])))
    assert _codes(issues) == ["ZERO_OR_NEGATIVE_NAV"] * 2
    assert C.check_nav(ctx(txns([txn(nav=None)]))) == []  # null NAV: L3 fills it


def test_future_date() -> None:
    issues = C.check_future(ctx(txns([txn(d=date(2025, 5, 1)), txn(d=None), _val()])))
    assert _codes(issues) == ["FUTURE_DATE"]
    assert C.check_future(ctx(txns([txn(d=AS_ON)]))) == []
    assert C.check_future(ctx(txns([txn(d=date(2030, 1, 1))]), as_on=None)) == []


# ---------------------------------------------------------------- summary checks


def _linked(rows: list[dict], **summary: Any) -> C.CheckContext:
    return ctx(txns(rows), _summary(**summary), {KEY: 3})


def test_summary_total_mismatch() -> None:
    rows = [txn(amount=-1000.0), txn(t="SWITCH_IN", amount=-2000.0, d=date(2024, 2, 1)), _val(5000)]
    issues = C.check_summary_totals(_linked(rows, sheet_invested=2500.0))
    assert _codes(issues) == ["SUMMARY_TOTAL_MISMATCH"]
    assert issues[0].details["ledger_value"] == 3000 and issues[0].details["sheet_value"] == 2500
    assert issues[0].fix is FixAction.USE_LEDGER_VALUE and issues[0].safe
    assert C.check_summary_totals(_linked(rows, sheet_invested=3000.5)) == []  # within Rs 1
    assert C.check_summary_totals(_linked(rows, sheet_invested=None)) == []


def test_summary_includes_valuation_replaces_total_mismatch() -> None:
    rows = [txn(amount=-20000.0), _val(18135.49)]
    issues = C.check_summary_totals(_linked(rows, sheet_invested=1864.51))
    assert _codes(issues) == ["SUMMARY_INCLUDES_VALUATION"]
    assert issues[0].severity is Severity.ERROR
    exited = [txn(amount=-20000.0)]  # no valuation: plain mismatch
    assert _codes(C.check_summary_totals(_linked(exited, sheet_invested=1864.51))) == [
        "SUMMARY_TOTAL_MISMATCH"
    ]


def test_summary_value_and_exited() -> None:
    rows = [txn(), _val(20856.55)]
    issues = C.check_summary_value(_linked(rows, sheet_value=41071.55))
    assert _codes(issues) == ["SUMMARY_VALUE_MISMATCH"]
    assert C.check_summary_value(_linked(rows, sheet_value=20856.0)) == []
    exited = [txn(), txn(t="SWITCH_OUT", amount=1000.0, d=date(2024, 2, 1))]
    assert _codes(C.check_summary_value(_linked(exited, sheet_value=253525.0))) == [
        "EXITED_HOLDING_HAS_VALUE"
    ]
    assert C.check_summary_value(_linked(exited, sheet_value=0.0)) == []
    assert C.check_summary_value(_linked(exited, sheet_value=None)) == []


def test_summary_xirr_suspect() -> None:
    rows = [txn(), _val()]
    assert _codes(C.check_summary_xirr(_linked(rows, sheet_xirr=0.0))) == ["SUMMARY_XIRR_SUSPECT"]
    assert _codes(C.check_summary_xirr(_linked(rows, sheet_xirr=None))) == ["SUMMARY_XIRR_SUSPECT"]
    assert C.check_summary_xirr(_linked(rows, sheet_xirr=0.12)) == []
    assert C.check_summary_xirr(_linked([txn()], sheet_xirr=0.0)) == []  # no valuation


def test_start_date_mismatch() -> None:
    rows = [txn(d=date(2024, 10, 19)), _val()]
    issues = C.check_start_date(_linked(rows, start_date=AS_ON))
    assert _codes(issues) == ["START_DATE_MISMATCH"]
    assert issues[0].details["difference_days"] == 169
    assert C.check_start_date(_linked(rows, start_date=date(2024, 10, 25))) == []  # 6 days
    assert C.check_start_date(_linked(rows, start_date=None)) == []


def test_folio_conflict() -> None:
    issues = C.check_folio_conflict(_linked([txn()], folio="5343605635"))
    assert _codes(issues) == ["FOLIO_CONFLICT"] and not issues[0].safe
    assert C.check_folio_conflict(_linked([txn()], folio="1/11")) == []  # digits equal
    assert C.check_folio_conflict(_linked([txn()], folio=None)) == []


def test_folio_shared_across_amc() -> None:
    rows = [txn(name="Tata Alpha Fund", folio="73229404 /82"), txn(name="HDFC Multi Fund", folio="7322940482"),
            txn(name="Motilal Small Fund", folio="9103"), txn(name="Motilal Large Fund", folio="9103")]  # fmt: skip
    issues = C.check_folio_shared(ctx(txns(rows)))
    assert _codes(issues) == ["FOLIO_SHARED_ACROSS_AMC"]
    assert issues[0].details["folio"] == "7322940482"
    assert "hdfc" in issues[0].message and "tata" in issues[0].message


def test_switch_note_mismatch() -> None:
    note = "Axis Alpha Fund switched from Axis Beta on 28-Feb-24 - amount Rs 288455.01"
    rows = [
        txn(t="SWITCH_IN", amount=-228444.0),
        txn(t="SWITCH_IN", amount=-25081.0, d=date(2024, 5, 1)),
    ]
    issues = C.check_switch_note(_linked(rows, name_raw=note))
    assert _codes(issues) == ["SWITCH_NOTE_MISMATCH"]
    assert issues[0].details["switch_in_total"] == 253525
    assert C.check_switch_note(_linked(rows, name_raw=note.replace("288455.01", "253,525"))) == []
    assert C.check_switch_note(_linked(rows, exit_load_text="switch of Rs 228444 done")) == []
    assert (
        C.check_switch_note(_linked(rows, name_raw="Axis Alpha amount Rs 5")) == []
    )  # no 'switch'
    assert C.check_switch_note(_linked(rows, target="switched, no amount")) == []
    assert _codes(C.check_switch_note(_linked([txn()], exit_load_text="switched in ₹500"))) == [
        "SWITCH_NOTE_MISMATCH"
    ]


def test_sip_gap() -> None:
    dates = [date(2024, 1, 5), date(2024, 2, 5), date(2024, 5, 6), date(2024, 6, 5)]
    issues = C.check_sip_gap(_linked([*_sip(dates), _val()]))
    assert _codes(issues) == ["SIP_GAP"]
    assert issues[0].details["gaps"][0][2] == 91
    monthly = [date(2024, m, 5) for m in range(1, 6)]
    assert C.check_sip_gap(_linked(_sip(monthly))) == []
    assert C.check_sip_gap(_linked(_sip(dates), mode="LUMPSUM")) == []


def test_irregular_sip_amount() -> None:
    dates = [date(2024, m, 5) for m in range(1, 5)]
    issues = C.check_irregular_sip(_linked(_sip(dates, [-1000, -1000, -1500, -1000])))
    assert _codes(issues) == ["IRREGULAR_SIP_AMOUNT"] and issues[0].txn_ids == ("T00003",)
    switch = [*_sip(dates), txn(t="SWITCH_IN", amount=-9999.0)]
    assert C.check_irregular_sip(_linked(switch)) == []  # SWITCH_IN excluded
    assert (
        C.check_irregular_sip(_linked(_sip(dates, [-1000, -1000, -1500, -1000]), mode="LUMPSUM"))
        == []
    )
    assert C.check_irregular_sip(_linked([_val()])) == []


def test_unlinked() -> None:
    t = txns([txn(), txn(name="Axis Beta Fund")])
    m = meta([{"name_raw": A, "src_row": 3}, {"name_raw": "Zeta Liquid", "src_row": 4}])
    issues = C.check_unlinked(ctx(t, m, {KEY: 3}))
    assert sorted(_codes(issues)) == ["UNLINKED_HOLDING", "UNLINKED_SUMMARY_ROW"]
    assert C.check_unlinked(ctx(t, None)) == []  # no summary sheet: nothing to link
    assert (
        C.check_unlinked(ctx(txns([txn()]), meta([{"name_raw": A, "src_row": 3}]), {KEY: 3})) == []
    )


def test_all_checks_registered() -> None:
    assert len(C.ALL_CHECKS) == 17
    assert all(callable(c) for c in C.ALL_CHECKS)


def test_checks_on_fixture_produce_exact_set(
    result: IngestResult, expected: dict[str, Any]
) -> None:
    links = link_summary(result.transactions, result.funds_meta)
    context = C.CheckContext(result.transactions, result.funds_meta, links, result.as_on_date)
    got = sorted((i.code, i.fund_key) for i in C.run_checks(context))
    assert got == expected["l2_issues"]


@pytest.mark.parametrize("value", [None, float("nan")])
def test_missing_helper(value: Any) -> None:
    assert C._missing(value)
    assert not C._missing("x")
