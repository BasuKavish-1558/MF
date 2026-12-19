"""L8 PDF: page 1 (title, as-on, filter, KPI tiles), charts with their tables, repeated
headers, the manifest and disclaimer on the last page, Indian money, the no-kaleido path."""

from __future__ import annotations

import math
import re
from datetime import date, datetime

import pandas as pd
import pytest

from core.utils import fmt_inr
from export import charts_static
from export import pdf as PDF
from export.common import DISCLAIMER, PRIVACY_NOTE, ChartSpec, ExportView
from tests.l8_helpers import NO_CHARTS, PAGE_IDS, pdf_pages, pdf_reader
from viz import charts as C


def _view(rows: int = 3, **kw) -> ExportView:
    df = pd.DataFrame({"Fund": [f"Fund {i}" for i in range(rows)],
                       "Invested": [100000.0 * (i + 1) for i in range(rows)],
                       "XIRR": [0.1 + i / 1000 for i in range(rows)]})  # fmt: skip
    base = {"page": "overview", "title": "Overview", "tables": {"Funds": df},
            "kpis": {"Invested": 1234567.0, "Current value": 2345678.0, "XIRR": 0.1234,
                     "Funds": rows},
            "charts": (), "filter_text": "AMC: Axis; Status: ACTIVE · 2 of 9 funds · ₹1 value",
            "as_on": date(2025, 3, 3), "rules_version": "FY25-26-v1",
            "kinds": {"Invested": "money", "XIRR": "rate", "kpi:Invested": "money",
                      "kpi:Current value": "money", "kpi:XIRR": "rate", "kpi:Funds": "count"},
            "totals": {"Funds": {"Invested": "sum", "XIRR": ("analytics", 0.1234)}},
            "footer": "Generated 16-Dec-2026 10:00 · as-on 03-Mar-2025 · rules FY25-26-v1 · "
                      "Facts from your sheet and cached NAVs. Not investment advice.",
            "generated": datetime(2026, 12, 16, 10, 0)}  # fmt: skip
    return ExportView(**{**base, **kw})


def _flat(text: str) -> str:
    return re.sub(r"\s+", " ", text)


# ----------------------------------------------------------------------------- fixture files
@pytest.mark.parametrize("page", PAGE_IDS)
def test_every_page_pdf_reads_cleanly(l8_files, page) -> None:
    data = l8_files[page]["pdf"]
    assert data[:5] == b"%PDF-"
    reader = pdf_reader(data)  # strict mode: raises on a malformed file
    assert len(reader.pages) >= 2
    pages = pdf_pages(data)
    view = l8_files[page]["view"]
    first = _flat(pages[0])
    assert view.title.split(":")[0] in first
    assert "as on 03-Mar-2025" in first and "Filter:" in first
    last = _flat(pages[-1])
    assert "Contents of this file" in last and DISCLAIMER in last
    for i, text in enumerate(pages, 1):
        flat = _flat(text)
        assert "Generated" in flat and "as-on 03-Mar-2025" in flat and f"Page {i}" in flat


@pytest.mark.parametrize("page", PAGE_IDS)
def test_page_count_is_in_the_expected_range(l8_files, page) -> None:
    """At least page 1 and the contents page (Overview: 3 or more); at most one page per chart
    plus, per printed table, one page and one more for every 20 rows (500-row cap). Catches
    blank pages and runaway pagination."""
    view = l8_files[page]["view"]
    n = len(pdf_reader(l8_files[page]["pdf"]).pages)
    printed = [df for name, df in view.tables.items() if name not in view.excel_only]
    upper = 2 + len(view.charts) + sum(1 + math.ceil(min(len(df), PDF.PDF_MAX_ROWS) / 20)
                                       for df in printed)  # fmt: skip
    lower = 3 if page == "overview" else 2
    assert lower <= n <= upper, (page, n, lower, upper)


