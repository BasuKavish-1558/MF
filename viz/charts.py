"""Figure builders (L7, moved to ``viz`` in L8). Plotly and pandas only; no streamlit, no I/O.

Every builder returns a ``go.Figure``. Empty input returns :func:`no_data` (a figure with no
traces whose ``layout.meta`` says ``no_data``; pages show the text instead of a plot). Colours
come from :mod:`viz.palette` only; money in hover text and on money axes is in Indian format
(:mod:`viz.fmt`, equal to ``fmt_inr``), rates are percentages. Titles say what a chart shows.
The app (``app/components/charts.py``) and the exports (``export/``) use these same builders.
"""

from __future__ import annotations

import math
from itertools import accumulate
from typing import Any

import pandas as pd
import plotly.graph_objects as go

from viz import palette as P
from viz.fmt import day, inr, inr_compact, pct

NO_DATA = "No data for this filter"
HEIGHT = 420


# ----------------------------------------------------------------------------- helpers
def no_data(title: str = "", message: str = NO_DATA) -> go.Figure:
    """The figure-less "No data" result (pages render ``message`` as text)."""
    fig = go.Figure()
    _style(fig, title)
    fig.update_layout(meta={"no_data": True, "message": message},
                      xaxis={"visible": False}, yaxis={"visible": False},
                      annotations=[{"text": message, "showarrow": False, "x": 0.5, "y": 0.5,
                                    "xref": "paper", "yref": "paper",
                                    "font": {"color": P.INK_SECONDARY, "size": 14}}])  # fmt: skip
    return fig


def is_no_data(fig: go.Figure) -> bool:
    meta = fig.layout.meta
    return isinstance(meta, dict) and bool(meta.get("no_data"))


def _empty(df: Any) -> bool:
    return df is None or (hasattr(df, "__len__") and len(df) == 0)


def _number_suffix(s: str) -> str:
    """The " #N" that ``display_names`` gives a repeated fund name ("" if none)."""
    _, sep, tail = s.rpartition(" #")
    return sep + tail if sep and tail.isascii() and tail.isdigit() else ""


def short_labels(names: Any, width: int) -> list[str]:
    """Names (an iterable) cut to ``width`` characters for a category axis, one label per
    distinct name.

    Plotly puts equal category labels on one row, so two names never share a label: a cut that
    would repeat an earlier label ends in " #2", " #3", ... instead, and a name's own " #N"
    (from ``display_names``) survives the cut. The same name always gets the same label (a
    fund's lots stay on one row); names that fit are unchanged."""
    labels: dict[str, str] = {}
    used: set[str] = set()
    out: list[str] = []
    for n in names:
        s = str(n)
        if s not in labels:
            tail = _number_suffix(s) if len(s) > width else ""
            base = s[: len(s) - len(tail)]
            label = s if len(s) <= width else base[: width - len(tail)].rstrip() + tail
            k = 2
            while label in used:
                tail = f" #{k}"
                label = base[: max(1, width - len(tail))].rstrip() + tail
                k += 1
            used.add(label)
            labels[s] = label
        out.append(labels[s])
    return out


def _style(fig: go.Figure, title: str, height: int | None = None, legend: bool = True
           ) -> go.Figure:  # fmt: skip
    axis = {
        "gridcolor": P.GRID,
        "linecolor": P.AXIS,
        "zerolinecolor": P.AXIS,
        "tickfont": {"color": P.INK_SECONDARY},
        "title": {"font": {"color": P.INK_SECONDARY}},
    }
    fig.update_layout(
        template="none",
        title={"text": title, "font": {"color": P.INK, "size": 16}, "x": 0, "xanchor": "left"},
        font={"family": P.FONT_FAMILY, "color": P.INK, "size": 13},
        paper_bgcolor=P.SURFACE, plot_bgcolor=P.SURFACE, height=height or HEIGHT,
        margin={"l": 60, "r": 24, "t": 56, "b": 48}, showlegend=legend,
        legend={"font": {"color": P.INK_SECONDARY}, "orientation": "h", "y": -0.18},
        hoverlabel={"bgcolor": P.SURFACE, "font": {"color": P.INK}},
        colorway=list(P.CATEGORICAL),
    )  # fmt: skip
    fig.update_xaxes(**axis)
    fig.update_yaxes(**axis)
    return fig


def _nice_ticks(lo: float, hi: float, n: int = 5) -> list[float]:
    lo = min(lo, 0.0)
    if not math.isfinite(lo) or not math.isfinite(hi) or hi <= lo:
        return [lo] if math.isfinite(lo) else [0.0]
    raw = (hi - lo) / n
    mag = 10 ** math.floor(math.log10(raw))
    step = next(m * mag for m in (1, 2, 2.5, 5, 10) if m * mag >= raw)
    start = math.floor(lo / step) * step
    return [start + i * step for i in range(math.ceil((hi - start) / step) + 1)]


def _money_axis(fig: go.Figure, values: Any, axis: str = "y") -> None:
    """Indian-format tick labels on a money axis (₹12.35 L style)."""
    v = pd.to_numeric(pd.Series(list(values)), errors="coerce").dropna()
    if v.empty:
        return
    ticks = _nice_ticks(float(v.min()), float(v.max()))
    text = [inr_compact(t) if abs(t) >= 1e5 else inr(t) for t in ticks]
    upd = {"tickvals": ticks, "ticktext": text}
    (fig.update_yaxes if axis == "y" else fig.update_xaxes)(**upd)


