"""L8 Excel: README first, Summary, one sheet per table, formats, live totals, native charts,
PNG charts (or a note without kaleido), the row cap, and clean loading in openpyxl."""

from __future__ import annotations

import io
import math
import re
import zipfile
from datetime import date, datetime

import numpy as np
import pandas as pd
import pytest
from openpyxl.utils import column_index_from_string

from analytics.allocation import FilterSpec
from export import charts_static
from export import excel as X
from export.common import AMFI_CODE_COLUMN, AMFI_CODE_NOTE, ChartSpec, ExportView
from tests.l8_helpers import NO_CHARTS, PAGE_IDS, load_workbook_quiet, xlsx_parts
from viz import charts as C
from viz import palette as P

SPEC_MONEY_FMT = r"[>=10000000]##\,##\,##\,##0;[>=100000]##\,##\,##0;##,##0"


def _wb(l8_files, page):
    wb, warns = load_workbook_quiet(l8_files[page]["xlsx"])
    assert warns == []
    return wb


def _small_view(rows: int = 3, **kw) -> ExportView:
    df = pd.DataFrame({"Fund": [f"Fund {i}" for i in range(rows)],
                       "Invested": [100000.0 * (i + 1) for i in range(rows)],
                       "Value": [123456.78 * (i + 1) for i in range(rows)],
                       "XIRR": [0.1 + i / 100 for i in range(rows)],
                       "Date": [date(2024, 1, 1 + i % 28) for i in range(rows)]})  # fmt: skip
    base = {"page": "overview", "title": "Overview", "tables": {"Funds": df},
            "kpis": {"Invested": 600000.0, "XIRR": 0.12, "Funds": rows},
            "charts": (), "filter_text": "All funds (no filter)", "as_on": date(2025, 3, 3),
            "rules_version": "FY25-26-v1", "kinds": {"kpi:Funds": "count"},
            "totals": {"Funds": {"Invested": "sum", "Value": "sum", "XIRR": ("analytics", 0.12)}},
            "footer": "Generated 16-Dec-2026 10:00 · as-on 03-Mar-2025 · rules FY25-26-v1 · "
                      "Facts from your sheet and cached NAVs. Not investment advice.",
            "generated": datetime(2026, 12, 16, 10, 0)}  # fmt: skip
    return ExportView(**{**base, **kw})


def _load(data: bytes):
    wb, warns = load_workbook_quiet(data)
    assert warns == []
    return wb


# ----------------------------------------------------------------------------- structure
def test_money_format_is_the_specified_one() -> None:
    assert X.MONEY_FMT == SPEC_MONEY_FMT
    assert X.FORMATS["money"] == SPEC_MONEY_FMT and X.FORMATS["rate"] == "0.00%"


@pytest.mark.parametrize("page", PAGE_IDS)
def test_sheets_readme_summary_then_one_per_table(l8_files, page) -> None:
    view = l8_files[page]["view"]
    wb = _wb(l8_files, page)
    names = wb.sheetnames
    assert names[:2] == ["README", "Summary"]
    tables = [n for n in names[2:] if n != "Charts"]
    assert len(tables) == len(view.tables)
    assert len(set(names)) == len(names) and all(len(n) <= 31 for n in names)


@pytest.mark.parametrize("page", PAGE_IDS)
def test_readme_has_title_footer_filter_and_manifest(l8_files, page) -> None:
    view = l8_files[page]["view"]
    ws = _wb(l8_files, page)["README"]
    col_a = [ws.cell(row=r, column=1).value for r in range(1, ws.max_row + 1)]
    col_b = {ws.cell(row=r, column=1).value: ws.cell(row=r, column=2).value
             for r in range(1, ws.max_row + 1)}  # fmt: skip
    assert col_a[0] == view.title
    assert col_a[1] == view.footer and col_a[1].startswith("Generated ")
    assert "Not investment advice." in col_a[1] and f"rules {view.rules_version}" in col_a[1]
    assert col_b["As on"] == "03-Mar-2025" and col_b["Filter"] == view.filter_text
    assert col_b["Tax rules"] == f"config/tax_rules.yaml {view.rules_version}"
    assert "Columns included" in col_a
    for name, df in view.tables.items():
        sheet = X.sheet_names(view.tables)[name]
        assert sheet in col_a
        assert col_b[sheet] == ", ".join(str(c) for c in df.columns)


