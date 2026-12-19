"""L7 pages in AppTest: every page renders on the fixture; a no-match filter shows "No data"."""

from __future__ import annotations

import random

import pytest

from app.components.charts import NO_DATA
from app.components.filters import DEFAULTS
from tests.l7_helpers import APP, PAGES, app_test, no_exceptions, rendered_text

FILTERED_PAGES = [p for p in PAGES if p.parent.name == "pages"]


EXPECTED = ["Home.py", "1_Overview.py", "2_Fund_Explorer.py", "3_Fund_Detail.py",
            "4_Allocation.py", "5_Benchmark_and_Costs.py", "6_Tax_and_Exit_Load.py",
            "7_Projections.py", "8_SIP_Calendar.py", "9_AI_Insights.py"]  # fmt: skip


def test_pages_are_the_specified_ones() -> None:
    names = [p.name for p in PAGES]
    assert names == EXPECTED, names


@pytest.mark.parametrize("page", PAGES, ids=lambda p: p.stem)
def test_page_renders_on_the_fixture(l7_env, page) -> None:
    at = app_test(page, l7_env)
    at.run()
    assert no_exceptions(at) == []
    assert not [e for e in at.error if "Analysis failed" in str(e.value)]
    assert at.title and len(rendered_text(at)) > 5


@pytest.mark.parametrize("page", FILTERED_PAGES, ids=lambda p: p.stem)
def test_page_with_a_filter_that_matches_nothing_says_no_data(l7_env, page) -> None:
    at = app_test(page, l7_env, filters={**DEFAULTS, "text": "no fund is called this"})
    at.run()
    assert no_exceptions(at) == []
    assert any(c.value.startswith("Filtered: 0 of") for c in at.caption)
    assert any(NO_DATA in str(i.value) for i in at.info)


def test_page_without_a_workbook_points_to_home() -> None:
    from streamlit.testing.v1 import AppTest

    at = AppTest.from_file(str(APP / "pages" / "1_Overview.py"), default_timeout=60)
    at.run()
    assert not at.exception
    assert any("Open a workbook on the Home page first." in str(i.value) for i in at.info)
    home = AppTest.from_file(str(APP / "Home.py"), default_timeout=60)
    home.run()
    assert not home.exception and any("No workbook open yet" in str(i.value) for i in home.info)


def _random_filters(rng: random.Random, view) -> dict:
    def pick(col):
        vals = sorted({str(v) for v in view[col].dropna() if str(v).strip()})
        return rng.choice(["All", *vals])

    amcs = sorted({str(v) for v in view["amc"].dropna()})
    return {**DEFAULTS, "amc": rng.sample(amcs, rng.randint(0, min(3, len(amcs)))),
            "user_category": pick("user_category"), "sebi_category": pick("sebi_category"),
            "plan": pick("plan"), "account": pick("account"), "mode": pick("mode"),
            "status": pick("status"), "profit": rng.choice(["All", "Gain", "Loss"]),
            "text": rng.choice(["", "", "fund", "alpha", "zz"])}  # fmt: skip


def test_fifty_random_filter_combinations_render_every_page(l7_env, l7_bundle) -> None:
    """Property: 50 random filter combinations; each page renders without an exception."""
    rng = random.Random(20261215)
    combos = [_random_filters(rng, l7_bundle.view) for _ in range(50)]
    failures = []
    for i, combo in enumerate(combos):
        page = FILTERED_PAGES[i % len(FILTERED_PAGES)]
        at = app_test(page, l7_env, filters=combo)
        at.run()
        if no_exceptions(at):
            failures.append((page.stem, combo, no_exceptions(at)[:1]))
    assert failures == []


# ------------------------------------------------------------------ stage B page checks
def _arr(v):
    """A plotly array, decoding the binary ``{dtype, bdata}`` form of plotly >= 6."""
    import base64

    import numpy as np

    if isinstance(v, dict) and "bdata" in v:
        return np.frombuffer(base64.b64decode(v["bdata"]), dtype=v["dtype"]).tolist()
    return list(v) if v is not None else []


def _fig(el):
    import plotly.io as pio

    return pio.from_json(el.proto.spec)


def _page(name: str):
    return next(p for p in PAGES if p.name == name)


def test_explorer_rows_bubbles_and_selection(l7_env, l7_bundle) -> None:
    import pandas as pd

    at = app_test(_page("2_Fund_Explorer.py"), l7_env)
    at.run()
    assert no_exceptions(at) == []
    table = at.dataframe[0].value
    assert len(table) == len(l7_bundle.view)
    assert "fund_key" not in table.columns and "folio" not in [c.lower() for c in table.columns]
    assert all(len(x) > 0 and not isinstance(x, str) for x in table["NAV, last year"])
    spec = _fig(at.get("plotly_chart")[0])
    v = l7_bundle.view
    valued = v[
        (pd.to_numeric(v["current_value"]) > 0) & v["xirr"].notna() & v["volatility"].notna()
    ]
    assert sum(len(_arr(t.x)) for t in spec.data) == len(valued)
    target = sorted(l7_bundle.names)[3]
    at.selectbox(key="explorer_pick").set_value(target).run()
    assert at.session_state["selected_fund"] == target
    detail = app_test(_page("3_Fund_Detail.py"), l7_env, selected_fund=target)
    detail.run()
    assert detail.selectbox(key="detail_pick").value == target
    assert detail.subheader[0].value == l7_bundle.names[target]