def _fold(labels: pd.Series, weights: pd.Series, slots: int) -> pd.Series:
    """Keep the ``slots - 1`` largest groups by weight (or all if they fit); others -> Other."""
    order = weights.groupby(labels).sum().sort_values(ascending=False)
    if len(order) <= slots:
        return labels
    keep = set(order.index[: slots - 1])
    return labels.map(lambda x: x if x in keep else "Other")


def _colour_map(labels: list[str]) -> dict[str, str]:
    """Fixed slot per label in first-seen order; "Other" is always grey."""
    out: dict[str, str] = {}
    i = 0
    for lab in labels:
        if lab in out:
            continue
        if lab == "Other":
            out[lab] = P.OTHER
        else:
            out[lab] = P.slot(i)
            i += 1
    return out


# ----------------------------------------------------------------------------- overview
def kpi_tiles(items: list[tuple[str, float | None, str]], title: str = "Key figures"
              ) -> go.Figure:  # fmt: skip
    """Stat tiles as a figure (for static export): items = (label, value, kind) with kind
    "money" or "rate"."""
    if _empty(items):
        return no_data(title)
    fig = go.Figure()
    n = len(items)
    for i, (label, value, kind) in enumerate(items):
        text = inr(value) if kind == "money" else pct(value)
        fig.add_annotation(x=(i + 0.5) / n, y=0.62, xref="paper", yref="paper", text=text,
                           showarrow=False, font={"size": 24, "color": P.INK})  # fmt: skip
        fig.add_annotation(x=(i + 0.5) / n, y=0.25, xref="paper", yref="paper", text=label,
                           showarrow=False, font={"size": 13, "color": P.INK_SECONDARY})  # fmt: skip
    _style(fig, title, height=160, legend=False)
    fig.update_xaxes(visible=False)
    fig.update_yaxes(visible=False)
    return fig


def invested_vs_value_area(series: pd.DataFrame, title: str = "Value and net invested over time"
                           ) -> go.Figure:  # fmt: skip
    """series: DataFrame[date, value, invested]."""
    if _empty(series):
        return no_data(title)
    s = series.dropna(subset=["value"])
    if s.empty:
        return no_data(title)
    fig = go.Figure()
    fig.add_trace(go.Scatter(x=s["date"], y=s["invested"], name="Net invested", mode="lines",
                             line={"color": P.slot(1), "width": 2},
                             customdata=[[inr(v), day(d)] for v, d in zip(s["invested"], s["date"],
                                                                          strict=True)],
                             hovertemplate="%{customdata[1]}<br>Net invested %{customdata[0]}"
                             "<extra></extra>"))  # fmt: skip
    fig.add_trace(go.Scatter(x=s["date"], y=s["value"], name="Value", mode="lines",
                             line={"color": P.slot(0), "width": 2}, fill="tozeroy",
                             fillcolor=P.rgba(P.slot(0), P.AREA_ALPHA),
                             customdata=[[inr(v), day(d)] for v, d in zip(s["value"], s["date"],
                                                                          strict=True)],
                             hovertemplate="%{customdata[1]}<br>Value %{customdata[0]}"
                             "<extra></extra>"))  # fmt: skip
    _style(fig, title)
    fig.update_layout(hovermode="x unified")
    _money_axis(fig, pd.concat([s["value"], s["invested"]]))
    return fig


def waterfall(parts: list[tuple[str, float]], title: str = "From money invested to value today"
              ) -> go.Figure:  # fmt: skip
    """parts: (label, amount) steps, the last one the total (Current value)."""
    if _empty(parts) or all(abs(v) < 0.5 for _, v in parts):
        return no_data(title)
    labels = [p[0] for p in parts]
    values = [p[1] for p in parts]
    measure = ["absolute"] + ["relative"] * (len(parts) - 2) + ["total"]
    fig = go.Figure(go.Waterfall(
        x=labels, y=values, measure=measure, text=[inr_compact(v) for v in values],
        textposition="outside", textfont={"color": P.INK},
        customdata=[inr(v) for v in values], hovertemplate="%{x}: %{customdata}<extra></extra>",
        connector={"line": {"color": P.AXIS, "width": 1}},
        increasing={"marker": {"color": P.DIVERGING_POS}},
        decreasing={"marker": {"color": P.DIVERGING_NEG}},
        totals={"marker": {"color": P.slot(0)}},
    ))  # fmt: skip
    _style(fig, title, legend=False)
    running = [*accumulate([values[0], *values[1:-1]]), values[-1]]
    _money_axis(fig, [0, *running, *values])
    return fig


