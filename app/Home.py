"""Home: open a workbook, data health (L1 ingestion, L2 issues, L3 matches, L4 model)."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import streamlit as st

from app.components import charts as C
from app.components import data as D
from app.components import layout as UI
from app.components import loader as L
from app.components.fmt import day
from ingest.pipeline import IngestError

bundle = UI.setup("Import & data health")

# ------------------------------------------------------------------ source
st.subheader("Open your workbook")
kind = st.radio("Source", ["Upload a file", "Local path", "Google Sheets link"], horizontal=True,
                key="source_kind")  # fmt: skip
if kind == "Upload a file":
    up = st.file_uploader("Workbook (.xlsx, .xls or .csv)", type=["xlsx", "xls", "csv"])
    keep = st.checkbox("Keep a local copy (saved under data/uploads, git-ignored)", value=False)
    if up is not None and st.button("Open upload"):
        if up.name.lower().endswith(".xls"):
            st.error("Please save the file as .xlsx and upload it again.")
        else:
            L.register_upload(up.name, up.getvalue(), keep_copy=keep)
            st.rerun()
elif kind == "Local path":
    text = st.text_input("Path to the workbook (outside this project folder)", key="path_text")
    if st.button("Open path"):
        path, err = D.check_local_path(text)
        if err:
            st.error(err)
        else:
            L.register_path(path)
            st.rerun()
else:
    url = st.text_input("Google Sheets link (shared as 'anyone with the link')", key="gsheet")
    st.caption("The sheet is downloaded only when you press the button.")
    if st.button("Read sheet") and url.strip():
        try:
            L.register_gsheet(url.strip())
            st.rerun()
        except IngestError as exc:
            st.error(f"The sheet could not be read: {exc}")

if bundle is None:
    err = st.session_state.get(L.LOAD_ERROR)
    if err:
        st.error(err)
    st.info("No workbook open yet. Upload one, or give a local path.")
    UI.export_section(None, "home")
    st.stop()

# ------------------------------------------------------------------ health tiles
h = D.health_counts(bundle)
st.subheader("Data health")
st.info(f"Login columns were detected and dropped on read: {h['credential_columns']} columns.")
c = st.columns(4)
c[0].metric("Holdings read", h["holdings_read"])
c[1].metric("Rows read", h["rows_read"])
c[2].metric("Rows kept", h["rows_kept"])
c[3].metric("Rows fixed (parse notes)", h["rows_fixed"])
c = st.columns(4)
c[0].metric("Issues", h["issues"])
c[1].metric("Errors", h["errors"])
c[2].metric("Warnings", h["warnings"])
c[3].metric("Info", h["infos"])
c = st.columns(5)
c[0].metric("Matched", h["matched"])
c[1].metric("Needs confirmation", h["needs_confirmation"])
c[2].metric("Unmatched", h["unmatched"])
c[3].metric("Holdings in model", h["in_model"])
c[4].metric("As on", day(h["as_on"]))
for w in bundle.ingest_warnings:
    st.caption(f"Note: {D.scrub(w, bundle)}")

# ------------------------------------------------------------------ issues
st.subheader("Data issues (L2)")
issues_all = D.issues_frame(bundle)
UI.show_chart(C.issues_bar(issues_all), "Count of detected data issues per code, by severity.")
f1, f2 = st.columns(2)
sev = f1.multiselect("Severity", ["ERROR", "WARNING", "INFO"], key="issue_sev")
codes = f2.multiselect("Code", sorted(issues_all["code"].unique()), key="issue_code")
issues = D.issues_frame(bundle, sev or None, codes or None)
if issues.empty:
    st.info("No issues for this selection.")
else:
    UI.show_table(issues)
    pick = st.selectbox(
        "Issue",
        list(issues["issue_id"]),
        key="issue_pick",
        format_func=lambda i: f"{i} · {issues.set_index('issue_id').at[i, 'code']}",
    )
    a, r = st.columns(2)
    decision = (
        "accept" if a.button("Accept fix") else ("reject" if r.button("Reject fix") else None)
    )
    if decision:
        from quality.overrides import set_decision

        set_decision(st.session_state[L.OVERRIDES], pick, decision)
        st.success(f"Recorded: {decision} for {pick}.")
        st.rerun()
    st.caption(
        f"Decisions are saved to the L2 overrides file ({Path(st.session_state[L.OVERRIDES]).name})."
    )

# ------------------------------------------------------------------ matches
st.subheader("Scheme matches (L3)")
review = D.match_review(bundle)
UI.show_table(review)
keys = list(bundle.matches["fund_key"])
open_keys = [k for k, s in zip(keys, bundle.matches["status"], strict=True) if s != "MATCHED"]
fund = st.selectbox("Set the scheme for a fund", open_keys or keys, key="match_fund",
                    format_func=lambda k: bundle.names.get(k, "Fund"))  # fmt: skip
cands = D.candidates_of(bundle, fund) if fund else []
if cands:
    labels = [f"{x.get('scheme_name')} · name {x.get('name_score')} · NAV error "
              f"{'—' if x.get('mape') is None else f'{100 * float(x['mape']):.2f}%'}"
              for x in cands]  # fmt: skip
    idx = st.selectbox("Candidate", range(len(cands)), format_func=lambda i: labels[i],
                       key="match_cand")  # fmt: skip
    if st.button("Set match"):
        from refdata.db import connect
        from refdata.matcher import set_match

        conn = connect(st.session_state.get(L.DB_PATH))
        try:
            set_match(fund, str(cands[idx]["code"]), conn)
        finally:
            conn.close()
        L.clear_cache()
        st.success("Match saved; the analysis will refresh.")
        st.rerun()
else:
    st.caption("No candidates to choose from for this fund.")

UI.export_section(bundle, "home")
