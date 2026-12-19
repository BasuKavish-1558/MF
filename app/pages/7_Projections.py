"""Projections: SIP future value, required SIP for a goal, scenario fan (estimates only)."""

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
from app.components.fmt import inr

bundle = UI.require(UI.setup("Projections"), "projections")
fview = UI.filtered_view(bundle)
st.warning("Projections are estimates, not predictions.")
if fview.empty:
    UI.no_data_message()
    UI.export_section(bundle, "projections")
    st.stop()

c = st.columns(5)
sip = c[0].number_input("Monthly SIP (₹)", min_value=0.0, value=10000.0, step=500.0, key="pj_sip")
years = c[1].number_input("Years", min_value=1, max_value=40, value=10, step=1, key="pj_years")
rate = c[2].number_input("Return a year (%)", min_value=0.0, max_value=30.0, value=12.0,
                         step=0.5, key="pj_rate")  # fmt: skip
step_up = c[3].number_input("Yearly step-up (%)", min_value=0.0, max_value=50.0, value=0.0,
                            step=1.0, key="pj_step")  # fmt: skip
goal = c[4].number_input("Goal (₹)", min_value=0.0, value=5000000.0, step=100000.0, key="pj_goal")
inputs = {"sip": sip, "years": int(years), "rate": rate, "step_up": step_up, "goal": goal}

if sip <= 0 or not 1 <= int(years) <= 40:
    st.error("Enter a monthly SIP above ₹0 and between 1 and 40 years.")
    UI.export_section(bundle, "projections", projection=inputs)
    st.stop()

fv, need = D.sip_projection(sip, rate / 100, int(years), step_up / 100, goal)
c = st.columns(2)
c[0].metric("Future value of the SIP", inr(fv))
c[1].metric("Monthly SIP needed for the goal", inr(need))
st.caption(f"Monthly SIP of {inr(sip)} for {int(years)} years at {rate:.2f}% a year "
           f"(instalments at the start of each month). Estimates only.")  # fmt: skip

paths, hist = D.scenario_paths(bundle, fview, sip, int(years), step_up / 100)
UI.show_chart(C.scenario_fan(paths),
              f"Today's value ({inr(hist['value'])}) plus the SIP, grown at fixed rates and at the "
              f"portfolio's past 3-year returns (from past returns, not a prediction).",
              key="fan")  # fmt: skip
UI.export_section(bundle, "projections", projection=inputs)
