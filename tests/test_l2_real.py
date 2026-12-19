"""Opt-in L2 test against the user's REAL workbook (CLAUDE.md hard rule 2).

Skipped unless ``MF_REAL_WORKBOOK`` points to a file outside the repo. Uses a temporary
overrides file (never data/overrides.json). Extra issues beyond the listed anchors do not fail
the test; they are printed (run with ``-s``) for review. Output shows amounts and fund names only.
"""

from __future__ import annotations

import os
from collections import Counter
from datetime import date
from pathlib import Path

import pytest

from core.utils import PROJECT_ROOT
from ingest.pipeline import ingest
from quality.issues import Issue
from quality.run import ValidationResult, validate

_ENV = os.environ.get("MF_REAL_WORKBOOK", "")
_PATH = Path(_ENV).resolve() if _ENV else None
_OUTSIDE = _PATH is not None and PROJECT_ROOT.resolve() not in _PATH.parents

pytestmark = pytest.mark.skipif(
    not (_PATH and _PATH.is_file() and _OUTSIDE),
    reason="set MF_REAL_WORKBOOK to a workbook outside the repo to run",
)

ANCHORED: set[tuple[str, str]] = set()  # (code, fund_key) covered by an assertion below
EXPECTED_SHARED = ({"hdfc", "tata"}, {"nippon", "pgim"})  # houses sharing one folio


@pytest.fixture(scope="module")
def real(tmp_path_factory: pytest.TempPathFactory) -> ValidationResult:
    assert _PATH is not None
    return validate(ingest(_PATH), tmp_path_factory.mktemp("ov") / "ov.json")


def _key(res: ValidationResult, *parts: str, switch_in: bool = False) -> str:
    """The single fund_key whose (pre-note) name contains every part; with ``switch_in``, the
    one of them that receives switch-ins. (No folio is written in this file.)"""
    df = res.clean_transactions.groupby("fund_key")[["fund_name_raw", "folio"]].first()
    name = df["fund_name_raw"].str.lower().str.split("switch").str[0]
    mask = name.notna()
    for part in parts:
        mask &= name.str.contains(part.lower(), regex=False)
    if switch_in:
        tx = res.clean_transactions
        mask &= df.index.isin(tx.loc[tx["type"] == "SWITCH_IN", "fund_key"])
    keys = df.index[mask].tolist()
    assert len(keys) == 1, f"{parts} switch_in={switch_in} matched {len(keys)} holdings"
    return keys[0]


def _digits(text: object) -> str:
    return "".join(ch for ch in str(text) if ch.isdigit())


def _shared(res: ValidationResult) -> dict[str, frozenset[str]]:
    """FOLIO_SHARED_ACROSS_AMC: folio (digits) -> the fund houses its message names."""
    return {i.details["folio"]: frozenset(i.message.split("(")[-1].split(")")[0].split(", "))
            for i in res.issues if i.code == "FOLIO_SHARED_ACROSS_AMC"}  # fmt: skip


def _folio_digits(res: ValidationResult, part: str) -> set[str]:
    """Digits of the ledger folios of the holdings whose name contains ``part``."""
    tx = res.clean_transactions
    rows = tx[tx["fund_name_raw"].str.lower().str.contains(part, regex=False)]
    return {_digits(f) for f in rows["folio"].dropna()}


def _of(res: ValidationResult, code: str) -> dict[str, list[Issue]]:
    out: dict[str, list[Issue]] = {}
    for i in res.issues:
        if i.code == code:
            out.setdefault(i.fund_key, []).append(i)
    return out


def _anchor(code: str, key: str) -> None:
    ANCHORED.add((code, key))


def test_links(real: ValidationResult) -> None:
    assert len(real.links) == 55
    assert real.clean_transactions["fund_key"].nunique() == 55
    assert not _of(real, "UNLINKED_HOLDING") and not _of(real, "UNLINKED_SUMMARY_ROW")