def test_readme_names_the_amfi_code_column(l8_files) -> None:
    wb = _wb(l8_files, "explorer")
    header = [c.value for c in wb["Funds"][1]]
    assert AMFI_CODE_COLUMN in header and "MF Code" not in header  # L9: no MF Code exported
    readme = wb["README"]
    rows = {readme.cell(row=r, column=1).value: readme.cell(row=r, column=2).value
            for r in range(1, readme.max_row + 1)}  # fmt: skip
    assert rows.get(AMFI_CODE_COLUMN) == AMFI_CODE_NOTE


def test_summary_kpi_block(l8_files) -> None:
    view = l8_files["overview"]["view"]
    ws = _wb(l8_files, "overview")["Summary"]
    assert ws.freeze_panes == "A5"
    got = {ws.cell(row=r, column=1).value: ws.cell(row=r, column=2)
           for r in range(5, ws.max_row + 1)}  # fmt: skip
    assert list(got) == list(view.kpis)
    assert got["Invested"].number_format == SPEC_MONEY_FMT
    assert got["Invested"].value == pytest.approx(view.kpis["Invested"])
    assert got["XIRR"].number_format == "0.00%"
    assert got["XIRR"].value == pytest.approx(view.kpis["XIRR"])


# ----------------------------------------------------------------------------- tables
def test_table_sheet_formats(l8_files) -> None:
    wb = _wb(l8_files, "overview")
    ws = wb["Funds"]
    header = [c.value for c in ws[1] if c.value is not None]
    assert all(c.font.bold for c in ws[1] if c.value)
    assert ws.freeze_panes == "A2"
    assert ws.auto_filter.ref == f"A1:{chr(64 + len(header))}{ws.max_row - 1}"
    for j in range(1, len(header) + 1):
        assert ws.column_dimensions[chr(64 + j)].width <= X.MAX_WIDTH
    inv = header.index("Invested") + 1
    xirr = header.index("XIRR") + 1
    assert ws.cell(row=2, column=inv).number_format == SPEC_MONEY_FMT
    assert ws.cell(row=2, column=xirr).number_format == "0.00%"
    lots = _wb(l8_files, "fund_detail")["Lots"]
    lh = [c.value for c in lots[1]]
    assert lots.cell(row=2, column=lh.index("Opened") + 1).number_format == "dd-mmm-yyyy"
    assert lots.cell(row=2, column=lh.index("Units bought") + 1).number_format == "#,##0.000"


def test_totals_row_is_live_formulas_and_xirr_from_analytics(l8_files) -> None:
    view = l8_files["overview"]["view"]
    df = view.tables["Funds"]
    ws = _wb(l8_files, "overview")["Funds"]
    header = [c.value for c in ws[1] if c.value is not None]
    n = len(df)
    total_row = n + 2
    assert ws.cell(row=total_row, column=1).value == "Total"
    for col in ("Invested", "Value", "Gain"):
        j = header.index(col) + 1
        letter = chr(64 + j)
        cell = ws.cell(row=total_row, column=j)
        assert cell.value == f"=SUM({letter}2:{letter}{n + 1})"
        assert cell.number_format == SPEC_MONEY_FMT
        summed = sum(ws.cell(row=r, column=j).value or 0 for r in range(2, n + 2))
        assert summed == pytest.approx(float(pd.to_numeric(df[col]).sum()))
    xj = header.index("XIRR") + 1
    assert ws.cell(row=total_row, column=xj).value == pytest.approx(view.kpis["XIRR"])
    note = ws.cell(row=total_row, column=len(header) + 1).value
    assert note == "XIRR: from analytics (not a sum)"


def test_cell_values_are_typed_numbers_and_dates(l8_files) -> None:
    ws = _wb(l8_files, "fund_detail")["Ledger"]
    header = [c.value for c in ws[1]]
    assert isinstance(ws.cell(row=2, column=header.index("Amount") + 1).value, (int, float))
    assert isinstance(ws.cell(row=2, column=header.index("Date") + 1).value, datetime)


def test_cell_value_conversions() -> None:
    assert X.cell_value(float("nan")) is None and X.cell_value(float("inf")) is None
    assert X.cell_value(np.int64(3)) == 3 and type(X.cell_value(np.float64(1.5))) is float
    assert X.cell_value(pd.Timestamp("2024-06-20")) == date(2024, 6, 20)
    assert X.cell_value(pd.NaT) is None and X.cell_value(None) is None
    assert X.cell_value("a\x01b") == "ab" and len(X.cell_value("x" * 40000)) <= 32767


