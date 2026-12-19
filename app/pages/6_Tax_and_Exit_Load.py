"""Tax & Exit Load: realised gains by FY, exemption headroom, exit-load windows, ELSS lock-in."""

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
from app.components.fmt import inr, money_frame

bundle = UI.require(UI.setup("Tax & Exit Load"), "tax")
fview = UI.filtered_view(bundle)
BANNER = f"Estimates under config/tax_rules.yaml {bundle.res.rules_version}. Not tax advice."
st.warning(BANNER)
if fview.empty:
    UI.no_data_message()
    UI.export_section(bundle, "tax", fy_choices=D.tax_years(bundle))
    st.stop()

years = D.tax_years(bundle)
tabs = st.tabs([f"FY {fy}" for fy in years]) if years else []
for fy, tab in zip(years, tabs, strict=True):
    with tab:
        t = bundle.res.tax_realised[fy]
        c = st.columns(4)
        c[0].metric("Short-term gain", inr(t["stcg"]))
        c[1].metric("Long-term gain", inr(t["ltcg"]))
        c[2].metric("Exemption used", inr(t["exemption_used"]))
        c[3].metric("Estimated tax", inr(t["est_tax"]))
        st.caption(BANNER)
        rows = D.realised_by_fund(bundle, fview, fy)
        UI.show_chart(C.stacked_stcg_ltcg(rows, f"Realised gains in FY {fy}, by fund"),
                      "Gains booked on redemptions in the year, split by holding period "
                      "(first in, first out).", key=f"stacked_{fy}",
                      table=money_frame(rows, money=["stcg", "ltcg"]))  # fmt: skip

st.subheader("Unrealised gains if sold at the sheet date")
u = bundle.res.tax_unrealised
c = st.columns(3)
c[0].metric("Short-term gain", inr(u["st_gain"]))
c[1].metric("Long-term gain", inr(u["lt_gain"]))
c[2].metric("Estimated tax", inr(u["est_tax"]))
st.caption(BANNER)

st.subheader("Long-term gain exemption")
UI.show_chart(C.headroom_gauge(bundle.res.harvest),
              f"Equity long-term gains booked in FY {bundle.res.harvest.get('fy')} against the "
              f"yearly exemption; headroom {inr(bundle.res.harvest.get('headroom'))} "
              f"({bundle.res.harvest.get('label')}).", key="gauge")  # fmt: skip
st.caption(BANNER)

st.subheader("Exit load")
UI.show_chart(C.exit_load_gantt(D.gantt_frame(bundle, fview)),
              "Each bar is an open lot still under an exit load; it ends on the date the load "
              "no longer applies.", key="gantt")  # fmt: skip

st.subheader("ELSS lock-in")
elss = D.elss_table(bundle, fview)
if elss.empty:
    st.caption("No ELSS lots in this selection.")
else:
    UI.show_table(money_frame(elss, money=["Locked value"], dates=["Bought", "Unlocks"]))
    st.caption("ELSS units are locked for three years from each purchase.")
UI.export_section(bundle, "tax", fy_choices=years)