def top_bottom_bar(df: pd.DataFrame, title: str = "Largest and smallest total gains"
                   ) -> go.Figure:  # fmt: skip
    """df: DataFrame[name, gain, group]; diverging colour by sign."""
    if _empty(df):
        return no_data(title)
    colours = [P.DIVERGING_POS if g >= 0 else P.DIVERGING_NEG for g in df["gain"]]
    fig = go.Figure(go.Bar(
        y=short_labels(df["name"], 48), x=df["gain"], orientation="h", marker_color=colours,
        width=0.6, text=[inr_compact(v) for v in df["gain"]], textposition="outside",
        textfont={"color": P.INK}, customdata=[inr(v) for v in df["gain"]],
        hovertemplate="%{y}<br>Total gain %{customdata}<extra></extra>", cliponaxis=False,
    ))  # fmt: skip
    _style(fig, title, height=max(HEIGHT, 40 * len(df) + 120), legend=False)
    _money_axis(fig, df["gain"], axis="x")
    # Room for the outside value labels (L8: the largest label was cut off in static images).
    g = pd.to_numeric(df["gain"], errors="coerce").dropna()
    lo, hi = min(0.0, float(g.min())), max(0.0, float(g.max()))
    pad = 0.14 * ((hi - lo) or 1.0)
    fig.update_xaxes(range=[lo - pad if lo < 0 else lo, hi + pad if hi > 0 else hi])
    fig.update_yaxes(automargin=True)
    return fig


def sparkline(nav_series: pd.DataFrame, title: str = "NAV") -> go.Figure:
    """nav_series: DataFrame[date, nav]; a small line with no axes."""
    if _empty(nav_series):
        return no_data(title)
    fig = go.Figure(go.Scatter(x=nav_series["date"], y=nav_series["nav"], mode="lines",
                               line={"color": P.slot(0), "width": 2},
                               hovertemplate="%{x|%d-%b-%Y}: %{y:.4f}<extra></extra>"))  # fmt: skip
    _style(fig, title, height=120, legend=False)
    fig.update_layout(margin={"l": 8, "r": 8, "t": 32, "b": 8})
    fig.update_xaxes(visible=False)
    fig.update_yaxes(visible=False)
    return fig


# ----------------------------------------------------------------------------- explorer
def xirr_vs_vol_bubble(fund_metrics: pd.DataFrame,
                       title: str = "XIRR against volatility (bubble size = value)"
                       ) -> go.Figure:  # fmt: skip
    """fund_metrics: DataFrame[name, xirr, volatility, value, category]. Rates are decimals.
    Colour = category: the two largest categories keep their slots, the rest fold into Other
    (scatter charts carry at most three categorical colours)."""
    if _empty(fund_metrics):
        return no_data(title)
    df = fund_metrics.copy()
    df["x"] = pd.to_numeric(df["volatility"], errors="coerce")
    df["y"] = pd.to_numeric(df["xirr"], errors="coerce")
    df["v"] = pd.to_numeric(df["value"], errors="coerce").fillna(0).clip(lower=0)
    df = df.dropna(subset=["x", "y"])
    df = df[df["v"] > 0]
    if df.empty:
        return no_data(title)
    df["cat"] = _fold(df["category"].fillna("Unknown").astype(str), df["v"], P.SCATTER_SLOTS)
    order = list(df.groupby("cat")["v"].sum().sort_values(ascending=False).index)
    order = [c for c in order if c != "Other"] + (["Other"] if "Other" in order else [])
    colours = _colour_map(order)
    vmax = float(df["v"].max())
    fig = go.Figure()
    for cat in order:
        g = df[df["cat"] == cat]
        fig.add_trace(go.Scatter(
            x=g["x"] * 100, y=g["y"] * 100, mode="markers", name=cat,
            marker={"size": [max(8.0, 48 * math.sqrt(v / vmax)) for v in g["v"]],
                    "color": colours[cat], "opacity": 0.85,
                    "line": {"color": P.SURFACE, "width": 2}},
            customdata=[[n, pct(y), pct(x), inr(v)] for n, y, x, v in
                        zip(g["name"], g["y"], g["x"], g["v"], strict=True)],
            hovertemplate="%{customdata[0]}<br>XIRR %{customdata[1]} · volatility "
                          "%{customdata[2]}<br>Value %{customdata[3]}<extra></extra>",
        ))  # fmt: skip
    _style(fig, title)
    fig.update_xaxes(title_text="Volatility (annualised, %)", ticksuffix="%")
    fig.update_yaxes(title_text="XIRR (%)", ticksuffix="%")
    return fig


def nav_with_markers(nav: pd.DataFrame, transactions: pd.DataFrame,
                     title: str = "NAV with your purchases and redemptions") -> go.Figure:  # fmt: skip
    """nav: DataFrame[date, nav]; transactions: DataFrame[date, nav, amount, side]."""
    if _empty(nav):
        return no_data(title)
    fig = go.Figure(go.Scatter(x=nav["date"], y=nav["nav"], mode="lines", name="NAV",
                               line={"color": P.slot(0), "width": 2},
                               hovertemplate="%{x|%d-%b-%Y}: NAV %{y:.4f}<extra></extra>"))  # fmt: skip
    t = transactions if transactions is not None else pd.DataFrame()
    for side, symbol, colour, name in (
        ("buy", "triangle-up", P.slot(2), "Purchase"),
        ("sell", "triangle-down", P.slot(1), "Redemption"),
    ):
        g = t[t["side"] == side] if len(t) else t
        if len(g):
            fig.add_trace(go.Scatter(
                x=g["date"], y=g["nav"], mode="markers", name=name,
                marker={"symbol": symbol, "size": 11, "color": colour,
                        "line": {"color": P.SURFACE, "width": 2}},
                customdata=[[day(d), inr(abs(a))] for d, a in zip(g["date"], g["amount"],
                                                                  strict=True)],
                hovertemplate=f"{name} %{{customdata[0]}}<br>%{{customdata[1]}} at NAV %{{y:.4f}}"
                              "<extra></extra>",
            ))  # fmt: skip
    _style(fig, title)
    fig.update_yaxes(title_text="NAV (₹ per unit)")
    return fig


