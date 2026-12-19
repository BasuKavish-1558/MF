"""L5 allocation: filters, splits, hierarchy, Sankey links, top / bottom."""

from __future__ import annotations

import math
from collections import defaultdict
from datetime import date

import pandas as pd
import pytest

from analytics.allocation import (
    DIMENSIONS,
    SPLIT_TAIL,
    FilterSpec,
    apply_filters,
    flow_links,
    hierarchy,
    split,
    top_bottom,
)
from tests.l4_helpers import fixture_model


@pytest.fixture(scope="module")
def l4(tmp_path_factory):
    bundle, _, model, conn = fixture_model(tmp_path_factory.mktemp("l5a"))
    hold = model.holdings.copy()
    # Give the synthetic holdings varied labels so every dimension has several groups.
    hold["amc"] = ["Alpha", "Bravo", "Alpha", "Delta", "Delta", "Echo", "Echo", "Golf", "Golf",
                   "India", "Juliet"][: len(hold)]  # fmt: skip
    hold["asset_class"] = ["Equity" if i % 3 else "Debt" for i in range(len(hold))]
    hold["sebi_category"] = [
        "Large Cap Fund" if i % 2 else "Mid Cap Fund" for i in range(len(hold))
    ]
    hold["account"] = ["BM" if i % 2 else "KB" for i in range(len(hold))]
    hold["plan"] = ["Regular" if i % 4 == 0 else "Direct" for i in range(len(hold))]
    hold.loc[hold.index[2], "total_gain"] = -500.0  # one losing holding for profit="loss"
    yield bundle, model, hold
    conn.close()


def _value(hold: pd.DataFrame) -> float:
    return float(pd.to_numeric(hold["current_value"], errors="coerce").fillna(0).sum())


@pytest.mark.parametrize("dim", sorted(DIMENSIONS))
def test_split_by_every_dimension_conserves_totals(l4, dim) -> None:
    _, model, hold = l4
    s = split(hold, dim, model=model)
    assert list(s.columns) == [dim, *SPLIT_TAIL]
    assert s["weight"].sum() == pytest.approx(1.0, abs=1e-9)
    assert s["current_value"].sum() == pytest.approx(_value(hold))
    assert s["invested"].sum() == pytest.approx(hold["invested_gross"].sum())
    assert s["n_funds"].sum() == len(hold)
    for x in s["xirr"]:
        assert x is None or (isinstance(x, float) and not math.isnan(x))


def test_split_by_two_dimensions(l4) -> None:
    _, _, hold = l4
    s = split(hold, ["asset_class", "plan"])
    assert s["weight"].sum() == pytest.approx(1.0, abs=1e-9)
    assert set(s.columns[:2]) == {"asset_class", "plan"}
    assert s["xirr"].isna().all()  # no model given


def test_split_labels_missing_values_unknown(l4) -> None:
    _, _, hold = l4
    h = hold.copy()
    h.loc[h.index[0], "amc"] = None
    assert "Unknown" in set(split(h, "amc")["amc"])


def test_split_rejects_an_unknown_dimension(l4) -> None:
    with pytest.raises(ValueError, match="unknown split dimension"):
        split(l4[2], "colour")


def test_hierarchy_parents_equal_the_sum_of_children(l4) -> None:
    _, _, hold = l4
    h = hierarchy(hold, ["asset_class", "amc", "fund"])
    assert list(h.columns) == ["ids", "labels", "parents", "value", "color_value"]
    children = defaultdict(float)
    for parent, value in zip(h["parents"], h["value"], strict=True):
        children[parent] += value
    for node_id, value in zip(h["ids"], h["value"], strict=True):
        if node_id in children:
            assert children[node_id] == pytest.approx(value)
    assert children[""] == pytest.approx(_value(hold))


def test_flow_links_conserve_flow_at_every_node(l4) -> None:
    _, _, hold = l4
    links = flow_links(hold)
    inflow, outflow = defaultdict(float), defaultdict(float)
    for s, t, v in zip(links["source"], links["target"], links["value"], strict=True):
        outflow[s] += v
        inflow[t] += v
    middle = set(inflow) & set(outflow)
    assert middle  # plan and asset_class nodes
    for node in middle:
        assert inflow[node] == pytest.approx(outflow[node])
    sources = {n for n in outflow if n.startswith("account:")}
    assert sum(outflow[n] for n in sources) == pytest.approx(_value(hold))


