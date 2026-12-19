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
from app.components import layout as UI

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
UI.export_section(bundle, "allocation", group_by=by)