# ----------------------------------------------------------------------------- allocation
def donut(split: pd.DataFrame, title: str = "Share of current value") -> go.Figure:
    """split: DataFrame[group, current_value]; at most six segments (the tail -> Other)."""
    if _empty(split):
        return no_data(title)
    df = split[pd.to_numeric(split["current_value"], errors="coerce").fillna(0) > 0]
    if df.empty:
        return no_data(title)
    labels = _fold(df["group"].astype(str), df["current_value"], 6)
    agg = df.assign(group=labels).groupby("group", sort=False)["current_value"].sum()
    agg = agg.sort_values(ascending=False)
    if "Other" in agg.index:
        agg = pd.concat([agg.drop("Other"), agg[["Other"]]])
    colours = _colour_map(list(agg.index))
    total = float(agg.sum())
    fig = go.Figure(go.Pie(
        labels=list(agg.index), values=list(agg.values), hole=0.55, sort=False,
        marker={"colors": [colours[x] for x in agg.index], "line": {"color": P.SURFACE, "width": 2}},
        customdata=[[inr(v), pct(v / total)] for v in agg.values], textinfo="percent",
        hovertemplate="%{label}<br>%{customdata[0]} (%{customdata[1]})<extra></extra>",
    ))  # fmt: skip
    _style(fig, title)
    return fig


def _hier_trace(kind: str, h: pd.DataFrame) -> Any:
    cv = pd.to_numeric(h["color_value"], errors="coerce")
    lim = float(cv.abs().max()) if cv.notna().any() else 0.1
    lim = max(lim, 0.01)
    data = [[inr(v), pct(c)] for v, c in zip(h["value"], cv, strict=True)]
    common = {"ids": h["ids"], "labels": h["labels"], "parents": h["parents"],
              "values": h["value"], "branchvalues": "total", "customdata": data,
              "hovertemplate": "%{label}<br>Value %{customdata[0]}<br>Gain on invested "
                               "%{customdata[1]}<extra></extra>",
              "marker": {"colors": cv.fillna(0).tolist(), "colorscale": P.DIVERGING_SCALE,
                         "cmid": 0.0, "cmin": -lim, "cmax": lim,
                         "line": {"color": P.SURFACE, "width": 2},
                         "colorbar": {"title": {"text": "Gain %"}, "tickformat": ".0%"}}}  # fmt: skip
    return go.Treemap(**common) if kind == "treemap" else go.Sunburst(**common)


def sunburst(hierarchy: pd.DataFrame, title: str = "Value by category and fund") -> go.Figure:
    """hierarchy: DataFrame[ids, labels, parents, value, color_value] (L5)."""
    if _empty(hierarchy) or float(pd.to_numeric(hierarchy["value"]).sum()) <= 0:
        return no_data(title)
    fig = go.Figure(_hier_trace("sunburst", hierarchy))
    _style(fig, title, height=520, legend=False)
    return fig


def treemap(hierarchy: pd.DataFrame, title: str = "Value by AMC and fund (colour = gain %)"
            ) -> go.Figure:  # fmt: skip
    """Diverging colour on gain / invested, centred on 0."""
    if _empty(hierarchy) or float(pd.to_numeric(hierarchy["value"]).sum()) <= 0:
        return no_data(title)
    fig = go.Figure(_hier_trace("treemap", hierarchy))
    _style(fig, title, height=520, legend=False)
    return fig


def grouped_invested_vs_current(split: pd.DataFrame, title: str = "Invested and current value"
                                ) -> go.Figure:  # fmt: skip
    """split: DataFrame[group, invested, current_value]."""
    if _empty(split):
        return no_data(title)
    df = split.head(20)
    groups = short_labels(df["group"], 32)
    fig = go.Figure()
    for col, name, colour in (
        ("invested", "Invested", P.slot(1)),
        ("current_value", "Current value", P.slot(0)),
    ):
        fig.add_trace(go.Bar(x=groups, y=df[col], name=name,
                             marker_color=colour, customdata=[inr(v) for v in df[col]],
                             hovertemplate=f"%{{x}}<br>{name} %{{customdata}}<extra></extra>"))  # fmt: skip
    _style(fig, title)
    fig.update_layout(barmode="group", bargap=0.3, bargroupgap=0.08)
    _money_axis(fig, pd.concat([df["invested"], df["current_value"]]))
    return fig


def sankey(flow_links: pd.DataFrame, title: str = "Where the money sits: account → plan → asset "
           "class → AMC") -> go.Figure:  # fmt: skip
    """flow_links: DataFrame[source, target, value] (L5 node names "dimension: label")."""
    if _empty(flow_links):
        return no_data(title)
    df = flow_links[pd.to_numeric(flow_links["value"], errors="coerce").fillna(0) > 0]
    if df.empty:
        return no_data(title)
    nodes = list(dict.fromkeys([*df["source"], *df["target"]]))
    idx = {n: i for i, n in enumerate(nodes)}
    levels = list(dict.fromkeys(n.split(":", 1)[0] for n in nodes))
    lvl_colour = {lv: P.slot(i) for i, lv in enumerate(levels)}
    fig = go.Figure(go.Sankey(
        node={"label": [n.split(": ", 1)[-1] for n in nodes], "pad": 14, "thickness": 14,
              "color": [lvl_colour[n.split(":", 1)[0]] for n in nodes],
              "line": {"color": P.SURFACE, "width": 2}},
        link={"source": [idx[s] for s in df["source"]], "target": [idx[t] for t in df["target"]],
              "value": df["value"].tolist(), "color": P.rgba(P.AXIS, 0.35),
              "customdata": [inr(v) for v in df["value"]],
              "hovertemplate": "%{source.label} → %{target.label}<br>%{customdata}<extra></extra>"},
    ))  # fmt: skip
    _style(fig, title, height=520, legend=False)
    return fig


