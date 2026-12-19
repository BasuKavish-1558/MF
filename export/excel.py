"""Excel export (L8): ``build_workbook(view, path) -> Path``.

Sheets: README (title, page, as-on, filter, the footer line, notes, the columns included),
Summary (the KPI block), then one sheet per table (name <= 31 characters, unique) with a bold
frozen header, an auto-filter, widths up to 40, ₹ / % / date formats and a totals row: live
``=SUM`` formulas for summed columns; XIRR is never summed but taken from analytics and labelled
"from analytics". Native openpyxl charts for the Overview top / bottom bar, the Allocation split
bar and the SIP monthly outflow; other charts are PNG images (viz + kaleido) on a Charts sheet;
without kaleido the workbook holds the tables only and the README says so. At most
``max_rows_excel`` rows per table (the README says how many were cut). Every table passes
:func:`export.common.privacy_scrub`. The workbook is built in memory: openpyxl's stock writer
puts each worksheet's XML in a temporary file in the system temp folder while saving, so
:class:`_MemoryWriter` keeps it in memory instead; the only file written is the export itself.
"""

from __future__ import annotations

import io
import math
import re
from collections.abc import Mapping
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any
from zipfile import ZIP_DEFLATED, ZipFile

import pandas as pd
from openpyxl import Workbook
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from openpyxl.chart import BarChart, LineChart, Reference
from openpyxl.chart.axis import ChartLines
from openpyxl.chart.layout import Layout, ManualLayout
from openpyxl.chart.marker import DataPoint
from openpyxl.chart.shapes import GraphicalProperties
from openpyxl.drawing.image import Image as XLImage
from openpyxl.drawing.line import LineProperties
from openpyxl.drawing.spreadsheet_drawing import SpreadsheetDrawing
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from openpyxl.worksheet._writer import WorksheetWriter
from openpyxl.writer.excel import ExcelWriter

from export.charts_static import fig_to_png, renderer_status
from export.common import (
    AMFI_CODE_COLUMN,
    AMFI_CODE_NOTE,
    PAGES,
    PRIVACY_NOTE,
    ExportView,
    assert_inside_exports,
    has_amfi_code,
    manifest,
    privacy_scrub,
    scrub_text,
    settings,
    write_new,
)
from viz import palette as P
from viz.charts import is_no_data

# The rupee number format (Indian grouping: crore, lakh, thousand), as specified for L8.
MONEY_FMT = r"[>=10000000]##\,##\,##\,##0;[>=100000]##\,##\,##0;##,##0"
FORMATS: dict[str, str] = {"money": MONEY_FMT, "money2": MONEY_FMT, "rate": "0.00%",
                           "date": "dd-mmm-yyyy", "units": "#,##0.000", "nav": "#,##0.0000",
                           "count": "#,##0", "days": "#,##0", "number": "0.00"}  # fmt: skip
FIXED_SHEETS = ("README", "Summary", "Charts")
MAX_WIDTH = 40
IMAGE_WIDTH = 900
_BAD_SHEET = re.compile(r"[\[\]:*?/\\]")


def _hex(colour: str) -> str:
    return colour.lstrip("#").upper()


_BOLD = Font(bold=True, color=_hex(P.INK))
_HEAD_FILL = PatternFill("solid", fgColor=_hex(P.PAGE))
_HEAD_BORDER = Border(bottom=Side(style="thin", color=_hex(P.AXIS)))
_MUTED = Font(color=_hex(P.INK_SECONDARY), italic=True)


# ----------------------------------------------------------------------------- cells
def cell_value(v: Any) -> Any:
    """A value openpyxl can write: missing / non-finite -> None, Timestamp -> date, numpy
    scalars -> Python, text without control characters (Excel's 32,767-character limit)."""
    if v is None:
        return None
    if isinstance(v, str):
        return ILLEGAL_CHARACTERS_RE.sub("", v)[:32000]
    if isinstance(v, bool):
        return v
    if isinstance(v, (pd.Timestamp, datetime)):  # NaT is a datetime too
        return None if pd.isna(v) else v.date()
    if isinstance(v, date):
        return v
    try:
        if pd.isna(v):
            return None
    except (TypeError, ValueError):
        return str(v)
    if hasattr(v, "item"):
        v = v.item()
    if isinstance(v, float) and not math.isfinite(v):
        return None
    return v if isinstance(v, (int, float)) else str(v)


def _put(ws: Any, row: int, col: int, value: Any, fmt: str | None = None) -> Any:
    c = ws.cell(row=row, column=col)
    v = cell_value(value)
    c.value = v
    if isinstance(v, str) and v.startswith("="):
        c.data_type = "s"  # a text cell, never a formula (only our totals are formulas)
    if fmt and v is not None and not isinstance(v, str):
        c.number_format = fmt
    return c