def test_overview_pdf_has_three_or_more_pages_and_kpi_tiles(l8_files) -> None:
    view = l8_files["overview"]["view"]
    pages = pdf_pages(l8_files["overview"]["pdf"])
    assert len(pages) >= 3
    first = _flat(pages[0])
    for label in view.kpis:
        assert label in first
    assert fmt_inr(view.kpis["Invested"], decimals=0) in first  # ₹6,62,000 style
    assert f"{view.kpis['XIRR'] * 100:.2f}%" in first


def test_charts_are_embedded_as_images(l8_files) -> None:
    ok, _ = charts_static.renderer_status()
    reader = pdf_reader(l8_files["overview"]["pdf"])
    images = sum(len(p.images) for p in reader.pages)
    if ok:
        assert images >= 2  # area, waterfall, top/bottom (one may say "No data")
    else:
        assert images == 0 and "charts not rendered" in _flat(pdf_pages(
            l8_files["overview"]["pdf"])[0])  # fmt: skip


def test_manifest_lists_tables_and_excel_only_ones(l8_files) -> None:
    view = l8_files["overview"]["view"]
    last = _flat(" ".join(pdf_pages(l8_files["overview"]["pdf"])[-2:]))
    for name, df in view.tables.items():
        assert name in last
        assert ", ".join(map(str, df.columns))[:30] in last
    assert "Value over time (Excel only)" in last
    assert PRIVACY_NOTE[:40] in last


def test_excel_only_tables_are_not_printed(l8_files) -> None:
    text = _flat(" ".join(pdf_pages(l8_files["fund_detail"]["pdf"])))
    assert 'Table "Value over time": in the Excel export only' in text or (
        "NAV history" in text and "Excel only" in text
    )


def test_tax_pdf_shows_the_banner(l8_files) -> None:
    view = l8_files["tax"]["view"]
    first = _flat(pdf_pages(l8_files["tax"]["pdf"])[0])
    assert f"Estimates under config/tax_rules.yaml {view.rules_version}. Not tax advice." in first


# ----------------------------------------------------------------------------- built here
def test_page_one_and_totals() -> None:
    data = PDF.pdf_bytes(_view(), NO_CHARTS)
    pages = pdf_pages(data)
    first = _flat(pages[0])
    assert "Overview · as on 03-Mar-2025" in first  # (the footer line is extracted first)
    assert "Filter: AMC: Axis; Status: ACTIVE" in first
    assert "₹12,34,567" in first and "₹23,45,678" in first and "12.34%" in first
    body = _flat(" ".join(pages))
    assert "Total" in body and "₹6,00,000" in body  # 1 + 2 + 3 lakh
    assert "* XIRR: from analytics (not a sum)." in body


def test_headers_repeat_on_every_page_of_a_long_table() -> None:
    data = PDF.pdf_bytes(_view(rows=150), NO_CHARTS)
    pages = pdf_pages(data)
    with_rows = [p for p in pages if "Fund 1" in p]
    assert len(with_rows) >= 3
    for text in with_rows:
        assert re.search(r"Fund\s+Invested\s+XIRR", text), text[:200]


def test_pdf_row_cap_note() -> None:
    data = PDF.pdf_bytes(_view(rows=PDF.PDF_MAX_ROWS + 5), NO_CHARTS)
    text = _flat(" ".join(pdf_pages(data)))
    assert f"The first {PDF.PDF_MAX_ROWS} of {PDF.PDF_MAX_ROWS + 5} rows" in text


def test_without_kaleido_page_one_says_so(monkeypatch) -> None:
    monkeypatch.setattr(PDF, "renderer_status", lambda: (False, "kaleido unavailable"))
    fig = C.waterfall([("Invested", 100.0), ("Value", 120.0)])
    view = _view(charts=(ChartSpec("w", "Waterfall", fig, "Funds"),))
    data = PDF.pdf_bytes(view, {"include_charts_pdf": True})
    reader = pdf_reader(data)
    assert sum(len(p.images) for p in reader.pages) == 0
    assert "charts not rendered: kaleido unavailable" in _flat(pdf_pages(data)[0])
    assert "Fund 2" in _flat(" ".join(pdf_pages(data)))  # the table is still there


