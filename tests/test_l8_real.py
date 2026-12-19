"""Opt-in L8 acceptance on the user's REAL workbook (offline, AI off, temporary overrides).

Skipped unless ``MF_REAL_WORKBOOK`` points to a workbook outside the repo and the NAV cache
holds history. Exports are written to ``MF_EXPORT_DIR`` when set (a local folder outside the
OneDrive-synced project keeps real exports off the cloud), else where the app writes them
(``data/exports/``, git-ignored). Nothing from the workbook is printed: folio / URN values are
read into memory only to prove no export holds them (credential columns are never read); the
output is timings and counts.
"""

from __future__ import annotations

import os
import re
import subprocess
import time
from pathlib import Path
from typing import Any

import openpyxl
import pandas as pd
import pytest
import streamlit as st

from analytics.allocation import FilterSpec
from analytics.tax import realised_tax
from core.utils import PROJECT_ROOT, fmt_inr
from export.common import export_path
from export.excel import build_workbook
from export.pdf import build_pdf
from refdata import http
from tests.l7_helpers import APP, PAGES
from tests.l8_helpers import (
    PAGE_FILES,
    PAGE_IDS,
    build,
    found,
    load_workbook_quiet,
    page_state,
    pdf_pages,
    pdf_reader,
    xlsx_strings,
    xlsx_text,
)

_ENV = os.environ.get("MF_REAL_WORKBOOK", "")
_PATH = Path(_ENV).resolve() if _ENV else None
_OUTSIDE = _PATH is not None and PROJECT_ROOT.resolve() not in _PATH.parents
EXPORT_DIR = Path(os.environ.get("MF_EXPORT_DIR") or PROJECT_ROOT / "data" / "exports").resolve()
IDENT_HEADER = re.compile(r"^(folio|urn)", re.IGNORECASE)

pytestmark = pytest.mark.skipif(
    not (_PATH and _PATH.is_file() and _OUTSIDE),
    reason="set MF_REAL_WORKBOOK to a workbook outside the repo to run",
)
WRITTEN: list[Path] = []


@pytest.fixture(scope="module")
def real(tmp_path_factory: pytest.TempPathFactory) -> Any:
    """The app's bundle for the real workbook (sheet as-on, offline, temporary overrides)."""
    from app.components import data as D
    from refdata.db import connect

    http.set_offline(True)
    conn = connect()
    try:
        if conn.execute("SELECT COUNT(*) FROM nav_history").fetchone()[0] == 0:
            pytest.skip("NAV cache is empty; run L3 online first")
    finally:
        conn.close()
    ov = tmp_path_factory.mktemp("ov8") / "ov.json"
    bundle = D.run_pipeline(D.read_source(_PATH), "real", "sheet", ov, None, offline=True)
    return {"bundle": bundle, "ov": ov, "cfg": {"dir": str(EXPORT_DIR)}}


def _write(real: Any, view: Any, kind: str) -> Path:
    cfg = real["cfg"]
    path = export_path(view, kind, cfg)
    out = (build_workbook if kind == "xlsx" else build_pdf)(view, path, cfg)
    WRITTEN.append(out)
    return out


def _identifiers(bundle: Any) -> set[str]:
    """Folios and URNs (summary and ledger columns, read into memory only) and fund keys.

    A decimal number is skipped: a folio or URN is never one, and the summary sheet's URN
    column also holds the sheet's own "Total" / "XIRR" calculation blocks (decimals such as a
    NAV-sized 12.34, which a NAV history would otherwise "match")."""
    out: set[str] = {str(k) for k in bundle.model.holdings["fund_key"]}
    out |= {str(f).strip() for f in bundle.model.holdings["folio"].dropna()}
    wb = openpyxl.load_workbook(_PATH, read_only=True, data_only=True)
    try:
        for ws in wb.worksheets:
            rows = list(ws.iter_rows(values_only=True))
            for h in range(min(3, len(rows))):
                for c, head in enumerate(rows[h]):
                    if not (isinstance(head, str) and IDENT_HEADER.search(head.strip())):
                        continue
                    for row in rows[h + 1 :]:
                        v = row[c] if c < len(row) else None
                        if v is None or (isinstance(v, float) and not v.is_integer()):
                            continue
                        s = str(int(v)) if isinstance(v, float) and v.is_integer() else str(v)
                        if len(s.strip()) >= 4 and any(ch.isdigit() for ch in s):
                            out.add(s.strip())
    finally:
        wb.close()
    return {i for i in out if len(i) >= 4}