def kind_of(view: ExportView, column: str, sample: Any = None, kpi: bool = False) -> str:
    k = view.kinds.get(f"kpi:{column}") if kpi else None
    k = k or view.kinds.get(column)
    if k:
        return k
    if isinstance(sample, (date, datetime, pd.Timestamp)):
        return "date"
    if isinstance(sample, (int, float)) and not isinstance(sample, bool):
        return "number"
    return "text"


def sheet_names(tables: Mapping[str, Any]) -> dict[str, str]:
    """Table name -> a valid, unique Excel sheet name (<= 31 characters)."""
    used = {s.lower() for s in FIXED_SHEETS} | {"history"}
    out: dict[str, str] = {}
    for name in tables:
        base = _BAD_SHEET.sub("-", str(name)).strip("'").strip() or "Table"
        cand, n = base[:31], 2
        while cand.lower() in used:
            suffix = f" {n}"
            cand, n = base[: 31 - len(suffix)] + suffix, n + 1
        used.add(cand.lower())
        out[name] = cand
    return out


# ----------------------------------------------------------------------------- tables
def write_table(ws: Any, df: pd.DataFrame, view: ExportView, table: str, cap: int) -> int:
    """Header, rows (at most ``cap``), formats, filter, frozen header, totals row. Returns
    the number of rows cut."""
    cols = [str(c) for c in df.columns]
    cut = max(0, len(df) - cap)
    body = df.head(cap)
    n = len(body)
    widths = [len(c) for c in cols]
    for j, c in enumerate(cols, 1):
        h = ws.cell(row=1, column=j, value=cell_value(c))
        h.font, h.fill, h.border = _BOLD, _HEAD_FILL, _HEAD_BORDER
        h.alignment = Alignment(vertical="center", wrap_text=False)
    kinds = []
    for j, c in enumerate(cols):
        sample = next((v for v in body.iloc[:, j] if cell_value(v) is not None), None)
        kinds.append(kind_of(view, c, sample))
    for i, row in enumerate(body.itertuples(index=False, name=None), 2):
        for j, v in enumerate(row):
            cell = _put(ws, i, j + 1, v, FORMATS.get(kinds[j]))
            text = cell.value
            if text is not None:
                width = (
                    len(str(text)) if isinstance(text, str) else 14 if kinds[j] != "date" else 12
                )
                widths[j] = max(widths[j], width)
    for j, w in enumerate(widths, 1):
        ws.column_dimensions[get_column_letter(j)].width = min(MAX_WIDTH, w + 2)
    if cols:
        ws.freeze_panes = "A2"
        ws.auto_filter.ref = f"A1:{get_column_letter(len(cols))}{max(n + 1, 1)}"
    spec = view.totals.get(table) or {}
    if spec and n:
        r = n + 2
        label = ws.cell(row=r, column=1, value="Total")
        label.font = _BOLD
        notes = []
        for col, how in spec.items():
            if col not in cols:
                continue
            j = cols.index(col) + 1
            letter = get_column_letter(j)
            fmt = FORMATS.get(kinds[j - 1])
            if how == "sum":
                c = ws.cell(row=r, column=j, value=f"=SUM({letter}2:{letter}{n + 1})")
                if fmt:
                    c.number_format = fmt
            elif isinstance(how, tuple) and how and how[0] == "analytics":
                c = _put(ws, r, j, how[1], fmt)
                notes.append(f"{col}: from analytics (not a sum)")
            else:
                continue
            c.font = _BOLD
        if notes:
            note = ws.cell(row=r, column=len(cols) + 1, value="; ".join(notes))
            note.font = _MUTED
    return cut


# ----------------------------------------------------------------------------- charts
def _value_axis(chart: Any, fmt: str | None) -> None:
    grid = GraphicalProperties(ln=LineProperties(solidFill=_hex(P.GRID), w=6350))
    chart.y_axis.majorGridlines = ChartLines(spPr=grid)
    chart.x_axis.majorGridlines = None
    chart.y_axis.delete = False
    chart.x_axis.delete = False
    if fmt:
        chart.y_axis.number_format = fmt  # NumFmt(formatCode=fmt, sourceLinked=False)