def test_summary_total_mismatch_exactly_five(real: ValidationResult) -> None:
    expected = {
        _key(real, "axis growth opportunities"): (245000, 260000),
        _key(real, "axis small cap"): (200000, 215000),
        _key(real, "axis mid cap"): (195000, 210000),
        _key(real, "canara robeco blue chip"): (250000, 260000),
        _key(real, "axis india manufacturing", switch_in=True): (283525, 303525),
    }
    found = _of(real, "SUMMARY_TOTAL_MISMATCH")
    assert set(found) == set(expected)
    for key, (sheet, ledger) in expected.items():
        d = found[key][0].details
        assert d["sheet_value"] == pytest.approx(sheet) and d["ledger_value"] == pytest.approx(
            ledger
        )
        _anchor("SUMMARY_TOTAL_MISMATCH", key)


def test_summary_includes_valuation(real: ValidationResult) -> None:
    key = _key(real, "nippon india nifty 500 momentum 50")
    issue = _of(real, "SUMMARY_INCLUDES_VALUATION")[key][0]
    assert issue.details["sheet_value"] == pytest.approx(1864.51)
    assert issue.details["ledger_value"] == pytest.approx(20000)
    assert key not in _of(real, "SUMMARY_TOTAL_MISMATCH")
    _anchor("SUMMARY_INCLUDES_VALUATION", key)


def test_single_holding_anchors(real: ValidationResult) -> None:
    xirr = _key(real, "quant small cap")
    assert xirr in _of(real, "SUMMARY_XIRR_SUSPECT")
    _anchor("SUMMARY_XIRR_SUSPECT", xirr)

    tata = _key(real, "tata nifty capital markets")
    start = _of(real, "START_DATE_MISMATCH")[tata][0].details
    assert start["sheet_value"] == date(2025, 4, 6) and start["ledger_value"] == date(2024, 10, 19)
    _anchor("START_DATE_MISMATCH", tata)

    blue = _key(real, "axis bluechip")
    exited = _of(real, "EXITED_HOLDING_HAS_VALUE")[blue][0].details
    assert exited["sheet_value"] == pytest.approx(253525)
    _anchor("EXITED_HOLDING_HAS_VALUE", blue)

    dsp = _key(real, "dsp healthcare")
    value = _of(real, "SUMMARY_VALUE_MISMATCH")[dsp][0].details
    assert value["sheet_value"] == pytest.approx(41071.55)
    assert value["ledger_value"] == pytest.approx(20856.55)
    _anchor("SUMMARY_VALUE_MISMATCH", dsp)

    mfg = _key(real, "axis india manufacturing", switch_in=True)
    note = _of(real, "SWITCH_NOTE_MISMATCH")[mfg][0].details
    assert note["note_amount"] == pytest.approx(288455.01)
    assert sorted(note["switch_in_amounts"]) == pytest.approx([10213, 14868, 228444])
    assert note["switch_in_total"] == pytest.approx(253525)
    _anchor("SWITCH_NOTE_MISMATCH", mfg)


def test_duplicates(real: ValidationResult) -> None:
    mfg = _key(real, "axis india manufacturing", switch_in=True)
    dups = _of(real, "DUPLICATE_TXN")[mfg]
    hit = [i for i in dups if "05-Mar-2025" in i.message]
    assert len(hit) == 1
    assert hit[0].details["count"] == 2 and "-₹5,000.00 at NAV 11.87" in hit[0].message
    _anchor("DUPLICATE_TXN", mfg)

    sbi = _key(real, "sbi flexicap")
    flagged = [
        i for code in ("DUPLICATE_TXN", "SAME_DAY_MULTIPLE")
        for i in _of(real, code).get(sbi, []) if "21-Nov-2024" in i.message
    ]  # fmt: skip
    assert len(flagged) == 1
    _anchor(flagged[0].code, sbi)


