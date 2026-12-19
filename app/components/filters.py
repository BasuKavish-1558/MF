"""Sidebar filters (L7) -> ``analytics.allocation.FilterSpec``.

Widget values are mirrored into ``st.session_state["filters"]`` (a plain dict) so they survive
page switches; the returned spec is what pages pass to ``apply_filters``. Changing a filter
only re-filters the cached view; it never re-runs ingestion or analysis.
"""

from __future__ import annotations

from datetime import date
from typing import Any

import pandas as pd
import streamlit as st

from analytics.allocation import FilterSpec, apply_filters
from app.components import data as D
from app.components.loader import FILTERS

DEFAULTS: dict[str, Any] = {"amc": [], "user_category": "All", "sebi_category": "All",
                            "plan": "All", "account": "All", "mode": "All", "status": "All",
                            "profit": "All", "xirr_pct": None, "dates": None, "text": ""}  # fmt: skip
_W = "_f_"  # widget key prefix


def _seed(name: str, value: Any) -> None:
    if _W + name not in st.session_state:
        st.session_state[_W + name] = value


def reset_filters() -> None:
    st.session_state[FILTERS] = {}
    for k in list(st.session_state.keys()):
        if str(k).startswith(_W):
            del st.session_state[k]


def _slider_range(lo: float, hi: float) -> tuple[float, float]:
    """The XIRR slider's ends: the data range widened to whole percent."""
    return float(int(lo) - 1), float(int(hi) + 1)


def options(holdings_df: pd.DataFrame) -> dict[str, Any]:
    """Filter choices with the XIRR range the slider actually offers."""
    opts = D.filter_options(holdings_df)
    lo, hi = opts["xirr_pct"]
    if hi > lo:
        opts = {**opts, "xirr_pct": _slider_range(lo, hi)}
    return opts


def current_spec(holdings_df: pd.DataFrame) -> FilterSpec:
    """The FilterSpec of the saved filter values: what :func:`render_sidebar_filters` returned
    on this run (the export buttons use it; no widget is drawn)."""
    values = {**DEFAULTS, **(st.session_state.get(FILTERS) or {})}
    return D.spec_from_values(values, options(holdings_df))


def render_sidebar_filters(holdings_df: pd.DataFrame) -> FilterSpec:
    """Draw the filters for ``holdings_df`` (the unfiltered view) and return the FilterSpec."""
    opts = D.filter_options(holdings_df)
    saved: dict[str, Any] = {**DEFAULTS, **(st.session_state.get(FILTERS) or {})}
    sb = st.sidebar
    sb.subheader("Filters")
    if sb.button("Reset filters", key="reset_filters"):
        reset_filters()
        saved = dict(DEFAULTS)

    _seed("amc", [a for a in saved["amc"] if a in opts["amc"]])
    sb.multiselect("AMC", opts["amc"], key=_W + "amc")
    for name, label in (
        ("user_category", "Type (your category)"),
        ("sebi_category", "SEBI category"),
        ("plan", "Plan"),
        ("account", "Account"),
        ("mode", "Mode"),
        ("status", "Status"),
    ):
        choices = ["All", *opts[name]]
        _seed(name, saved[name] if saved[name] in choices else "All")
        sb.selectbox(label, choices, key=_W + name)
    _seed("profit", saved["profit"] if saved["profit"] in ("All", "Gain", "Loss") else "All")
    sb.radio("Profit / loss", ["All", "Gain", "Loss"], key=_W + "profit", horizontal=True)

    lo, hi = opts["xirr_pct"]
    if hi > lo:
        lo_r, hi_r = _slider_range(lo, hi)
        rng = saved["xirr_pct"] or (lo_r, hi_r)
        _seed("xirr_pct", (max(lo_r, float(rng[0])), min(hi_r, float(rng[1]))))
        sb.slider("XIRR range (%)", lo_r, hi_r, key=_W + "xirr_pct", step=0.5)
        opts = {**opts, "xirr_pct": (lo_r, hi_r)}
    if opts["dates"]:
        first, last = opts["dates"]
        _seed("dates", tuple(saved["dates"]) if saved["dates"] else (first, last))
        sb.date_input("Invested between", min_value=first, max_value=max(last, date.today()),
                      key=_W + "dates", format="DD/MM/YYYY")  # fmt: skip
    _seed("text", saved["text"])
    sb.text_input("Search fund name", key=_W + "text")

    values = {k: st.session_state.get(_W + k, DEFAULTS[k]) for k in DEFAULTS}
    st.session_state[FILTERS] = values
    return D.spec_from_values(values, opts)


def filter_holdings(view: pd.DataFrame, spec: FilterSpec) -> pd.DataFrame:
    """``apply_filters`` with the name-only text search (fund keys embed the folio)."""
    if spec.text:
        return D.filtered(view, spec)
    return apply_filters(view, spec)