# ----------------------------------------------------------------------------- benchmark
def dumbbell_xirr(fund_vs_bench: pd.DataFrame,
                  title: str = "Your XIRR against the index replay of the same cash flows"
                  ) -> go.Figure:  # fmt: skip
    """fund_vs_bench: DataFrame[name, fund_xirr, bench_xirr] (decimals), sorted by the gap."""
    if _empty(fund_vs_bench):
        return no_data(title)
    df = fund_vs_bench.dropna(subset=["fund_xirr", "bench_xirr"]).copy()
    if df.empty:
        return no_data(title)
    df["gap"] = df["fund_xirr"] - df["bench_xirr"]
    df = df.sort_values("gap", kind="stable")
    names = short_labels(df["name"], 48)
    fig = go.Figure()
    for n, a, b in zip(names, df["fund_xirr"], df["bench_xirr"], strict=True):
        fig.add_trace(go.Scatter(x=[a * 100, b * 100], y=[n, n], mode="lines",
                                 line={"color": P.AXIS, "width": 2}, showlegend=False,
                                 hoverinfo="skip"))  # fmt: skip
    for col, name, colour in (
        ("fund_xirr", "Your XIRR", P.slot(0)),
        ("bench_xirr", "Index replay XIRR", P.slot(1)),
    ):
        fig.add_trace(go.Scatter(
            x=df[col] * 100, y=names, mode="markers", name=name,
            marker={"size": 10, "color": colour, "line": {"color": P.SURFACE, "width": 2}},
            customdata=[pct(v) for v in df[col]],
            hovertemplate=f"%{{y}}<br>{name} %{{customdata}}<extra></extra>"))  # fmt: skip
    _style(fig, title, height=max(HEIGHT, 26 * len(df) + 140))
    fig.update_xaxes(title_text="XIRR (%)", ticksuffix="%")
    fig.update_yaxes(automargin=True)
    return fig


def portfolio_vs_index_line(mine: pd.DataFrame, bench: pd.DataFrame,
                            title: str = "Portfolio value against the Nifty 50 replay"
                            ) -> go.Figure:  # fmt: skip
    """mine, bench: DataFrame[date, value]."""
    if _empty(mine) or _empty(bench):
        return no_data(title)
    fig = go.Figure()
    for df, name, colour in (
        (mine, "Your portfolio", P.slot(0)),
        (bench, "Same flows in Nifty 50", P.slot(1)),
    ):
        fig.add_trace(go.Scatter(x=df["date"], y=df["value"], name=name, mode="lines",
                                 line={"color": colour, "width": 2},
                                 customdata=[inr(v) for v in df["value"]],
                                 hovertemplate=f"{name} %{{customdata}}<extra></extra>"))  # fmt: skip
    _style(fig, title)
    fig.update_layout(hovermode="x unified")
    _money_axis(fig, pd.concat([mine["value"], bench["value"]]))
    return fig


def leak_bar(cost_df: pd.DataFrame, title: str = "Estimated cost of Regular plans so far"
             ) -> go.Figure:  # fmt: skip
    """cost_df: DataFrame[name, leak_so_far]."""
    if _empty(cost_df):
        return no_data(title)
    df = cost_df.dropna(subset=["leak_so_far"]).sort_values("leak_so_far", kind="stable")
    if df.empty:
        return no_data(title)
    fig = go.Figure(go.Bar(
        y=short_labels(df["name"], 48), x=df["leak_so_far"], orientation="h",
        marker_color=P.slot(1), width=0.6, customdata=[inr(v) for v in df["leak_so_far"]],
        hovertemplate="%{y}<br>Leak so far %{customdata}<extra></extra>",
    ))  # fmt: skip
    _style(fig, title, height=max(HEIGHT, 26 * len(df) + 140), legend=False)
    _money_axis(fig, df["leak_so_far"], axis="x")
    fig.update_yaxes(automargin=True)
    return fig


def leak_projection_line(path: pd.DataFrame,
                         title: str = "Estimated cumulative cost of Regular plans, next 10 years"
                         ) -> go.Figure:  # fmt: skip
    """path: DataFrame[year, leak]."""
    if _empty(path):
        return no_data(title)
    fig = go.Figure(go.Scatter(x=path["year"], y=path["leak"], mode="lines+markers",
                               line={"color": P.slot(1), "width": 2},
                               marker={"size": 8, "line": {"color": P.SURFACE, "width": 2}},
                               customdata=[inr(v) for v in path["leak"]],
                               hovertemplate="Year %{x}: %{customdata}<extra></extra>"))  # fmt: skip
    _style(fig, title, legend=False)
    fig.update_xaxes(title_text="Years from today", dtick=1)
    _money_axis(fig, path["leak"])
    return fig


