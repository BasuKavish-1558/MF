"""L8 wiring in AppTest: one Excel and one PDF download button per page, built only when
pressed, written under the exports folder (a temporary one here) and downloaded as the same
bytes; the page's selection reaches the file; Recent exports lists files and deletes none."""

from __future__ import annotations

import io
import logging
import os
import re
import threading
import time
import zipfile
from datetime import datetime, timedelta

import pytest
import streamlit as st

import app.components.exports as X
from app.components import data as D
from app.components.filters import DEFAULTS
from tests.l7_helpers import APP, app_test, no_exceptions
from tests.l8_helpers import (
    NO_CHARTS,
    PAGE_FILES,
    PAGE_IDS,
    files_in,
    identifiers,
    load_workbook_quiet,
    pdf_pages,
)


@pytest.fixture
def exports_dir(tmp_path, monkeypatch):
    d = tmp_path / "exports"
    monkeypatch.setattr(X, "EXPORT_CFG", {"dir": str(d), **NO_CHARTS})
    return d


@pytest.fixture
def captured(monkeypatch):
    """Every ``st.download_button`` call of the run: label, data (the callable), kwargs."""
    calls: list[dict] = []
    real = st.download_button

    def spy(label, data, *args, **kwargs):
        calls.append({"label": label, "data": data, **kwargs})
        return real(label, data, *args, **kwargs)

    monkeypatch.setattr(st, "download_button", spy)
    return calls


def _page(page_id: str):
    name = PAGE_FILES[page_id]
    return APP / name if name == "Home.py" else APP / "pages" / name


def _last(calls: list[dict]) -> dict[str, dict]:
    """The Excel and PDF calls of the latest run."""
    out: dict[str, dict] = {}
    for c in reversed(calls):
        kind = "xlsx" if c["label"] == "Export Excel" else "pdf"
        out.setdefault(kind, c)
        if len(out) == 2:
            break
    return out


def _readme(data: bytes) -> dict:
    wb, warns = load_workbook_quiet(data)
    assert warns == []
    ws = wb["README"]
    pairs = [(ws.cell(row=r, column=1).value, ws.cell(row=r, column=2).value)
             for r in range(1, ws.max_row + 1)]  # fmt: skip
    return {"title": ws["A1"].value, "rows": dict(pairs),
            "notes": [v for k, v in pairs if k == "Note"], "wb": wb}  # fmt: skip


# ----------------------------------------------------------------------------- every page
@pytest.mark.parametrize("page_id", PAGE_IDS)
def test_one_excel_and_one_pdf_button_per_page(l7_env, exports_dir, captured, page_id) -> None:
    at = app_test(_page(page_id), l7_env)
    at.run()
    assert no_exceptions(at) == []
    buttons = list(at.get("download_button"))
    assert sorted(b.proto.label for b in buttons) == ["Export Excel", "Export PDF"]
    assert all(not b.proto.disabled for b in buttons)
    assert any(h.value == "Export" for h in at.subheader)
    assert not exports_dir.exists() or files_in(exports_dir) == []  # rendering builds nothing
    calls = _last(captured)
    assert set(calls) == {"xlsx", "pdf"} and all(callable(c["data"]) for c in calls.values())
    assert calls["xlsx"]["mime"] == X.XLSX_MIME and calls["pdf"]["mime"] == X.PDF_MIME
    assert calls["xlsx"]["on_click"] == "ignore" and calls["xlsx"]["key"] == "export_xlsx"
    for kind, c in calls.items():
        name = c["file_name"]
        assert re.match(rf"^\d{{8}}_{page_id}_[a-z0-9-]+\.{kind}$", name) and len(name) <= 80
    data_x = calls["xlsx"]["data"]()
    data_p = calls["pdf"]["data"]()
    written = files_in(exports_dir)
    assert len(written) == 2
    by_ext = {p.suffix: p for p in written}
    assert by_ext[".xlsx"].read_bytes() == data_x and by_ext[".pdf"].read_bytes() == data_p
    for p in written:
        assert re.match(rf"^\d{{8}}-\d{{6}}_{page_id}_[a-z0-9-]+\.(xlsx|pdf)$", p.name), p.name
    assert zipfile.ZipFile(io.BytesIO(data_x)).testzip() is None
    assert data_p[:5] == b"%PDF-" and pdf_pages(data_p)
    at.run()  # a rerun builds nothing new
    assert len(files_in(exports_dir)) == 2


def test_pressing_twice_never_overwrites(l7_env, exports_dir, captured) -> None:
    at = app_test(_page("overview"), l7_env)
    at.run()
    run = _last(captured)["xlsx"]["data"]
    a, b = run(), run()
    names = sorted(p.name for p in files_in(exports_dir))
    assert len(names) == 2 and a[:2] == b[:2] == b"PK"
    assert any(n.endswith("_2.xlsx") for n in names) or names[0] != names[1]