def _summary(wb: Any) -> dict[str, Any]:
    ws = wb["Summary"]
    return {ws.cell(row=r, column=1).value: ws.cell(row=r, column=2).value
            for r in range(5, ws.max_row + 1)}  # fmt: skip


def _column_sum(ws: Any, header: str) -> float:
    cols = [c.value for c in ws[1]]
    j = cols.index(header) + 1
    total = 0.0
    for r in range(2, ws.max_row + 1):
        if ws.cell(row=r, column=1).value == "Total":
            break
        v = ws.cell(row=r, column=j).value
        total += float(v) if isinstance(v, (int, float)) else 0.0
    return total


# ----------------------------------------------------------------------------- checks 1-2
def test_01_full_excel_totals_equal_l5(real) -> None:
    b = real["bundle"]
    view = build(b, "overview")
    p = _write(real, view, "xlsx")
    wb, warns = load_workbook_quiet(p.read_bytes())
    assert warns == []
    kpi = _summary(wb)
    value = float(b.res.holdings["current_value"].fillna(0).sum())
    invested = float(b.res.holdings["invested_gross"].fillna(0).sum())
    assert abs(kpi["Current value"] - value) <= 1 and abs(kpi["Invested"] - invested) <= 1
    funds = wb["Funds"]
    assert abs(_column_sum(funds, "Value") - value) <= 1
    assert abs(_column_sum(funds, "Invested") - invested) <= 1
    total_row = next(r for r in range(2, funds.max_row + 1)
                     if funds.cell(row=r, column=1).value == "Total")  # fmt: skip
    assert str(funds.cell(row=total_row, column=[c.value for c in funds[1]].index("Value") + 1)
               .value).startswith("=SUM(")  # fmt: skip
    print(
        f"\n1: value {fmt_inr(value, 0)} invested {fmt_inr(invested, 0)}; "
        f"{len(wb.sheetnames)} sheets"
    )


def test_02_full_pdf(real) -> None:
    b = real["bundle"]
    view = build(b, "overview")
    p = _write(real, view, "pdf")
    data = p.read_bytes()
    assert data[:5] == b"%PDF-"
    pages = pdf_pages(data)
    assert len(pages) >= 3
    as_on = f"{b.res.as_on:%d-%b-%Y}"
    assert f"as on {as_on}" in re.sub(r"\s+", " ", pages[0])
    idents = _identifiers(b)
    hits = found("\n".join(pages), idents)
    print(f"\n2: {len(pages)} pages; identifiers scanned {len(idents)}, found {len(hits)}")
    assert hits == []


# ----------------------------------------------------------------------------- checks 3-6
def _axis(b: Any) -> list[str]:
    return sorted({a for a in b.view["amc"].dropna() if "axis" in str(a).lower()})