def test_formula_like_text_stays_text() -> None:
    df = pd.DataFrame({"Fund": ["=HYPERLINK(\"http://x\",\"y\")", "+1+2", "@SUM(A1)", "-3"],
                       "Value": [1.0, 2.0, 3.0, 4.0]})  # fmt: skip
    data = X.workbook_bytes(_small_view(tables={"Funds": df}, totals={}), NO_CHARTS)
    ws = _load(data)["Funds"]
    cell = ws.cell(row=2, column=1)
    assert cell.data_type == "s" and cell.value.startswith("=HYPERLINK")
    sheet_xml = next(v for k, v in xlsx_parts(data).items() if k.endswith("sheet3.xml"))
    assert "<f>" not in sheet_xml  # no formula in the table sheet without a totals row


def test_sheet_names_are_unique_short_and_valid() -> None:
    tables = {"A very long table name that goes past thirty-one characters": 1,
              "A very long table name that goes past thirty-one characters, again": 2,
              "Bad: [chars]*?/\\": 3, "README": 4, "Summary": 5, "": 6}  # fmt: skip
    names = X.sheet_names(tables)
    vals = list(names.values())
    assert len(set(vals)) == len(vals)
    assert all(0 < len(v) <= 31 and not set(v) & set("[]:*?/\\") for v in vals)
    assert "README" not in vals and "Summary" not in vals


def test_row_cap_cuts_with_a_note() -> None:
    view = _small_view(rows=30)
    data = X.workbook_bytes(view, {**NO_CHARTS, "max_rows_excel": 10})
    wb = _load(data)
    ws = wb["Funds"]
    assert (
        ws.cell(row=11, column=1).value == "Fund 9" and ws.cell(row=12, column=1).value == "Total"
    )
    assert ws.cell(row=12, column=2).value == "=SUM(B2:B11)"
    notes = [wb["README"].cell(row=r, column=2).value for r in range(1, wb["README"].max_row + 1)]
    assert 'Sheet "Funds": the first 10 of 30 rows (20 rows cut; max_rows_excel).' in notes


def test_empty_table_has_a_header_and_no_totals() -> None:
    view = _small_view(rows=0)
    ws = _load(X.workbook_bytes(view, NO_CHARTS))["Funds"]
    assert [c.value for c in ws[1]][:3] == ["Fund", "Invested", "Value"]
    assert ws.max_row == 1


# ----------------------------------------------------------------------------- charts
def _chart_xml(data: bytes) -> list[str]:
    return [v for k, v in sorted(xlsx_parts(data).items()) if k.startswith("xl/charts/chart")]


@pytest.mark.parametrize(("page", "sheet_prefix", "bar_dir", "n_series"), [
    ("overview", "Top and bottom", "bar", 1), ("allocation", "Split by", "col", 2),
    ("sip_calendar", "Monthly outflow", "col", 1),
])  # fmt: skip
def test_native_charts(l8_files, page, sheet_prefix, bar_dir, n_series) -> None:
    data = l8_files[page]["xlsx"]
    charts = _chart_xml(data)
    assert charts, page
    xml = next(c for c in charts if re.search(rf'<(?:\w+:)?barDir val="{bar_dir}"\s*/>', c))
    assert len(re.findall(r"<(?:\w+:)?ser>", xml)) == n_series
    assert re.search(r'<(?:\w+:)?gapWidth val="160"\s*/>', xml)
    fills = {P.slot(0).lstrip("#").upper(), P.slot(1).lstrip("#").upper(),
             P.GOOD.lstrip("#").upper(), P.CRITICAL.lstrip("#").upper(),
             P.DIVERGING_POS.lstrip("#").upper(), P.DIVERGING_NEG.lstrip("#").upper()}  # fmt: skip
    used = set(re.findall(r'srgbClr val="([0-9A-Fa-f]{6})"', xml))
    assert used and {u.upper() for u in used} <= fills | {
        P.GRID.lstrip("#").upper(),
        P.AXIS.lstrip("#").upper(),
        P.INK_SECONDARY.lstrip("#").upper(),
    }
    assert bool(re.search(r"<(?:\w+:)?legend>", xml)) == (n_series > 1)
    wb = _wb(l8_files, page)
    sheet = next(n for n in wb.sheetnames if n.startswith(sheet_prefix))
    assert wb[sheet]._charts, sheet


