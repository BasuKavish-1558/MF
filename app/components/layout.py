"""Shared page scaffold (L7): page setup, sidebar, the bundle gate, charts, tables, export (L8).

No page shows a credential column: :func:`show_table` refuses a frame whose column names look
like one, and display frames are built from whitelisted columns in ``data.py``.
"""

from __future__ import annotations

from typing import Any

import pandas as pd
import plotly.graph_objects as go
import streamlit as st

from app.components import charts as C
from app.components import data as D
from app.components import exports as X
from app.components import loader as L
from app.components.exports import export_section
from app.components.filters import filter_holdings, render_sidebar_filters
from app.components.fmt import day, inr


def setup(title: str) -> D.Bundle | None:
    """Page config + the common sidebar; returns the cached bundle (or None)."""
    cfg = D.app_settings()
    st.set_page_config(page_title=f"{title} · {cfg['title']}", layout="wide")
    L.init_state()
    st.title(title)
    bundle = L.current_bundle()
    _sidebar_common(bundle)
    return bundle


def _sidebar_common(bundle: D.Bundle | None) -> None:
    sb = st.sidebar
    ss = st.session_state
    if ss.get(L.WB_NAME):
        sb.caption(f"Workbook: {ss[L.WB_NAME]}")
    choices = ["sheet", "latest"]
    current = ss.get(L.AS_ON, "sheet")
    if current not in choices:
        choices.append(str(current))
    labels = {"sheet": "Sheet date (NAVs as typed)", "latest": "Latest entered NAVs"}
    sb.selectbox("Value as on", choices, index=choices.index(current), key="_as_on_pick",
                 format_func=lambda x: labels.get(x, x),
                 on_change=lambda: ss.__setitem__(L.AS_ON, ss["_as_on_pick"]))  # fmt: skip
    if bundle is not None:
        sb.caption(f"As on {day(bundle.res.as_on)}")
        if sb.button("Refresh NAVs", help="Downloads NAV histories of matched schemes "
                     "(scheme codes only). The only network call the app makes."):  # fmt: skip
            with st.spinner("Downloading NAV histories…"):
                stats = L.refresh_navs()
            sb.caption(f"Downloaded {len(stats['downloaded'])}, failed {len(stats['failed'])}.")


def require(bundle: D.Bundle | None, page: str) -> D.Bundle:
    """Stop the page with a pointer to Home when no workbook is loaded (the export buttons
    show, disabled)."""
    if bundle is None:
        err = st.session_state.get(L.LOAD_ERROR)
        if err:
            st.error(err)
        st.info("Open a workbook on the Home page first.")
        link("Home.py", "Go to Home")
        export_section(None, page)
        st.stop()
    return bundle


def log_answer(question: str, answer: Any) -> None:
    """Keep a Q&A answer in the session for the AI Insights export (last 10)."""
    X.log_answer(question, answer)


def link(page: str, label: str) -> None:
    try:
        st.page_link(page, label=label)
    except Exception:  # noqa: BLE001 - page registry missing (e.g. a page run on its own)
        st.caption(label)


def filtered_view(bundle: D.Bundle) -> pd.DataFrame:
    """Sidebar filters -> the filtered view, with the one-line "Filtered: ..." caption."""
    spec = render_sidebar_filters(bundle.view)
    fview = filter_holdings(bundle.view, spec)
    value = pd.to_numeric(fview["current_value"], errors="coerce").fillna(0).sum()
    st.caption(f"Filtered: {len(fview)} of {len(bundle.view)} funds · {inr(value)} value")
    return fview


def no_data_message(message: str = C.NO_DATA) -> None:
    st.info(message)


def show_chart(fig: go.Figure, caption: str, table: pd.DataFrame | None = None,
               key: str | None = None) -> None:  # fmt: skip
    """A chart (or the "No data" text), its caption, and a table view twin."""
    if C.is_no_data(fig):
        meta = fig.layout.meta or {}
        title = fig.layout.title.text or ""
        st.info(f"{title}: {meta.get('message', C.NO_DATA)}" if title else C.NO_DATA)
        return
    cfg = D.app_settings()
    if not fig.layout.height:
        fig.update_layout(height=cfg["chart_height"])
    st.plotly_chart(fig, width="stretch", theme=None, key=key,
                    config={"displaylogo": False})  # fmt: skip
    st.caption(caption)
    if table is not None and len(table):
        with st.expander("Table view"):
            show_table(table)


def assert_safe_columns(df: pd.DataFrame) -> None:
    bad = [c for c in df.columns if D.CREDENTIAL_RE.search(str(c))]
    if bad:
        raise ValueError("refusing to display a credential-like column")


def show_table(df: pd.DataFrame, **kwargs: Any) -> Any:
    """``st.dataframe`` with the row cap and the credential-column guard."""
    assert_safe_columns(df)
    cap = int(D.app_settings()["max_table_rows"])
    if len(df) > cap:
        st.caption(f"Showing the first {cap} of {len(df)} rows.")
        df = df.head(cap)
    kwargs.setdefault("hide_index", True)
    kwargs.setdefault("width", "stretch")
    return st.dataframe(df, **kwargs)
