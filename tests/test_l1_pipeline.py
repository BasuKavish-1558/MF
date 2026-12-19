"""L1 end to end on the synthetic messy workbook: every fixture acceptance anchor."""

from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Any

import pandas as pd
import pytest
from openpyxl import Workbook
from openpyxl import load_workbook as open_xlsx

from ingest import IngestError
from ingest.ledger import TRANSACTION_COLUMNS, TXN_TYPES
from ingest.pipeline import IngestResult, _col_letter, ingest
from scripts.inspect import main as inspect_main
from tests.conftest import holding
from tests.fixtures import make_messy_workbook as fx


def _types(rows: pd.DataFrame) -> dict[str, int]:
    return rows["type"].value_counts().to_dict()


def test_holdings_and_as_on(result: IngestResult, expected: dict[str, Any]) -> None:
    assert result.transactions["fund_key"].nunique() == expected["holdings"] == 6
    assert result.as_on_date == expected["as_on"] == date(2025, 4, 6)


def test_every_fund_matches_spec(result: IngestResult, expected: dict[str, Any]) -> None:
    df = result.transactions
    for label, spec in expected["funds"].items():
        rows = df[df["fund_name_raw"] == spec["name"]]
        assert len(rows) == spec["rows"], label
        assert _types(rows) == spec["types"], label
        assert -rows.loc[rows["type"] == "BUY", "amount"].sum() == spec["buy_total"], label
        val = rows.loc[rows["type"] == "VALUATION", "amount"]
        assert (val.iloc[0] if len(val) else None) == spec["valuation"], label
        assert rows["folio"].unique().tolist() == [spec["folio"]], label
        assert rows["parse_note"].notna().sum() == spec["noted_rows"], label


def test_alpha_bluechip(result: IngestResult) -> None:
    rows = holding(result, "Alpha Bluechip")
    assert _types(rows) == {"BUY": 8, "SWITCH_OUT": 1}
    assert "VALUATION" not in rows["type"].values
    assert rows["src_row"].is_monotonic_increasing  # original order kept
    assert not pd.Series(rows["date"].tolist()).is_monotonic_increasing  # out of date order


def test_alpha_manufacturing_switch_in_and_duplicate(result: IngestResult) -> None:
    blue = holding(result, "Alpha Bluechip")
    mfg = holding(result, "Alpha Manufacturing")
    assert _types(mfg) == {"BUY": 4, "SWITCH_IN": 1, "VALUATION": 1}
    out_link = blue.loc[blue["type"] == "SWITCH_OUT", "link_id"].iloc[0]
    in_row = mfg[mfg["type"] == "SWITCH_IN"].iloc[0]
    assert pd.notna(out_link) and in_row["link_id"] == out_link
    assert in_row["amount"] == -30000 and in_row["date"] == date(2024, 9, 4)
    dup = mfg[(mfg["date"] == date(2024, 11, 7)) & (mfg["amount"] == -5000)]
    assert len(dup) == 2
    assert dup[["date", "amount", "nav", "code_raw"]].duplicated().iloc[1]


def test_gamma_real_redemption(result: IngestResult) -> None:
    rows = holding(result, "Gamma")
    assert _types(rows) == {"BUY": 2, "REDEEM": 1, "VALUATION": 1}
    redeem = rows[rows["type"] == "REDEEM"].iloc[0]
    assert redeem["amount"] == 20215 and redeem["date"] == date(2024, 6, 20)
    assert pd.isna(redeem["link_id"])


def test_beta_code_change_and_delta_messy_name(result: IngestResult) -> None:
    beta = holding(result, "Beta Small Cap")
    assert set(beta["code_raw"]) == {"125354", "125355"}
    delta = holding(result, "DELTA INDEX")
    assert delta["fund_key"].iloc[0] == "delta-index-fund-direct-growth__7062038658"
    assert delta["fund_name_raw"].iloc[0] == "DELTA INDEX FUND DIRECT GROWTH "