def test_png_charts_on_a_charts_sheet(l8_files) -> None:
    ok, _ = charts_static.renderer_status()
    if not ok:  # the no-kaleido path is tested below with the renderer switched off
        assert "Charts" not in _wb(l8_files, "overview").sheetnames
        return
    data = l8_files["overview"]["xlsx"]
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        media = [n for n in z.namelist() if n.startswith("xl/media/") and n.endswith(".png")]
        assert media and all(z.read(n)[:8] == b"\x89PNG\r\n\x1a\n" for n in media)
    assert "Charts" in _wb(l8_files, "overview").sheetnames


def test_without_kaleido_tables_only_and_a_readme_note(monkeypatch) -> None:
    monkeypatch.setattr(X, "renderer_status", lambda: (False, "kaleido unavailable"))
    fig = C.waterfall([("Invested", 100.0), ("Withdrawn", -10.0), ("Value", 120.0)])
    view = _small_view(charts=(ChartSpec("waterfall", "Waterfall", fig, "Funds"),))
    data = X.workbook_bytes(view, {"include_charts_excel": True})
    wb = _load(data)
    assert "Charts" not in wb.sheetnames
    notes = [wb["README"].cell(row=r, column=2).value for r in range(1, wb["README"].max_row + 1)]
    assert "Charts not rendered: kaleido unavailable; this file holds the tables only." in notes
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        assert not [n for n in z.namelist() if n.startswith("xl/media/")]


def test_a_chart_that_fails_to_render_is_noted(monkeypatch) -> None:
    monkeypatch.setattr(X, "renderer_status", lambda: (True, "kaleido"))
    monkeypatch.setattr(X, "fig_to_png", lambda *a, **k: None)
    fig = C.waterfall([("Invested", 100.0), ("Value", 120.0)])
    empty = C.no_data("Nothing")
    view = _small_view(charts=(ChartSpec("w", "Waterfall", fig, "Funds"),
                               ChartSpec("e", "Empty", empty, None)))  # fmt: skip
    wb = _load(X.workbook_bytes(view, {"include_charts_excel": True}))
    notes = [wb["README"].cell(row=r, column=2).value for r in range(1, wb["README"].max_row + 1)]
    assert 'Chart "Waterfall" could not be rendered.' in notes
    assert 'Chart "Empty": no data for this filter.' in notes


def test_charts_off_setting() -> None:
    fig = C.waterfall([("Invested", 100.0), ("Value", 120.0)])
    view = _small_view(charts=(ChartSpec("w", "Waterfall", fig, "Funds", native="bar",
                                         x="Fund", y=("Invested",)),))  # fmt: skip
    data = X.workbook_bytes(view, NO_CHARTS)
    assert not _chart_xml(data)
    wb = _load(data)
    notes = [wb["README"].cell(row=r, column=2).value for r in range(1, wb["README"].max_row + 1)]
    assert "Charts not included (include_charts_excel is off)." in notes


def test_line_native_chart_and_sign_colours() -> None:
    df = pd.DataFrame({"Year": [1, 2, 3], "Leak": [100.0, 250.0, 400.0],
                       "Gain": [-5.0, 3.0, 8.0]})  # fmt: skip
    charts = (ChartSpec("line", "Leak path", C.no_data(), "T", native="line", x="Year",
                        y=("Leak",)),
              ChartSpec("bars", "Gains", C.no_data(), "T", native="barh", x="Year", y=("Gain",),
                        sign_colours=True))  # fmt: skip
    view = _small_view(tables={"T": df}, totals={}, charts=charts)
    xml = "".join(_chart_xml(X.workbook_bytes(view, {"include_charts_excel": True})))
    assert re.search(r"<(?:\w+:)?lineChart>", xml)
    assert re.search(r'<(?:\w+:)?barDir val="bar"\s*/>', xml)
    assert P.DIVERGING_NEG.lstrip("#").upper() in xml.upper()


def test_openpyxl_reads_every_page_without_warnings(l8_files) -> None:
    for page in PAGE_IDS:
        wb, warns = load_workbook_quiet(l8_files[page]["xlsx"])
        assert warns == [], page
        assert wb.sheetnames[0] == "README"


