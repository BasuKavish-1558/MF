"""L8 viz move: the chart builders, palette and formats now live in ``viz/`` (plotly + pandas
only); the app modules re-export the same objects and the outputs are unchanged."""

from __future__ import annotations

import random
from datetime import date, datetime

import numpy as np
import pandas as pd
import pytest
from scipy.cluster.hierarchy import dendrogram as sp_dendrogram
from scipy.cluster.hierarchy import linkage as sp_linkage

from app.components import charts as AC
from app.components import fmt as AF
from app.components import palette as AP
from core.utils import fmt_inr as core_fmt_inr
from viz import charts as VC
from viz import fmt as VF
from viz import palette as VP


# ----------------------------------------------------------------------------- re-exports
def test_app_charts_re_exports_viz() -> None:
    assert AC.BUILDERS is VC.BUILDERS and len(VC.BUILDERS) == 26
    for name in AC.__all__:
        assert getattr(AC, name) is getattr(VC, name), name
    assert set(AC.__all__) >= {b.__name__ for b in VC.BUILDERS}


def test_app_palette_re_exports_viz() -> None:
    for name in AP.__all__:
        assert getattr(AP, name) is getattr(VP, name), name
    assert AP.CATEGORICAL is VP.CATEGORICAL and AP.slot(3) == VP.slot(3)


# ----------------------------------------------------------------------------- formats
def _money_values(n: int = 400) -> list[float]:
    rng = random.Random(8)
    out = [0.0, 0.004, -0.004, 0.005, 0.5, 1.0, -1.0, 999.999, 1000.0, 99999.5, 100000.0,
           -100000.0, 1234567.891, 12345678.9, -98765432.1, 1e12, 9999999.995]  # fmt: skip
    out += [rng.choice((-1, 1)) * 10 ** rng.uniform(-3, 12) for _ in range(n)]
    return out


@pytest.mark.parametrize("compact", [False, True])
@pytest.mark.parametrize("decimals", [0, 1, 2])
def test_viz_money_equals_core(decimals, compact) -> None:
    for x in _money_values():
        assert VF.fmt_inr(x, decimals, compact) == core_fmt_inr(x, decimals, compact), x


def test_viz_inr_equals_app() -> None:
    for x in [*_money_values(100), None, float("nan"), pd.NA, np.float64(1234567.0), 12]:
        assert VF.inr(x) == AF.inr(x) and VF.inr(x, 2) == AF.inr(x, 2)
        assert VF.inr_compact(x) == AF.inr_compact(x)


def test_viz_pct_equals_app() -> None:
    rng = random.Random(3)
    values = [0.0, -0.0, -0.00001, 0.00001, 0.1234, -0.1234, 1.5, -2.0, None, float("nan"),
              float("inf"), np.float64(0.05)]  # fmt: skip
    values += [rng.uniform(-3, 3) for _ in range(300)]
    for x in values:
        for d in (0, 1, 2):
            assert VF.pct(x, d) == AF.pct(x, d), (x, d)


def test_viz_day_equals_app() -> None:
    values = [date(2024, 6, 20), datetime(2024, 6, 20, 15, 30), pd.Timestamp("2024-06-20"),
              "2024-06-20", "20/06/2024", "20-06-2024", None, float("nan"), pd.NaT,
              "not a date"]  # fmt: skip
    for x in values:
        assert VF.day(x) == AF.day(x), x


# ----------------------------------------------------------------------------- dendrogram
@pytest.mark.parametrize("n", [2, 3, 4, 5, 7, 9, 12])
@pytest.mark.parametrize("method", ["average", "single", "complete"])
def test_dendrogram_layout_equals_scipy(n, method) -> None:
    rng = np.random.default_rng(n * 7 + len(method))
    z = sp_linkage(rng.normal(size=(n, 3)), method=method)
    labels = [f"Fund {i}" for i in range(n)]
    ref = sp_dendrogram(z, labels=labels, no_plot=True)
    icoord, dcoord, ivl = VC.dendrogram_layout(z.tolist(), labels)
    assert ivl == ref["ivl"]
    assert np.allclose(np.array(icoord), np.array(ref["icoord"]))
    assert np.allclose(np.array(dcoord), np.array(ref["dcoord"]))


def test_dendrogram_figure_and_invalid_linkage() -> None:
    z = sp_linkage(np.random.default_rng(1).normal(size=(4, 2)), method="average")
    fig = VC.dendrogram(z, ["a", "b", "c", "d"])
    assert not VC.is_no_data(fig) and len(fig.data) == 3
    bad = [[0, 0, 1.0, 2], [1, 2, 1.0, 2], [3, 4, 2.0, 4]]  # leaf 0 joined twice
    assert VC.is_no_data(VC.dendrogram(bad, ["a", "b", "c", "d"]))
    assert VC.is_no_data(VC.dendrogram([[0, 1, float("nan"), 2]], ["a", "b"]))
    assert VC.is_no_data(VC.dendrogram(z, ["a", "b"]))  # labels do not fit
    assert VC.is_no_data(VC.dendrogram("not a matrix", ["a"]))