def test_03_axis_active_count_equals_the_explorer(real, monkeypatch) -> None:
    import app.components.exports as X
    from app.components import data as D
    from app.components.filters import DEFAULTS

    b = real["bundle"]
    axis = _axis(b)
    assert axis
    spec = FilterSpec(amc=axis, status="ACTIVE")
    fv = D.filtered(b.view, spec)
    table, _ = D.explorer_rows(b, fv, "Current value")
    view = build(b, "explorer", spec)
    p = _write(real, view, "xlsx")
    wb, warns = load_workbook_quiet(p.read_bytes())
    assert warns == []
    rows = sum(1 for r in range(2, wb["Funds"].max_row + 1)
               if wb["Funds"].cell(row=r, column=1).value not in (None, "Total"))  # fmt: skip
    assert rows == len(fv) == len(table)
    t = D.totals(fv, b)
    funds, kpi = wb["Funds"], _summary(wb)
    for col, key, label in (("Invested", "invested", "Invested"),
                            ("Value", "value", "Current value"),
                            ("Gain", "gain", "Total gain")):  # fmt: skip
        j = [c.value for c in funds[1]].index(col) + 1
        formula = funds.cell(row=rows + 2, column=j).value
        assert str(formula).startswith("=SUM(") and str(formula).endswith(f"{rows + 1})")
        assert abs(_column_sum(funds, col) - t[key]) <= 1 and abs(kpi[label] - t[key]) <= 1
    # the same filter on the Explorer page in AppTest, pressing its Excel button
    from streamlit.testing.v1 import AppTest

    calls: list[dict] = []
    real_btn = st.download_button
    monkeypatch.setattr(st, "download_button",
                        lambda label, data, *a, **k: (calls.append({"label": label, "data": data}),
                                                      real_btn(label, data, *a, **k))[1])  # fmt: skip
    monkeypatch.setattr(X, "EXPORT_CFG", real["cfg"])
    at = AppTest.from_file(str(APP / "pages" / PAGE_FILES["explorer"]), default_timeout=300)
    at.session_state["wb_path"] = str(_PATH)
    at.session_state["overrides_path"] = str(real["ov"])
    at.session_state["as_on"] = "sheet"
    at.session_state["filters"] = {**DEFAULTS, "amc": axis, "status": "ACTIVE"}
    at.run()
    assert not at.exception
    shown = len(at.dataframe[0].value)
    before = set(EXPORT_DIR.glob("*"))
    data = next(c for c in reversed(calls) if c["label"] == "Export Excel")["data"]()
    new = sorted(set(EXPORT_DIR.glob("*")) - before)
    WRITTEN.extend(new)
    wb2, warns2 = load_workbook_quiet(data)
    assert warns2 == []
    rows2 = sum(1 for r in range(2, wb2["Funds"].max_row + 1)
                if wb2["Funds"].cell(row=r, column=1).value not in (None, "Total"))  # fmt: skip
    print(
        f"\n3: AMC Axis + ACTIVE: page {shown} rows, export {rows} / button {rows2} rows; "
        f"Invested, Value and Gain totals (live =SUM) and KPIs equal the filtered analytics"
    )
    assert shown == rows == rows2 and len(new) == 1


def test_03b_axis_active_loss_on_the_overview(real, monkeypatch) -> None:
    """Spec step 3: the L7 three-filter combination (AMC = Axis, ACTIVE, Loss) on the Overview
    page, both buttons pressed; the files match the screen. On this workbook every active Axis
    holding is in profit (L7), so the page shows "No data for this filter" and the files carry
    the filter, 0 funds, empty tables and "No fund matches this filter." (the totals are
    compared too whenever the combination selects funds)."""
    from streamlit.testing.v1 import AppTest

    import app.components.exports as X
    from app.components import data as D
    from app.components.filters import DEFAULTS
    from export.views import NO_MATCH_NOTE
    from viz.charts import NO_DATA

    b = real["bundle"]
    axis = _axis(b)
    fv = D.filtered(b.view, FilterSpec(amc=axis, status="ACTIVE", profit="loss"))
    calls: list[dict] = []
    real_btn = st.download_button
    monkeypatch.setattr(st, "download_button",
                        lambda label, data, *a, **k: (calls.append({"label": label, "data": data}),
                                                      real_btn(label, data, *a, **k))[1])  # fmt: skip
    monkeypatch.setattr(X, "EXPORT_CFG", real["cfg"])
    at = AppTest.from_file(str(APP / "pages" / PAGE_FILES["overview"]), default_timeout=300)
    at.session_state["wb_path"] = str(_PATH)
    at.session_state["overrides_path"] = str(real["ov"])
    at.session_state["as_on"] = "sheet"
    at.session_state["filters"] = {**DEFAULTS, "amc": axis, "status": "ACTIVE", "profit": "Loss"}
    at.run()
    assert not at.exception
    caption = next(c.value for c in at.caption if str(c.value).startswith("Filtered:"))
    n = int(re.match(r"Filtered: (\d+) of", caption).group(1))
    assert n == len(fv)
    before = set(EXPORT_DIR.glob("*"))
    got = {c["label"]: c["data"]() for c in calls if callable(c["data"])}
    new = sorted(set(EXPORT_DIR.glob("*")) - before)
    WRITTEN.extend(new)
    assert set(got) == {"Export Excel", "Export PDF"} and len(new) == 2
    wb, warns = load_workbook_quiet(got["Export Excel"])
    assert warns == []
    readme = [(wb["README"].cell(row=r, column=1).value, wb["README"].cell(row=r, column=2).value)
              for r in range(1, wb["README"].max_row + 1)]  # fmt: skip
    filt = next(str(v) for k, v in readme if k == "Filter")
    words = f"AMC: {', '.join(axis)}; Status: ACTIVE; Profit: loss"
    assert filt.startswith(words) and f"{n} of {len(b.view)} funds" in filt
    funds = wb["Funds"]
    rows = sum(1 for r in range(2, funds.max_row + 1)
               if funds.cell(row=r, column=1).value not in (None, "Total"))  # fmt: skip
    assert rows == n
    page1 = re.sub(r"\s+", " ", pdf_pages(got["Export PDF"])[0])
    assert "Status: ACTIVE; Profit: loss" in page1 and f"{n} of {len(b.view)} funds" in page1
    if n == 0:
        assert any(NO_DATA in str(i.value) for i in at.info)  # the screen: "No data"
        assert ("Note", NO_MATCH_NOTE) in readme and NO_MATCH_NOTE in page1
        assert all(wb[s].max_row == 1 for s in wb.sheetnames[2:])  # header rows only
        assert _summary(wb) == {}
        shown = "No data for this filter; files: 0 rows, the note, empty tables"
    else:
        t = D.totals(fv, b)
        kpi = _summary(wb)
        assert abs(kpi["Current value"] - t["value"]) <= 1
        assert abs(_column_sum(funds, "Value") - t["value"]) <= 1
        shown = "totals equal the page"
    print(f"\n3b: Overview, AMC Axis + ACTIVE + Loss: page {n} funds, Excel {rows} rows; {shown}")


