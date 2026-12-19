"""Fund Explorer: every fund in a sortable table with a NAV sparkline, flags and a bubble chart."""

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
from app.components import loader as L

bundle = UI.require(UI.setup("Fund Explorer"), "explorer")
fview = UI.filtered_view(bundle)
if fview.empty:
    UI.no_data_message()
    UI.export_section(bundle, "explorer")
    st.stop()

sort = st.selectbox("Sort by", list(D.SORTS), key="explorer_sort")
table, keys = D.explorer_rows(bundle, fview, sort)
st.caption("Click a row to open the fund. Money in ₹, rates in % (XIRR annualised).")
cfg = {"NAV, last year": st.column_config.LineChartColumn("NAV, last year", width="small"),
       "Fund": st.column_config.TextColumn("Fund", width="large")}  # fmt: skip
event = UI.show_table(table, column_config=cfg, on_select="rerun",
                      selection_mode="single-row", key="explorer_table")  # fmt: skip
rows = []
try:
    rows = list(event.selection.rows)
except AttributeError:  # selection API unavailable: the selectbox below is the fallback
    rows = []
if rows and rows[0] < len(keys) and st.session_state.get("_explorer_rows") != rows:
    # a new row click wins over the fund box below (which keeps its own state otherwise)
    st.session_state[L.SELECTED] = keys[rows[0]]
    st.session_state["explorer_pick"] = keys[rows[0]]
st.session_state["_explorer_rows"] = rows

current = st.session_state.get(L.SELECTED)
pick = st.selectbox("Fund", keys, index=keys.index(current) if current in keys else 0,
                    format_func=lambda k: bundle.names.get(k, "Fund"), key="explorer_pick")  # fmt: skip
st.session_state[L.SELECTED] = pick
UI.link("pages/3_Fund_Detail.py", f"Open {bundle.names.get(pick, 'the fund')} in Fund Detail")

UI.show_chart(C.xirr_vs_vol_bubble(D.bubble_frame(fview)),
              "Each bubble is a fund with return and risk figures: higher is better return, "
              "further right is a bumpier ride. Bubble area follows current value.")  # fmt: skip
UI.export_section(bundle, "explorer", sort=sort)
