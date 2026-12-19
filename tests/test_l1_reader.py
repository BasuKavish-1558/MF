"""L1 reader: xlsx / csv / bytes / Google Sheets URL, size caps and error messages."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

import pytest
import requests
from openpyxl import Workbook

from ingest import IngestError, reader
from ingest.reader import MAX_COLS, gsheet_export_url, load_workbook
from tests.fixtures.make_messy_workbook import JUNK_VALUE, write_ledger_csv


def test_xlsx_sheets_in_order(messy_path: Path) -> None:
    wb = load_workbook(messy_path)
    assert list(wb) == ["Summary", "Txns", "NPS"]
    assert wb["Txns"][2][:4] == ["MF Name", "Folio No.", "Date", "Amount"]


def test_column_cap_defeats_wide_junk_row(messy_path: Path) -> None:
    grid = load_workbook(messy_path)["Txns"]
    assert max(len(r) for r in grid) <= MAX_COLS
    junk = [r for r in grid if r and r[0] == JUNK_VALUE]
    assert len(junk) == 1 and len(junk[0]) == MAX_COLS


def test_row_cap(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    wb = Workbook()
    for i in range(1, 31):
        wb.active.cell(row=i, column=1, value=i)
    path = tmp_path / "long.xlsx"
    wb.save(path)
    monkeypatch.setattr(reader, "MAX_ROWS", 10)
    assert len(load_workbook(path)["Sheet"]) == 10


def test_trailing_empty_rows_trimmed(tmp_path: Path) -> None:
    wb = Workbook()
    wb.active["A1"] = "x"
    wb.active["A5"] = None
    wb.active["C9"] = ""
    path = tmp_path / "t.xlsx"
    wb.save(path)
    assert load_workbook(path)["Sheet"] == [["x"]]


def test_csv_one_sheet_named_after_file(tmp_path: Path) -> None:
    path = tmp_path / "ledger_export.csv"
    write_ledger_csv(path)
    wb = load_workbook(path)
    assert list(wb) == ["ledger_export"]
    grid = wb["ledger_export"]
    assert grid[2][0] == "MF Name"
    assert grid[3][0] == "Alpha Bluechip Fund - Growth Regular"
    assert max(len(r) for r in grid) <= MAX_COLS
    assert grid[3][6] == "14.2%"  # strings, not converted
    assert grid[4][0] is None  # blank cells become None


def test_csv_semicolon_and_cp1252(tmp_path: Path) -> None:
    path = tmp_path / "semi.csv"
    path.write_bytes("Fund;Date;Amount\nCaf\xe9 Fund;01/02/2024;-500\n".encode("cp1252"))
    grid = load_workbook(path)["semi"]
    assert grid == [["Fund", "Date", "Amount"], ["Café Fund", "01/02/2024", "-500"]]


def test_bytes_xlsx_matches_path(messy_path: Path) -> None:
    assert load_workbook(messy_path.read_bytes()) == load_workbook(messy_path)


def test_bytes_csv() -> None:
    wb = load_workbook(b"a,b\n1,2\n")
    assert wb == {"upload": [["a", "b"], ["1", "2"]]}


@pytest.mark.parametrize(
    ("data", "message"),
    [
        (b"", "empty"),
        (b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1rest", "Please save the file as .xlsx"),
        (b"<!DOCTYPE html><html><body>login</body></html>", "web page"),
        (b"\x81\x8d\x8f\x90\x9d", "Unrecognised file format"),
        (b"PK\x03\x04garbage", "damaged"),
    ],
)
def test_bad_bytes(data: bytes, message: str) -> None:
    with pytest.raises(IngestError, match=message):
        load_workbook(data)


def test_xls_rejected(tmp_path: Path) -> None:
    with pytest.raises(IngestError, match=r"Please save the file as \.xlsx"):
        load_workbook(tmp_path / "old.xls")


def test_unsupported_and_missing(tmp_path: Path) -> None:
    with pytest.raises(IngestError, match="Unsupported file type"):
        load_workbook(tmp_path / "notes.txt")
    with pytest.raises(IngestError, match="File not found"):
        load_workbook(tmp_path / "missing.xlsx")


def test_corrupt_xlsx(tmp_path: Path) -> None:
    path = tmp_path / "bad.xlsx"
    path.write_bytes(b"not a zip")
    with pytest.raises(IngestError, match="damaged"):
        load_workbook(path)


@pytest.mark.parametrize(
    "url",
    [
        "https://docs.google.com/spreadsheets/d/AbC-123_x/edit#gid=0",
        "https://docs.google.com/spreadsheets/d/AbC-123_x/edit?usp=sharing",
        "https://docs.google.com/spreadsheets/d/AbC-123_x",
        "http://docs.google.com/spreadsheets/d/AbC-123_x/view",
    ],
)
def test_gsheet_url_rewrite(url: str) -> None:
    expected = "https://docs.google.com/spreadsheets/d/AbC-123_x/export?format=xlsx"
    assert gsheet_export_url(url) == expected


def test_non_gsheet_url() -> None:
    assert gsheet_export_url("https://example.com/sheet.xlsx") is None
    with pytest.raises(IngestError, match="Only Google Sheets links"):
        load_workbook("https://example.com/sheet.xlsx")


def _response(status: int, content: bytes, ctype: str) -> MagicMock:
    resp = MagicMock()
    resp.status_code = status
    resp.content = content
    resp.headers = {"Content-Type": ctype}
    return resp


def test_gsheet_download_ok(messy_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    xlsx = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    get = MagicMock(return_value=_response(200, messy_path.read_bytes(), xlsx))
    monkeypatch.setattr(reader.requests, "get", get)
    wb = load_workbook("https://docs.google.com/spreadsheets/d/XYZ/edit#gid=0")
    assert list(wb) == ["Summary", "Txns", "NPS"]
    get.assert_called_once_with(
        "https://docs.google.com/spreadsheets/d/XYZ/export?format=xlsx", timeout=30
    )


@pytest.mark.parametrize(
    ("status", "content", "ctype"),
    [
        (200, b"<html><body>Sign in</body></html>", "text/html; charset=utf-8"),
        (200, b"<!doctype html><html>", "application/octet-stream"),
        (403, b"", "text/plain"),
    ],
)
def test_gsheet_not_shared(
    status: int, content: bytes, ctype: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        reader.requests, "get", MagicMock(return_value=_response(status, content, ctype))
    )
    with pytest.raises(IngestError, match="Anyone with the link can view"):
        load_workbook("https://docs.google.com/spreadsheets/d/XYZ/edit")


def test_gsheet_http_error_and_network(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(reader.requests, "get", MagicMock(return_value=_response(500, b"", "")))
    with pytest.raises(IngestError, match="HTTP 500"):
        load_workbook("https://docs.google.com/spreadsheets/d/XYZ/edit")
    boom = MagicMock(side_effect=requests.ConnectionError("dns"))
    monkeypatch.setattr(reader.requests, "get", boom)
    with pytest.raises(IngestError, match="network error"):
        load_workbook("https://docs.google.com/spreadsheets/d/XYZ/edit")
