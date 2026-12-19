"""Fund Detail: one fund's figures, ledger, lots, NAV chart, benchmark, SIP, exit load, flags."""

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
from app.components.fmt import day, days_text, inr, mask_folio, money_frame, num, pct

bundle = UI.require(UI.setup("Fund Detail"), "fund_detail")
fview = UI.filtered_view(bundle)
if fview.empty:
    UI.no_data_message()
    UI.export_section(bundle, "fund_detail")
    st.stop()

keys = list(fview.sort_values("display_name", kind="stable")["fund_key"])
current = st.session_state.get(L.SELECTED)
key = st.selectbox("Fund", keys, index=keys.index(current) if current in keys else 0,
                   format_func=lambda k: bundle.names.get(k, "Fund"), key="detail_pick")  # fmt: skip
st.session_state[L.SELECTED] = key
h = D.holding_row(bundle, key)

st.subheader(h["display_name"])
st.markdown(
    f"**Category:** {h.get('sebi_category') or '—'} · **Type:** {h.get('user_category') or '—'} · "
    f"**AMC:** {h.get('amc') or '—'} · **Plan:** {h.get('plan') or '—'} · "
    f"**Account:** {h.get('account') or '—'} · **Status:** {h.get('status')} · "
    f"**Folio:** {mask_folio(h.get('folio'))}"
)
c = st.columns(4)
c[0].metric("Invested", inr(h["invested_gross"]))
c[1].metric("Current value", inr(h["current_value"]))
c[2].metric("Total gain", inr(h["total_gain"]))
c[3].metric("Units held", num(h["units_held"], 3))
c = st.columns(4)
c[0].metric("XIRR", pct(h["xirr"]))
c[1].metric("CAGR (single purchase)", pct(h["cagr_lumpsum"]))
c[2].metric("Absolute return", pct(h["abs_return"]))
c[3].metric("Holding period", days_text(h["holding_days"]))
if h.get("xirr_flag") == "annualised_short":
    st.caption("XIRR is annualised over less than a year of holding; short periods swing widely.")
elif h.get("xirr_flag") not in (None, "ok"):
    st.caption(f"XIRR note: {h.get('xirr_flag')}.")
c = st.columns(4)
c[0].metric("Volatility", pct(h["volatility"]))
c[1].metric("Max drawdown", pct(h["max_drawdown"]))
c[2].metric("Sharpe", num(h["sharpe"]))
c[3].metric("Beta", num(h["beta"]))

st.subheader("Ledger")
ledger = D.fund_ledger(bundle, key)
if ledger.empty:
    st.info("No transactions for this fund.")
else:
    shown = money_frame(ledger, money=["amount", "value_now"], dates=["date"], decimals=2)
    for col in ("nav", "avg_nav"):
        shown[col] = ledger[col].map(lambda v: num(v, 4))
    for col in ("units", "running_units"):
        shown[col] = ledger[col].map(lambda v: num(v, 3))
    UI.show_table(shown.rename(columns={
        "date": "Date", "type": "Type", "amount": "Amount", "nav": "NAV", "units": "Units",
        "running_units": "Units after", "avg_nav": "Average cost NAV",
        "value_now": "Value at today's NAV"}))  # fmt: skip
    st.caption("Amounts: negative = money invested, positive = money received. Units are derived "
               "from the amount and the NAV used (stamp duty applied from July 2020).")  # fmt: skip

st.subheader("Lots (first in, first out)")
lots = D.fund_lots(bundle, key)
if lots.empty:
    st.info("No lots.")
else:
    lshown = money_frame(lots, money=["cost", "remaining_cost"], dates=["open_date"], decimals=2)
    for col in ("units", "remaining_units"):
        lshown[col] = lots[col].map(lambda v: num(v, 3))
    lshown["nav"] = lots["nav"].map(lambda v: num(v, 4))
    UI.show_table(lshown.rename(columns={
        "open_date": "Opened", "units": "Units bought", "cost": "Cost", "nav": "NAV",
        "remaining_units": "Units left", "remaining_cost": "Cost left", "source": "From"}))  # fmt: skip
    st.caption(f"{len(lots)} lot(s); {int((lots['remaining_units'] > 1e-9).sum())} still open.")

UI.show_chart(C.nav_with_markers(D.fund_nav(bundle, key), D.fund_trades(bundle, key)),
              "Daily NAV from the cached history; triangles mark your purchases (up) and "
              "redemptions (down) at the NAV used.", key="nav_chart")  # fmt: skip
series = D.fund_series(bundle, key)
UI.show_chart(C.invested_vs_value_area(series, "This fund: value and net invested"),
              "Value of the units you held each day against the money put in, net of "
              "withdrawals.", key="fund_area")  # fmt: skip
UI.show_chart(C.portfolio_vs_index_line(series, D.fund_bench_series(bundle, key),
                                        "This fund against its index replay"),
              "The same purchases and redemptions replayed into the category's index fund "
              "(estimate from cached NAVs).", key="fund_bench")  # fmt: skip

st.subheader("SIP health")
sip = D.sip_health(bundle, key)
if sip is None:
    st.caption("Not a SIP holding.")
else:
    c = st.columns(5)
    c[0].metric("SIP amount", inr(sip["sip_amount"]))
    c[1].metric("Expected instalments", int(sip["n_expected"]))
    c[2].metric("Missed", int(sip["missed"]))
    c[3].metric("Extra", int(sip["extra"]))
    c[4].metric("Amount changed", int(sip["amount_changed"]))

st.subheader("Exit load")
el = D.exit_load_status(bundle, key)
c = st.columns(3)
c[0].metric("Load if sold today", pct(el["rate"]))
c[1].metric("Exit load in ₹ if sold today", inr(el["load_value"]))
c[2].metric("Free of load from", day(el["free_date"]))
if h.get("exit_load_text"):
    st.caption(f"Rule on the sheet: {D.scrub(h['exit_load_text'], bundle)}")
elss = D.elss_status(bundle, key)
if len(elss):
    st.subheader("ELSS lock-in")
    locked = float(elss["locked_value"].fillna(0).sum())
    nxt = min((d for d in elss["unlock_date"] if d is not None), default=None)
    c = st.columns(2)
    c[0].metric("Locked value", inr(locked))
    c[1].metric("Next unlock", day(nxt))

st.subheader("Flags")
flags = D.fund_flags(bundle, key)
if flags.empty:
    st.caption("No flags for this fund.")
for f in flags.to_dict("records"):
    st.markdown(f"**{f['code']}**: {D.scrub(f['title'], bundle)}. {D.scrub(f['detail'], bundle)}")
UI.export_section(bundle, "fund_detail", fund_key=key)
