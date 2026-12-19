"""AI Insights: Q&A, monthly summary, clustering, flag cards, cleanup proposals.

Works fully with AI off: templates, the deterministic summary and scikit-learn clustering.
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import streamlit as st

from ai.cleanup import apply_proposal, propose_exit_load_parses, propose_name_matches
from ai.facts import build_facts
from ai.privacy import assert_no_identifiers, preview_payload
from ai.provider import KEY_ENV, DisabledProvider, get_provider
from ai.qa import TEMPLATES, answer_question
from ai.summary import TITLES, monthly_summary
from app.components import charts as C
from app.components import data as D
from app.components import layout as UI
from app.components import loader as L

bundle = UI.require(UI.setup("AI Insights"), "ai_insights")
fview = UI.filtered_view(bundle)
res = bundle.res
provider = get_provider()
on = not isinstance(provider, DisabledProvider)
status = "AI on (Claude)" if on else f"AI off: add {KEY_ENV} to enable"
st.session_state[L.AI_STATUS] = status
(st.success if on else st.info)(status)
cr = D.clusters(bundle)

# ------------------------------------------------------------------ Q&A
st.subheader("Ask about your portfolio")
st.caption("Try: " + " · ".join(TEMPLATES))
question = st.text_input("Question", key="ai_question")
if st.button("Ask", key="ai_ask") and question.strip():
    ans = answer_question(question, res, provider, ctx=D.tool_context(bundle, cr))
    UI.log_answer(question, ans)  # kept for the export (only if "Include AI answers")
    st.markdown(ans.text)
    st.caption(f"Source: {ans.source} · {'verified' if ans.verified else 'not verified'}"
               + (f" · {ans.note}" if ans.note else ""))  # fmt: skip
    with st.expander("Tool trace"):
        st.json(ans.tool_trace or [])
if st.button("Preview payload", key="ai_preview"):
    text = preview_payload(build_facts(res, "full"))
    assert_no_identifiers(text, res)
    st.caption(f"This is exactly what would be sent ({len(text.encode('utf-8')):,} bytes); "
               "nothing is sent while AI is off.")  # fmt: skip
    st.code(text, language="json")

# ------------------------------------------------------------------ summary
st.subheader("Monthly summary")
month = st.text_input("Month (YYYY-MM)", value=f"{res.as_on:%Y-%m}", key="ai_month")
if st.button("Generate monthly summary", key="ai_summary"):
    s = monthly_summary(res, provider, month=month.strip() or None,
                        open_issues=len(bundle.validation.pending))  # fmt: skip
    for k, text in s.sections.items():
        st.markdown(f"**{TITLES[k]}**")
        st.markdown(text)
    st.caption(f"Source: {s.source} · {'verified' if s.verified else 'not verified'}")
    st.caption(s.text.splitlines()[-1])

# ------------------------------------------------------------------ clustering
st.subheader("Fund groups (clustering)")
if fview.empty:
    UI.no_data_message()
elif not cr.labels:
    st.info("Clustering needs more funds with risk figures. " + " ".join(cr.notes))
else:
    sil = "—" if cr.silhouette is None else f"{cr.silhouette:.2f}"
    st.caption(f"{cr.n_clusters} groups over {len(cr.labels)} funds (silhouette {sil}); "
               f"features: {', '.join(cr.features_used)}.")  # fmt: skip
    for note in cr.notes:
        st.caption(f"Note: {note}")
    table = D.cluster_table(bundle, cr, fview)
    UI.show_chart(
        C.cluster_scatter(D.cluster_points(cr, fview), cr.labels, bundle.names),
        "Funds placed by their return and risk figures (two main components); colour is the group.",
        key="cluster_scatter",
        table=table,
    )
    corr = D.named_corr(bundle, cr, fview)
    UI.show_chart(C.corr_heatmap(corr), "How similarly fund NAVs move day to day (1 = in step, "
                  "0 = unrelated).", key="corr")  # fmt: skip
    full = cr.correlation_matrix
    UI.show_chart(C.dendrogram(cr.linkage_matrix, [bundle.names.get(k, "Fund")
                                                   for k in full.columns]),
                  "Funds joined early move together; the longer the branch, the less alike.",
                  key="dendro")  # fmt: skip
    UI.show_table(table)

# ------------------------------------------------------------------ flags
st.subheader("Flags")
cards = D.flag_cards(bundle, fview, ("UNDERPERFORMER", "REDUNDANT_CATEGORY"))
if cards.empty:
    st.caption("No underperformer or redundant-category flags in this selection.")
for f in cards.to_dict("records"):
    st.markdown(f"**{f['code']}** · {f['fund']}: {D.scrub(f['title'], bundle)}. "
                f"{D.scrub(f['detail'], bundle)}")  # fmt: skip

# ------------------------------------------------------------------ cleanup
st.subheader("Cleanup proposals")
st.caption("AI proposes, you apply. Nothing changes until you tick the box and press Apply.")
props = propose_name_matches(bundle.matches, D.scheme_master(bundle), provider if on else None,
                             names=bundle.names, identifiers=res)  # fmt: skip
if on:
    unread = res.warnings.loc[res.warnings["code"] == "EXIT_LOAD_UNPARSED", "fund_key"]
    hold = res.holdings.set_index("fund_key")
    texts = [(k, str(hold.at[k, "exit_load_text"])) for k in unread if k in hold.index]
    props += propose_exit_load_parses(texts, provider, res)
if not props:
    st.caption("No proposals: every holding is matched"
               + ("" if on else " (exit-load proposals need AI on)") + ".")  # fmt: skip
for p in props:
    target = p.candidate_name or "exit-load rule"
    st.markdown(f"**{bundle.names.get(p.fund_key, 'Fund')}** → {target} ({p.source}): "
                f"{D.scrub(p.reason, bundle)}")  # fmt: skip
    ok = st.checkbox("I have checked this proposal", key=f"confirm_{p.proposal_id}")
    if st.button("Apply", key=f"apply_{p.proposal_id}", disabled=not ok):
        apply_proposal(p)
        st.success("Applied to the AI overrides file.")
UI.export_section(bundle, "ai_insights")