# ----------------------------------------------------------------------------- tax
def stacked_stcg_ltcg(tax_df: pd.DataFrame, title: str = "Realised gains by fund: short and long "
                      "term") -> go.Figure:  # fmt: skip
    """tax_df: DataFrame[name, stcg, ltcg] (rupees)."""
    if _empty(tax_df):
        return no_data(title)
    df = tax_df.copy()
    names = short_labels(df["name"], 48)
    fig = go.Figure()
    for col, name, colour in (
        ("stcg", "Short-term gain", P.slot(1)),
        ("ltcg", "Long-term gain", P.slot(0)),
    ):
        fig.add_trace(go.Bar(x=df[col], y=names,
                             orientation="h", name=name, marker_color=colour, width=0.6,
                             marker_line={"color": P.SURFACE, "width": 2},
                             customdata=[inr(v) for v in df[col]],
                             hovertemplate=f"%{{y}}<br>{name} %{{customdata}}<extra></extra>"))  # fmt: skip
    _style(fig, title, height=max(HEIGHT, 30 * len(df) + 140))
    fig.update_layout(barmode="relative")
    _money_axis(fig, pd.concat([df["stcg"], df["ltcg"], df["stcg"] + df["ltcg"]]), axis="x")
    fig.update_yaxes(automargin=True)
    return fig


def headroom_gauge(harvest: dict[str, Any] | None,
                   title: str = "Long-term gain exemption used this financial year"
                   ) -> go.Figure:  # fmt: skip
    """harvest: L5 ``harvest`` dict (exemption, realised_equity_ltcg, headroom)."""
    if not harvest or not harvest.get("exemption"):
        return no_data(title)
    exemption = float(harvest["exemption"])
    used = float(harvest.get("realised_equity_ltcg") or 0.0)
    fig = go.Figure(go.Indicator(
        mode="gauge+number", value=used, number={"prefix": "₹", "valueformat": ",.0f"},
        gauge={"axis": {"range": [0, max(exemption, used)], "tickvals": [0, exemption],
                        "ticktext": ["₹0", inr(exemption)]},
               "bar": {"color": P.slot(0)}, "bgcolor": P.SEQUENTIAL[0],
               "threshold": {"line": {"color": P.INK, "width": 2}, "value": exemption}},
    ))  # fmt: skip
    _style(fig, title, height=300, legend=False)
    return fig


def exit_load_gantt(timeline: pd.DataFrame,
                    title: str = "Exit-load windows of open lots (bar ends on the free date)"
                    ) -> go.Figure:  # fmt: skip
    """timeline: DataFrame[name, start, end, rate]; one bar per lot under a load."""
    if _empty(timeline):
        return no_data(title)
    df = timeline.dropna(subset=["start", "end"]).copy()
    if df.empty:
        return no_data(title)
    df["start"] = pd.to_datetime(df["start"])
    df["end"] = pd.to_datetime(df["end"])
    names = short_labels(df["name"], 40)
    fig = go.Figure(go.Bar(
        base=df["start"], x=(df["end"] - df["start"]).dt.total_seconds() * 1000, y=names,
        orientation="h", marker_color=P.slot(3), width=0.5,
        customdata=[[day(s), day(e), pct(r)] for s, e, r in zip(df["start"], df["end"],
                                                                df["rate"], strict=True)],
        hovertemplate="%{y}<br>%{customdata[0]} → %{customdata[1]} · load %{customdata[2]}"
                      "<extra></extra>",
    ))  # fmt: skip
    _style(fig, title, height=max(HEIGHT, 22 * len(set(names)) + 140), legend=False)
    fig.update_xaxes(type="date", tickformat="%d-%b-%Y")
    fig.update_yaxes(automargin=True)
    return fig


# ----------------------------------------------------------------------------- projections
def scenario_fan(paths: pd.DataFrame, title: str = "Projected value under fixed return rates "
                 "(estimates, not predictions)") -> go.Figure:  # fmt: skip
    """paths: DataFrame[label, year, value]; one line per scenario (at most eight)."""
    if _empty(paths):
        return no_data(title)
    labels = list(dict.fromkeys(paths["label"]))[:8]
    fig = go.Figure()
    for i, lab in enumerate(labels):
        g = paths[paths["label"] == lab]
        fig.add_trace(go.Scatter(x=g["year"], y=g["value"], mode="lines", name=lab,
                                 line={"color": P.slot(i), "width": 2},
                                 customdata=[inr(v) for v in g["value"]],
                                 hovertemplate=f"{lab}, year %{{x}}: %{{customdata}}"
                                               "<extra></extra>"))  # fmt: skip
    _style(fig, title)
    fig.update_layout(hovermode="x unified")
    fig.update_xaxes(title_text="Years from today", dtick=1)
    _money_axis(fig, paths["value"])
    return fig