def test_build_workbook_writes_the_same_bytes(tmp_path) -> None:
    cfg = {"dir": str(tmp_path), **NO_CHARTS}
    view = _small_view()
    p = X.build_workbook(view, tmp_path / "a.xlsx", cfg)
    wb = _load(p.read_bytes())
    assert wb["Funds"].cell(row=2, column=1).value == "Fund 0"
    assert math.isclose(wb["Funds"].cell(row=2, column=2).value, 100000.0)


def test_workbook_is_saved_without_temporary_files(monkeypatch) -> None:
    """Regression (L8): openpyxl's stock save writes every sheet's XML to a temporary file in
    the system temp folder; the export keeps it in memory, with the same parts."""
    import openpyxl.worksheet._writer as w

    made: list[str] = []
    real = w.create_temporary_file

    def spy(*a, **k):
        made.append(real(*a, **k))
        return made[-1]

    monkeypatch.setattr(w, "create_temporary_file", spy)
    view = _small_view(rows=5)
    data = X.workbook_bytes(view, NO_CHARTS)
    assert made == []
    wb = _load(data)
    std = io.BytesIO()
    wb.save(std)  # the stock writer does use temporary files
    assert made
    a, b = zipfile.ZipFile(io.BytesIO(data)), zipfile.ZipFile(io.BytesIO(X.save_in_memory(wb)))
    assert set(b.namelist()) <= set(zipfile.ZipFile(io.BytesIO(std.getvalue())).namelist())
    assert "xl/worksheets/sheet3.xml" in a.namelist()


# ----------------------------------------------------------------------------- totals = analytics
SUM_RE = re.compile(r"^=SUM\(([A-Z]+)(\d+):([A-Z]+)(\d+)\)$")
TOTAL_SPECS = {"all": None, "active_gain": "active_gain"}


def evaluate_sum(ws, formula: str) -> tuple[int, int, float]:
    """(first row, last row, value) of ``=SUM(Xa:Xb)``, evaluated over the sheet's own cells
    (numbers only, as Excel does)."""
    m = SUM_RE.match(str(formula))
    assert m, formula
    c1, r1, c2, r2 = m.group(1), int(m.group(2)), m.group(3), int(m.group(4))
    assert c1 == c2
    j = column_index_from_string(c1)
    vals = [ws.cell(row=r, column=j).value for r in range(r1, r2 + 1)]
    return r1, r2, float(sum(v for v in vals if isinstance(v, (int, float))
                             and not isinstance(v, bool)))  # fmt: skip


def _s(df: pd.DataFrame, col: str) -> float:
    return float(pd.to_numeric(df[col], errors="coerce").fillna(0).sum())


