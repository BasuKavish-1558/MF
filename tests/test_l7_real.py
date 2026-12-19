"""Opt-in L7 acceptance on the user's REAL workbook (AppTest, offline, AI off).

Skipped unless ``MF_REAL_WORKBOOK`` points to a workbook outside the repo and the NAV cache
holds history. Pages run in ``AppTest`` with a temporary L2 overrides file and the default
cache db. Reference figures come straight from the lower layers' facades (L1-L5). Nothing from
the workbook is printed: identifier columns are read into memory only to prove they never
reach the screen.
"""

from __future__ import annotations

import os
import re
import time
from pathlib import Path
from typing import Any

import openpyxl
import pandas as pd
import plotly.io as pio
import pytest

from ai.provider import KEY_ENV
from analytics.run import analyze
from app.components.fmt import inr, pct
from core.model import build_portfolio
from core.utils import PROJECT_ROOT
from ingest.pipeline import ingest
from quality.run import validate
from refdata import http
from refdata.db import connect
from refdata.matcher import match_all
from refdata.queries import queries_from_frames
from tests.l7_helpers import APP, PAGES, rendered_text

_ENV = os.environ.get("MF_REAL_WORKBOOK", "")
_PATH = Path(_ENV).resolve() if _ENV else None
_OUTSIDE = _PATH is not None and PROJECT_ROOT.resolve() not in _PATH.parents
CREDENTIAL_HEADER = re.compile(r"url|user\s*id|login|password|pin|otp", re.IGNORECASE)
IDENT_HEADER = re.compile(r"^(folio|urn|mf code)", re.IGNORECASE)

pytestmark = pytest.mark.skipif(
    not (_PATH and _PATH.is_file() and _OUTSIDE),
    reason="set MF_REAL_WORKBOOK to a workbook outside the repo to run",
)


@pytest.fixture(scope="module")
def ref(tmp_path_factory: pytest.TempPathFactory) -> Any:
    """L1-L5 reference figures (sheet as-on, offline) and the temporary overrides file."""
    http.set_offline(True)
    ov = tmp_path_factory.mktemp("ov7") / "ov.json"
    conn = connect()
    try:
        if conn.execute("SELECT COUNT(*) FROM nav_history").fetchone()[0] == 0:
            pytest.skip("NAV cache is empty; run L3 online first")
        ing = ingest(_PATH)
        val = validate(ing, ov)
        matches = match_all(queries_from_frames(val.clean_transactions, val.funds_meta,
                                                val.links), conn)  # fmt: skip
        model = build_portfolio(val, matches, db=conn, as_on="sheet", offline=True)
        res = analyze(model, db=conn, offline=True)
    finally:
        conn.close()
    return {"ing": ing, "val": val, "model": model, "res": res, "ov": ov}


def _at(ref, page: Path, **state: Any):
    from streamlit.testing.v1 import AppTest

    at = AppTest.from_file(str(page), default_timeout=300)
    at.session_state["wb_path"] = str(_PATH)
    at.session_state["overrides_path"] = str(ref["ov"])
    at.session_state["as_on"] = "sheet"
    for k, v in state.items():
        at.session_state[k] = v
    return at


def _page(name: str) -> Path:
    return next(p for p in PAGES if p.name == name)


def _ok(at) -> None:
    assert [str(e.value) for e in at.exception] == []


def _metrics(at) -> dict[str, str]:
    return {m.label: m.value for m in at.metric}


def _money(text: str) -> float:
    return float(text.replace("₹", "").replace(",", ""))


def _arr(v):
    import base64

    import numpy as np

    if isinstance(v, dict) and "bdata" in v:
        return np.frombuffer(base64.b64decode(v["bdata"]), dtype=v["dtype"]).tolist()
    return list(v) if v is not None else []


def test_12_first_load_and_warm_filter_change_are_fast(ref) -> None:
    from app.components import loader

    loader._bundle.clear()
    loader._ingested.clear()
    at = _at(ref, _page("1_Overview.py"))
    t0 = time.perf_counter()
    at.run()
    first = time.perf_counter() - t0
    _ok(at)
    t0 = time.perf_counter()
    at.radio(key="_f_profit").set_value("Loss").run()
    warm = time.perf_counter() - t0
    _ok(at)
    print(f"\nfirst load {first:.1f}s, filter change {warm:.2f}s")
    assert first < 15 and warm < 2


