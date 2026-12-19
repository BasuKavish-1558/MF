"""L8 views: each page's export holds the same rows and totals as the page itself.

The page side is ``app/components/data.py`` (what the Streamlit page shows for the same filter
and selection); the export side is ``export.views.build_view`` through the app bridge.
"""

from __future__ import annotations

import pandas as pd
import pytest

from analytics.allocation import FilterSpec
from app.components import data as D
from export import views as V
from export.excel import workbook_bytes
from export.pdf import pdf_bytes
from tests.l8_helpers import NO_CHARTS, first_fund, page_state, pdf_pages, xlsx_text
from tests.l8_helpers import build as build_view

SPECS = {
    "all": None,
    "active_gain": FilterSpec(status="ACTIVE", profit="gain"),
    "text": FilterSpec(text="direct"),
    "amc": None,  # filled from the fixture (the two most common AMCs)
}
PAGES9 = ("overview", "explorer", "fund_detail", "allocation", "benchmark", "tax",
          "projections", "sip_calendar", "ai_insights")  # fmt: skip


def _spec(bundle, name):
    if name == "amc":
        amcs = bundle.view["amc"].value_counts().index[:2].tolist()
        return FilterSpec(amc=amcs)
    return SPECS[name]


def _sum(s) -> float:
    return float(pd.to_numeric(pd.Series(s), errors="coerce").fillna(0).sum())


def _close(a, b) -> bool:
    if a is None or b is None or (isinstance(a, float) and pd.isna(a)):
        return (a is None or pd.isna(a)) and (b is None or pd.isna(b))
    return abs(float(a) - float(b)) <= 1e-6 * max(1.0, abs(float(b)))


# ----------------------------------------------------------------------------- per page
def check_overview(bundle, fv, view, state) -> None:
    t = D.totals(fv, bundle)
    funds = view.tables["Funds"]
    assert len(funds) == len(fv)
    assert _close(_sum(funds["Invested"]), t["invested"]) and _close(
        _sum(funds["Value"]), t["value"]
    )
    assert _close(_sum(funds["Gain"]), t["gain"])
    for label, key in (("Invested", "invested"), ("Current value", "value"),
                       ("Total gain", "gain"), ("Absolute return", "abs_return"),
                       ("XIRR", "xirr"), ("TWR (annualised)", "twr")):  # fmt: skip
        assert _close(view.kpis[label], t[key]), label
    assert view.totals["Funds"]["XIRR"][0] == "analytics"
    assert _close(view.totals["Funds"]["XIRR"][1], t["xirr"])
    wf = D.waterfall_parts(fv)
    got = list(zip(view.tables["Waterfall"]["Step"], view.tables["Waterfall"]["Amount"],
                   strict=True))  # fmt: skip
    assert [s for s, _ in got] == [s for s, _ in wf]
    assert all(_close(a, b) for (_, a), (_, b) in zip(got, wf, strict=True))
    tb = D.top_bottom_frame(fv, 5)
    mine = view.tables["Top and bottom"]
    assert len(mine) == len(tb) and sorted(mine["Fund"]) == sorted(tb["name"])
    assert _close(_sum(mine["Gain"]), _sum(tb["gain"]))
    area = D.portfolio_area(bundle, fv)
    assert len(view.tables.get("Value over time", [])) == len(area)


def check_explorer(bundle, fv, view, state) -> None:
    table, keys = D.explorer_rows(bundle, fv, state["sort"])
    mine = view.tables["Funds"]
    assert len(mine) == len(table) == len(keys)
    assert list(mine["Fund"]) == list(table["Fund"])
    assert _close(_sum(mine["Invested"]), _sum(fv["invested_gross"]))
    assert _close(_sum(mine["Value"]), _sum(fv["current_value"]))
    assert view.kpis["Funds"] == len(fv)