def test_epsilon_messy_cells(result: IngestResult, expected: dict[str, Any]) -> None:
    rows = holding(result, "Epsilon")
    buys = rows[rows["type"] == "BUY"]
    assert buys["amount"].tolist() == [-5000.0] * 4
    assert buys["amount"].dtype == "float64"
    assert rows["date"].dropna().tolist() == [
        date(2024, 4, 8), date(2024, 5, 6), date(2024, 6, 6), date(2025, 4, 6),
    ]  # fmt: skip
    nodate = rows[rows["date"].isna()]
    assert len(nodate) == 1 and nodate["parse_note"].iloc[0] == "missing date"
    assert len(rows) == expected["funds"]["epsilon"]["rows"] == 5  # empty row skipped
    src = rows["src_row"].tolist()
    assert src[2] - src[1] == 2  # the empty row between them produced nothing


def test_junk_and_helper_columns_add_no_rows(result: IngestResult, expected: dict) -> None:
    df = result.transactions
    rep = result.report
    assert len(df) == expected["rows_kept"]
    assert not df["fund_name_raw"].astype(str).str.contains(str(fx.JUNK_VALUE)).any()
    assert not (df["amount"] == fx.JUNK_VALUE).any()
    assert rep["rows_skipped"] == {
        "blank": expected["skipped_blank"],
        "junk_wide_row": expected["skipped_junk"],
    }
    assert rep["rows_read"] == expected["rows_read"]
    assert rep["rows_kept"] + sum(rep["rows_skipped"].values()) == rep["rows_read"]
    assert rep["sheets"]["Txns"]["columns"] == "A:G"


def test_report(result: IngestResult, expected: dict[str, Any]) -> None:
    rep = result.report
    assert rep["sheets_seen"] == ["Summary", "Txns", "NPS"]
    assert rep["ledger_sheet"] == "Txns" and rep["summary_sheet"] == "Summary"
    assert rep["header_rows"] == {"Txns": 3, "Summary": 2}
    assert set(rep["mapped_columns"]["Txns"]) == {"name", "folio", "date", "amount", "nav", "code"}
    assert len(rep["mapped_columns"]["Summary"]) == 15
    assert rep["dropped_credential_columns"] == expected["dropped_credential_columns"] == 3
    assert rep["dropped_unnamed_columns"] >= 1
    assert rep["blocks"] == 6 and rep["holdings"] == 6
    exp_counts = {t: expected["counts_by_type"].get(t, 0) for t in TXN_TYPES}
    assert rep["counts_by_type"] == exp_counts
    assert rep["switch_pairs"] == expected["switch_pairs"] == 1
    assert rep["as_on_date"] == expected["as_on"]
    assert result.warnings == ["1 ledger row(s) kept with a parse note; review them in L2."]


def test_data_contract(result: IngestResult) -> None:
    df = result.transactions
    assert list(df.columns) == TRANSACTION_COLUMNS
    assert set(df["type"].dropna()) <= set(TXN_TYPES)
    assert (df.loc[df["type"].isin(["BUY", "SWITCH_IN"]), "amount"] < 0).all()
    assert (df.loc[df["type"].isin(["REDEEM", "SWITCH_OUT", "VALUATION"]), "amount"] > 0).all()
    assert df["txn_id"].is_unique
    assert df.groupby("fund_key")["block_id"].nunique().eq(1).all()


def _without_sheet(df: pd.DataFrame) -> pd.DataFrame:
    return df.drop(columns=["src_sheet"]).reset_index(drop=True)


def test_renamed_and_reordered_sheets_identical(
    messy_path: Path, result: IngestResult, tmp_path: Path
) -> None:
    wb = open_xlsx(messy_path)
    wb["Txns"].title = "Ledger 2025"
    wb["Summary"].title = "Autopay"
    wb["NPS"].title = "Misc"
    wb.move_sheet("Misc", offset=-2)  # Misc, Autopay, Ledger 2025
    path = tmp_path / "renamed.xlsx"
    wb.save(path)
    other = ingest(path)
    assert other.report["sheets_seen"] == ["Misc", "Autopay", "Ledger 2025"]
    pd.testing.assert_frame_equal(
        _without_sheet(other.transactions), _without_sheet(result.transactions)
    )
    pd.testing.assert_frame_equal(other.funds_meta, result.funds_meta)
    assert other.as_on_date == result.as_on_date
    for key in ("rows_kept", "rows_skipped", "counts_by_type", "switch_pairs", "holdings"):
        assert other.report[key] == result.report[key]