def test_04_dsp_healthcare_redemption_and_lots(real) -> None:
    b = real["bundle"]
    key = next(k for k, n in zip(b.model.holdings["fund_key"], b.model.holdings["name"],
                                 strict=True) if "dsp healthcare" in str(n).lower())  # fmt: skip
    view = build(b, "fund_detail", None, page_state(b, "fund_detail", fund_key=key))
    p = _write(real, view, "xlsx")
    wb, warns = load_workbook_quiet(p.read_bytes())
    assert warns == []
    led = wb["Ledger"]
    head = [c.value for c in led[1]]
    di, ti = head.index("Date") + 1, head.index("Type") + 1
    red = [
        r
        for r in range(2, led.max_row + 1)
        if getattr(led.cell(row=r, column=di).value, "date", lambda: None)()
        == pd.Timestamp("2024-06-20").date()
        and led.cell(row=r, column=ti).value == "REDEEM"
    ]
    lots = wb["Lots"]
    n_lots = sum(1 for r in range(2, lots.max_row + 1)
                 if lots.cell(row=r, column=1).value not in (None, "Total"))  # fmt: skip
    print(f"\n4: DSP Healthcare: redemption rows on 20-Jun-2024 = {len(red)}, lots = {n_lots}")
    assert len(red) == 1 and n_lots == 2
    pdf = _write(real, view, "pdf")
    assert pdf.read_bytes()[:5] == b"%PDF-"


def test_05_tax_fy_2024_25_equals_l5(real) -> None:
    b = real["bundle"]
    fy = "2024-25"
    view = build(b, "tax", None, page_state(b, "tax", fy=fy))
    t = realised_tax(b.model, fy)
    assert abs(view.kpis[f"Short-term gain (FY {fy})"] - t["stcg"]) <= 0.01
    assert abs(view.kpis[f"Long-term gain (FY {fy})"] - t["ltcg"]) <= 0.01
    p = _write(real, view, "xlsx")
    wb, warns = load_workbook_quiet(p.read_bytes())
    assert warns == []
    kpi = _summary(wb)
    assert abs(kpi[f"Short-term gain (FY {fy})"] - t["stcg"]) <= 0.01
    assert abs(kpi[f"Long-term gain (FY {fy})"] - t["ltcg"]) <= 0.01
    readme = "\n".join(str(wb["README"].cell(row=r, column=2).value)
                       for r in range(1, wb["README"].max_row + 1))  # fmt: skip
    banner = f"Estimates under config/tax_rules.yaml {b.res.rules_version}. Not tax advice."
    assert banner in readme
    print(
        f"\n5: FY {fy} STCG {fmt_inr(t['stcg'], 0)} LTCG {fmt_inr(t['ltcg'], 0)} "
        f"(rules {b.res.rules_version})"
    )


