"""L2 end to end on the synthetic fixture: every acceptance anchor, plus the demo command."""

from __future__ import annotations

import copy
import subprocess
import sys
from pathlib import Path
from typing import Any

import pandas as pd
import pytest
from openpyxl import load_workbook as open_xlsx

from core.utils import PROJECT_ROOT
from ingest.pipeline import IngestResult, ingest
from quality import overrides as ov
from quality.run import validate
from scripts.inspect import main as inspect_main
from tests.fixtures.make_messy_workbook import SECRETS, write_ledger_csv


def _dup(res: Any) -> Any:
    return next(i for i in res.issues if i.code == "DUPLICATE_TXN")


def test_exact_issue_set(result: IngestResult, expected: dict[str, Any], tmp_path: Path) -> None:
    res = validate(result, tmp_path / "ov.json")
    got = sorted((i.code, i.fund_key) for i in res.issues)
    assert got == expected["l2_issues"]
    assert len({i.issue_id for i in res.issues}) == len(res.issues)
    assert res.counts["total"] == len(expected["l2_issues"])
    assert sum(res.counts["by_code"].values()) == res.counts["total"]
    assert res.counts["by_severity"] == {"ERROR": 4, "WARNING": 11, "INFO": 5}
    assert list(res.issues_df["issue_id"]) == [i.issue_id for i in res.issues]
    assert len(res.links) == len(expected["linked_holdings"])


def test_ids_stable_across_runs_and_sheet_renames(messy_path: Path, tmp_path: Path) -> None:
    ids1 = {i.issue_id for i in validate(ingest(messy_path), tmp_path / "a.json").issues}
    ids2 = {i.issue_id for i in validate(ingest(messy_path), tmp_path / "b.json").issues}
    wb = open_xlsx(messy_path)
    wb["Txns"].title = "Ledger 2025"
    wb["Summary"].title = "Autopay"
    wb.move_sheet("NPS", offset=-2)
    renamed = tmp_path / "renamed.xlsx"
    wb.save(renamed)
    ids3 = {i.issue_id for i in validate(ingest(renamed), tmp_path / "c.json").issues}
    assert ids1 == ids2 == ids3


def test_defaults_apply_safe_and_hold_unsafe(
    result: IngestResult, expected: dict, tmp_path: Path
) -> None:
    res = validate(result, tmp_path / "ov.json")
    clean = res.clean_transactions
    blue = clean[clean["fund_key"] == expected["funds"]["alpha_bluechip"]["fund_key"]]
    dates = [d for d, t in zip(blue["date"], blue["type"], strict=True) if t != "VALUATION"]
    assert dates == sorted(dates)  # safe SORT_BLOCK applied
    assert len(clean) == len(result.transactions)  # unsafe DROP_ROWs pending
    dup = _dup(res)
    assert dup in res.pending and all(i.safe for i in res.applied)
    assert all(not i.safe for i in res.pending)
    assert set(dup.txn_ids) <= set(clean["txn_id"])
    assert "UNSORTED_BLOCK" in blue["quality_flags"].iloc[0]


def test_accept_reject_and_persistence(result: IngestResult, tmp_path: Path) -> None:
    path = tmp_path / "ov.json"
    dup = _dup(validate(result, path))
    ov.set_decision(path, dup.issue_id, "accept")
    accepted = validate(result, path)
    assert len(accepted.clean_transactions) == len(result.transactions) - 1
    assert not set(dup.txn_ids) & set(accepted.clean_transactions["txn_id"])
    assert dup in accepted.applied and dup not in accepted.pending
    # a fresh process sees the same decision and drops the same row
    code = (
        "import sys; from ingest.pipeline import ingest; from quality.run import validate; "
        "r = validate(ingest(sys.argv[1]), sys.argv[2]); print(len(r.clean_transactions))"
    )
    src = result.report["ledger_sheet"]
    assert src == "Txns"
    ov.set_decision(path, dup.issue_id, "reject")
    rejected = validate(result, path)
    assert len(rejected.clean_transactions) == len(result.transactions)
    assert dup not in rejected.pending and dup not in rejected.applied
    ov.set_decision(path, dup.issue_id, "accept")
    out = subprocess.run(
        [sys.executable, "-c", code, str(_fixture_path(result, tmp_path)), str(path)],
        cwd=PROJECT_ROOT, capture_output=True, check=False, text=True,
    )  # fmt: skip
    assert out.stdout.strip() == str(len(result.transactions) - 1)


def _fixture_path(result: IngestResult, tmp_path: Path) -> Path:
    from tests.fixtures.make_messy_workbook import build

    path = tmp_path / "fresh.xlsx"
    build(path)
    return path