def _usual_codes(res: ValidationResult, part: str) -> set[str]:
    """The usual (most common) MF Code of each holding whose name contains ``part``, read from
    the workbook at run time: the sheet's MF Codes are not quoted in this file."""
    tx = res.clean_transactions
    out = set()
    for _, rows in tx[tx["code_raw"].notna()].groupby("fund_key"):
        if part in str(rows["fund_name_raw"].iloc[0]).lower():
            out.add(Counter(rows["code_raw"]).most_common(1)[0][0])
    return out


def test_code_mismatch(real: ValidationResult) -> None:
    found = _of(real, "CODE_MISMATCH")
    # The odd rows carry the Axis India Manufacturing holdings' usual code (read at run time).
    manufacturing = _usual_codes(real, "axis india manufacturing")
    assert len(manufacturing) == 1
    for parts, rows in ((("axis growth opportunities",), 3), (("axis mid cap",), 1)):
        key = _key(real, *parts)
        issue = found[key][0]
        assert len(issue.txn_ids) == rows and issue.details["codes"] == sorted(manufacturing)
        _anchor("CODE_MISMATCH", key)


def test_unsorted_only_bluechip(real: ValidationResult) -> None:
    blue = _key(real, "axis bluechip")
    assert set(_of(real, "UNSORTED_BLOCK")) == {blue}
    _anchor("UNSORTED_BLOCK", blue)
    rows = real.clean_transactions[real.clean_transactions["fund_key"] == blue]
    dates = [d for d, t in zip(rows["date"], rows["type"], strict=True) if t != "VALUATION"]
    assert dates == sorted(dates)


def test_folio_conflicts(real: ValidationResult) -> None:
    found = _of(real, "FOLIO_CONFLICT")
    for parts in (("pgim",), ("dsp healthcare",), ("dsp nifty top 10",)):
        key = _key(real, *parts)
        assert key in found
        _anchor("FOLIO_CONFLICT", key)


def test_folio_shared_across_amc(real: ValidationResult) -> None:
    shared = _shared(real)
    by_houses = {h: f for f, h in shared.items()}
    for houses in EXPECTED_SHARED:
        folio = by_houses[frozenset(houses)]
        for house in houses:  # the flagged folio is the ledger folio of both houses' holdings
            assert folio in _folio_digits(real, house), house
    # Several schemes of ONE fund house (Motilal Oswal) sharing a folio are not flagged.
    tx = real.clean_transactions
    mot = tx[tx["fund_name_raw"].str.lower().str.contains("motilal", regex=False)]
    per_folio = mot.groupby("folio")["fund_key"].nunique()
    same_house = {_digits(f) for f in per_folio[per_folio >= 2].index}
    assert same_house and not (same_house & set(shared))
    _anchor("FOLIO_SHARED_ACROSS_AMC", "")


def test_no_error_level_data_issues(real: ValidationResult) -> None:
    for code in ("MISSING_DATE", "MISSING_AMOUNT", "ZERO_OR_NEGATIVE_NAV", "FUTURE_DATE"):
        assert not _of(real, code), code


def test_zz_print_extra_issues(real: ValidationResult) -> None:
    """Not an assertion on content: lists issues not covered by an anchor, for review."""
    shared_ok = {f for f, h in _shared(real).items() if set(h) in EXPECTED_SHARED}
    extras = [
        i for i in real.issues
        if (i.code, i.fund_key) not in ANCHORED
        and not (i.code == "FOLIO_SHARED_ACROSS_AMC" and i.details.get("folio") in shared_ok)
    ]  # fmt: skip
    print(f"\n--- {len(extras)} extra issue(s) beyond the anchors ---")
    for i in extras:
        print(f"[{i.severity.value}] {i.code} | {i.fund_name[:60]} | {i.message}")
    print(f"--- total issues {len(real.issues)}; clean rows {len(real.clean_transactions)} ---")