# ----------------------------------------------------------------------------- SIP
def calendar_heatmap(cal: pd.DataFrame, markers: pd.DataFrame | None = None,
                     title: str = "SIP debits by day of month") -> go.Figure:  # fmt: skip
    """cal: DataFrame[month, day, amount]; markers: DataFrame[month, day, kind, name]."""
    if _empty(cal):
        return no_data(title)
    grid = cal.pivot_table(index="day", columns="month", values="amount", aggfunc="sum")
    grid = grid.reindex(range(1, 32))
    text = [[inr(v) if pd.notna(v) else "" for v in row] for row in grid.to_numpy()]
    fig = go.Figure(go.Heatmap(
        z=grid.to_numpy(), x=list(grid.columns), y=list(grid.index), customdata=text,
        colorscale=[[i / (len(P.SEQUENTIAL) - 1), c] for i, c in enumerate(P.SEQUENTIAL)],
        xgap=2, ygap=2, hovertemplate="%{x}, day %{y}: %{customdata}<extra></extra>",
        colorbar={"title": {"text": "Debited"}}, hoverongaps=False,
    ))  # fmt: skip
    if markers is not None and len(markers):
        for kind, symbol, colour in (
            ("missed", "x", P.CRITICAL),
            ("duplicate", "diamond", P.WARNING),
        ):
            g = markers[markers["kind"] == kind]
            if len(g):
                fig.add_trace(go.Scatter(
                    x=g["month"], y=g["day"], mode="markers", name=kind.capitalize(),
                    marker={"symbol": symbol, "size": 12, "color": colour,
                            "line": {"color": P.INK, "width": 1}},
                    customdata=[[n, day(d)] for n, d in zip(g["name"], g["date"], strict=True)],
                    hovertemplate=f"{kind.capitalize()}: %{{customdata[0]}} "
                                  "(%{customdata[1]})<extra></extra>"))  # fmt: skip
    _style(fig, title, height=560)
    fig.update_yaxes(title_text="Day of month", autorange="reversed", dtick=5)
    fig.update_xaxes(type="category")
    return fig


def monthly_outflow_bar(monthly: pd.DataFrame, title: str = "Money invested per month"
                        ) -> go.Figure:  # fmt: skip
    """monthly: DataFrame[month, amount]."""
    if _empty(monthly):
        return no_data(title)
    fig = go.Figure(go.Bar(x=monthly["month"], y=monthly["amount"], marker_color=P.slot(0),
                           customdata=[inr(v) for v in monthly["amount"]],
                           hovertemplate="%{x}: %{customdata}<extra></extra>"))  # fmt: skip
    _style(fig, title, legend=False)
    fig.update_layout(bargap=0.3)
    fig.update_xaxes(type="category")
    _money_axis(fig, monthly["amount"])
    return fig


# ----------------------------------------------------------------------------- clusters
def corr_heatmap(corr: pd.DataFrame, title: str = "Correlation of daily NAV returns"
                 ) -> go.Figure:  # fmt: skip
    """corr: square DataFrame (labels = display names); diverging, centred on 0."""
    if _empty(corr) or corr.shape[0] < 2:
        return no_data(title)
    labels = short_labels(corr.columns, 28)
    fig = go.Figure(go.Heatmap(
        z=corr.to_numpy(float), x=labels, y=labels, zmin=-1, zmax=1, zmid=0,
        colorscale=P.DIVERGING_SCALE, xgap=1, ygap=1,
        hovertemplate="%{y} · %{x}: %{z:.2f}<extra></extra>",
        colorbar={"title": {"text": "Correlation"}},
    ))  # fmt: skip
    _style(fig, title, height=max(520, 14 * len(labels) + 200), legend=False)
    fig.update_xaxes(tickangle=-45, automargin=True)
    fig.update_yaxes(automargin=True, autorange="reversed")
    return fig


def _linkage_rows(linkage: Any) -> list[list[float]] | None:
    """A linkage matrix (any 2-D sequence, e.g. a numpy array) as rows of floats, or None."""
    if linkage is None:
        return []
    try:
        rows = [[float(v) for v in row] for row in linkage]
    except (TypeError, ValueError):
        return None
    return rows if all(len(r) >= 3 for r in rows) else None


def _valid_linkage(rows: list[list[float]]) -> bool:
    """Each row joins two existing clusters (leaves 0..n-1, then n + earlier rows), once each."""
    n = len(rows) + 1
    used: set[int] = set()
    for j, r in enumerate(rows):
        a, b, h = r[0], r[1], r[2]
        if not (a.is_integer() and b.is_integer() and math.isfinite(h)):
            return False
        for c in (int(a), int(b)):
            if not 0 <= c < n + j or c in used:
                return False
            used.add(c)
    return True


def dendrogram_layout(rows: list[list[float]], labels: list[str]
                      ) -> tuple[list[list[float]], list[list[float]], list[str]]:  # fmt: skip
    """The coordinates of a SciPy ``dendrogram(Z, labels, no_plot=True)`` in plain Python
    (default ordering, no child swap): leaves at 5, 15, 25, ... in order; each link has
    ``icoord`` [xl, xl, xr, xr] and ``dcoord`` [hl, h, h, hr] and is appended after both of its
    children. Returns (icoord, dcoord, leaf labels in order). Tested equal to SciPy in
    ``tests/test_l8_viz.py``."""
    n = len(rows) + 1
    icoord: list[list[float]] = []
    dcoord: list[list[float]] = []
    ivl: list[str] = []

    def walk(i: int, iv: float) -> tuple[float, float, float]:
        if i < n:
            ivl.append(labels[i])
            return iv + 5.0, 10.0, 0.0
        a, b, h = int(rows[i - n][0]), int(rows[i - n][1]), rows[i - n][2]
        xa, wa, ha = walk(a, iv)
        xb, wb, hb = walk(b, iv + wa)
        icoord.append([xa, xa, xb, xb])
        dcoord.append([ha, h, h, hb])
        return (xa + xb) / 2, wa + wb, h

    walk(2 * n - 2, 0.0)
    return icoord, dcoord, ivl


