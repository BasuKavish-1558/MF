"""Overview: headline figures, value over time, invested-to-value waterfall, top / bottom."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import pandas as pd
import streamlit as st

from app.components import charts as C
from app.components import data as D
from app.components import layout as UI
from app.components.fmt import inr, money_frame, pct

bundle = UI.require(UI.setup("Overview"), "overview")
fview = UI.filtered_view(bundle)
if fview.empty:
    UI.no_data_message()
    UI.export_section(bundle, "overview")
    st.stop()

t = D.totals(fview, bundle)
c = st.columns(6)
c[0].metric("Invested", inr(t["invested"]))
c[1].metric("Current value", inr(t["value"]))
c[2].metric("Total gain", inr(t["gain"]))
c[3].metric("Absolute return", pct(t["abs_return"]))
c[4].metric("XIRR", pct(t["xirr"]))
c[5].metric("TWR (annualised)", pct(t["twr"]))
st.caption(
    "Invested counts purchases and switches in; total gain = value + withdrawn − invested."
    + ("" if t["full"] else " TWR is shown for the whole portfolio only.")
)

area = D.portfolio_area(bundle, fview)
UI.show_chart(C.invested_vs_value_area(area),
              "Daily value of the model-valued funds against the money put in net of "
              "withdrawals." + ("" if t["full"] else " Shown when no filter is set."))  # fmt: skip
parts = D.waterfall_parts(fview)
UI.show_chart(C.waterfall(parts),
              "Money invested, minus money taken out, plus gains booked and gains on paper, "
              "equals today's value.",
              table=money_frame(pd.DataFrame(parts, columns=["step", "amount"]),
                                money=["amount"]))  # fmt: skip
tb = D.top_bottom_frame(fview, 5)
UI.show_chart(C.top_bottom_bar(tb), "The five largest and five smallest total gains in rupees.",
              table=money_frame(tb, money=["gain"]))  # fmt: skip
UI.export_section(bundle, "overview")