def add_native_chart(ws: Any, spec: Any, df: pd.DataFrame, n: int, view: ExportView) -> bool:
    """A native openpyxl bar / line chart from the table already written on ``ws``."""
    cols = [str(c) for c in df.columns]
    if not n or spec.x not in cols or not all(y in cols for y in spec.y):
        return False
    if spec.native in ("bar", "barh"):
        chart: Any = BarChart()
        chart.type = "bar" if spec.native == "barh" else "col"
        chart.grouping = "clustered"
        chart.gapWidth = 160  # thin bars
        chart.overlap = -10 if len(spec.y) > 1 else 0
    else:
        chart = LineChart()
    chart.title = spec.title
    chart.style = 2
    for y in spec.y:
        j = cols.index(y) + 1
        chart.add_data(Reference(ws, min_col=j, min_row=1, max_row=n + 1), titles_from_data=True)
    chart.set_categories(Reference(ws, min_col=cols.index(spec.x) + 1, min_row=2,
                                   max_row=n + 1))  # fmt: skip
    colours = [P.slot(0)] if len(spec.y) == 1 else [P.slot(1), P.slot(0)] + [
        P.slot(i) for i in range(2, len(spec.y))]  # fmt: skip
    for s, colour in zip(chart.series, colours, strict=False):
        gp = s.graphicalProperties
        if spec.native == "line":
            gp.line.solidFill = _hex(colour)
            gp.line.width = 25400  # 2 px
        else:
            gp.solidFill = _hex(colour)
            gp.line.noFill = True
    if spec.sign_colours and chart.series:
        j = cols.index(spec.y[0])
        for i, v in enumerate(df.iloc[:n, j]):
            pt = DataPoint(idx=i)
            pt.graphicalProperties.solidFill = _hex(
                P.DIVERGING_POS if (cell_value(v) or 0) >= 0 else P.DIVERGING_NEG)  # fmt: skip
            pt.graphicalProperties.line.noFill = True
            chart.series[0].dPt.append(pt)
    _value_axis(chart, FORMATS.get(kind_of(view, spec.y[0])))
    if len(spec.y) < 2:
        chart.legend = None
    else:
        chart.legend.position = "b"
    chart.width = 24
    chart.height = max(9.0, min(30.0, 0.7 * n + 3)) if spec.native == "barh" else 11
    chart.layout = Layout(manualLayout=ManualLayout(x=0.02, y=0.08, w=0.96, h=0.82))
    ws.add_chart(chart, f"{get_column_letter(len(cols) + 3)}2")
    return True


def add_png_charts(wb: Any, view: ExportView, charts: list[Any]) -> list[str]:
    """PNG images of the non-native charts on a Charts sheet. Returns the notes."""
    notes: list[str] = []
    if not charts:
        return notes
    ok, reason = renderer_status()
    if not ok:
        return [f"Charts not rendered: {reason}; this file holds the tables only."]
    ws = wb.create_sheet("Charts")
    ws.column_dimensions["A"].width = 120
    row = 1
    for spec in charts:
        fig = spec.figure
        if fig is None or is_no_data(fig):
            notes.append(f'Chart "{spec.title}": no data for this filter.')
            continue
        h = int(fig.layout.height or 420)
        png = fig_to_png(fig, IMAGE_WIDTH, h, 1.0)
        if png is None:
            notes.append(f'Chart "{spec.title}" could not be rendered.')
            continue
        title = ws.cell(row=row, column=1, value=cell_value(scrub_text(spec.title,
                                                                       view.identifiers)))  # fmt: skip
        title.font = _BOLD
        img = XLImage(io.BytesIO(png))
        img.width, img.height = IMAGE_WIDTH, h
        ws.add_image(img, f"A{row + 1}")
        row += math.ceil(h / 20) + 3
    return notes


# ----------------------------------------------------------------------------- sheets
def _readme(ws: Any, view: ExportView, notes: list[str], frames: dict[str, pd.DataFrame]) -> None:
    ident = view.identifiers
    ws.column_dimensions["A"].width = 24
    ws.column_dimensions["B"].width = 120
    wrap = Alignment(wrap_text=True, vertical="top")
    t = ws.cell(row=1, column=1, value=cell_value(scrub_text(view.title, ident)))
    t.font = Font(bold=True, size=14, color=_hex(P.INK))
    ws.cell(row=2, column=1, value=cell_value(view.footer)).font = _MUTED
    rows: list[tuple[str, str]] = [
        ("Page", PAGES.get(view.page, view.page)),
        ("As on", view.as_on.strftime("%d-%b-%Y") if view.as_on else "—"),
        ("Filter", scrub_text(view.filter_text, ident)),
        ("Tax rules", f"config/tax_rules.yaml {view.rules_version}"),
        ("Formats", ("Money in ₹ with Indian grouping (12,34,567); rates as percentages; "
                     "dates DD-MMM-YYYY. Totals rows are live formulas.")),
    ]  # fmt: skip
    rows += [("Note", scrub_text(n, ident)) for n in (*view.notes, *notes)]
    rows.append(("Privacy", PRIVACY_NOTE))
    if has_amfi_code(frames):
        rows.append((AMFI_CODE_COLUMN, AMFI_CODE_NOTE))
    r = 4
    for k, v in rows:
        ws.cell(row=r, column=1, value=k).font = _BOLD
        c = ws.cell(row=r, column=2, value=cell_value(v))
        c.alignment = wrap
        r += 1
    r += 1
    ws.cell(row=r, column=1, value="Columns included").font = Font(bold=True, size=12)
    r += 1
    for sheet, cols in manifest({"Summary": pd.DataFrame(columns=["Measure", "Value"]),
                                 **frames}):  # fmt: skip
        ws.cell(row=r, column=1, value=cell_value(sheet)).font = _BOLD
        c = ws.cell(row=r, column=2, value=cell_value(", ".join(cols)))
        c.alignment = wrap
        r += 1
    ws.sheet_view.showGridLines = False


