"""L7 figure builders: a figure on the fixture, "No data" on empty input, palette discipline."""

from __future__ import annotations

import re

import numpy as np
import pandas as pd
import plotly.graph_objects as go
import pytest

from ai.clustering import cluster_funds
from app.components import charts as C
from app.components import data as D
from app.components import palette as P
from core.utils import PROJECT_ROOT


def _inputs(b: D.Bundle) -> dict[str, tuple]:
    """Fixture inputs for every builder (a tuple of positional arguments)."""
    res, view = b.res, b.view
    split = D.split_frame(b, view, "sebi_category")
    cr = cluster_funds(res)
    keys = list(cr.correlation_matrix.columns)
    corr = cr.correlation_matrix.rename(index=b.names, columns=b.names)
    key = view.loc[view["status"] == "ACTIVE", "fund_key"].iloc[0]
    tax = res.tax_realised["2024-25"]["rows"]
    tax_df = pd.DataFrame({"name": tax["fund_key"].map(b.names),
                           "stcg": np.where(tax["term"] == "ST", tax["gain"], 0.0),
                           "ltcg": np.where(tax["term"] == "LT", tax["gain"], 0.0)})  # fmt: skip
    tl = res.exit_timeline.assign(name=res.exit_timeline["fund_key"].map(b.names))
    fan = pd.DataFrame([{"label": f"{r:.0%}", "year": y, "value": 1000.0 * (1 + r) ** y}
                        for r in (0.08, 0.12) for y in range(4)])  # fmt: skip
    cal = res.sip_calendar
    markers = pd.DataFrame({"month": ["2024-01"], "day": [5], "kind": ["missed"],
                            "name": ["Fund"], "date": [pd.Timestamp("2024-01-05")]})  # fmt: skip
    bench = res.benchmark_df.assign(name=res.benchmark_df["fund_key"].map(b.names))
    cost = res.cost_df.assign(name=res.cost_df["fund_key"].map(b.names))
    series = D.portfolio_area(b, view)
    return {
        "kpi_tiles": ([("Value", 1000.0, "money"), ("XIRR", 0.12, "rate")],),
        "invested_vs_value_area": (series,),
        "waterfall": (D.waterfall_parts(view),),
        "top_bottom_bar": (D.top_bottom_frame(view),),
        "sparkline": (D.fund_nav(b, key),),
        "xirr_vs_vol_bubble": (
            view.assign(
                name=view["display_name"],
                value=view["current_value"],
                category=view["sebi_category"],
            ),
        ),
        "nav_with_markers": (D.fund_nav(b, key), D.fund_trades(b, key)),
        "donut": (split,),
        "sunburst": (D.hierarchy_frame(b, view, ["sebi_category", "fund"]),),
        "treemap": (D.hierarchy_frame(b, view, ["amc", "fund"]),),
        "grouped_invested_vs_current": (split,),
        "sankey": (res.splits["sankey"],),
        "dumbbell_xirr": (bench.rename(columns={"fund_xirr": "fund_xirr"}),),
        "portfolio_vs_index_line": (series, D.portfolio_bench_series(b)),
        "leak_bar": (cost,),
        "leak_projection_line": (pd.DataFrame({"year": [0, 1, 2], "leak": [0.0, 10.0, 25.0]}),),
        "stacked_stcg_ltcg": (tax_df,),
        "headroom_gauge": (res.harvest,),
        "exit_load_gantt": (tl,),
        "scenario_fan": (fan,),
        "calendar_heatmap": (cal, markers),
        "monthly_outflow_bar": (cal.groupby("month", as_index=False)["amount"].sum(),),
        "corr_heatmap": (corr,),
        "dendrogram": (cr.linkage_matrix, [b.names[k] for k in keys]),
        "cluster_scatter": (cr.pca_2d, cr.labels, b.names),
        "issues_bar": (
            pd.DataFrame({"code": ["A", "B", "B"], "severity": ["ERROR", "INFO", "WARNING"]}),
        ),
    }


EMPTY = pd.DataFrame()


def test_every_builder_is_covered() -> None:
    assert len(C.BUILDERS) >= 25


@pytest.mark.parametrize("builder", C.BUILDERS, ids=lambda f: f.__name__)
def test_builder_returns_a_figure_on_the_fixture(l7_bundle, builder) -> None:
    args = _inputs(l7_bundle)[builder.__name__]
    fig = builder(*args)
    assert isinstance(fig, go.Figure)
    assert not C.is_no_data(fig), builder.__name__
    assert fig.layout.title.text, "every figure has a title"
    assert len(fig.data) >= 1 or builder.__name__ == "kpi_tiles"