def check_fund_detail(bundle, fv, view, state) -> None:
    if fv.empty:
        assert "Ledger" not in view.tables
        return
    key = state["fund_key"]
    h = D.holding_row(bundle, key)
    assert bundle.names[key] in view.title
    ledger, lots = D.fund_ledger(bundle, key), D.fund_lots(bundle, key)
    assert len(view.tables.get("Ledger", [])) == len(ledger)
    if len(ledger):
        assert _close(_sum(view.tables["Ledger"]["Amount"]), _sum(ledger["amount"]))
    assert len(view.tables.get("Lots", [])) == len(lots)
    if len(lots):
        assert _close(_sum(view.tables["Lots"]["Cost"]), _sum(lots["cost"]))
        assert _close(_sum(view.tables["Lots"]["Cost left"]), _sum(lots["remaining_cost"]))
    assert len(view.tables.get("Flags", [])) == len(D.fund_flags(bundle, key))
    assert len(view.tables.get("NAV history", [])) == len(D.fund_nav(bundle, key))
    assert len(view.tables.get("Value over time", [])) == len(D.fund_series(bundle, key))
    for label, col in (("Invested", "invested_gross"), ("Current value", "current_value"),
                       ("Total gain", "total_gain"), ("Units held", "units_held"),
                       ("XIRR", "xirr")):  # fmt: skip
        assert _close(view.kpis[label], h[col]), label


def check_allocation(bundle, fv, view, state) -> None:
    by = state["group_by"]
    label = D.DIM_LABELS.get(by, by)
    split = D.split_frame(bundle, fv, by)
    mine = view.tables[f"Split by {label.lower()}"]
    assert len(mine) == len(split)
    assert _close(_sum(mine["Invested"]), _sum(split["invested"]))
    assert _close(_sum(mine["Value"]), _sum(split["current_value"]))
    assert _close(_sum(mine["Gain"]), _sum(split["gain"]))
    for dim in ("sebi_category", "amc"):
        lab = D.DIM_LABELS.get(dim, dim).lower()
        if dim != by and f"Split by {lab}" in view.tables:
            assert len(view.tables[f"Split by {lab}"]) == len(D.split_frame(bundle, fv, dim))
    assert len(view.tables.get("Flows", [])) == len(D.sankey_links(fv))


def check_benchmark(bundle, fv, view, state) -> None:
    bench = D.bench_frame(bundle, fv)
    assert len(view.tables["Fund vs index"]) == len(bench)
    cost = D.cost_frame(bundle, fv)
    mine = view.tables["Cost of Regular plans"]
    assert len(mine) == len(cost)
    assert _close(_sum(mine["Leak so far"]), _sum(cost["leak_so_far"]))
    assert _close(view.kpis["Estimated leak so far"], _sum(cost["leak_so_far"]))
    assert _close(view.kpis["Estimated leak, next 10 years"], _sum(cost["leak_10y"]))
    assert view.kpis["Regular plans"] == len(cost)
    path = D.leak_path(bundle, fv)
    mine_path = view.tables.get("Leak path", pd.DataFrame(columns=["Year", "Leak"]))
    assert len(mine_path) == len(path)
    if len(path):
        assert path["leak"].notna().all() and mine_path["Leak"].notna().all()
        assert all(_close(a, b) for a, b in zip(mine_path["Leak"], path["leak"], strict=True))
        # the last year of the path is L5's 10-year leak of the same funds
        assert _close(float(path["leak"].iloc[-1]), _sum(cost["leak_10y"]))
    ct = D.agent_crosstab(bundle, fv)
    if len(ct):
        mine_ct = view.tables["Account and plan"].set_index("Account")
        for plan in ct.columns:
            for acct in ct.index:
                assert int(mine_ct.at[acct, str(plan)]) == int(ct.at[acct, plan])
    full = len(fv) == len(bundle.view)
    expect = len(D.portfolio_bench_series(bundle)) if full else 0
    assert len(view.tables.get("Portfolio vs Nifty 50", [])) == expect