def _summary(ws: Any, view: ExportView) -> None:
    ws.column_dimensions["A"].width = 36
    ws.column_dimensions["B"].width = 22
    ws.cell(row=1, column=1, value=cell_value(scrub_text(view.title, view.identifiers))).font = (
        Font(bold=True, size=14, color=_hex(P.INK)))  # fmt: skip
    ws.cell(row=2, column=1, value=cell_value(scrub_text(view.filter_text,
                                                         view.identifiers))).font = _MUTED  # fmt: skip
    for j, h in enumerate(("Measure", "Value"), 1):
        c = ws.cell(row=4, column=j, value=h)
        c.font, c.fill, c.border = _BOLD, _HEAD_FILL, _HEAD_BORDER
    r = 5
    for label, value in view.kpis.items():
        ws.cell(row=r, column=1, value=cell_value(scrub_text(label, view.identifiers)))
        kind = kind_of(view, label, value, kpi=True)
        v = scrub_text(value, view.identifiers) if isinstance(value, str) else value
        c = _put(ws, r, 2, v, FORMATS.get(kind))
        if c.value is None:
            c.value = "—"
        c.alignment = Alignment(horizontal="right")
        r += 1
    ws.freeze_panes = "A5"


def workbook_bytes(view: ExportView, cfg: Mapping[str, Any] | None = None) -> bytes:
    """The workbook of ``view`` as .xlsx bytes."""
    s = settings(cfg)
    cap = int(s["max_rows_excel"])
    wb = Workbook()
    readme = wb.active
    readme.title = "README"
    _summary(wb.create_sheet("Summary"), view)
    names = sheet_names(view.tables)
    frames: dict[str, pd.DataFrame] = {}
    notes: list[str] = []
    native_done: set[str] = set()
    for table, df in view.tables.items():
        clean = privacy_scrub(df, view.identifiers)
        sheet = names[table]
        frames[sheet] = clean
        ws = wb.create_sheet(sheet)
        cut = write_table(ws, clean, view, table, cap)
        if cut:
            notes.append(f"Sheet \"{sheet}\": the first {cap:,} of {len(clean):,} rows "
                         f"({cut:,} rows cut; max_rows_excel).")  # fmt: skip
        if s["include_charts_excel"]:
            for spec in view.charts:
                if spec.native and spec.table == table and add_native_chart(
                        ws, spec, clean, min(len(clean), cap), view):  # fmt: skip
                    native_done.add(spec.key)
    if s["include_charts_excel"]:
        others = [c for c in view.charts if c.key not in native_done]
        notes += add_png_charts(wb, view, others)
    else:
        notes.append("Charts not included (include_charts_excel is off).")
    _readme(readme, view, notes, frames)
    wb.properties.creator = "MF Analyzer"
    wb.properties.title = scrub_text(view.title, view.identifiers)
    return save_in_memory(wb)


class _MemoryWriter(ExcelWriter):
    """openpyxl's writer with each worksheet's XML kept in memory (the stock
    ``write_worksheet`` writes it to a temporary file in the system temp folder first)."""

    def write_worksheet(self, ws: Any) -> None:
        ws._drawing = SpreadsheetDrawing()
        ws._drawing.charts = ws._charts
        ws._drawing.images = ws._images
        out = io.BytesIO()
        writer = WorksheetWriter(ws, out=out)
        writer.write()
        ws._rels = writer._rels
        self._archive.writestr(ws.path[1:], out.getvalue())
        self.manifest.append(ws)


def save_in_memory(wb: Any) -> bytes:
    """The .xlsx bytes of ``wb`` without any temporary file."""
    buf = io.BytesIO()
    archive = ZipFile(buf, "w", ZIP_DEFLATED, allowZip64=True)
    wb.properties.modified = datetime.now(tz=UTC).replace(tzinfo=None)  # as openpyxl
    _MemoryWriter(wb, archive).save()  # writes every part, then closes the archive
    return buf.getvalue()


def build_workbook(view: ExportView, path: str | Path,
                   cfg: Mapping[str, Any] | None = None) -> Path:  # fmt: skip
    """Write the workbook of ``view`` at ``path`` (inside the exports folder; an existing name
    gets ``_2``, ``_3``, ...). Returns the path written."""
    target = assert_inside_exports(path, cfg)
    return write_new(target, workbook_bytes(view, cfg), cfg)