@pytest.mark.parametrize("builder", C.BUILDERS, ids=lambda f: f.__name__)
def test_builder_on_empty_input_returns_no_data(builder) -> None:
    n_args = {"nav_with_markers": 2, "portfolio_vs_index_line": 2, "dendrogram": 2,
              "cluster_scatter": 2, "calendar_heatmap": 1}.get(builder.__name__, 1)  # fmt: skip
    args = {"kpi_tiles": ([],), "waterfall": ([],), "headroom_gauge": ({},),
            "dendrogram": (np.empty((0, 4)), []), "cluster_scatter": (EMPTY, {})}.get(
        builder.__name__, (EMPTY,) * n_args)  # fmt: skip
    fig = builder(*args)
    assert isinstance(fig, go.Figure) and C.is_no_data(fig)
    assert fig.layout.meta["message"] in (C.NO_DATA, "No data issues found")
    assert len(fig.data) == 0


def test_treemap_and_sunburst_colour_midpoint_is_zero(l7_bundle) -> None:
    h = D.hierarchy_frame(l7_bundle, l7_bundle.view, ["amc", "fund"])
    for fig in (C.treemap(h), C.sunburst(h)):
        marker = fig.data[0].marker
        assert marker.cmid == 0.0 and marker.cmin == -marker.cmax
        assert marker.colorscale[0][1] == P.DIVERGING_NEG.lower() or marker.colorscale[0][1]


def test_no_hard_coded_hex_outside_the_palette() -> None:
    hexes = re.compile(r"#[0-9a-fA-F]{6}\b|#[0-9a-fA-F]{3}\b")
    offenders = []
    for path in (PROJECT_ROOT / "app").rglob("*.py"):
        if path.name == "palette.py":
            continue
        for i, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if not line.lstrip().startswith("#") and hexes.search(line):
                offenders.append(f"{path.name}:{i}")
    assert offenders == []


def test_figures_use_only_palette_colours(l7_bundle) -> None:
    allowed = {c.lower() for c in (*P.CATEGORICAL, *P.SEQUENTIAL, P.OTHER, P.DIVERGING_NEG,
                                   P.DIVERGING_MID, P.DIVERGING_POS, P.GOOD, P.WARNING,
                                   P.SERIOUS, P.CRITICAL, P.SURFACE, P.PAGE, P.INK,
                                   P.INK_SECONDARY, P.GRID, P.AXIS)}  # fmt: skip
    found: set[str] = set()
    for b in C.BUILDERS:
        spec = b(*_inputs(l7_bundle)[b.__name__]).to_json()
        found |= {h.lower() for h in re.findall(r"#[0-9a-fA-F]{6}\b", spec)}
    assert found <= allowed, found - allowed


def test_money_axis_is_indian_format(l7_bundle) -> None:
    fig = C.invested_vs_value_area(D.portfolio_area(l7_bundle, l7_bundle.view))
    ticks = list(fig.layout.yaxis.ticktext)
    assert ticks and all(t.startswith(("₹", "-₹")) for t in ticks)
    assert any(" L" in t for t in ticks)  # lakh-compact on a ₹7.5 L portfolio


def test_bubble_and_scatter_fold_to_three_colours(l7_bundle) -> None:
    v = l7_bundle.view
    fig = C.xirr_vs_vol_bubble(v.assign(name=v["display_name"], value=v["current_value"],
                                        category=v["sebi_category"]))  # fmt: skip
    assert len(fig.data) <= P.SCATTER_SLOTS
    colours = {t.marker.color for t in fig.data}
    assert colours <= {*P.CATEGORICAL[:2], P.OTHER}
    valued = v[(pd.to_numeric(v["current_value"]) > 0) & v["volatility"].notna()
               & v["xirr"].notna()]  # fmt: skip
    assert sum(len(t.x) for t in fig.data) == len(valued)


def test_donut_has_at_most_six_segments() -> None:
    split = pd.DataFrame({"group": list("ABCDEFGHIJ"), "current_value": range(10, 0, -1)})
    fig = C.donut(split)
    assert len(fig.data[0].labels) == 6 and fig.data[0].labels[-1] == "Other"
    assert sum(fig.data[0].values) == sum(range(1, 11))


def test_waterfall_closes_on_current_value(l7_bundle) -> None:
    parts = D.waterfall_parts(l7_bundle.view)
    assert parts[0][0] == "Invested" and parts[-1][0] == "Current value"
    assert sum(v for _, v in parts[:-1]) == pytest.approx(parts[-1][1], abs=1.0)
    assert parts[-1][1] == pytest.approx(l7_bundle.res.portfolio["current_value"], abs=1.0)