def test_callable_runs_off_the_script_thread(l7_env, exports_dir, captured) -> None:
    at = app_test(_page("sip_calendar"), l7_env)
    at.run()
    run = _last(captured)["pdf"]["data"]
    box: dict = {}
    t = threading.Thread(target=lambda: box.setdefault("data", run()))
    t.start()
    t.join(120)
    assert box["data"][:5] == b"%PDF-"


# ----------------------------------------------------------------------------- selections
def test_fund_detail_exports_the_selected_fund(l7_env, l7_bundle, exports_dir, captured) -> None:
    keys = sorted(l7_bundle.view["fund_key"], key=lambda k: l7_bundle.names[k])
    target = keys[2]
    at = app_test(_page("fund_detail"), l7_env, selected_fund=target)
    at.run()
    assert at.selectbox(key="detail_pick").value == target
    calls = _last(captured)
    name = l7_bundle.names[target]
    info = _readme(calls["xlsx"]["data"]())
    assert info["title"] == f"Fund Detail: {name}"
    ledger = info["wb"]["Ledger"]
    assert ledger.max_row - 1 - (1 if ledger.cell(row=ledger.max_row, column=1).value == "Total"
                                 else 0) == len(D.fund_ledger(l7_bundle, target))  # fmt: skip
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:40].rstrip("-")
    assert slug in calls["pdf"]["file_name"]
    text = " ".join(pdf_pages(calls["pdf"]["data"]()))
    others = [l7_bundle.names[k] for k in keys if k != target]
    assert name in text and not [o for o in others if o in text]


def test_ai_insights_qa_only_when_ticked(l7_env, exports_dir, captured) -> None:
    at = app_test(_page("ai_insights"), l7_env)
    at.run()
    at.text_input(key="ai_question").set_value("which funds are losing money?")
    at.button(key="ai_ask").click().run()
    assert len(at.session_state["ai_qa_log"]) == 1
    off = _readme(_last(captured)["xlsx"]["data"]())
    assert "Q&A" not in off["wb"].sheetnames
    assert any("AI answers are not included" in str(v) for v in off["notes"])
    at.checkbox(key="export_include_ai").check().run()
    on = _readme(_last(captured)["xlsx"]["data"]())
    qa = on["wb"]["Q&A"]
    assert qa["A2"].value == "which funds are losing money?" and qa["B2"].value


def test_tax_exports_the_chosen_year(l7_env, l7_bundle, exports_dir, captured) -> None:
    years = D.tax_years(l7_bundle)
    assert len(years) >= 2
    at = app_test(_page("tax"), l7_env)
    at.run()
    at.selectbox(key="export_fy").set_value(years[1]).run()
    calls = _last(captured)
    info = _readme(calls["xlsx"]["data"]())
    assert info["title"] == f"Tax & Exit Load: FY {years[1]}"
    assert f"fy-{years[1]}" in calls["xlsx"]["file_name"]
    assert info["rows"]["Tax rules"] == f"config/tax_rules.yaml {l7_bundle.res.rules_version}"


def test_allocation_exports_the_group_by(l7_env, exports_dir, captured) -> None:
    at = app_test(_page("allocation"), l7_env)
    at.run()
    at.selectbox(key="alloc_by").set_value("amc").run()
    info = _readme(_last(captured)["xlsx"]["data"]())
    assert info["title"] == "Allocation by amc" and "Split by amc" in info["wb"].sheetnames


def test_projection_inputs_reach_the_file(l7_env, exports_dir, captured) -> None:
    at = app_test(_page("projections"), l7_env)
    at.run()
    at.number_input(key="pj_sip").set_value(25000.0).run()
    info = _readme(_last(captured)["xlsx"]["data"]())
    inputs = info["wb"]["Inputs"]
    assert inputs["A2"].value == "Monthly SIP" and inputs["B2"].value == "₹25,000"


def test_overview_with_three_filters(l7_env, l7_bundle, exports_dir, captured) -> None:
    filters = {**DEFAULTS, "status": "ACTIVE", "plan": "Direct", "profit": "Gain"}
    at = app_test(_page("overview"), l7_env, filters=filters)
    at.run()
    caption = next(c.value for c in at.caption if c.value.startswith("Filtered:"))
    n = int(re.match(r"Filtered: (\d+) of", caption).group(1))
    calls = _last(captured)
    assert "plan-direct-status-active-profit-gain" in calls["xlsx"]["file_name"]
    info = _readme(calls["xlsx"]["data"]())
    assert info["rows"]["Filter"].startswith("Plan: Direct; Status: ACTIVE; Profit: gain")
    assert f"{n} of {len(l7_bundle.view)} funds" in info["rows"]["Filter"]
    funds = info["wb"]["Funds"]
    assert funds.cell(row=n + 2, column=1).value == "Total"