def analytics_totals(bundle, page: str, view, fv: pd.DataFrame, state: dict) -> dict:
    """{table: {column: value}} read straight from the L4 model / L5 result (not the view)."""
    res, model = bundle.res, bundle.model
    keys = set(fv["fund_key"])
    full = len(fv) == len(bundle.view)
    h = res.holdings[res.holdings["fund_key"].isin(keys)]
    funds = {"Invested": _s(h, "invested_gross"), "Value": _s(h, "current_value"),
             "Gain": _s(h, "total_gain")}  # fmt: skip
    elss = res.elss[res.elss["fund_key"].isin(keys)]
    locked = {"Locked units": _s(elss, "locked_units"), "Locked value": _s(elss, "locked_value")}
    if page in ("overview", "explorer"):
        return {"Funds": funds}
    if page == "allocation":
        weight = {"Weight": 1.0} if funds["Value"] > 0 else {}
        return {t: {**funds, "Funds": float(len(keys)), **weight}
                for t in view.tables if t.startswith("Split by")}  # fmt: skip
    if page == "fund_detail":
        key = state["fund_key"]
        one = res.holdings.set_index("fund_key").loc[key]
        lots = model.lots_df[model.lots_df["fund_key"] == key]
        e = res.elss[res.elss["fund_key"] == key]
        return {"Ledger": {"Amount": float(one["withdrawn_gross"]) - float(one["invested_gross"])},
                "Lots": {"Units bought": _s(lots, "units"), "Cost": _s(lots, "cost"),
                         "Units left": _s(lots, "remaining_units"),
                         "Cost left": _s(lots, "remaining_cost")},
                "ELSS lock-in": {"Locked units": _s(e, "locked_units"),
                                 "Locked value": _s(e, "locked_value")}}  # fmt: skip
    if page == "benchmark":
        c = res.cost_df[res.cost_df["fund_key"].isin(keys)]
        out = {"Cost of Regular plans": {"Leak so far": _s(c, "leak_so_far"),
                                         "Leak, next 10 years": _s(c, "leak_10y")}}  # fmt: skip
        if full:
            ct = res.cost_summary["agent_vs_plan"]
            out["Account and plan"] = {str(col): float(ct[col].sum()) for col in ct.columns}
            p = res.portfolio
            for col, k in (("Leak so far", "cost_leak_total"), ("Leak, next 10 years",
                                                                "cost_leak_10y")):  # fmt: skip
                if isinstance(p.get(k), (int, float)):
                    assert out["Cost of Regular plans"][col] == pytest.approx(p[k], abs=0.01)
        return out
    if page == "tax":
        fy = state["fy"]
        rows = res.tax_realised[fy]["rows"]
        rows = rows[rows["fund_key"].isin(keys)]
        st = float(pd.to_numeric(rows["gain"].where(rows["term"] == "ST", 0.0)).sum())
        lt = float(pd.to_numeric(rows["gain"].where(rows["term"] == "LT", 0.0)).sum())
        if full:
            assert st == pytest.approx(res.tax_realised[fy]["stcg"], abs=0.01)
            assert lt == pytest.approx(res.tax_realised[fy]["ltcg"], abs=0.01)
        return {f"Realised FY {fy}"[:31]: {"Short-term gain": st, "Long-term gain": lt},
                "ELSS lock-in": locked}  # fmt: skip
    if page == "sip_calendar":
        up = res.upcoming[res.upcoming["fund_key"].isin(keys)]
        out = {"Upcoming debits": {"Amount": _s(up, "amount")}}
        if full:
            debits = _s(res.sip_calendar, "amount")
            out["Debits by day"] = {"Amount": debits}
            out["Monthly outflow"] = {"Amount": debits}
        return out
    return {}


@pytest.mark.parametrize("spec_name", list(TOTAL_SPECS))
@pytest.mark.parametrize("page", PAGE_IDS)
def test_totals_formulas_evaluate_to_the_analytics_values(l7_bundle, page, spec_name) -> None:
    """Every totals row: each ``=SUM`` covers exactly the data rows, evaluates to the column's
    sum and to the value read from the L4 model / L5 result (within ₹0.01); an
    ``("analytics", value)`` cell holds that value, not a formula."""
    from app.components import data as D
    from tests.l8_helpers import build, first_fund, page_state

    spec = None if TOTAL_SPECS[spec_name] is None else FilterSpec(status="ACTIVE", profit="gain")
    fv = D.filtered(l7_bundle.view, spec)
    state = page_state(l7_bundle, page)
    if page == "fund_detail":
        state["fund_key"] = first_fund(l7_bundle, fv["fund_key"])
    view = build(l7_bundle, page, spec, state)
    wb = _load(X.workbook_bytes(view, NO_CHARTS))
    names = X.sheet_names(view.tables)
    want = analytics_totals(l7_bundle, page, view, fv, state)
    compared = set()
    for table, cols in view.totals.items():
        df = view.tables[table]
        n = len(df)
        if not n:
            continue
        ws = wb[names[table]]
        header = [c.value for c in ws[1]]
        assert ws.cell(row=n + 2, column=1).value == "Total", table
        for col, how in cols.items():
            cell = ws.cell(row=n + 2, column=header.index(col) + 1).value
            if how == "sum":
                first, last, got = evaluate_sum(ws, cell)
                assert (first, last) == (2, n + 1), (table, col)
                assert got == pytest.approx(_s(df, col), abs=0.01), (table, col)
                if col in want.get(table, {}):
                    assert got == pytest.approx(want[table][col], abs=0.01), (table, col)
                    compared.add((table, col))
            else:
                assert how[0] == "analytics" and not str(cell).startswith("=")
                assert cell == pytest.approx(how[1], abs=1e-9)
    expected = {
        (t, c)
        for t, cols in want.items()
        for c in cols
        if t in view.tables and len(view.tables[t]) and c in view.totals.get(t, {})
    }
    assert compared == expected
    if page in ("overview", "explorer", "allocation", "fund_detail", "benchmark", "tax",
                "sip_calendar"):  # fmt: skip
        assert compared, page  # each of these pages has at least one money total checked
