"""Benchmark & Costs: your XIRR against index replays, Regular-plan cost leak, agent crosstab."""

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
from app.components.fmt import inr, money_frame, pct, pp

bundle = UI.require(UI.setup("Benchmark & Costs"), "benchmark")
fview = UI.filtered_view(bundle)
st.caption("Estimates from cached NAVs.")
if fview.empty:
    UI.no_data_message()
    UI.export_section(bundle, "benchmark")
    st.stop()

p = bundle.res.portfolio
vs = p.get("vs_nifty50") or {}
c = st.columns(3)
c[0].metric("Portfolio XIRR", pct(vs.get("portfolio_xirr")))
c[1].metric("Same flows in Nifty 50", pct(vs.get("bench_xirr")))
c[2].metric("Difference", pp(vs.get("alpha_pp")))

bench = D.bench_frame(bundle, fview)
shown = money_frame(bench, rates=["fund_xirr", "bench_xirr"])
shown["alpha_pp"] = bench["alpha_pp"].map(pp)
UI.show_chart(C.dumbbell_xirr(bench),
              "For each fund, its own purchases and redemptions replayed into an index fund of "
              "its category; the gap is the difference in XIRR.", key="dumbbell",
              table=shown.rename(columns={"name": "Fund", "fund_xirr": "Your XIRR",
                                          "bench_xirr": "Index replay XIRR",
                                          "alpha_pp": "Difference", "proxy": "Index"}))  # fmt: skip
if len(fview) == len(bundle.view):
    UI.show_chart(C.portfolio_vs_index_line(D.portfolio_area(bundle, fview)[["date", "value"]],
                                            D.portfolio_bench_series(bundle)),
                  "Your portfolio's value against the same external cash flows invested in the "
                  "Nifty 50 index fund.", key="pf_bench")  # fmt: skip
else:
    st.caption("The portfolio-against-index line is shown when no filter is set.")

st.subheader("Cost of Regular plans")
cost = D.cost_frame(bundle, fview)
c = st.columns(3)
c[0].metric("Regular plans", len(cost))
c[1].metric("Estimated leak so far", inr(cost["leak_so_far"].fillna(0).sum()))
c[2].metric("Estimated leak, next 10 years", inr(cost["leak_10y"].fillna(0).sum()))
UI.show_chart(C.leak_bar(cost),
              "What each Regular plan has cost so far compared with its Direct plan, the same "
              "cash flows replayed into both.", key="leak_bar",
              table=money_frame(cost, money=["leak_so_far", "leak_10y"],
                                rates=["annual_gap"]))  # fmt: skip
UI.show_chart(C.leak_projection_line(D.leak_path(bundle, fview)),
              "Cumulative difference over the next years at the assumed return, if today's "
              "value and SIPs stay in Regular plans.", key="leak_line")  # fmt: skip

st.subheader("Account and plan")
ct = D.agent_crosstab(bundle, fview)
UI.show_table(ct.reset_index().rename(columns={"account": "Account"}))
st.caption("Holdings per account (BM / KB) and plan (Direct / Regular).")
UI.export_section(bundle, "benchmark")
