"""PDF export (L8): ``build_pdf(view, path) -> Path`` with reportlab.

Page 1: title, as-on, the filter in words, KPI tiles (three a row), the page's banners. Pages
2+: each chart (a kaleido PNG at ``pdf_dpi``) followed by its table, headers repeated on every
page; then the other tables. Last page: the manifest (tables and their columns), the privacy
note and the disclaimer. Every page carries the footer line and a page number. Money is in
Indian format (``fmt_inr``); a TrueType font with the ₹ glyph is used when one is installed,
otherwise Helvetica with "Rs". Without kaleido, page 1 says "charts not rendered: kaleido
unavailable" and the tables are still written. Every table passes ``privacy_scrub``.
"""

from __future__ import annotations

import io
import os
from collections.abc import Mapping
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape

import pandas as pd
from reportlab.lib import colors
from reportlab.lib.enums import TA_RIGHT
from reportlab.lib.pagesizes import A4, LETTER, landscape
from reportlab.lib.styles import ParagraphStyle
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import (
    CondPageBreak,
    Image,
    KeepTogether,
    PageBreak,
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)

from core.utils import get_logger
from export.charts_static import fig_to_png, renderer_status
from export.common import (
    AMFI_CODE_NOTE,
    DISCLAIMER,
    PAGES,
    PRIVACY_NOTE,
    ExportView,
    assert_inside_exports,
    day_text,
    format_value,
    has_amfi_code,
    manifest,
    privacy_scrub,
    scrub_text,
    settings,
    write_new,
)
from export.excel import cell_value, kind_of
from viz import palette as P
from viz.charts import is_no_data

_log = get_logger("export.pdf")
PDF_MAX_ROWS = 500  # per table; the Excel file has every row
MARGIN = 36.0
IMAGE_WIDTH = 1000  # CSS pixels a chart is laid out at before scaling to pdf_dpi
NUMERIC = ("money", "money2", "rate", "units", "nav", "count", "days", "number")
_FONT_FILES = (("segoeui.ttf", "segoeuib.ttf"), ("arial.ttf", "arialbd.ttf"),
               ("calibri.ttf", "calibrib.ttf"), ("tahoma.ttf", "tahomabd.ttf"),
               ("DejaVuSans.ttf", "DejaVuSans-Bold.ttf"),
               ("NotoSans-Regular.ttf", "NotoSans-Bold.ttf"))  # fmt: skip
_FONT_DIRS = (Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts",
              Path("/usr/share/fonts/truetype/dejavu"), Path("/usr/share/fonts/truetype/noto"),
              Path("/Library/Fonts"), Path("/System/Library/Fonts/Supplemental"))  # fmt: skip
_FONTS: dict[str, Any] = {}
_ASCII = {"₹": "Rs ", "−": "-", "→": "->", "≥": ">=", "≤": "<=", "•": "*"}


def fonts() -> tuple[str, str, bool]:
    """(regular, bold, has the ₹ glyph): the first installed TrueType font with ₹, else
    Helvetica (then "₹" is written as "Rs")."""
    if not _FONTS:
        _FONTS["v"] = ("Helvetica", "Helvetica-Bold", False)
        for reg, bold in _FONT_FILES:
            for d in _FONT_DIRS:
                r, b = d / reg, d / bold
                if not r.is_file():
                    continue
                try:
                    regular = TTFont("MFSans", str(r))
                    if 0x20B9 not in regular.face.charToGlyph:
                        continue
                    pdfmetrics.registerFont(regular)
                    pdfmetrics.registerFont(TTFont("MFSans-Bold", str(b if b.is_file() else r)))
                except Exception as exc:  # noqa: BLE001 - try the next font
                    _log.debug("font %s not usable (%s)", reg, type(exc).__name__)
                    continue
                _FONTS["v"] = ("MFSans", "MFSans-Bold", True)
                break
            if _FONTS["v"][2]:
                break
    return _FONTS["v"]


def _txt(text: Any, unicode_ok: bool) -> str:
    s = "" if text is None else str(text)
    if not unicode_ok:
        for k, v in _ASCII.items():
            s = s.replace(k, v)
    return escape(s)


