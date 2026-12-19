"""The fixed, safe query tools the Q&A LLM may call (L6). No eval, no SQL, no free code.

Each tool validates its typed arguments against :data:`TOOL_SCHEMAS` and returns a small JSON
dict (at most :data:`MAX_ROWS` rows). An unknown tool or a bad argument returns
``{"error": ...}``; tools never raise and never return fund keys, folios or codes. Rates are in
percent, money in rupees (as in :mod:`ai.facts`).
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pandas as pd

from ai.facts import display_names, fund_rows, money, pct
from analytics.allocation import FilterSpec, apply_filters

MAX_ROWS = 50
AGG_DIMS = ("asset_class", "sebi_category", "user_category", "amc", "plan", "account", "mode",
            "status")  # fmt: skip
AGG_METRICS = ("current_value", "invested", "total_gain", "xirr", "weight")
TOP_BY = ("total_gain", "xirr", "current_value")
FILTER_KEYS = {"amc": "str_or_list", "sebi_category": "str_or_list",
               "user_category": "str_or_list", "asset_class": "str_or_list",
               "plan": "str_or_list", "status": "str_or_list", "mode": "str_or_list",
               "profit": "profit", "xirr_min": "number", "xirr_max": "number",
               "text": "str"}  # fmt: skip

_FILTER_SCHEMA = {
    "type": "object", "additionalProperties": False,
    "properties": {k: ({"type": "number"} if t == "number" else
                       {"type": "string", "enum": ["profit", "loss"]} if t == "profit" else
                       {"type": "string"} if t == "str" else
                       {"anyOf": [{"type": "string"}, {"type": "array", "items": {"type": "string"}}]})
                   for k, t in FILTER_KEYS.items()},
    "description": "Optional filter. xirr_min / xirr_max are percent.",
}  # fmt: skip
TOOL_SCHEMAS: list[dict[str, Any]] = [
    {"name": "filter_holdings", "description": "List funds matching a filter (max 50).",
     "input_schema": {"type": "object", "additionalProperties": False,
                      "properties": {"filter": _FILTER_SCHEMA}, "required": []}},
    {"name": "aggregate", "description": "Group funds by a dimension and total a metric.",
     "input_schema": {"type": "object", "additionalProperties": False,
                      "properties": {"by": {"type": "string", "enum": list(AGG_DIMS)},
                                     "metric": {"type": "string", "enum": list(AGG_METRICS)},
                                     "filter": _FILTER_SCHEMA},
                      "required": ["by", "metric"]}},
    {"name": "top_n", "description": "The n funds with the highest (or lowest) metric.",
     "input_schema": {"type": "object", "additionalProperties": False,
                      "properties": {"n": {"type": "integer", "minimum": 1, "maximum": 20},
                                     "by": {"type": "string", "enum": list(TOP_BY)},
                                     "ascending": {"type": "boolean"},
                                     "filter": _FILTER_SCHEMA},
                      "required": ["n", "by"]}},
    {"name": "fund_detail", "description": "One fund's metrics, flags and tax class.",
     "input_schema": {"type": "object", "additionalProperties": False,
                      "properties": {"fund": {"type": "string"}}, "required": ["fund"]}},
    {"name": "flags_list", "description": "Flags (facts about the portfolio), optionally one code.",
     "input_schema": {"type": "object", "additionalProperties": False,
                      "properties": {"code": {"type": "string"}}, "required": []}},
    {"name": "benchmark_compare",
     "description": "A fund's (or 'portfolio') XIRR against its index-fund benchmark.",
     "input_schema": {"type": "object", "additionalProperties": False,
                      "properties": {"fund": {"type": "string"}}, "required": ["fund"]}},
    {"name": "cost_leak_summary", "description": "Regular-plan cost leak (estimates).",
     "input_schema": {"type": "object", "additionalProperties": False, "properties": {},
                      "required": []}},
    {"name": "cluster_summary", "description": "Groups of funds with similar return and risk.",
     "input_schema": {"type": "object", "additionalProperties": False, "properties": {},
                      "required": []}},
]  # fmt: skip
TOOL_NAMES = tuple(t["name"] for t in TOOL_SCHEMAS)


class ToolArgError(ValueError):
    pass


# --------------------------------------------------------------------- validation
def _check_type(name: str, value: Any, spec: dict[str, Any]) -> Any:
    if "anyOf" in spec:
        if isinstance(value, str):
            return value
        if isinstance(value, list) and all(isinstance(v, str) for v in value) and value:
            return value
        raise ToolArgError(f"{name} must be a string or a list of strings")
    t = spec.get("type")
    if t == "string":
        if not isinstance(value, str) or not value.strip():
            raise ToolArgError(f"{name} must be a non-empty string")
        if "enum" in spec and value not in spec["enum"]:
            raise ToolArgError(f"{name} must be one of {spec['enum']}")
        return value
    if t == "integer":
        if isinstance(value, bool) or not isinstance(value, int):
            raise ToolArgError(f"{name} must be an integer")
        if value < spec.get("minimum", value) or value > spec.get("maximum", value):
            raise ToolArgError(f"{name} must be between {spec['minimum']} and {spec['maximum']}")
        return value
    if t == "number":
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ToolArgError(f"{name} must be a number")
        return float(value)
    if t == "boolean":
        if not isinstance(value, bool):
            raise ToolArgError(f"{name} must be true or false")
        return value
    if t == "object":
        if not isinstance(value, dict):
            raise ToolArgError(f"{name} must be an object")
        props = spec.get("properties", {})
        extra = sorted(set(value) - set(props))
        if extra:
            raise ToolArgError(f"unknown argument(s) {extra}")
        missing = [k for k in spec.get("required", []) if k not in value]
        if missing:
            raise ToolArgError(f"missing argument(s) {missing}")
        return {k: _check_type(k, v, props[k]) for k, v in value.items()}
    raise ToolArgError(f"{name}: unsupported type")  # pragma: no cover


def validate_args(tool: str, args: Any) -> dict[str, Any]:
    schema = next((t["input_schema"] for t in TOOL_SCHEMAS if t["name"] == tool), None)
    if schema is None:
        raise ToolArgError(f"unknown tool {tool!r}")
    return _check_type("arguments", {} if args is None else args, schema)


# ----------------------------------------------------------------------- the context
class ToolContext:
    """The AnalyticsResult behind the tools, plus display names and an optional cluster
    result (computed on first use)."""

    def __init__(self, res: Any, clusters: Any = None, cfg: Any = None) -> None:
        self.res = res
        self.cfg = cfg
        self._clusters = clusters
        self.names = display_names(res.holdings)
        rows = fund_rows(res, self.names)
        self.rows = {r["name"]: r for r in rows}
        self.key_of = {v: k for k, v in self.names.items()}
        hold = res.holdings.copy()
        fm = res.fund_metrics.set_index("fund_key")
        hold["xirr"] = [fm.at[k, "xirr"] if k in fm.index else None for k in hold["fund_key"]]
        self.holdings = hold

    @property
    def clusters(self) -> Any:
        if self._clusters is None:
            from ai.clustering import cluster_funds

            self._clusters = cluster_funds(self.res, self.cfg)
        return self._clusters

    def find(self, text: str) -> str | None:
        """fund_key for a display name / fund key / unique name fragment."""
        if text in self.key_of:
            return self.key_of[text]
        if text in self.names:
            return text
        low = text.lower().strip()
        hits = [k for k, n in self.names.items() if low and low in n.lower()]
        return hits[0] if len(hits) == 1 else None

    def filtered(self, spec: dict[str, Any] | None) -> pd.DataFrame:
        if not spec:
            return self.holdings
        kw = dict(spec)
        for k in ("xirr_min", "xirr_max"):
            if k in kw:
                kw[k] = kw[k] / 100.0
        return apply_filters(self.holdings, FilterSpec(**kw))

    def row(self, key: str) -> dict[str, Any]:
        return self.rows[self.names[key]]


# ------------------------------------------------------------------------- the tools
def _cap(rows: list[dict[str, Any]]) -> dict[str, Any]:
    return {"rows": rows[:MAX_ROWS], "n_rows": len(rows), "truncated": len(rows) > MAX_ROWS}


def _brief(ctx: ToolContext, key: str) -> dict[str, Any]:
    r = ctx.row(key)
    return {k: r[k] for k in ("name", "sebi_category", "amc", "plan", "status", "invested",
                              "value", "gain", "xirr_pct", "holding_days", "flags")}  # fmt: skip


def t_filter_holdings(ctx: ToolContext, filter: dict | None = None) -> dict[str, Any]:
    df = ctx.filtered(filter)
    return _cap([_brief(ctx, k) for k in sorted(df["fund_key"], key=lambda k: ctx.names[k])])


def t_aggregate(ctx: ToolContext, by: str, metric: str, filter: dict | None = None
                ) -> dict[str, Any]:  # fmt: skip
    from analytics.allocation import split

    df = ctx.filtered(filter)
    if df.empty:
        return _cap([])
    g = split(df, by)
    col = {"invested": "invested", "total_gain": "gain", "weight": "weight"}.get(metric, metric)
    rows = []
    for r in g.to_dict("records"):
        v = r[col]
        rows.append({"group": str(r[by]), "funds": int(r["n_funds"]),
                     metric + ("_pct" if metric in ("xirr", "weight") else ""):
                     pct(v) if metric in ("xirr", "weight") else money(v)})  # fmt: skip
    return _cap(rows)


def t_top_n(ctx: ToolContext, n: int, by: str, ascending: bool = False,
            filter: dict | None = None) -> dict[str, Any]:  # fmt: skip
    df = ctx.filtered(filter)
    df = df[df["status"] == "ACTIVE"]
    col = {"total_gain": "total_gain", "xirr": "xirr", "current_value": "current_value"}[by]
    vals = pd.to_numeric(pd.Series(list(df[col]), index=df.index, dtype=object), errors="coerce")
    df = df.assign(_v=vals.astype(float)).dropna(subset=["_v"])
    df = df.assign(_n=[ctx.names[k] for k in df["fund_key"]])
    df = df.sort_values(["_v", "_n"], ascending=[ascending, True], kind="stable").head(n)
    return _cap([_brief(ctx, k) for k in df["fund_key"]])


def t_fund_detail(ctx: ToolContext, fund: str) -> dict[str, Any]:
    from analytics.tax import tax_class

    key = ctx.find(fund)
    if key is None:
        return {"error": f"no single fund matches {fund!r}"}
    h = ctx.res.holdings.set_index("fund_key").loc[key]
    tc = tax_class(h.to_dict())
    return {**ctx.row(key), "tax_class": tc.tax_class, "elss": bool(tc.elss)}


def t_flags_list(ctx: ToolContext, code: str | None = None) -> dict[str, Any]:
    f = ctx.res.flags
    if code:
        f = f[f["code"] == code.upper()]
    rows = [{"code": r["code"], "severity": r["severity"],
             "fund": ctx.names.get(r["fund_key"]) if isinstance(r["fund_key"], str) else None,
             "title": r["title"]} for r in f.to_dict("records")]  # fmt: skip
    return _cap(rows)


def t_benchmark_compare(ctx: ToolContext, fund: str) -> dict[str, Any]:
    if fund.strip().lower() == "portfolio":
        p = ctx.res.portfolio
        out = {"portfolio_xirr_pct": pct(p.get("xirr"))}
        for k in ("vs_nifty50", "vs_category"):
            v = p.get(k) or {}
            out[k] = {"bench_xirr_pct": pct(v.get("bench_xirr")), "alpha_pct": pct(v.get("alpha_pp")),
                      "bench_value": money(v.get("bench_value"))}  # fmt: skip
        return out
    key = ctx.find(fund)
    if key is None:
        return {"error": f"no single fund matches {fund!r}"}
    b = ctx.res.benchmark_df.set_index("fund_key").loc[key]
    return {"name": ctx.names[key], "fund_xirr_pct": pct(b["fund_xirr"]),
            "bench_xirr_pct": pct(b["bench_xirr"]), "alpha_pct": pct(b["alpha_pp"]),
            "bench_value": money(b["bench_value"]), "value_diff": money(b["value_diff"]),
            "proxy": b["proxy_key"] if isinstance(b["proxy_key"], str) else None}  # fmt: skip


def t_cost_leak_summary(ctx: ToolContext) -> dict[str, Any]:
    cs = ctx.res.cost_summary
    rows = [{"name": ctx.names.get(r["fund_key"]), "leak_so_far": money(r["leak_so_far"]),
             "annual_gap_pct": pct(r["annual_gap"]), "leak_10y_estimate": money(r["leak_10y"])}
            for r in cs["rows"].to_dict("records")]  # fmt: skip
    return {"total_leak": money(cs["total_leak"]), "total_leak_10y_estimate":
            money(cs["total_leak_10y"]), "regular_plans": int(cs["n_regular"]),
            "is_estimate": True, **_cap(rows)}  # fmt: skip


def t_cluster_summary(ctx: ToolContext) -> dict[str, Any]:
    cr = ctx.clusters
    groups: dict[str, list[str]] = {}
    for key, label in cr.labels.items():
        groups.setdefault(label, []).append(ctx.names.get(key, "?"))
    rows = []
    med = cr.medians.set_index("label") if len(cr.medians) else pd.DataFrame()
    for label in sorted(groups):
        m = med.loc[label] if label in med.index else {}
        rows.append({"group": label, "funds": sorted(groups[label]),
                     **{f"median_{f}_pct" if f != "sharpe" and f != "beta" else f"median_{f}":
                        (pct(m[f]) if f not in ("sharpe", "beta") else round(float(m[f]), 2))
                        for f in cr.features_used if len(m)}})  # fmt: skip
    return {"n_clusters": cr.n_clusters,
            "silhouette": None if cr.silhouette is None else round(cr.silhouette, 3),
            "excluded": len(cr.excluded), **_cap(rows)}  # fmt: skip


TOOLS: dict[str, Callable[..., dict[str, Any]]] = {
    "filter_holdings": t_filter_holdings, "aggregate": t_aggregate, "top_n": t_top_n,
    "fund_detail": t_fund_detail, "flags_list": t_flags_list,
    "benchmark_compare": t_benchmark_compare, "cost_leak_summary": t_cost_leak_summary,
    "cluster_summary": t_cluster_summary,
}  # fmt: skip


def run_tool(ctx: ToolContext, name: str, args: Any) -> dict[str, Any]:
    """Validate and run one tool; errors come back as ``{"error": ...}``."""
    if name not in TOOLS:
        return {"error": f"unknown tool {name!r}; allowed: {list(TOOL_NAMES)}"}
    try:
        clean = validate_args(name, args)
        return TOOLS[name](ctx, **clean)
    except (ToolArgError, KeyError, ValueError, TypeError) as exc:
        return {"error": f"bad arguments for {name}: {exc}"}