# ----------------------------------------------------------------------------- the L8 fix
def test_top_bottom_value_labels_are_not_clipped() -> None:
    df = pd.DataFrame({"name": ["A", "B", "C"], "gain": [-50000.0, 120000.0, 775000.0],
                       "group": ["Bottom", "Top", "Top"]})  # fmt: skip
    fig = VC.top_bottom_bar(df)
    assert fig.data[0].cliponaxis is False
    lo, hi = fig.layout.xaxis.range
    assert lo < -50000.0 and hi > 775000.0 * 1.1


def test_figures_are_plain_plotly_with_the_palette() -> None:
    fig = VC.waterfall([("Invested", 100.0), ("Withdrawn", -10.0), ("Value", 120.0)])
    assert fig.layout.template.layout.to_plotly_json() == {}  # template "none"
    js = fig.to_json()
    assert VP.GOOD.lower() in js.lower() or VP.slot(0).lower() in js.lower()


# ----------------------------------------------------------------------------- unique labels
# Regression (real-data file check): two holdings whose display names differ only after the
# cut ("<long name>" and "<long name> #2") were drawn on one row of the dumbbell, because the
# builders cut names to a fixed width and Plotly merges equal category labels.
LONG = "Axis India Manufacturing Fund Regular Growth Growth Option"  # 58 characters


def test_short_labels_keep_names_apart() -> None:
    names = [LONG, f"{LONG} #2", "Short fund", LONG, f"{LONG} (IDCW)"]
    got = VC.short_labels(names, 48)
    assert len(got) == 5 and all(len(x) <= 48 for x in got)
    assert got[0] == got[3]  # the same name keeps its label (one row per fund)
    assert len({got[0], got[1], got[4]}) == 3  # different names never share one
    assert got[1].endswith(" #2") and got[2] == "Short fund"
    assert got[0] == LONG[:48].rstrip()
    assert VC.short_labels(["a", "b"], 48) == ["a", "b"]  # names that fit are unchanged
    assert VC.short_labels([], 10) == []


def test_short_labels_number_every_clash() -> None:
    names = [f"{LONG} variant {i}" for i in range(12)]
    got = VC.short_labels(names, 30)
    assert len(set(got)) == 12 and all(len(x) <= 30 for x in got)


def _two_funds() -> list[str]:
    return [LONG, f"{LONG} #2"]


def _rows(values) -> int:
    return len({str(v) for v in values})


def test_every_name_builder_gives_each_fund_its_own_row() -> None:
    a, b = _two_funds()
    fig = VC.top_bottom_bar(pd.DataFrame({"name": [a, b], "gain": [100.0, -50.0],
                                          "group": ["Top", "Bottom"]}))  # fmt: skip
    assert _rows(fig.data[0].y) == 2
    fig = VC.dumbbell_xirr(pd.DataFrame({"name": [a, b], "fund_xirr": [0.12, 0.08],
                                         "bench_xirr": [0.10, 0.11]}))  # fmt: skip
    markers = [t for t in fig.data if t.mode == "markers"]
    assert all(_rows(t.y) == 2 for t in markers)
    assert _rows(v for t in fig.data if t.mode == "lines" for v in t.y) == 2
    fig = VC.leak_bar(pd.DataFrame({"name": [a, b], "leak_so_far": [1000.0, 2000.0]}))
    assert _rows(fig.data[0].y) == 2
    fig = VC.stacked_stcg_ltcg(pd.DataFrame({"name": [a, b], "stcg": [10.0, 20.0],
                                             "ltcg": [5.0, 0.0]}))  # fmt: skip
    assert all(_rows(t.y) == 2 for t in fig.data)
    tl = pd.DataFrame({"name": [a, a, b], "start": ["2025-01-01", "2025-02-01", "2025-03-01"],
                       "end": ["2026-01-01", "2026-02-01", "2026-03-01"],
                       "rate": [0.01, 0.01, 0.01]})  # fmt: skip
    fig = VC.exit_load_gantt(tl)
    assert _rows(fig.data[0].y) == 2  # two funds; the first fund's two lots share its row
    split = pd.DataFrame({"group": [a, b], "invested": [100.0, 200.0],
                          "current_value": [110.0, 190.0]})  # fmt: skip
    fig = VC.grouped_invested_vs_current(split)
    assert all(_rows(t.x) == 2 for t in fig.data)
    corr = pd.DataFrame([[1.0, 0.5], [0.5, 1.0]], index=[a, b], columns=[a, b])
    fig = VC.corr_heatmap(corr)
    assert _rows(fig.data[0].x) == 2 and _rows(fig.data[0].y) == 2
    fig = VC.dendrogram([[0, 1, 0.5, 2]], [a, b])
    assert _rows(fig.layout.yaxis.ticktext) == 2