def test_06_projection(real) -> None:
    b = real["bundle"]
    view = build(b, "projections")
    fv = view.kpis["Future value of the SIP"]
    p = _write(real, view, "pdf")
    text = re.sub(r"\s+", " ", " ".join(pdf_pages(p.read_bytes())))
    px = _write(real, view, "xlsx")
    wb, warns = load_workbook_quiet(px.read_bytes())
    assert warns == []
    cell = next(wb["Summary"].cell(row=r, column=2) for r in range(5, wb["Summary"].max_row + 1)
                if wb["Summary"].cell(row=r, column=1).value == "Future value of the SIP")  # fmt: skip
    print(f"\n6: projection {fmt_inr(fv, 0)} (PDF and the Excel Summary table)")
    assert fmt_inr(fv, 0) == "₹23,23,391" and "₹23,23,391" in text
    assert abs(cell.value - fv) < 0.005 and fmt_inr(cell.value, 0) == "₹23,23,391"
    assert cell.number_format == r"[>=10000000]##\,##\,##\,##0;[>=100000]##\,##\,##0;##,##0"


# ----------------------------------------------------------------------------- checks 8-10
def test_08_files_read_cleanly(real) -> None:
    for p in WRITTEN:
        data = p.read_bytes()
        if p.suffix == ".xlsx":
            _, warns = load_workbook_quiet(data)
            assert warns == [], p.name
        else:
            assert len(pdf_reader(data).pages) >= 1  # strict mode raises on any error
    print(f"\n8: {len(WRITTEN)} files read: openpyxl warnings 0, pypdf errors 0")


def test_09_full_exports_are_fast_warm(real) -> None:
    b = real["bundle"]
    for _ in range(2):  # the first run warms kaleido and the caches; the second is timed
        t0 = time.perf_counter()
        px = _write(real, build(b, "overview"), "xlsx")
        tx = time.perf_counter() - t0
        t0 = time.perf_counter()
        pp = _write(real, build(b, "overview"), "pdf")
        tp = time.perf_counter() - t0
    print(
        f"\n9: warm full Excel {tx:.1f}s ({px.stat().st_size // 1024} KB), "
        f"PDF {tp:.1f}s ({pp.stat().st_size // 1024} KB)"
    )
    assert tx < 30 and tp < 30


def test_10_every_page_button_builds_clean_files(real, monkeypatch) -> None:
    """Press both buttons of every page (AppTest captures the download callables)."""
    import app.components.exports as X

    calls: list[dict] = []
    real_btn = st.download_button
    monkeypatch.setattr(st, "download_button",
                        lambda label, data, *a, **k: (calls.append({"label": label, "data": data}),
                                                      real_btn(label, data, *a, **k))[1])  # fmt: skip
    monkeypatch.setattr(X, "EXPORT_CFG", real["cfg"])
    from streamlit.testing.v1 import AppTest

    idents = _identifiers(real["bundle"])
    longer = {i for i in idents if len(i) > 4}
    notes = []
    for page_id, page in zip(PAGE_IDS, PAGES, strict=True):
        assert page.name == PAGE_FILES[page_id]
        calls.clear()
        at = AppTest.from_file(str(page), default_timeout=300)
        at.session_state["wb_path"] = str(_PATH)
        at.session_state["overrides_path"] = str(real["ov"])
        at.session_state["as_on"] = "sheet"
        at.run()
        assert not at.exception, page.name
        before = set(EXPORT_DIR.glob("*"))
        got = {c["label"]: c["data"]() for c in calls if callable(c["data"])}
        new = sorted(set(EXPORT_DIR.glob("*")) - before)
        WRITTEN.extend(new)
        assert set(got) == {"Export Excel", "Export PDF"} and len(new) == 2, page.name
        wb, warns = load_workbook_quiet(got["Export Excel"])
        reader = pdf_reader(got["Export PDF"])
        text = "\n".join(pdf_pages(got["Export PDF"]))
        assert warns == [] and not found(xlsx_strings(got["Export Excel"]), idents)
        assert not found(xlsx_text(got["Export Excel"]), longer) and not found(text, idents)
        images = sum(len(p.images) for p in reader.pages)
        notes.append(f"{page_id}: {len(wb.sheetnames)} sheets, {len(reader.pages)} PDF pages, "
                     f"{images} chart images")  # fmt: skip
    print("\n10: " + "\n    ".join(notes))