def test_corrupt_overrides_still_runs(result: IngestResult, tmp_path: Path) -> None:
    path = tmp_path / "ov.json"
    path.write_text("{corrupt", encoding="utf-8")
    res = validate(result, path)
    assert (tmp_path / "ov.json.bak").is_file()
    assert res.counts["total"] > 0


def test_input_unchanged(messy_path: Path, tmp_path: Path) -> None:
    ingested = ingest(messy_path)
    before_t = ingested.transactions.copy(deep=True)
    before_m = ingested.funds_meta.copy(deep=True)
    before_report = copy.deepcopy(ingested.report)
    ov.set_decision(
        tmp_path / "ov.json", _dup(validate(ingested, tmp_path / "ov.json")).issue_id, "accept"
    )
    validate(ingested, tmp_path / "ov.json")
    pd.testing.assert_frame_equal(ingested.transactions, before_t)
    pd.testing.assert_frame_equal(ingested.funds_meta, before_m)
    assert ingested.report == before_report


def test_no_credential_text_in_issues(result: IngestResult, tmp_path: Path) -> None:
    res = validate(result, tmp_path / "ov.json")
    blob = repr(res.issues) + res.issues_df.to_string() + repr([i.details for i in res.issues])
    for secret in SECRETS:
        assert secret not in blob


def test_ledger_only_csv(tmp_path: Path) -> None:
    path = tmp_path / "ledger.csv"
    write_ledger_csv(path)
    res = validate(ingest(path), tmp_path / "ov.json")
    codes = {i.code for i in res.issues}
    assert res.links.empty and res.funds_meta is None
    assert not codes & {"UNLINKED_HOLDING", "UNLINKED_SUMMARY_ROW", "SUMMARY_TOTAL_MISMATCH"}
    assert {"DUPLICATE_TXN", "UNSORTED_BLOCK", "FUTURE_DATE"} <= codes


def test_default_overrides_path(
    result: IngestResult, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "default.json"
    monkeypatch.setattr(ov, "default_overrides_path", lambda: target)
    dup = _dup(validate(result))
    ov.set_decision(None, dup.issue_id, "accept")
    assert len(validate(result).clean_transactions) == len(result.transactions) - 1


# ---------------------------------------------------------------- demo command


def test_demo_overview(
    messy_path: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    ovp = tmp_path / "ov.json"
    assert inspect_main(["l2", str(messy_path), "--overrides", str(ovp), "--clear"]) == 0
    out = capsys.readouterr().out
    assert "Issues total : 20 (ERROR 4, WARNING 11, INFO 5)" in out
    assert "Links: 5 of 6 holdings linked; 1 unlinked holding(s), 1 unlinked summary row(s)" in out
    assert "Lowest name scores:" in out and "Issues: 20 shown" in out
    assert "Decisions: applied 10, pending 10, rejected 0" in out  # 10 safe + 10 unsafe codes
    for secret in SECRETS:
        assert secret not in out


def test_demo_filters(messy_path: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    base = ["l2", str(messy_path), "--overrides", str(tmp_path / "ov.json")]
    inspect_main([*base, "--severity", "error"])
    assert "Issues: 4 shown" in capsys.readouterr().out
    inspect_main([*base, "--code", "duplicate_txn"])
    assert "Issues: 1 shown" in capsys.readouterr().out
    inspect_main([*base, "--fund", "gamma"])
    assert "Issues: 4 shown" in capsys.readouterr().out


def test_demo_accept_reject(messy_path: Path, tmp_path: Path, result: IngestResult,
                            capsys: pytest.CaptureFixture[str]) -> None:  # fmt: skip
    ovp = tmp_path / "ov.json"
    dup = _dup(validate(result, ovp)).issue_id
    base = ["l2", str(messy_path), "--overrides", str(ovp)]
    assert inspect_main([*base, "--accept", dup]) == 0
    out = capsys.readouterr().out
    assert f"Decision {dup} (DUPLICATE_TXN" in out and "pending -> accept" in out
    assert "ledger invested of this holding ₹51,000.00 -> ₹46,000.00" in out
    assert inspect_main([*base, "--reject", dup]) == 0
    assert "accept -> reject" in capsys.readouterr().out
    assert inspect_main([*base, "--accept", "ffffffffffff"]) == 2
    assert "Unknown issue id" in capsys.readouterr().out


def test_demo_ingest_error(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert (
        inspect_main(["l2", str(tmp_path / "x.xls"), "--overrides", str(tmp_path / "o.json")]) == 1
    )
    assert "Please save the file as .xlsx" in capsys.readouterr().out