def check_tax(bundle, fv, view, state) -> None:
    fy = state["fy"]
    rows = D.realised_by_fund(bundle, fv, fy)
    mine = view.tables[f"Realised FY {fy}"]
    assert len(mine) == len(rows)
    assert _close(_sum(mine["Short-term gain"]), _sum(rows["stcg"]))
    assert _close(_sum(mine["Long-term gain"]), _sum(rows["ltcg"]))
    t = bundle.res.tax_realised[fy]
    assert _close(view.kpis[f"Short-term gain (FY {fy})"], t["stcg"])
    assert _close(view.kpis[f"Long-term gain (FY {fy})"], t["ltcg"])
    assert _close(view.kpis["Estimated tax"], t["est_tax"])
    assert len(view.tables.get("Exit-load windows", [])) == len(D.gantt_frame(bundle, fv))
    assert len(view.tables.get("ELSS lock-in", [])) == len(D.elss_table(bundle, fv))
    assert any(f"config/tax_rules.yaml {bundle.res.rules_version}" in n for n in view.notes)


def check_projections(bundle, fv, view, state) -> None:
    p = state["projection"]
    fv_amt, need = D.sip_projection(p["sip"], p["rate"] / 100, p["years"], p["step_up"] / 100,
                                    p["goal"])  # fmt: skip
    assert _close(view.kpis["Future value of the SIP"], fv_amt)
    assert _close(view.kpis["Monthly SIP needed for the goal"], need)
    paths, hist = D.scenario_paths(bundle, fv, p["sip"], p["years"], p["step_up"] / 100)
    assert _close(view.kpis["Today's value"], hist["value"])
    wide = view.tables["Scenarios"]
    assert len(wide) == paths["year"].nunique()
    assert list(wide.columns[1:]) == list(dict.fromkeys(paths["label"]))
    for lab, grp in paths.groupby("label", sort=False):
        assert _close(_sum(wide[lab]), _sum(grp["value"])), lab


def check_sip_calendar(bundle, fv, view, state) -> None:
    cal = D.sip_calendar(bundle, fv)
    assert len(view.tables["Debits by day"]) == len(cal)
    assert _close(_sum(view.tables["Debits by day"]["Amount"]), _sum(cal["amount"]))
    markers = D.sip_markers(bundle, fv)
    assert len(view.tables["Missed and duplicate"]) == len(markers)
    assert view.kpis["Missed instalments"] == int((markers["kind"] == "missed").sum())
    assert view.kpis["Duplicate instalments"] == int((markers["kind"] == "duplicate").sum())
    monthly = D.monthly_outflow(cal)
    assert len(view.tables["Monthly outflow"]) == len(monthly)
    assert _close(_sum(view.tables["Monthly outflow"]["Amount"]), _sum(monthly["amount"]))
    up = D.upcoming_table(bundle, fv)
    assert len(view.tables["Upcoming debits"]) == len(up)
    assert _close(_sum(view.tables["Upcoming debits"]["Amount"]), _sum(up["Amount"]))


def check_ai_insights(bundle, fv, view, state) -> None:
    cr = D.clusters(bundle)
    if cr.labels:
        assert len(view.tables.get("Fund groups", [])) == len(D.cluster_table(bundle, cr, fv))
    cards = D.flag_cards(bundle, fv, ("UNDERPERFORMER", "REDUNDANT_CATEGORY"))
    assert len(view.tables["Flags"]) == len(cards)
    assert "Q&A" not in view.tables


CHECKS = {"overview": check_overview, "explorer": check_explorer,
          "fund_detail": check_fund_detail, "allocation": check_allocation,
          "benchmark": check_benchmark, "tax": check_tax, "projections": check_projections,
          "sip_calendar": check_sip_calendar, "ai_insights": check_ai_insights}  # fmt: skip