def test_10b_overview_with_three_filters(real, monkeypatch) -> None:
    """Plan Direct + Status ACTIVE + Profit Gain on the Overview page: both buttons export the
    filtered funds, with the page's totals and the filter in words."""
    from streamlit.testing.v1 import AppTest

    import app.components.exports as X
    from app.components import data as D
    from app.components.filters import DEFAULTS

    b = real["bundle"]
    fv = D.filtered(b.view, FilterSpec(plan="Direct", status="ACTIVE", profit="gain"))
    t = D.totals(fv, b)
    calls: list[dict] = []
    real_btn = st.download_button
    monkeypatch.setattr(st, "download_button",
                        lambda label, data, *a, **k: (calls.append({"label": label, "data": data,
                                                                    "name": k.get("file_name")}),
                                                      real_btn(label, data, *a, **k))[1])  # fmt: skip
    monkeypatch.setattr(X, "EXPORT_CFG", real["cfg"])
    at = AppTest.from_file(str(APP / "pages" / PAGE_FILES["overview"]), default_timeout=300)
    at.session_state["wb_path"] = str(_PATH)
    at.session_state["overrides_path"] = str(real["ov"])
    at.session_state["as_on"] = "sheet"
    at.session_state["filters"] = {**DEFAULTS, "plan": "Direct", "status": "ACTIVE",
                                   "profit": "Gain"}  # fmt: skip
    at.run()
    assert not at.exception
    caption = next(c.value for c in at.caption if str(c.value).startswith("Filtered:"))
    n = int(re.match(r"Filtered: (\d+) of", caption).group(1))
    assert n == len(fv) > 0
    before = set(EXPORT_DIR.glob("*"))
    got = {c["label"]: (c["name"], c["data"]()) for c in calls if callable(c["data"])}
    new = sorted(set(EXPORT_DIR.glob("*")) - before)
    WRITTEN.extend(new)
    assert set(got) == {"Export Excel", "Export PDF"} and len(new) == 2
    assert all("plan-direct-status-active-profit-gain" in name for name, _ in got.values())
    assert all("plan-direct-status-active-profit-gain" in p.name for p in new)
    wb, warns = load_workbook_quiet(got["Export Excel"][1])
    assert warns == []
    readme = {wb["README"].cell(row=r, column=1).value: wb["README"].cell(row=r, column=2).value
              for r in range(1, wb["README"].max_row + 1)}  # fmt: skip
    words = "Plan: Direct; Status: ACTIVE; Profit: gain"
    assert str(readme["Filter"]).startswith(words)
    assert f"{n} of {len(b.view)} funds" in str(readme["Filter"])
    funds = wb["Funds"]
    rows = sum(1 for r in range(2, funds.max_row + 1)
               if funds.cell(row=r, column=1).value not in (None, "Total"))  # fmt: skip
    kpi = _summary(wb)
    assert rows == n
    assert abs(kpi["Current value"] - t["value"]) <= 1 and abs(kpi["Invested"] - t["invested"]) <= 1
    assert abs(_column_sum(funds, "Value") - t["value"]) <= 1
    assert abs(_column_sum(funds, "Invested") - t["invested"]) <= 1
    page1 = re.sub(r"\s+", " ", pdf_pages(got["Export PDF"][1])[0])
    assert words in page1 and fmt_inr(t["value"], 0) in page1
    print(f"\n10b: Overview, Plan Direct + ACTIVE + Gain: page {n} funds, Excel {rows} rows, "
          f"totals equal the page; PDF page 1 has the filter and the value")  # fmt: skip


# ----------------------------------------------------------------------------- check 7
def _git(*args: str) -> str:
    return subprocess.run(["git", "-C", str(PROJECT_ROOT), *args], capture_output=True,
                          text=True, check=False).stdout  # fmt: skip


def test_11_files_stay_in_the_exports_folder_and_untracked(real) -> None:
    assert WRITTEN
    assert all(EXPORT_DIR in p.resolve().parents for p in WRITTEN)
    tracked = set(_git("ls-files").splitlines())
    inside = [p for p in WRITTEN if PROJECT_ROOT.resolve() in p.resolve().parents]
    for p in inside:
        rel = p.resolve().relative_to(PROJECT_ROOT.resolve()).as_posix()
        assert rel not in tracked
        assert _git("check-ignore", rel).strip() == rel  # git-ignored
    porcelain = _git("status", "--porcelain", "--untracked-files=all")
    assert not re.search(r"\.(xlsx|pdf|png)$|data/exports", porcelain, re.MULTILINE)
    probe = "data/exports/probe.xlsx"
    assert _git("check-ignore", probe).strip() == probe
    where = "inside the repo (git-ignored)" if inside else "outside the repo"
    print(f"\n7: {len(WRITTEN)} files, all under the exports folder, {where}; none tracked")