def test_explorer_row_click_selects_the_fund(l7_env, l7_bundle) -> None:
    at = app_test(_page("2_Fund_Explorer.py"), l7_env, explorer_sort="Fund name")
    at.run()
    order = sorted(l7_bundle.names, key=lambda k: l7_bundle.names[k])
    at.session_state["explorer_table"] = {"selection": {"rows": [2], "columns": []}}
    at.run()
    # L9: this used to skip on any page exception, which could hide a failure; selection is
    # settable in AppTest on the pinned Streamlit, so an exception now fails the test.
    assert no_exceptions(at) == []
    assert at.session_state["selected_fund"] == order[2]


def test_fund_detail_masks_the_folio_and_shows_ledger_and_lots(
    l7_env, l7_bundle, l6_fixture
) -> None:
    b = l7_bundle
    key = next(
        k for k in b.view["fund_key"] if len(b.model.lots_df[b.model.lots_df["fund_key"] == k]) > 1
    )
    at = app_test(_page("3_Fund_Detail.py"), l7_env, selected_fund=key)
    at.run()
    assert no_exceptions(at) == []
    folio = "".join(ch for ch in str(b.view.set_index("fund_key").at[key, "folio"]) if ch.isdigit())
    text = " ".join(rendered_text(at))
    assert f"••••{folio[-4:]}" in text and folio not in text.replace(f"••••{folio[-4:]}", "")
    ledger, lots = at.dataframe[0].value, at.dataframe[1].value
    assert list(ledger.columns) == [
        "Date",
        "Type",
        "Amount",
        "NAV",
        "Units",
        "Units after",
        "Average cost NAV",
        "Value at today's NAV",
    ]
    n_txn = int(
        (
            (b.model.transactions["fund_key"] == key)
            & (b.model.transactions["type"] != "VALUATION")
        ).sum()
    )
    assert len(ledger) == n_txn
    assert len(lots) == int((b.model.lots_df["fund_key"] == key).sum())
    units = float(b.view.set_index("fund_key").at[key, "units_held"])
    assert float(str(ledger["Units after"].iloc[-1]).replace(",", "")) == pytest.approx(
        units, abs=0.002
    )
    labels = [m.label for m in at.metric]
    for want in (
        "XIRR",
        "CAGR (single purchase)",
        "Absolute return",
        "Holding period",
        "Volatility",
        "Max drawdown",
        "Sharpe",
        "Beta",
        "Load if sold today",
    ):
        assert want in labels


def test_allocation_weights_sum_and_treemap_root(l7_env, l7_bundle) -> None:
    from core.utils import fmt_inr

    for by in ("asset_class", "sebi_category", "amc", "plan", "fund"):
        at = app_test(_page("4_Allocation.py"), l7_env, alloc_by=by)
        at.run()
        assert no_exceptions(at) == []
        table = at.dataframe[0].value
        total = sum(float(w.rstrip("%")) for w in table["Weight"] if w != "—")
        assert total == pytest.approx(100.0, abs=0.05 * len(table)), by
    figs = [_fig(c) for c in at.get("plotly_chart")]
    charts = {f.data[0].type: f for f in figs}
    tm = charts["treemap"].data[0]
    roots = [v for v, p in zip(_arr(tm.values), _arr(tm.parents), strict=True) if p == ""]
    assert sum(roots) == pytest.approx(l7_bundle.res.portfolio["current_value"], abs=1.0)
    assert tm.marker.cmid == 0
    assert {"pie", "bar", "sunburst", "treemap", "sankey"} <= set(charts)
    assert fmt_inr(1.0)  # formatting helper importable


# ------------------------------------------------------------------ stage C page checks
def test_benchmark_crosstab_matches_l5(l7_env, l7_bundle) -> None:
    at = app_test(_page("5_Benchmark_and_Costs.py"), l7_env)
    at.run()
    assert no_exceptions(at) == []
    assert any(c.value == "Estimates from cached NAVs." for c in at.caption)
    ct = at.dataframe[-1].value.set_index("Account")
    l5 = l7_bundle.res.cost_summary["agent_vs_plan"]
    assert ct.to_dict() == {c: {i: int(v) for i, v in l5[c].items()} for c in l5.columns}
    types = {_fig(c).data[0].type for c in at.get("plotly_chart")}
    assert {"scatter", "bar"} <= types


def test_page_tests_see_an_empty_exports_folder_not_data_exports(l7_env) -> None:
    """Regression (L9): the user's real exports in data/exports/ were listed under "Recent
    exports" during the page tests, which broke the crosstab check above. Every page test now
    gets a fresh temporary folder (tests/conftest.py), so the pages show no Recent exports."""
    from app.components import exports as X
    from core.utils import PROJECT_ROOT
    from export.common import exports_dir, recent_exports

    d = exports_dir(X.EXPORT_CFG)
    assert (PROJECT_ROOT / "data").resolve() not in d.parents
    assert recent_exports(X.EXPORT_CFG) == []
    at = app_test(_page("5_Benchmark_and_Costs.py"), l7_env)
    at.run()
    assert no_exceptions(at) == []
    recent = next(e for e in at.expander if e.label == "Recent exports")
    assert len(recent.dataframe) == 0
    assert any(str(c.value).startswith("No exports yet") for c in recent.caption)