class _Styles:
    def __init__(self, small_tables: bool = False) -> None:
        self.reg, self.bold, self.uni = fonts()
        ink, muted = colors.HexColor(P.INK), colors.HexColor(P.INK_SECONDARY)
        size = 6.5 if small_tables else 7.5
        self.title = ParagraphStyle("t", fontName=self.bold, fontSize=18, leading=22,
                                    textColor=ink, spaceAfter=6)  # fmt: skip
        self.h2 = ParagraphStyle("h2", fontName=self.bold, fontSize=12.5, leading=16,
                                 textColor=ink, spaceBefore=6, spaceAfter=4)  # fmt: skip
        self.body = ParagraphStyle("b", fontName=self.reg, fontSize=9, leading=12, textColor=ink)
        self.muted = ParagraphStyle("m", fontName=self.reg, fontSize=8, leading=10.5,
                                    textColor=muted)  # fmt: skip
        self.kpi_value = ParagraphStyle("kv", fontName=self.bold, fontSize=15, leading=19,
                                        textColor=ink)  # fmt: skip
        self.kpi_label = ParagraphStyle("kl", fontName=self.reg, fontSize=8, leading=10,
                                        textColor=muted)  # fmt: skip
        self.cell = ParagraphStyle("c", fontName=self.reg, fontSize=size, leading=size + 2,
                                   textColor=ink)  # fmt: skip
        self.cell_r = ParagraphStyle("cr", parent=self.cell, alignment=TA_RIGHT)
        self.head = ParagraphStyle("h", parent=self.cell, fontName=self.bold)
        self.head_r = ParagraphStyle("hr", parent=self.head, alignment=TA_RIGHT)
        self.total = ParagraphStyle("tt", parent=self.cell, fontName=self.bold)
        self.total_r = ParagraphStyle("ttr", parent=self.total, alignment=TA_RIGHT)

    def p(self, text: Any, style: ParagraphStyle) -> Paragraph:
        return Paragraph(_txt(text, self.uni), style)


def _page_size(name: str) -> tuple[float, float]:
    return landscape(LETTER if str(name).strip().lower() == "letter" else A4)


def _kpi_tiles(view: ExportView, st: _Styles, width: float) -> Table | None:
    items = list(view.kpis.items())
    if not items:
        return None
    cells = []
    for label, value in items:
        kind = kind_of(view, label, value, kpi=True)
        text = scrub_text(value, view.identifiers) if isinstance(value, str) else format_value(
            cell_value(value), kind)  # fmt: skip
        cells.append([st.p(text, st.kpi_value), st.p(scrub_text(label, view.identifiers),
                                                     st.kpi_label)])  # fmt: skip
    while len(cells) < 6 or len(cells) % 3:
        cells.append("")
    rows = [cells[i : i + 3] for i in range(0, len(cells), 3)]
    t = Table(rows, colWidths=[width / 3] * 3)
    t.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor(P.PAGE)),
        ("INNERGRID", (0, 0), (-1, -1), 4, colors.HexColor(P.SURFACE)),
        ("BOX", (0, 0), (-1, -1), 4, colors.HexColor(P.SURFACE)),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (-1, -1), 10), ("TOPPADDING", (0, 0), (-1, -1), 8),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 8),
    ]))  # fmt: skip
    return t


def _widths(header: list[str], body: list[list[str]], width: float) -> list[float]:
    raw = []
    for j, h in enumerate(header):
        longest = max([len(h)] + [len(r[j]) for r in body[:200]])
        raw.append(min(max(longest, 4), 48))
    total = sum(raw) or 1
    return [width * r / total for r in raw]


def _sum(series: pd.Series) -> float:
    return float(pd.to_numeric(series, errors="coerce").fillna(0).sum())


