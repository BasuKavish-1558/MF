"""Distribution figures for the Allocation page's chart picker. Plotly and pandas only.

Each builder takes the L5 numbers as they are (``analytics.allocation.split`` rows renamed to
``group``, ``analytics.allocation.hierarchy`` nodes, or the per-fund XIRR of ``fund_metrics``)
and returns a ``go.Figure``; empty input gives the "No data for this filter" figure. No maths
beyond folding small slices into "Other" and the median line of the histogram.
"""

from __future__ import annotations

import pandas as pd
import plotly.graph_objects as go

from viz import palette as P
from viz.charts import _colour_map, _money_axis, _style, no_data, short_labels
from viz.fmt import inr, pct

# Picker measure -> (split column, label, kind). ``total_gain`` is the split's ``gain``.
MEASURES: dict[str, tuple[str, str, str]] = {
    "current_value": ("current_value", "Current value", "money"),
    "invested": ("invested", "Invested", "money"),
    "total_gain": ("gain", "Total gain", "money"),
    "weight": ("weight", "Weight", "rate"),
}
CHART_TYPES = ("pie", "donut", "bar", "treemap", "histogram")
PIE_SLICES = 8
LONG_LABEL = 14
NEGATIVE_NOTE = "A pie cannot show negative values; pick the bar chart for this measure."


def _fmt(kind: str, v: float) -> str:
    return pct(v) if kind == "rate" else inr(v)


def _values(split: pd.DataFrame, measure: str) -> tuple[pd.DataFrame, str, str]:
    col, label, kind = MEASURES[measure]
    df = pd.DataFrame({"group": split["group"].astype(str),
                       "v": pd.to_numeric(split[col], errors="coerce").fillna(0.0)})  # fmt: skip
    return df, label, kind


def _pie(split: pd.DataFrame, measure: str, title: str, hole: float) -> go.Figure:
    if split is None or len(split) == 0:
        return no_data(title)
    df, label, kind = _values(split, measure)
    if (df["v"] < 0).any():
        return no_data(title, NEGATIVE_NOTE)
    df = df[df["v"] > 0].sort_values("v", ascending=False, kind="stable")
    if df.empty:
        return no_data(title)
    if len(df) > PIE_SLICES:
        rest = float(df["v"].iloc[PIE_SLICES:].sum())
        df = pd.concat([df.head(PIE_SLICES), pd.DataFrame({"group": ["Other"], "v": [rest]})])
    colours = _colour_map(list(df["group"]))
    total = float(df["v"].sum())
    fig = go.Figure(go.Pie(
        labels=list(df["group"]), values=list(df["v"]), hole=hole, sort=False,
        marker={"colors": [colours[g] for g in df["group"]],
                "line": {"color": P.SURFACE, "width": 2}},
        customdata=[[_fmt(kind, v), pct(v / total)] for v in df["v"]], textinfo="percent",
        hovertemplate=f"%{{label}}<br>{label} %{{customdata[0]}} (%{{customdata[1]}})"
                      "<extra></extra>",
    ))  # fmt: skip
    _style(fig, title)
    return fig


def pie(split: pd.DataFrame, measure: str = "current_value", title: str = "Share by group"
        ) -> go.Figure:  # fmt: skip
    """split: DataFrame[group, <measure column>]; the 8 largest slices, the rest as Other."""
    return _pie(split, measure, title, 0.0)


def donut(split: pd.DataFrame, measure: str = "current_value", title: str = "Share by group"
          ) -> go.Figure:  # fmt: skip
    """As :func:`pie`, with a hole."""
    return _pie(split, measure, title, 0.55)


