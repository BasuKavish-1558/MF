"""SIP Calendar: debits by day of month, monthly outflow, missed / duplicate markers, upcoming."""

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
from app.components.fmt import day, inr, money_frame

bundle = UI.require(UI.setup("SIP Calendar"), "sip_calendar")
fview = UI.filtered_view(bundle)
if fview.empty:
    UI.no_data_message()
    UI.export_section(bundle, "sip_calendar")
    st.stop()

cal = D.sip_calendar(bundle, fview)
markers = D.sip_markers(bundle, fview)
c = st.columns(3)
c[0].metric("Monthly SIP outflow", inr(bundle.res.portfolio.get("monthly_sip_outflow")))
c[1].metric("Missed instalments", int((markers["kind"] == "missed").sum()))
c[2].metric("Duplicate instalments", int((markers["kind"] == "duplicate").sum()))
UI.show_chart(C.calendar_heatmap(cal, markers),
              "Purchases by month and day of month (darker = more money). Crosses mark missed "
              "SIP instalments, diamonds mark duplicates.", key="calendar",
              table=money_frame(markers.drop(columns=["month", "day"]), dates=["date"]))  # fmt: skip
UI.show_chart(C.monthly_outflow_bar(D.monthly_outflow(cal)),
              "Total purchases per month.", key="outflow")  # fmt: skip

st.subheader(f"Upcoming debits (projected, sheet data ends {day(bundle.res.as_on)})")
up = D.upcoming_table(bundle, fview)
if up.empty:
    st.caption("No upcoming SIP debits in this selection.")
else:
    UI.show_table(money_frame(up, money=["Amount"], dates=["Date"]))
UI.export_section(bundle, "sip_calendar")