def table_flowables(view: ExportView, name: str, df: pd.DataFrame, width: float,
                    st: _Styles) -> list[Any]:  # fmt: skip
    """A table with a repeated header row, formatted cells and the totals row."""
    df = privacy_scrub(df, view.identifiers)
    out: list[Any] = []
    if df.empty:
        return [st.p(f"{name}: no rows for this filter.", st.muted)]
    cols = [str(c) for c in df.columns]
    small = len(cols) > 9
    s = _Styles(small_tables=True) if small else st
    body_df = df.head(PDF_MAX_ROWS)
    kinds = []
    for j, c in enumerate(cols):
        sample = next((v for v in body_df.iloc[:, j] if cell_value(v) is not None), None)
        kinds.append(kind_of(view, c, sample))
    text_rows = [[format_value(cell_value(v), k) if not isinstance(v, str) else v
                  for v, k in zip(row, kinds, strict=True)]
                 for row in body_df.itertuples(index=False, name=None)]  # fmt: skip
    data = [[s.p(c, s.head_r if k in NUMERIC else s.head) for c, k in zip(cols, kinds,
                                                                          strict=True)]]  # fmt: skip
    for row in text_rows:
        data.append([s.p(v, s.cell_r if k in NUMERIC else s.cell)
                     for v, k in zip(row, kinds, strict=True)])  # fmt: skip
    spec = view.totals.get(name) or {}
    note = []
    if spec:
        tot = []
        for j, c in enumerate(cols):
            how = spec.get(c)
            if j == 0 and how is None:
                tot.append(s.p("Total", s.total))
            elif how == "sum":
                tot.append(s.p(format_value(_sum(df[c]), kinds[j]), s.total_r))
            elif isinstance(how, tuple) and how and how[0] == "analytics":
                tot.append(s.p(format_value(cell_value(how[1]), kinds[j]) + " *", s.total_r))
                note.append(f"* {c}: from analytics (not a sum).")
            else:
                tot.append("")
        data.append(tot)
    t = Table(data, colWidths=_widths(cols, text_rows, width), repeatRows=1)
    style = [
        ("LINEBELOW", (0, 0), (-1, 0), 0.8, colors.HexColor(P.AXIS)),
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor(P.PAGE)),
        ("LINEBELOW", (0, 1), (-1, -1), 0.25, colors.HexColor(P.GRID)),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (-1, -1), 3), ("RIGHTPADDING", (0, 0), (-1, -1), 3),
        ("TOPPADDING", (0, 0), (-1, -1), 2), ("BOTTOMPADDING", (0, 0), (-1, -1), 2),
    ]  # fmt: skip
    if spec:
        style.append(("LINEABOVE", (0, -1), (-1, -1), 0.8, colors.HexColor(P.AXIS)))
    t.setStyle(TableStyle(style))
    out.append(t)
    if len(df) > PDF_MAX_ROWS:
        out.append(st.p(f"The first {PDF_MAX_ROWS:,} of {len(df):,} rows; the Excel export has "
                        "all of them.", st.muted))  # fmt: skip
    out.extend(st.p(n, st.muted) for n in note)
    return out


def _chart_image(fig: Any, width: float, max_height: float, dpi: int) -> Image | None:
    h_px = int(fig.layout.height or 420)
    scale = max(1.0, width / 72.0 * dpi / IMAGE_WIDTH)
    png = fig_to_png(fig, IMAGE_WIDTH, h_px, scale)
    if png is None:
        return None
    w, h = width, width * h_px / IMAGE_WIDTH
    if h > max_height:
        w, h = w * max_height / h, max_height
    return Image(io.BytesIO(png), width=w, height=h)