def dendrogram(linkage: Any, labels: list[str],
               title: str = "Funds grouped by how their NAVs move (1 − correlation)"
               ) -> go.Figure:  # fmt: skip
    """linkage: a linkage matrix (n - 1 rows of [a, b, distance, count]); labels: one display
    name per leaf."""
    rows = _linkage_rows(linkage)
    if not rows or len(labels) != len(rows) + 1 or not _valid_linkage(rows):
        return no_data(title)
    icoord, dcoord, ivl = dendrogram_layout(rows, short_labels(labels, 36))
    fig = go.Figure()
    for xs, ys in zip(icoord, dcoord, strict=True):
        fig.add_trace(go.Scatter(x=ys, y=xs, mode="lines", line={"color": P.slot(0), "width": 2},
                                 hoverinfo="skip", showlegend=False))  # fmt: skip
    ticks = [5 + 10 * i for i in range(len(ivl))]
    _style(fig, title, height=max(420, 18 * len(labels) + 120), legend=False)
    fig.update_yaxes(tickvals=ticks, ticktext=ivl, automargin=True, showgrid=False)
    fig.update_xaxes(title_text="Distance (1 − correlation)")
    return fig


def cluster_scatter(pca_2d: pd.DataFrame, labels: dict[str, str] | pd.Series,
                    names: dict[str, str] | None = None,
                    title: str = "Funds by risk and return profile (2-D projection)"
                    ) -> go.Figure:  # fmt: skip
    """pca_2d: DataFrame indexed by fund key with pc1, pc2 (or columns fund_key, pc1, pc2);
    labels: fund key -> cluster label; names: fund key -> display name."""
    if _empty(pca_2d) or not len(labels):
        return no_data(title)
    df = pca_2d.copy()
    if "fund_key" in df.columns:
        df = df.set_index("fund_key")
    cols = [c for c in df.columns if c != "cluster"][:2]
    if len(cols) < 2:
        return no_data(title)
    df["label"] = [dict(labels).get(k, "Other") for k in df.index]
    df["name"] = [(names or {}).get(k, "Fund") for k in df.index]
    df["label"] = _fold(df["label"], pd.Series(1.0, index=df.index), P.SCATTER_SLOTS)
    order = list(df["label"].value_counts().index)
    order = [c for c in order if c != "Other"] + (["Other"] if "Other" in order else [])
    colours = _colour_map(order)
    fig = go.Figure()
    for lab in order:
        g = df[df["label"] == lab]
        fig.add_trace(go.Scatter(x=g[cols[0]], y=g[cols[1]], mode="markers", name=lab,
                                 marker={"size": 11, "color": colours[lab],
                                         "line": {"color": P.SURFACE, "width": 2}},
                                 customdata=g["name"], hovertemplate="%{customdata}<br>" + lab
                                 + "<extra></extra>"))  # fmt: skip
    _style(fig, title)
    fig.update_xaxes(title_text="Component 1")
    fig.update_yaxes(title_text="Component 2")
    return fig


# ----------------------------------------------------------------------------- data health
def issues_bar(issues: pd.DataFrame, title: str = "Data issues by code") -> go.Figure:
    """issues: DataFrame[code, severity] (one row per issue)."""
    if _empty(issues):
        return no_data(title, "No data issues found")
    sev_colour = {"ERROR": P.CRITICAL, "WARNING": P.WARNING, "INFO": P.slot(0)}
    sev_order = ["ERROR", "WARNING", "INFO"]
    df = issues.assign(severity=issues["severity"].astype(str).str.upper())
    counts = df.groupby(["code", "severity"]).size().reset_index(name="n")
    order = list(counts.groupby("code")["n"].sum().sort_values(ascending=True).index)
    fig = go.Figure()
    for sev in sev_order:
        g = counts[counts["severity"] == sev].set_index("code").reindex(order).dropna()
        if len(g):
            fig.add_trace(go.Bar(y=list(g.index), x=g["n"], orientation="h", name=sev.title(),
                                 marker_color=sev_colour[sev], width=0.6,
                                 marker_line={"color": P.SURFACE, "width": 2},
                                 hovertemplate=f"%{{y}}: %{{x}} ({sev.lower()})<extra></extra>"))  # fmt: skip
    _style(fig, title, height=max(320, 26 * len(order) + 140))
    fig.update_layout(barmode="stack")
    fig.update_xaxes(title_text="Issues", dtick=max(1, int(counts["n"].max() // 5) or 1))
    fig.update_yaxes(automargin=True)
    return fig


BUILDERS = (kpi_tiles, invested_vs_value_area, waterfall, top_bottom_bar, sparkline,
            xirr_vs_vol_bubble, nav_with_markers, donut, sunburst, treemap,
            grouped_invested_vs_current, sankey, dumbbell_xirr, portfolio_vs_index_line, leak_bar,
            leak_projection_line, stacked_stcg_ltcg, headroom_gauge, exit_load_gantt,
            scenario_fan, calendar_heatmap, monthly_outflow_bar, corr_heatmap, dendrogram,
            cluster_scatter, issues_bar)  # fmt: skip