# ----------------------------------------------------------------------------- the rest
def test_recent_exports_lists_the_newest_ten_and_deletes_none(l7_env, exports_dir) -> None:
    exports_dir.mkdir(parents=True)
    now = time.time()
    for i in range(12):
        p = exports_dir / f"20260101-0000{i:02d}_overview_all-funds.xlsx"
        p.write_bytes(b"x" * 2048)
        os.utime(p, (now - 100 + i, now - 100 + i))
    at = app_test(_page("overview"), l7_env)
    at.run()
    exp = next(e for e in at.expander if e.label == "Recent exports")
    df = exp.dataframe[0].value
    assert list(df.columns) == ["File", "Size", "Saved"] and len(df) == 10
    assert df["File"].iloc[0].startswith("20260101-000011") and df["Size"].iloc[0] == "2 KB"
    assert any("12 export file(s)" in c.value for c in exp.caption)
    assert len(files_in(exports_dir)) == 12


def test_failure_is_reported_without_values(l7_env, exports_dir, captured, monkeypatch,
                                            caplog) -> None:  # fmt: skip
    at = app_test(_page("overview"), l7_env)
    at.run()
    run = _last(captured)["xlsx"]["data"]

    def boom(*a, **k):
        raise ValueError("FAKE-OTP-4321 in a cell")

    monkeypatch.setattr(X, "build_view", boom)
    with caplog.at_level(logging.DEBUG), pytest.raises(RuntimeError) as err:
        run()
    assert str(err.value) == "Export failed (ValueError)."
    assert err.value.__cause__ is None and err.value.__suppress_context__
    assert "FAKE-OTP-4321" not in caplog.text and "ValueError" in caplog.text
    assert not exports_dir.exists() or files_in(exports_dir) == []


# A name starts with the clock: YYYYMMDD (download) or YYYYMMDD-HHMMSS (file on disk).
_CLOCK = re.compile(r"^(\d{8})(?:-(\d{6}))?_")


def _after_clock(name: str, start: datetime, end: datetime) -> str:
    """The name after its clock prefix, lower-cased. The prefix must be exactly the time of the
    export (between ``start`` and ``end``), so no data can hide in it; its digits may still
    spell a 4-digit folio by chance (11:50:03 -> 115003), which is not a leak."""
    m = _CLOCK.match(name)
    assert m, name
    if m.group(2):
        stamp = datetime.strptime(f"{m.group(1)}{m.group(2)}", "%Y%m%d%H%M%S")
        assert start - timedelta(seconds=1) <= stamp <= end, name
    else:
        assert start.date() <= datetime.strptime(m.group(1), "%Y%m%d").date() <= end.date()
    return name[m.end() :].lower()


def test_download_names_hold_no_identifier(l7_env, l7_bundle, exports_dir, captured) -> None:
    idents = identifiers(l7_env, l7_bundle)
    key = max(idents, key=len)
    start = datetime.now()
    at = app_test(_page("overview"), l7_env, filters={**DEFAULTS, "text": key})
    at.run()
    calls = _last(captured).values()
    for c in calls:
        c["data"]()
    end = datetime.now()
    for c in calls:
        assert not [i for i in idents if i.lower() in _after_clock(c["file_name"], start, end)]
    files = files_in(exports_dir)
    assert len(files) == 2
    for p in files:
        assert not [i for i in idents if i.lower() in _after_clock(p.name, start, end)]


def test_a_clock_that_spells_a_folio_is_not_a_leak(l7_env, l7_bundle, tmp_path) -> None:
    """Regression (full-suite run at 11:50:03): the stamp 115003 holds the fixture folio 5003.
    The check reads the name after the clock; the filter's folio there stays masked."""
    from analytics.allocation import FilterSpec
    from export.common import export_path
    from tests.l8_helpers import build

    idents = identifiers(l7_env, l7_bundle)
    assert "5003" in idents
    at = datetime(2026, 12, 16, 11, 50, 3)
    view = build(l7_bundle, "overview", FilterSpec(text="5003"), now=at)
    p = export_path(view, "xlsx", {"dir": str(tmp_path / "exports")})
    assert p.name.startswith("20261216-115003_overview_") and "5003" in p.name[:15]
    rest = _after_clock(p.name, at, at)
    assert rest.startswith("overview_name-contains-")
    assert not [i for i in idents if i.lower() in rest]


def test_log_answer_keeps_the_last_ten(monkeypatch) -> None:
    state: dict = {}
    monkeypatch.setattr(X.st, "session_state", state)

    class Ans:
        def __init__(self, i):
            self.text, self.source, self.verified = f"answer {i}", "disabled", True

    for i in range(13):
        X.log_answer(f" question {i} ", Ans(i))
    log = state["ai_qa_log"]
    assert (
        len(log) == 10 and log[0]["question"] == "question 3" and log[-1]["answer"] == "answer 12"
    )
    assert set(log[0]) == {"question", "answer", "source", "verified"}


def test_unknown_page_and_kind_are_refused(l7_bundle) -> None:
    with pytest.raises(ValueError):
        X.export_section(l7_bundle, "settings")
    with pytest.raises(ValueError):
        X.make_export(l7_bundle, "overview", None, {}, "docx")