def story(view: ExportView, cfg: Mapping[str, Any] | None = None) -> tuple[list[Any], Any]:
    """The flowables of the PDF and its page size."""
    s = settings(cfg)
    size = _page_size(s["pdf_page_size"])
    width, height = size[0] - 2 * MARGIN, size[1] - 2 * MARGIN - 18
    st = _Styles()
    ident = view.identifiers
    charts_on = bool(s["include_charts_pdf"])
    ok, reason = renderer_status() if charts_on and view.charts else (True, "")
    flow: list[Any] = [st.p(scrub_text(view.title, ident), st.title),
                       st.p(f"{PAGES.get(view.page, view.page)} · as on {day_text(view.as_on)}",
                            st.body),
                       st.p(f"Filter: {scrub_text(view.filter_text, ident)}", st.body),
                       Spacer(1, 8)]  # fmt: skip
    if charts_on and view.charts and not ok:
        flow.append(st.p(f"charts not rendered: {reason}", st.body))
    elif not charts_on and view.charts:
        flow.append(st.p("charts not included (include_charts_pdf is off)", st.body))
    tiles = _kpi_tiles(view, st, width)
    if tiles is not None:
        flow += [tiles, Spacer(1, 10)]
    flow += [st.p(scrub_text(n, ident), st.muted) for n in view.notes]
    printed: set[str] = set()
    body: list[Any] = []
    for spec in view.charts:
        block: list[Any] = [st.p(scrub_text(spec.title, ident), st.h2)]
        if spec.figure is None or is_no_data(spec.figure):
            block.append(st.p("No data for this filter.", st.muted))
        elif charts_on and ok:
            img = _chart_image(spec.figure, width, height * 0.62, int(s["pdf_dpi"]))
            block.append(img if img is not None else st.p("Chart could not be rendered.",
                                                          st.muted))  # fmt: skip
        body.append(KeepTogether(block))
        tname = spec.table
        if tname and tname in view.tables and tname not in printed:
            if tname in view.excel_only:
                body.append(st.p(f"Table \"{tname}\": in the Excel export only "
                                 f"({len(view.tables[tname]):,} rows).", st.muted))  # fmt: skip
            else:
                body += [Spacer(1, 4), *table_flowables(view, tname, view.tables[tname], width,
                                                        st)]  # fmt: skip
            printed.add(tname)
        body.append(Spacer(1, 12))
        body.append(CondPageBreak(height * 0.35))
    rest = [n for n in view.tables if n not in printed and n not in view.excel_only]
    for name in rest:
        body += [CondPageBreak(height * 0.25), st.p(name, st.h2),
                 *table_flowables(view, name, view.tables[name], width, st), Spacer(1, 10)]  # fmt: skip
    if body:
        flow += [PageBreak(), *body]
    flow += [PageBreak(), st.p("Contents of this file", st.h2)]
    frames = {n: privacy_scrub(df, ident) for n, df in view.tables.items()}
    rows = [[st.p("Table", st.head), st.p("Columns", st.head)]]
    for name, cols in manifest(frames):
        where = " (Excel only)" if name in view.excel_only else ""
        rows.append([st.p(name + where, st.cell), st.p(", ".join(cols), st.cell)])
    if len(rows) > 1:
        t = Table(rows, colWidths=[width * 0.25, width * 0.75], repeatRows=1)
        t.setStyle(TableStyle([("LINEBELOW", (0, 0), (-1, -1), 0.25, colors.HexColor(P.GRID)),
                               ("VALIGN", (0, 0), (-1, -1), "TOP")]))  # fmt: skip
        flow.append(t)
    else:
        flow.append(st.p("No tables for this filter.", st.muted))
    flow += [Spacer(1, 10), st.p(PRIVACY_NOTE, st.body)]
    if has_amfi_code(frames):
        flow.append(st.p(AMFI_CODE_NOTE, st.body))
    flow += [Spacer(1, 6), st.p(view.footer, st.muted), Spacer(1, 6), st.p(DISCLAIMER, st.h2)]
    return flow, size


def pdf_bytes(view: ExportView, cfg: Mapping[str, Any] | None = None) -> bytes:
    flow, size = story(view, cfg)
    reg, _bold, uni = fonts()
    footer = _txt(view.footer, uni).replace("&amp;", "&")

    def on_page(canvas: Any, doc: Any) -> None:
        canvas.saveState()
        canvas.setFont(reg, 7)
        canvas.setFillColor(colors.HexColor(P.INK_SECONDARY))
        canvas.drawString(MARGIN, 18, footer)
        canvas.drawRightString(size[0] - MARGIN, 18, f"Page {doc.page}")
        canvas.restoreState()

    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=size, leftMargin=MARGIN, rightMargin=MARGIN,
                            topMargin=MARGIN, bottomMargin=MARGIN + 14,
                            title=scrub_text(view.title, view.identifiers),
                            author="MF Analyzer", subject=PAGES.get(view.page, view.page),
                            creator="MF Analyzer")  # fmt: skip
    doc.build(flow, onFirstPage=on_page, onLaterPages=on_page)
    return buf.getvalue()


def build_pdf(view: ExportView, path: str | Path, cfg: Mapping[str, Any] | None = None) -> Path:
    """Write the PDF of ``view`` at ``path`` (inside the exports folder; an existing name gets
    ``_2``, ``_3``, ...). Returns the path written."""
    target = assert_inside_exports(path, cfg)
    return write_new(target, pdf_bytes(view, cfg), cfg)