def test_chart_render_failure_and_no_data(monkeypatch) -> None:
    monkeypatch.setattr(PDF, "renderer_status", lambda: (True, "kaleido"))
    monkeypatch.setattr(PDF, "fig_to_png", lambda *a, **k: None)
    fig = C.waterfall([("Invested", 100.0), ("Value", 120.0)])
    view = _view(charts=(ChartSpec("w", "Waterfall", fig, "Funds"),
                         ChartSpec("e", "Empty one", C.no_data(), None)))  # fmt: skip
    text = _flat(" ".join(pdf_pages(PDF.pdf_bytes(view, {"include_charts_pdf": True}))))
    assert "Chart could not be rendered." in text and "No data for this filter." in text


def test_charts_off_setting() -> None:
    fig = C.waterfall([("Invested", 100.0), ("Value", 120.0)])
    view = _view(charts=(ChartSpec("w", "Waterfall", fig, "Funds"),))
    data = PDF.pdf_bytes(view, NO_CHARTS)
    assert "charts not included (include_charts_pdf is off)" in _flat(pdf_pages(data)[0])
    assert sum(len(p.images) for p in pdf_reader(data).pages) == 0


def test_a_chart_is_an_image_when_rendering_works() -> None:
    ok, _ = charts_static.renderer_status()
    fig = C.waterfall([("Invested", 100.0), ("Value", 120.0)])
    view = _view(charts=(ChartSpec("w", "Waterfall", fig, "Funds"),))
    data = PDF.pdf_bytes(view, {"include_charts_pdf": True, "pdf_dpi": 100})
    # one image with kaleido; without it, the page-1 note (also tested with kaleido switched off)
    assert sum(len(p.images) for p in pdf_reader(data).pages) == (1 if ok else 0)


def test_ascii_fallback_font(monkeypatch) -> None:
    monkeypatch.setattr(PDF, "fonts", lambda: ("Helvetica", "Helvetica-Bold", False))
    text = _flat(" ".join(pdf_pages(PDF.pdf_bytes(_view(), NO_CHARTS))))
    assert "Rs 12,34,567" in text and "₹" not in text


def test_letter_page_size_and_empty_view() -> None:
    view = _view(tables={}, kpis={}, totals={})
    data = PDF.pdf_bytes(view, {**NO_CHARTS, "pdf_page_size": "letter"})
    reader = pdf_reader(data)
    box = reader.pages[0].mediabox
    assert (round(float(box.width)), round(float(box.height))) == (792, 612)
    assert "No tables for this filter." in _flat(" ".join(pdf_pages(data)))


def test_empty_table_says_no_rows() -> None:
    view = _view(rows=0, totals={})
    text = _flat(" ".join(pdf_pages(PDF.pdf_bytes(view, NO_CHARTS))))
    assert "Funds: no rows for this filter." in text


def test_build_pdf_writes_inside_the_folder(tmp_path) -> None:
    cfg = {"dir": str(tmp_path), **NO_CHARTS}
    p = PDF.build_pdf(_view(), tmp_path / "a.pdf", cfg)
    assert p.read_bytes()[:5] == b"%PDF-"
    q = PDF.build_pdf(_view(), tmp_path / "a.pdf", cfg)
    assert q.name == "a_2.pdf"


def test_metadata_has_no_identifier() -> None:
    view = _view(title="Fund Detail: Alpha 1234567890", identifiers=frozenset({"1234567890"}))
    reader = pdf_reader(PDF.pdf_bytes(view, NO_CHARTS))
    meta = reader.metadata
    assert "1234567890" not in str(meta.title) and meta.creator == "MF Analyzer"
    assert "1234567890" not in " ".join(pdf_pages(PDF.pdf_bytes(view, NO_CHARTS)))