def bar(split: pd.DataFrame, measure: str = "current_value", title: str = "Value by group"
        ) -> go.Figure:  # fmt: skip
    """One bar per group, largest first; horizontal when a label is long. Negative values
    (losses) take the diverging red."""
    if split is None or len(split) == 0:
        return no_data(title)
    df, label, kind = _values(split, measure)
    df = df.sort_values("v", ascending=False, kind="stable")
    names = short_labels(df["group"], 40)
    horizontal = max(len(n) for n in names) > LONG_LABEL
    colours = [P.DIVERGING_NEG if v < 0 else P.slot(0) for v in df["v"]]
    text = [_fmt(kind, v) for v in df["v"]]
    common = {"marker_color": colours, "customdata": text, "name": label,
              "hovertemplate": f"%{{{'y' if horizontal else 'x'}}}<br>{label} %{{customdata}}"
                               "<extra></extra>"}  # fmt: skip
    if horizontal:
        fig = go.Figure(go.Bar(x=list(df["v"]), y=names, orientation="h", **common))
        _style(fig, title, height=max(320, 60 + 32 * len(df)), legend=False)
        fig.update_yaxes(autorange="reversed")
    else:
        fig = go.Figure(go.Bar(x=names, y=list(df["v"]), **common))
        _style(fig, title, legend=False)
    axis = "x" if horizontal else "y"
    if kind == "rate":
        (fig.update_xaxes if horizontal else fig.update_yaxes)(tickformat=".0%")
    else:
        _money_axis(fig, df["v"], axis=axis)
    return fig


def treemap(hierarchy: pd.DataFrame, title: str = "Value by group and fund (colour = gain %)"
            ) -> go.Figure:  # fmt: skip
    """hierarchy: DataFrame[ids, labels, parents, value, color_value] (L5). Sized by value,
    diverging colour on gain / invested centred on 0. Negative sizes cannot be drawn."""
    if hierarchy is None or len(hierarchy) == 0:
        return no_data(title)
    values = pd.to_numeric(hierarchy["value"], errors="coerce").fillna(0.0)
    if (values < 0).any():
        return no_data(title, "A treemap cannot size boxes by negative values; pick the bar "
                              "chart for this measure.")  # fmt: skip
    if float(values.sum()) <= 0:
        return no_data(title)
    cv = pd.to_numeric(hierarchy["color_value"], errors="coerce")
    lim = max(float(cv.abs().max()) if cv.notna().any() else 0.1, 0.01)
    fig = go.Figure(go.Treemap(
        ids=hierarchy["ids"], labels=hierarchy["labels"], parents=hierarchy["parents"],
        values=values, branchvalues="total",
        customdata=[[inr(v), pct(c)] for v, c in zip(values, cv, strict=True)],
        hovertemplate="%{label}<br>Value %{customdata[0]}<br>Gain on invested "
                      "%{customdata[1]}<extra></extra>",
        marker={"colors": cv.fillna(0).tolist(), "colorscale": P.DIVERGING_SCALE, "cmid": 0.0,
                "cmin": -lim, "cmax": lim, "line": {"color": P.SURFACE, "width": 2},
                "colorbar": {"title": {"text": "Gain %"}, "tickformat": ".0%"}},
    ))  # fmt: skip
    _style(fig, title, height=520, legend=False)
    return fig


def histogram(fund_xirr: pd.DataFrame, title: str = "Funds by XIRR") -> go.Figure:
    """fund_xirr: DataFrame[xirr] (decimals, one row per fund; missing rates skipped). A dashed
    line marks the median."""
    if fund_xirr is None or len(fund_xirr) == 0 or "xirr" not in fund_xirr:
        return no_data(title)
    x = pd.to_numeric(fund_xirr["xirr"], errors="coerce").dropna()
    if x.empty:
        return no_data(title)
    med = float(x.median())
    fig = go.Figure(go.Histogram(x=list(x), marker={"color": P.slot(0),
                                 "line": {"color": P.SURFACE, "width": 2}}, name="Funds",
                                 hovertemplate="XIRR %{x}<br>%{y} fund(s)<extra></extra>"))  # fmt: skip
    _style(fig, title, legend=False)
    fig.add_vline(x=med, line={"color": P.INK_SECONDARY, "dash": "dash", "width": 2},
                  annotation_text=f"Median {pct(med)}", annotation_position="top right",
                  annotation_font_color=P.INK_SECONDARY)  # fmt: skip
    fig.update_xaxes(tickformat=".0%", title={"text": "XIRR"})
    fig.update_yaxes(title={"text": "Funds"})
    return fig


BUILDERS = (pie, donut, bar, treemap, histogram)