@pytest.mark.parametrize("spec_name", list(SPECS))
@pytest.mark.parametrize("page", PAGES9)
def test_export_view_matches_the_page(l7_bundle, page, spec_name) -> None:
    spec = _spec(l7_bundle, spec_name)
    fv = D.filtered(l7_bundle.view, spec)
    state = page_state(l7_bundle, page)
    if page == "fund_detail" and len(fv):
        state["fund_key"] = first_fund(l7_bundle, fv["fund_key"])
    view = build_view(l7_bundle, page, spec, state)
    assert view.page == page
    assert f"{len(fv)} of {len(l7_bundle.view)} funds" in view.filter_text
    CHECKS[page](l7_bundle, fv, view, state)


EMPTY_SPECS = {"text": FilterSpec(text="zz-no-such-fund-zz"),
               "amc": FilterSpec(amc=["No Such AMC"], status="ACTIVE")}  # fmt: skip


@pytest.mark.parametrize("spec_name", list(EMPTY_SPECS))
@pytest.mark.parametrize("page", PAGES9)
def test_an_empty_filter_gives_empty_tables_and_a_note(l7_bundle, page, spec_name) -> None:
    """A filter that selects no fund: no exception, every table empty (columns kept), the note
    "No fund matches this filter." in the view and in both files, as the page shows only its
    banner and "No data for this filter". AI Insights keeps the portfolio-level flags its page
    lists under any filter (``D.flag_cards``)."""
    spec = EMPTY_SPECS[spec_name]
    fv = D.filtered(l7_bundle.view, spec)
    assert fv.empty
    view = build_view(l7_bundle, page, spec)
    assert f"0 of {len(l7_bundle.view)} funds" in view.filter_text
    assert view.notes.count(V.NO_MATCH_NOTE) == 1
    for name, df in view.tables.items():
        if page == "ai_insights" and name == "Flags":
            cards = D.flag_cards(l7_bundle, fv, V.AI_FLAG_CODES)
            assert len(df) == len(cards) and set(df["Fund"]) <= {"Portfolio"}
        else:
            assert df.empty, name
    if page == "ai_insights":
        assert view.tables["Fund groups"].empty and view.charts == ()
    else:
        assert view.kpis == {} and view.charts == () and len(view.notes) <= 2
    banner = {"benchmark": V.BENCH_CAPTION, "projections": V.PROJECTION_BANNER,
              "tax": V.TAX_BANNER.format(version=l7_bundle.res.rules_version)}.get(page)  # fmt: skip
    if banner:
        assert view.notes[0] == banner
    assert V.NO_MATCH_NOTE in xlsx_text(workbook_bytes(view, NO_CHARTS))
    assert V.NO_MATCH_NOTE in " ".join(" ".join(pdf_pages(pdf_bytes(view, NO_CHARTS))).split())


def test_home_view_matches_the_page(l7_bundle) -> None:
    view = build_view(l7_bundle, "home", None, {})
    assert len(view.tables["Issues"]) == len(D.issues_frame(l7_bundle))
    assert len(view.tables["Scheme matches"]) == len(D.match_review(l7_bundle))
    h = D.health_counts(l7_bundle)
    assert view.kpis["Holdings read"] == h["holdings_read"] and view.kpis["Matched"] == h["matched"]
    assert view.kpis["Rows kept"] == h["rows_kept"]


@pytest.mark.parametrize("sort", list(D.SORTS))
def test_explorer_sort_orders_match(l7_bundle, sort) -> None:
    view = build_view(l7_bundle, "explorer", None, page_state(l7_bundle, "explorer", sort=sort))
    table, _ = D.explorer_rows(l7_bundle, l7_bundle.view, sort)
    assert list(view.tables["Funds"]["Fund"]) == list(table["Fund"])
    assert sort in view.title


@pytest.mark.parametrize("dim", ["asset_class", "sebi_category", "user_category", "amc", "plan",
                                 "account", "mode", "fund"])  # fmt: skip
def test_allocation_group_by_each_dimension(l7_bundle, dim) -> None:
    view = build_view(l7_bundle, "allocation", None, page_state(l7_bundle, "allocation",
                                                                group_by=dim))  # fmt: skip
    check_allocation(l7_bundle, l7_bundle.view, view, {"group_by": dim})


