"""Allocation: splits by any dimension, sunburst, treemap, invested vs current, Sankey."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import streamlit as st

from app.components import charts as C
from app.components import data as D
from app.components import distribution as V
from app.components import layout as UI
from app.components.fmt import money_frame

bundle = UI.require(UI.setup("Allocation"), "allocation")
fview = UI.filtered_view(bundle)
if fview.empty:
    UI.no_data_message()
    UI.export_section(bundle, "allocation")
    st.stop()

dims = D.dims_available(fview)
by = st.selectbox("Group by", dims, format_func=lambda d: D.DIM_LABELS.get(d, d), key="alloc_by")
split = D.split_frame(bundle, fview, by)
table = D.split_display(split)
label = D.DIM_LABELS.get(by, by)

UI.show_chart(C.donut(split, f"Share of current value by {label.lower()}"),
              "Each segment is a group's share of today's value; groups past the fifth are "
              "combined as Other.", key="donut")  # fmt: skip
UI.show_table(table)
st.caption("Weights are shares of current value and add up to 100%. XIRR is each group's "
           "combined cash-flow return.")  # fmt: skip

UI.show_chart(C.grouped_invested_vs_current(split, f"Invested and current value by "
                                                   f"{label.lower()}"),
              "Money put in (gross, switches included) next to today's value, per group.",
              key="grouped")  # fmt: skip

sun = D.hierarchy_frame(bundle, fview, ["sebi_category", "fund"])
UI.show_chart(C.sunburst(sun), "Inner ring: SEBI category; outer ring: funds. Colour is gain on "
              "money invested (red below zero, blue above).", key="sunburst",
              table=D.split_display(D.split_frame(bundle, fview, "sebi_category")))  # fmt: skip
tree = D.hierarchy_frame(bundle, fview, ["amc", "fund"])
UI.show_chart(C.treemap(tree), "Boxes sized by current value, grouped by AMC. Colour is gain on "
              "money invested, centred on zero.", key="treemap",
              table=D.split_display(D.split_frame(bundle, fview, "amc")))  # fmt: skip
UI.show_chart(C.sankey(D.sankey_links(fview)),
              "How today's value flows from account to plan, asset class and AMC.", key="sankey",
              table=D.money_table(D.sankey_links(fview)))  # fmt: skip
st.subheader("Chart picker")
PICK_DIMS = [d for d in ("asset_class", "sebi_category", "user_category", "amc", "plan", "account",
                         "mode", "status") if d in dims]  # fmt: skip
CHART_LABELS = {"pie": "Pie", "donut": "Donut", "bar": "Bar", "treemap": "Treemap",
                "histogram": "Histogram (fund XIRR)"}  # fmt: skip
c1, c2, c3 = st.columns(3)
p_by = c1.selectbox("Group by", PICK_DIMS, format_func=lambda d: D.DIM_LABELS.get(d, d),
                    key="pick_by")  # fmt: skip
p_measure = c2.selectbox("Measure", list(V.MEASURES), format_func=lambda m: V.MEASURES[m][1],
                         key="pick_measure")  # fmt: skip
p_kind = c3.selectbox("Chart type", list(V.CHART_TYPES), format_func=CHART_LABELS.get,
                      key="pick_kind")  # fmt: skip
if st.button("Draw chart", key="pick_draw"):
    st.session_state["pick_drawn"] = True
if st.session_state.get("pick_drawn"):
    # Redraws from the cached bundle and the filtered view only; the analysis is not re-run.
    p_label = D.DIM_LABELS.get(p_by, p_by).lower()
    m_label = V.MEASURES[p_measure][1]
    if p_kind == "histogram":
        xr = D.fund_xirr_frame(bundle, fview)
        UI.show_chart(V.histogram(xr, "Filtered funds by XIRR"),
                      "Each bar counts the filtered funds in an XIRR range; the dashed line is "
                      "the median. Group by and Measure do not apply.", key="pick_chart")  # fmt: skip
        UI.show_table(money_frame(xr.rename(columns={"fund": "Fund", "xirr": "XIRR"}),
                                  rates=["XIRR"]))  # fmt: skip
    else:
        p_split = D.split_frame(bundle, fview, p_by)
        if p_kind == "treemap":
            h = D.hierarchy_frame(bundle, fview, [p_by, "fund"], D.PICK_VALUE[p_measure])
            fig = V.treemap(h, f"{m_label} by {p_label} and fund (colour = gain %)")
        else:
            build = {"pie": V.pie, "donut": V.donut, "bar": V.bar}[p_kind]
            fig = build(p_split, p_measure, f"{m_label} by {p_label}")
        UI.show_chart(fig, f"{m_label} of the filtered funds, grouped by {p_label}.",
                      key="pick_chart")  # fmt: skip
        UI.show_table(D.split_display(p_split))
UI.export_section(bundle, "allocation", group_by=by)
