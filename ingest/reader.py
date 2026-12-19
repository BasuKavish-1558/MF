"""Workbook reader (L1): file / bytes / Google Sheets URL -> ``{sheet name: grid}``.

A grid is a list of rows, each a list of cell values (cached values, never formulas). Only the
first :data:`MAX_ROWS` rows and :data:`MAX_COLS` columns of each sheet are read, which defeats
junk rows that are filled across thousands of columns.
"""

from __future__ import annotations

import csv
import io
import re
import zipfile
from pathlib import Path
from typing import Any

import openpyxl
import requests

from core.utils import get_logger
from ingest import IngestError

MAX_ROWS = 5_000
MAX_COLS = 60
DOWNLOAD_TIMEOUT_S = 30

Grid = list[list[Any]]

_log = get_logger(__name__)
_GSHEET_RE = re.compile(r"^https?://docs\.google\.com/spreadsheets/d/([A-Za-z0-9_-]+)")
_ZIP_MAGIC = b"PK\x03\x04"
_OLE_MAGIC = b"\xd0\xcf\x11\xe0"
_NOT_SHARED = "Sheet is not shared as 'Anyone with the link can view'"


def _trim(grid: Grid) -> Grid:
    """Cap to MAX_ROWS x MAX_COLS, drop trailing empty cells and trailing empty rows."""
    out: Grid = []
    for row in grid[:MAX_ROWS]:
        cells = list(row[:MAX_COLS])
        while cells and (cells[-1] is None or cells[-1] == ""):
            cells.pop()
        out.append(cells)
    while out and not out[-1]:
        out.pop()
    return out


def _read_xlsx(stream: io.BytesIO | Path) -> dict[str, Grid]:
    try:
        wb = openpyxl.load_workbook(stream, data_only=True, read_only=True)
    except (zipfile.BadZipFile, KeyError, OSError, ValueError) as exc:
        raise IngestError(
            "Could not open the workbook: the file is damaged or is not a real .xlsx/.xlsm file."
        ) from exc
    try:
        sheets: dict[str, Grid] = {}
        for ws in wb.worksheets:
            rows = ws.iter_rows(max_row=MAX_ROWS, max_col=MAX_COLS, values_only=True)
            sheets[ws.title] = _trim([list(r) for r in rows])
        return sheets
    finally:
        wb.close()


def _read_csv_text(text: str, sheet_name: str) -> dict[str, Grid]:
    sample = text[:4096]
    try:
        dialect: Any = csv.Sniffer().sniff(sample, delimiters=",;\t")
    except csv.Error:
        dialect = csv.excel
    grid: Grid = []
    for i, row in enumerate(csv.reader(io.StringIO(text), dialect)):
        if i >= MAX_ROWS:
            break
        grid.append([cell if cell.strip() else None for cell in row[:MAX_COLS]])
    return {sheet_name: _trim(grid)}


def _decode(data: bytes) -> str:
    for encoding in ("utf-8-sig", "cp1252"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    raise IngestError("Unrecognised file format: expected .xlsx, .xlsm or .csv.")


def _looks_like_html(data: bytes) -> bool:
    head = data[:512].lstrip().lower()
    return head.startswith((b"<!doctype html", b"<html", b"<head", b"<?xml version")) or (
        b"<html" in head
    )


def _read_bytes(data: bytes, name: str = "upload") -> dict[str, Grid]:
    if not data:
        raise IngestError("The file is empty.")
    if data.startswith(_ZIP_MAGIC):
        return _read_xlsx(io.BytesIO(data))
    if data.startswith(_OLE_MAGIC):
        raise IngestError("Please save the file as .xlsx")
    if _looks_like_html(data):
        raise IngestError("The file is a web page, not a spreadsheet.")
    return _read_csv_text(_decode(data), name)


def gsheet_export_url(url: str) -> str | None:
    """Rewrite a Google Sheets link to its ``export?format=xlsx`` URL (``None`` if not one)."""
    match = _GSHEET_RE.match(url.strip())
    if not match:
        return None
    return f"https://docs.google.com/spreadsheets/d/{match.group(1)}/export?format=xlsx"


def _download_gsheet(url: str) -> dict[str, Grid]:
    export = gsheet_export_url(url)
    if export is None:
        raise IngestError(
            "Only Google Sheets links (docs.google.com/spreadsheets/...) are supported."
        )
    try:
        resp = requests.get(export, timeout=DOWNLOAD_TIMEOUT_S)
    except requests.RequestException as exc:
        raise IngestError("Could not download the Google Sheet (network error).") from exc
    if resp.status_code in (401, 403, 404):
        raise IngestError(_NOT_SHARED)
    if resp.status_code >= 400:
        raise IngestError(f"Could not download the Google Sheet (HTTP {resp.status_code}).")
    content_type = resp.headers.get("Content-Type", "").lower()
    if "text/html" in content_type or _looks_like_html(resp.content):
        raise IngestError(_NOT_SHARED)
    _log.info("Downloaded Google Sheet export (%d bytes)", len(resp.content))
    return _read_bytes(resp.content, "Sheet1")


def load_workbook(source: str | Path | bytes) -> dict[str, Grid]:
    """Read a workbook into ``{sheet name: grid}`` (cached cell values, sheet order kept).

    ``source`` may be a path to ``.xlsx``/``.xlsm``/``.csv`` (a CSV becomes one sheet named
    after the file), raw bytes (e.g. a Streamlit upload) or a Google Sheets URL, which is
    downloaded as xlsx (timeout 30 s).

    Raises:
        IngestError: for ``.xls``, unsupported or missing files, unreadable content, or a
            Google Sheet that is not shared publicly.
    """
    if isinstance(source, (bytes, bytearray)):
        return _read_bytes(bytes(source))
    if isinstance(source, str) and re.match(r"^https?://", source.strip(), re.IGNORECASE):
        return _download_gsheet(source)

    path = Path(source)
    suffix = path.suffix.lower()
    if suffix == ".xls":
        raise IngestError("Please save the file as .xlsx")
    if suffix not in (".xlsx", ".xlsm", ".csv"):
        raise IngestError(
            f"Unsupported file type {suffix or '(none)'!r}: use .xlsx, .xlsm or .csv."
        )
    if not path.is_file():
        raise IngestError(f"File not found: {path}")
    if suffix == ".csv":
        return _read_csv_text(_decode(path.read_bytes()), path.stem)
    return _read_xlsx(path)