def test_tax_tabs_banner_and_stacked_bar(l7_env, l7_bundle) -> None:
    at = app_test(_page("6_Tax_and_Exit_Load.py"), l7_env)
    at.run()
    assert no_exceptions(at) == []
    banner = f"Estimates under config/tax_rules.yaml {l7_bundle.res.rules_version}. Not tax advice."
    assert any(w.value == banner for w in at.warning)
    assert sum(c.value == banner for c in at.caption) >= 3  # every tax output carries it
    assert [t.label for t in at.tabs] == [
        f"FY {fy}" for fy in sorted(l7_bundle.res.tax_realised, reverse=True)
    ]
    titles = [_fig(c).layout.title.text for c in at.get("plotly_chart")]
    assert "Realised gains in FY 2024-25, by fund" in titles


def test_projection_matches_the_l5_formula(l7_env) -> None:
    at = app_test(_page("7_Projections.py"), l7_env)
    at.run()
    assert no_exceptions(at) == []
    m = {x.label: x.value for x in at.metric}
    assert m["Future value of the SIP"] == "₹23,23,391"
    assert any("not predictions" in str(w.value) for w in at.warning)
    labels = {t.name for t in _fig(at.get("plotly_chart")[0]).data}
    assert {"8% a year", "12% a year", "15% a year"} <= labels
    assert any("from past returns, not a prediction" in x for x in labels)
    at.number_input(key="pj_sip").set_value(0.0).run()
    assert any("above ₹0" in str(e.value) for e in at.error) and no_exceptions(at) == []


def test_sip_calendar_marks_missed_instalments(l7_env, l7_bundle) -> None:
    at = app_test(_page("8_SIP_Calendar.py"), l7_env)
    at.run()
    assert no_exceptions(at) == []
    heat = _fig(at.get("plotly_chart")[0])
    names = {t.name for t in heat.data}
    assert "Missed" in names
    missed = int((l7_bundle.res.sip_recon["status"] == "missed").sum())
    assert {m.label: m.value for m in at.metric}["Missed instalments"] == str(missed)
    assert any(s.value.startswith("Upcoming debits (projected, sheet data ends")
               for s in at.subheader)  # fmt: skip


# ------------------------------------------------------------------ Home actions
def test_home_opens_a_local_path_and_rejects_one_inside_the_repo(l7_env) -> None:
    from streamlit.testing.v1 import AppTest

    at = AppTest.from_file(str(APP / "Home.py"), default_timeout=180)
    at.session_state["db_path"] = l7_env.db_path
    at.session_state["overrides_path"] = str(l7_env.overrides)
    at.run()
    at.radio(key="source_kind").set_value("Local path").run()
    inside = APP.parent / "pyproject.toml"
    at.text_input(key="path_text").set_value(str(inside)).run()
    at.button[0].click().run()
    assert any("xlsx" in str(e.value) or "outside" in str(e.value) for e in at.error)
    at.text_input(key="path_text").set_value(str(l7_env.path)).run()
    next(b for b in at.button if b.label == "Open path").click().run()
    assert no_exceptions(at) == []
    assert {m.label: m.value for m in at.metric}["Holdings read"] == "9"
    assert at.session_state["wb_kind"] == "path"


def test_home_accept_writes_the_l2_overrides_file(l7_env, tmp_path) -> None:
    import json

    ov = tmp_path / "ov.json"
    at = app_test(APP / "Home.py", l7_env, overrides_path=str(ov))
    at.run()
    issue = at.selectbox(key="issue_pick").value
    next(b for b in at.button if b.label == "Accept fix").click().run()
    assert no_exceptions(at) == []
    assert json.loads(ov.read_text(encoding="utf-8"))[issue]["decision"] == "accept"
    next(b for b in at.button if b.label == "Reject fix").click().run()
    assert json.loads(ov.read_text(encoding="utf-8"))[issue]["decision"] == "reject"


def test_refresh_navs_is_the_only_network_path(l7_env, monkeypatch) -> None:
    from refdata import http, navs

    seen = {}

    def fake_prefetch(codes, conn, refresh=False, source=None):
        seen["codes"], seen["refresh"], seen["offline"] = list(codes), refresh, http._offline
        return {"downloaded": list(codes), "cached": [], "failed": {}}

    monkeypatch.setattr(navs, "prefetch", fake_prefetch)
    at = app_test(_page("1_Overview.py"), l7_env)
    at.run()
    assert "codes" not in seen  # nothing downloaded on a normal run
    next(b for b in at.sidebar.button if b.label == "Refresh NAVs").click().run()
    assert seen["refresh"] is True and seen["offline"] is False and seen["codes"]
    assert http._offline is True and no_exceptions(at) == []