def test_01_home_kpis(ref) -> None:
    at = _at(ref, APP / "Home.py")
    at.run()
    _ok(at)
    m = _metrics(at)
    assert m["Holdings read"] == "55" == str(ref["ing"].report["holdings"])
    assert m["Issues"] == str(ref["val"].counts["total"])
    n = ref["ing"].report["dropped_credential_columns"]
    assert any(str(i.value) == f"Login columns were detected and dropped on read: {n} columns."
               for i in at.info)  # fmt: skip


def test_02_overview_totals_match_l5(ref) -> None:
    at = _at(ref, _page("1_Overview.py"))
    at.run()
    _ok(at)
    m = _metrics(at)
    p = ref["res"].portfolio
    assert abs(_money(m["Current value"]) - p["current_value"]) <= 1.0
    assert m["XIRR"] == pct(p["xirr"])
    print(f"\nOverview value {m['Current value']} XIRR {m['XIRR']}")


def test_03_explorer_rows_and_bubbles(ref) -> None:
    at = _at(ref, _page("2_Fund_Explorer.py"))
    at.run()
    _ok(at)
    table = at.dataframe[0].value
    assert len(table) == 55
    assert (table["Status"] == "ACTIVE").sum() == 54 and (table["Status"] == "EXITED").sum() == 1
    fm = ref["res"].fund_metrics
    valued = fm[(pd.to_numeric(fm["current_value"]) > 0) & fm["xirr"].notna()
                & fm["volatility"].notna()]  # fmt: skip
    fig = pio.from_json(at.get("plotly_chart")[0].proto.spec)
    assert sum(len(_arr(t.x)) for t in fig.data) == len(valued)


def test_04_dsp_healthcare_detail(ref) -> None:
    model = ref["model"]
    key = next(k for k, n in zip(model.holdings["fund_key"], model.holdings["name"], strict=True)
               if "dsp healthcare" in str(n).lower())  # fmt: skip
    at = _at(ref, _page("3_Fund_Detail.py"), selected_fund=key)
    at.run()
    _ok(at)
    ledger, lots = at.dataframe[0].value, at.dataframe[1].value
    assert len(lots) == 2
    red = ledger[(ledger["Date"] == "20-Jun-2024") & (ledger["Type"] == "REDEEM")]
    assert len(red) == 1
    folio = "".join(c for c in str(model.holdings.set_index("fund_key").at[key, "folio"])
                    if c.isdigit())  # fmt: skip
    text = "\n".join(rendered_text(at)).replace(f"••••{folio[-4:]}", "")
    assert folio not in text


def test_05_allocation_sums(ref) -> None:
    value = ref["res"].portfolio["current_value"]
    for by in ("asset_class", "sebi_category", "user_category", "amc", "plan", "account",
               "mode", "fund"):  # fmt: skip
        at = _at(ref, _page("4_Allocation.py"), alloc_by=by)
        at.run()
        _ok(at)
        w = [float(x.rstrip("%")) for x in at.dataframe[0].value["Weight"] if x != "—"]
        assert sum(w) == pytest.approx(100.0, abs=0.01 * max(1, len(w))), by
    figs = [pio.from_json(c.proto.spec) for c in at.get("plotly_chart")]
    tm = next(f for f in figs if f.data[0].type == "treemap").data[0]
    roots = [v for v, p in zip(_arr(tm.values), _arr(tm.parents), strict=True) if p == ""]
    assert sum(roots) == pytest.approx(value, abs=1.0)


def test_06_benchmark_crosstab(ref) -> None:
    at = _at(ref, _page("5_Benchmark_and_Costs.py"))
    at.run()
    _ok(at)
    ct = at.dataframe[-1].value.set_index("Account")
    l5 = ref["res"].cost_summary["agent_vs_plan"]
    assert ct.to_dict() == {c: {i: int(v) for i, v in l5[c].items()} for c in l5.columns}