def test_top_bottom_by_gain(l4) -> None:
    _, _, hold = l4
    top, bottom = top_bottom(hold, 3)
    assert len(top) == 3 and top["total_gain"].is_monotonic_decreasing
    assert bottom["total_gain"].is_monotonic_increasing
    with pytest.raises(KeyError):
        top_bottom(hold, 3, by="xirr")
    with pytest.raises(ValueError):
        top_bottom(hold, 3, by="value")


# --------------------------------------------------------------------------- filters
@pytest.mark.parametrize("spec, check", [
    (FilterSpec(amc="alpha"), lambda h: set(h["amc"]) == {"Alpha"}),
    (FilterSpec(sebi_category=["Large Cap Fund"]), lambda h: set(h["sebi_category"]) == {"Large Cap Fund"}),
    (FilterSpec(asset_class="Debt"), lambda h: set(h["asset_class"]) == {"Debt"}),
    (FilterSpec(plan="Regular"), lambda h: set(h["plan"]) == {"Regular"}),
    (FilterSpec(account="BM"), lambda h: set(h["account"]) == {"BM"}),
    (FilterSpec(status="EXITED"), lambda h: set(h["status"]) == {"EXITED"}),
    (FilterSpec(profit="gain"), lambda h: (h["total_gain"] > 0).all()),
    (FilterSpec(profit="loss"), lambda h: (h["total_gain"] < 0).all()),
    (FilterSpec(text="golf"), lambda h: h["fund_key"].str.contains("golf").all()),
    (FilterSpec(date_from=date(2025, 1, 1)), lambda h: (h["last_txn_date"] >= date(2025, 1, 1)).all()),
    (FilterSpec(date_to=date(2019, 12, 31)), lambda h: (h["first_date"] <= date(2019, 12, 31)).all()),
])  # fmt: skip
def test_each_filter_alone(l4, spec, check) -> None:
    _, _, hold = l4
    out = apply_filters(hold, spec)
    assert len(out) >= 1 and check(out)
    assert len(out) < len(hold) or spec.profit == "gain"


def test_mode_and_fund_key_filters(l4) -> None:
    _, _, hold = l4
    keys = list(hold["fund_key"][:2])
    assert list(apply_filters(hold, FilterSpec(fund_keys=keys))["fund_key"]) == keys
    h = hold.assign(mode=["SIP" if i % 2 else "LUMPSUM" for i in range(len(hold))])
    assert set(apply_filters(h, FilterSpec(mode="sip"))["mode"]) == {"SIP"}


def test_two_filters_combined(l4) -> None:
    _, _, hold = l4
    out = apply_filters(hold, FilterSpec(account="KB", plan="Direct"))
    assert len(out) >= 1
    assert set(out["account"]) == {"KB"} and set(out["plan"]) == {"Direct"}


def test_empty_result_gives_empty_splits_not_errors(l4) -> None:
    _, model, hold = l4
    out = apply_filters(hold, FilterSpec(amc="Nobody"))
    assert out.empty
    assert split(out, "amc", model=model).empty
    assert hierarchy(out, ["amc"]).empty and flow_links(out).empty


def test_no_filter_returns_a_copy(l4) -> None:
    _, _, hold = l4
    out = apply_filters(hold, FilterSpec())
    assert out.equals(hold) and out is not hold
    assert apply_filters(hold, None).equals(hold)


def test_xirr_filters_need_an_xirr_column(l4) -> None:
    _, _, hold = l4
    with pytest.raises(KeyError):
        apply_filters(hold, FilterSpec(xirr_min=0.1))
    h = hold.assign(xirr=[round(0.05 * i, 2) for i in range(len(hold))])
    out = apply_filters(h, FilterSpec(xirr_min=0.1, xirr_max=0.3))
    assert out["xirr"].between(0.1, 0.3).all() and len(out) == 5


def test_bad_profit_value_is_rejected(l4) -> None:
    with pytest.raises(ValueError):
        apply_filters(l4[2], FilterSpec(profit="maybe"))


def test_filters_never_modify_the_input(l4) -> None:
    _, _, hold = l4
    before = hold.copy()
    apply_filters(hold, FilterSpec(amc="Alpha", profit="gain"))
    split(hold, "amc")
    pd.testing.assert_frame_equal(hold, before)