def test_csv_ledger_alone(result: IngestResult, tmp_path: Path) -> None:
    path = tmp_path / "ledger.csv"
    expected = fx.write_ledger_csv(path)
    res = ingest(path)
    assert res.funds_meta is None
    assert res.report["summary_sheet"] is None and res.report["ledger_sheet"] == "ledger"
    assert res.report["dropped_credential_columns"] == 0
    assert "No summary (SIP) sheet found" in res.warnings[0]
    assert res.as_on_date == expected["as_on"]
    pd.testing.assert_frame_equal(
        _without_sheet(res.transactions), _without_sheet(result.transactions)
    )


def test_bytes_source_matches_path(messy_path: Path, result: IngestResult) -> None:
    res = ingest(messy_path.read_bytes())
    pd.testing.assert_frame_equal(res.transactions, result.transactions)


def test_no_ledger_and_empty_ledger(tmp_path: Path) -> None:
    wb = Workbook()
    wb.active.append(["Scheme", "Units", "NAV", "Value"])
    path = tmp_path / "noledger.xlsx"
    wb.save(path)
    with pytest.raises(IngestError, match="No ledger sheet found"):
        ingest(path)
    wb = Workbook()
    wb.active.append(["MF Name", "Folio No.", "Date", "Amount"])
    path = tmp_path / "empty.xlsx"
    wb.save(path)
    with pytest.raises(IngestError, match="contains no transactions"):
        ingest(path)


def test_untyped_rows_warning(tmp_path: Path) -> None:
    path = tmp_path / "x.csv"
    path.write_text("MF Name,Date,Amount\nA Fund,01/01/2024,-100\n,02/01/2024,\n", encoding="utf-8")
    res = ingest(path)
    assert any("no usable amount" in w for w in res.warnings)
    assert any("latest transaction date" in w for w in res.warnings)


def test_col_letter() -> None:
    assert [_col_letter(i) for i in (0, 6, 24, 25, 26, 701)] == ["A", "G", "Y", "Z", "AA", "ZZ"]


def test_fixture_cli(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    out, csv_out = tmp_path / "out.xlsx", tmp_path / "out.csv"
    assert fx.main([str(out), "--csv", str(csv_out)]) == 0
    assert out.is_file() and csv_out.is_file()
    assert "6 holdings" in capsys.readouterr().out


def test_demo_command(messy_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert inspect_main(["l1", str(messy_path)]) == 0
    out = capsys.readouterr().out
    assert "'Txns'         ledger   header row 3, columns A:G" in out
    assert "'NPS'          ignored" in out
    assert "As-on date   : 06-Apr-2025" in out
    assert "Holdings     : 6" in out
    assert (
        "Alpha Bluechip Fund - Growth Regular -> Alpha Manufacturing Fund Regular Growth: ₹30,000.00"
        in out
    )
    assert "Dropped columns: 3 credential, 1 unnamed" in out
    assert "Top 5 holdings by total invested:" in out


def test_demo_fund_filter(messy_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert inspect_main(["l1", str(messy_path), "--fund", "epsilon"]) == 0
    out = capsys.readouterr().out
    assert "missing date" in out and "BUY total : ₹20,000.00" in out
    assert "Valuation : ₹21,500.00" in out
    assert inspect_main(["l1", str(messy_path), "--fund", "alpha bluechip"]) == 0
    assert "no valuation row" in capsys.readouterr().out
    assert inspect_main(["l1", str(messy_path), "--fund", "zzz"]) == 0
    assert "No holding matches" in capsys.readouterr().out


def test_demo_fund_ambiguous_lists_matches(
    messy_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert inspect_main(["l1", str(messy_path), "--fund", "alpha"]) == 0
    out = capsys.readouterr().out
    assert "2 holdings match 'alpha'; re-run with a more specific --fund:" in out
    assert "alpha-bluechip-fund-growth-regular__701168584048" in out
    assert "BUY total" not in out  # no guessing
    key = "alpha-manufacturing-fund-regular-growth__701168584048"
    assert inspect_main(["l1", str(messy_path), "--fund", key]) == 0
    assert "Valuation : ₹52,000.00" in capsys.readouterr().out
    assert inspect_main(["l1", str(messy_path), "--fund", "9651543/82"]) == 0  # by folio
    assert "Beta Small Cap" in capsys.readouterr().out


def test_demo_error(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert inspect_main(["l1", str(tmp_path / "old.xls")]) == 1
    assert "Please save the file as .xlsx" in capsys.readouterr().out