def test_07_tax_tab_and_banner(ref) -> None:
    at = _at(ref, _page("6_Tax_and_Exit_Load.py"))
    at.run()
    _ok(at)
    banner = f"Estimates under config/tax_rules.yaml {ref['res'].rules_version}. Not tax advice."
    assert any(w.value == banner for w in at.warning)
    assert "FY 2024-25" in [t.label for t in at.tabs]
    titles = [pio.from_json(c.proto.spec).layout.title.text for c in at.get("plotly_chart")]
    assert "Realised gains in FY 2024-25, by fund" in titles


def test_08_projection(ref) -> None:
    at = _at(ref, _page("7_Projections.py"))
    at.run()
    _ok(at)
    assert _metrics(at)["Future value of the SIP"] == inr(2323390.76) == "₹23,23,391"


def test_09_sip_duplicate_marker(ref) -> None:
    at = _at(ref, _page("8_SIP_Calendar.py"))
    at.run()
    _ok(at)
    heat = pio.from_json(at.get("plotly_chart")[0].proto.spec)
    dup = next(t for t in heat.data if t.name == "Duplicate")
    pts = [(str(c[0]), str(c[1])) for c in dup.customdata]
    assert any("axis india manufacturing" in n.lower() and d == "05-Mar-2025" for n, d in pts)


def test_10_ai_insights_off(ref, monkeypatch, tmp_path) -> None:
    import ai.provider as prov

    monkeypatch.delenv(KEY_ENV, raising=False)
    monkeypatch.setattr(prov, "PROJECT_ROOT", tmp_path)
    at = _at(ref, _page("9_AI_Insights.py"))
    at.run()
    _ok(at)
    assert any(str(i.value) == f"AI off: add {KEY_ENV} to enable" for i in at.info)
    cap = next(c.value for c in at.caption if "groups over" in c.value)
    n = int(re.search(r"groups over (\d+) funds", cap).group(1))
    assert n >= 40
    at.text_input(key="ai_question").set_value("which funds are losing money?")
    at.button(key="ai_ask").click().run()
    assert any("Source: disabled" in c.value for c in at.caption)
    print(f"\nclusters: {cap}")


def _workbook_identifiers() -> set[str]:
    out: set[str] = set()
    wb = openpyxl.load_workbook(_PATH, read_only=True, data_only=True)
    try:
        for ws in wb.worksheets:
            rows = list(ws.iter_rows(values_only=True))
            for h in range(min(3, len(rows))):
                for c, head in enumerate(rows[h]):
                    if not isinstance(head, str):
                        continue
                    cred = bool(CREDENTIAL_HEADER.search(head))
                    if not (IDENT_HEADER.search(head.strip()) or cred):
                        continue
                    for row in rows[h + 1 :]:
                        v = row[c] if c < len(row) else None
                        if v is None:
                            continue
                        s = str(int(v)) if isinstance(v, float) and v.is_integer() else str(v)
                        # In a folio / URN / MF Code column a value with no digit is a label
                        # row ("Total", "XIRR"), not an id; credential values always count.
                        if len(s.strip()) >= 4 and (cred or any(ch.isdigit() for ch in s)):
                            out.add(s.strip())
    finally:
        wb.close()
    return out


def test_11_privacy_on_every_page(ref) -> None:
    idents = _workbook_identifiers()
    assert idents
    found = 0
    for page in PAGES:
        at = _at(ref, page)
        at.run()
        _ok(at)
        if page.name == "9_AI_Insights.py":
            at.text_input(key="ai_question").set_value("top 5 by XIRR")
            at.button(key="ai_ask").click().run()
            at.button(key="ai_summary").click().run()
            at.button(key="ai_preview").click().run()
        text = re.sub(r"••••\d{0,4}", "••••", "\n".join(rendered_text(at)))
        found += sum(1 for i in idents
                     if re.search(r"(?<![\w.])" + re.escape(i) + r"(?![\w]|\.\d)", text))  # fmt: skip
    print(f"\nidentifiers scanned={len(idents)} found on screen={found}")
    assert found == 0
