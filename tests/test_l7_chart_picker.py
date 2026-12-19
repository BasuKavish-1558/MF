"""Allocation chart picker: the viz.distribution builders and the page's "Draw chart" flow."""

from __future__ import annotations

import re

import pandas as pd
import plotly.graph_objects as go
import pytest

from app.components import data as D
from tests.l7_helpers import app_test, no_exceptions
from tests.test_l7_privacy import _identifiers
from viz import distribution as V
from viz.charts import is_no_data

PAGE_DIMS = ["asset_class", "sebi_category", "user_category", "amc", "plan", "account", "mode",
             "status"]  # fmt: skip


def _inputs(bundle, by="sebi_category", measure="current_value"):
    view = bundle.view
    return {"pie": D.split_frame(bundle, view, by), "donut": D.split_frame(bundle, view, by),
            "bar": D.split_frame(bundle, view, by),
            "treemap": D.hierarchy_frame(bundle, view, [by, "fund"], D.PICK_VALUE[measure]),
            "histogram": D.fund_xirr_frame(bundle, view)}  # fmt: skip


@pytest.mark.parametrize("builder", V.BUILDERS, ids=lambda f: f.__name__)
def test_builder_draws_the_fixture_and_handles_empty_input(l7_bundle, builder) -> None:
    fig = builder(_inputs(l7_bundle)[builder.__name__])
    assert isinstance(fig, go.Figure) and not is_no_data(fig) and len(fig.data) == 1
    for empty in (None, pd.DataFrame()):
        out = builder(empty)
        assert isinstance(out, go.Figure) and is_no_data(out)


@pytest.mark.parametrize("by", PAGE_DIMS)
def test_pie_slices_sum_to_the_total_value(l7_bundle, by) -> None:
    for kind in (V.pie, V.donut):
        fig = kind(D.split_frame(l7_bundle, l7_bundle.view, by))
        assert sum(fig.data[0].values) == pytest.approx(
            l7_bundle.res.portfolio["current_value"], abs=0.01
        )


def test_pie_merges_slices_beyond_eight_into_other() -> None:
    split = pd.DataFrame({"group": [f"G{i}" for i in range(12)],
                          "current_value": [float(100 - i) for i in range(12)]})  # fmt: skip
    fig = V.pie(split)
    labels = list(fig.data[0].labels)
    assert len(labels) == 9 and labels[-1] == "Other" and labels[:8] == [f"G{i}" for i in range(8)]
    assert sum(fig.data[0].values) == pytest.approx(split["current_value"].sum())


def test_negative_measures_never_draw_a_pie_or_treemap() -> None:
    split = pd.DataFrame({"group": ["A", "B"], "gain": [100.0, -50.0]})
    assert is_no_data(V.pie(split, "total_gain")) and is_no_data(V.donut(split, "total_gain"))
    assert not is_no_data(V.bar(split, "total_gain"))
    h = pd.DataFrame({"ids": ["A"], "labels": ["A"], "parents": [""], "value": [-5.0],
                      "color_value": [-0.1]})  # fmt: skip
    assert is_no_data(V.treemap(h))


def test_bar_turns_horizontal_for_long_labels() -> None:
    short = pd.DataFrame({"group": ["Debt", "Equity"], "current_value": [1.0, 2.0]})
    long = pd.DataFrame({"group": ["Equity Scheme - Large Cap Fund", "Debt"],
                         "current_value": [1.0, 2.0]})  # fmt: skip
    assert V.bar(short).data[0].orientation != "h"
    assert V.bar(long).data[0].orientation == "h"


def test_histogram_marks_the_median(l7_bundle) -> None:
    xr = D.fund_xirr_frame(l7_bundle, l7_bundle.view)
    fig = V.histogram(xr)
    assert len(fig.data[0].x) == len(xr)
    assert any(s.type == "line" and s.x0 == pytest.approx(float(xr["xirr"].median()))
               for s in fig.layout.shapes)  # fmt: skip


def test_no_folio_or_urn_in_any_figure(l7_env, l7_bundle) -> None:
    idents = _identifiers(l7_env, l7_bundle)
    assert len(idents) >= 10
    leaked = 0
    for by in PAGE_DIMS:
        for measure in V.MEASURES:
            inputs = _inputs(l7_bundle, by, measure)
            for b in V.BUILDERS:
                arg = inputs[b.__name__]
                fig = b(arg) if b in (V.treemap, V.histogram) else b(arg, measure)
                text = fig.to_json()
                leaked += sum(bool(re.search(r"(?<![\w.])" + re.escape(i) + r"(?![\w]|\.\d)",
                                             text)) for i in idents)  # fmt: skip
    assert leaked == 0


def test_draw_chart_gives_one_figure_and_redraws_without_new_analysis(l7_env, monkeypatch
                                                                      ) -> None:  # fmt: skip
    from app.components import loader
    from tests.test_l7_pages import _page

    calls = {"analyze": 0}
    real = D.analyze

    def spy(*a, **k):
        calls["analyze"] += 1
        return real(*a, **k)

    monkeypatch.setattr(D, "analyze", spy)
    loader._bundle.clear()
    loader._ingested.clear()
    at = app_test(_page("4_Allocation.py"), l7_env)
    at.run()
    assert no_exceptions(at) == []
    before = len(at.get("plotly_chart"))
    at.button(key="pick_draw").click().run()
    assert no_exceptions(at) == []
    assert len(at.get("plotly_chart")) == before + 1
    for kind in ("donut", "bar", "treemap", "histogram"):
        at.selectbox(key="pick_kind").set_value(kind).run()
        assert no_exceptions(at) == [] and len(at.get("plotly_chart")) == before + 1, kind
    at.selectbox(key="pick_measure").set_value("invested").run()
    at.selectbox(key="pick_by").set_value("amc").run()
    assert no_exceptions(at) == []
    assert calls["analyze"] == 1