def test_tax_each_financial_year(l7_bundle) -> None:
    for fy in D.tax_years(l7_bundle):
        view = build_view(l7_bundle, "tax", None, page_state(l7_bundle, "tax", fy=fy))
        assert view.title == f"Tax & Exit Load: FY {fy}"
        check_tax(l7_bundle, l7_bundle.view, view, {"fy": fy})


def test_fund_detail_is_one_fund_only(l7_bundle) -> None:
    keys = sorted(l7_bundle.view["fund_key"], key=lambda k: l7_bundle.names[k])
    target = keys[3]
    view = build_view(l7_bundle, "fund_detail", None, {"fund_key": target})
    name = l7_bundle.names[target]
    assert view.title == f"Fund Detail: {name}"
    fund = view.tables["Fund"].set_index("Field")["Detail"]
    assert fund["Fund"] == name
    others = {l7_bundle.names[k] for k in keys if k != target}
    text = " ".join(str(v) for df in view.tables.values() for v in df.to_numpy().ravel())
    assert not [o for o in others if o in text]


def test_ai_answers_only_when_ticked(l7_bundle) -> None:
    qa = [{"question": "which funds are losing money?", "answer": "Hotel Thematic Fund.",
           "source": "disabled", "verified": True}]  # fmt: skip
    off = build_view(l7_bundle, "ai_insights", None, {"include_ai_answers": False, "qa": qa})
    assert "Q&A" not in off.tables
    on = build_view(l7_bundle, "ai_insights", None, {"include_ai_answers": True, "qa": qa})
    assert list(on.tables["Q&A"]["Question"]) == ["which funds are losing money?"]
    assert list(on.tables["Q&A"]["Verified"]) == ["yes"]


def test_projection_with_invalid_inputs_has_a_note(l7_bundle) -> None:
    state = page_state(l7_bundle, "projections")
    state["projection"] = {**state["projection"], "sip": 0.0}
    view = build_view(l7_bundle, "projections", None, state)
    assert "Scenarios" not in view.tables
    assert any("Enter a monthly SIP above" in n for n in view.notes)


def test_leak_path_counts_a_blank_sip_amount_as_no_sip(l7_bundle) -> None:
    """Regression (real data): a Regular fund marked SIP-active with a blank SIP amount made
    every year of the leak path NaN, on the page and in the export (a NaN is truthy). L5 counts
    a blank amount as no SIP; so do both paths now."""
    from types import SimpleNamespace

    from export import views as V

    c = l7_bundle.res.cost_df
    keys = list(c.loc[c["annual_gap"].notna(), "fund_key"])
    assert keys  # the fixture has a Regular fund with a Direct counterpart
    h = l7_bundle.model.holdings.copy()
    blank, nosip = h.copy(), h.copy()
    at = h["fund_key"] == keys[0]
    blank.loc[at, "sip_active"], blank.loc[at, "sip_amount"] = True, float("nan")
    nosip.loc[at, "sip_active"] = False

    def page(holdings):
        return D.leak_path(SimpleNamespace(res=l7_bundle.res,
                                           model=SimpleNamespace(holdings=holdings)),
                           l7_bundle.view)  # fmt: skip

    def export(holdings):
        return V.leak_path(SimpleNamespace(result=l7_bundle.res,
                                           model=SimpleNamespace(holdings=holdings),
                                           fview=l7_bundle.view))  # fmt: skip

    want = page(nosip)
    assert len(want) == 11 and want["leak"].notna().all()
    for got in (page(blank), export(blank)):
        assert got["leak"].notna().all()
        assert all(_close(a, b) for a, b in zip(got["leak"], want["leak"], strict=True))
    assert l7_bundle.model.holdings.equals(h)  # the inputs are not changed


def test_unknown_page_is_refused(l7_bundle) -> None:
    from export.common import ExportError
    from export.views import build_view as raw

    with pytest.raises(ExportError):
        raw("settings", None, l7_bundle.res, l7_bundle.model, {})
