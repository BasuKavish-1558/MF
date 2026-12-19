"""Allocation (L5): filters, splits by dimension, hierarchy (sunburst/treemap), Sankey links.

Everything works on a holdings-shaped frame (``PortfolioModel.holdings`` or ``fund_metrics``)
and returns tidy DataFrames; the UI draws them. Weights are shares of ``current_value``
(missing values count as 0) and sum to 1 when anything is held.
"""

from __future__ import annotations

import itertools
from collections.abc import Iterable
from dataclasses import dataclass, fields
from typing import TYPE_CHECKING, Any

import pandas as pd

from analytics.common import rate
from core.utils import to_date

if TYPE_CHECKING:  # pragma: no cover
    from core.model import PortfolioModel

# Dimension name -> holdings column.
DIMENSIONS: dict[str, str] = {
    "asset_class": "asset_class", "sebi_category": "sebi_category",
    "user_category": "user_category", "amc": "amc", "plan": "plan", "account": "account",
    "mode": "mode", "status": "status", "fund": "fund_key",
}  # fmt: skip
UNKNOWN = "Unknown"
SPLIT_TAIL = ["n_funds", "invested", "current_value", "gain", "gain_pct", "weight", "xirr"]


@dataclass(frozen=True)
class FilterSpec:
    """Holding filters. A field left None does not filter. Text fields accept one value or a
    list (any of them; case ignored). ``profit``: "gain" | "loss" | "any". ``xirr_min`` /
    ``xirr_max`` need an ``xirr`` column (fund_metrics). ``date_from`` / ``date_to`` keep
    holdings active in that range (first_date <= date_to and last_txn_date >= date_from).
    ``text`` matches the fund name, scheme name or fund key."""

    amc: Any = None
    sebi_category: Any = None
    user_category: Any = None
    asset_class: Any = None
    plan: Any = None
    account: Any = None
    mode: Any = None
    status: Any = None
    profit: str | None = None
    xirr_min: float | None = None
    xirr_max: float | None = None
    date_from: Any = None
    date_to: Any = None
    fund_keys: Any = None
    text: str | None = None

    def is_empty(self) -> bool:
        return all(getattr(self, f.name) is None for f in fields(self))


_EQUALITY = ("amc", "sebi_category", "user_category", "asset_class", "plan", "account", "mode",
             "status")  # fmt: skip


def _values(value: Any) -> list[str]:
    items = [value] if isinstance(value, str) or not isinstance(value, Iterable) else list(value)
    return [str(v).strip().lower() for v in items]


def apply_filters(holdings: pd.DataFrame, spec: FilterSpec | None) -> pd.DataFrame:
    """The rows of ``holdings`` matching every set field of ``spec`` (a filtered copy)."""
    if spec is None or spec.is_empty():
        return holdings.copy()
    mask = pd.Series(True, index=holdings.index)
    for name in _EQUALITY:
        wanted = getattr(spec, name)
        if wanted is not None:
            col = holdings[name].fillna("").astype(str).str.strip().str.lower()
            mask &= col.isin(_values(wanted))
    if spec.profit in ("gain", "loss"):
        gain = pd.to_numeric(holdings["total_gain"], errors="coerce")
        mask &= gain > 0 if spec.profit == "gain" else gain < 0
    elif spec.profit not in (None, "any"):
        raise ValueError(f"profit must be 'gain', 'loss' or 'any', not {spec.profit!r}")
    if spec.xirr_min is not None or spec.xirr_max is not None:
        if "xirr" not in holdings.columns:
            raise KeyError("xirr_min / xirr_max need an 'xirr' column (use fund_metrics).")
        x = pd.to_numeric(holdings["xirr"], errors="coerce")
        if spec.xirr_min is not None:
            mask &= x >= float(spec.xirr_min)
        if spec.xirr_max is not None:
            mask &= x <= float(spec.xirr_max)
    if spec.date_from is not None:
        start = to_date(spec.date_from)
        mask &= holdings["last_txn_date"].map(lambda d: pd.notna(d) and d >= start)
    if spec.date_to is not None:
        end = to_date(spec.date_to)
        mask &= holdings["first_date"].map(lambda d: pd.notna(d) and d <= end)
    if spec.fund_keys is not None:
        mask &= holdings["fund_key"].isin(list(spec.fund_keys))
    if spec.text:
        needle = spec.text.strip().lower()
        hay = (holdings["fund_key"].astype(str) + " " + holdings["name"].fillna("").astype(str)
               + " " + holdings["scheme_name"].fillna("").astype(str)).str.lower()  # fmt: skip
        mask &= hay.str.contains(needle, regex=False)
    return holdings[mask.astype(bool)].copy()


def _num(df: pd.DataFrame, col: str) -> pd.Series:
    return pd.to_numeric(df[col], errors="coerce").fillna(0.0).astype(float)


def _columns(by: str | list[str]) -> list[str]:
    dims = [by] if isinstance(by, str) else list(by)
    bad = [d for d in dims if d not in DIMENSIONS]
    if bad:
        raise ValueError(f"unknown split dimension(s) {bad}; use {sorted(DIMENSIONS)}")
    return dims


def _labelled(holdings: pd.DataFrame, dims: list[str]) -> pd.DataFrame:
    df = holdings.copy()
    for dim in dims:
        col = DIMENSIONS[dim]
        df[dim] = df[col].map(lambda v: UNKNOWN if pd.isna(v) or str(v).strip() == ""
                              else str(v))  # fmt: skip
    return df


def split(
    holdings: pd.DataFrame, by: str | list[str], value: str = "current_value",
    model: PortfolioModel | None = None,
) -> pd.DataFrame:  # fmt: skip
    """DataFrame[group..., n_funds, invested, current_value, gain, gain_pct, weight, xirr].

    invested = invested_gross; gain = total_gain; weight = share of ``value``; xirr = group XIRR
    (needs ``model``; else None). Sorted by value, largest first. Empty input -> empty frame.
    """
    dims = _columns(by)
    if holdings.empty:
        return pd.DataFrame(columns=[*dims, *SPLIT_TAIL])
    df = _labelled(holdings, dims)
    df["_v"] = _num(df, value)
    df["_inv"] = _num(df, "invested_gross")
    df["_gain"] = _num(df, "total_gain")
    total = float(df["_v"].sum())
    rows = []
    for keys, grp in df.groupby(dims, sort=False, dropna=False):
        keys = keys if isinstance(keys, tuple) else (keys,)
        inv, gain, val = float(grp["_inv"].sum()), float(grp["_gain"].sum()), float(grp["_v"].sum())
        x = None
        if model is not None:
            from analytics.returns import group_returns

            x = group_returns(model, list(grp["fund_key"]))
        rows.append({**dict(zip(dims, keys, strict=True)), "n_funds": len(grp),
                     "invested": inv, "current_value": val, "gain": gain,
                     "gain_pct": rate(gain / inv) if inv > 0 else None,
                     "weight": val / total if total > 0 else None, "xirr": rate(x)})  # fmt: skip
    out = pd.DataFrame(rows, columns=[*dims, *SPLIT_TAIL])
    return out.sort_values(["current_value", *dims], ascending=[False, *[True] * len(dims)],
                           kind="stable").reset_index(drop=True)  # fmt: skip


def hierarchy(holdings: pd.DataFrame, path: list[str], value: str = "current_value"
              ) -> pd.DataFrame:  # fmt: skip
    """Sunburst / treemap frame: DataFrame[ids, labels, parents, value, color_value].

    One row per node of every level of ``path``; ``ids`` join the labels with "/", top-level
    nodes have parent "". A parent's value is the sum of its children. color_value = the
    node's gain / invested (None when nothing was invested)."""
    dims = _columns(path)
    cols = ["ids", "labels", "parents", "value", "color_value"]
    if holdings.empty:
        return pd.DataFrame(columns=cols)
    df = _labelled(holdings, dims)
    df["_v"], df["_inv"], df["_gain"] = _num(df, value), _num(df, "invested_gross"), _num(
        df, "total_gain")  # fmt: skip
    rows = []
    for level in range(1, len(dims) + 1):
        for keys, grp in df.groupby(dims[:level], sort=True, dropna=False):
            keys = keys if isinstance(keys, tuple) else (keys,)
            inv = float(grp["_inv"].sum())
            rows.append({"ids": "/".join(keys), "labels": keys[-1],
                         "parents": "/".join(keys[:-1]), "value": float(grp["_v"].sum()),
                         "color_value": rate(float(grp["_gain"].sum()) / inv) if inv > 0
                         else None})  # fmt: skip
    return pd.DataFrame(rows, columns=cols)


def flow_links(holdings: pd.DataFrame, path: list[str] | None = None,
               value: str = "current_value") -> pd.DataFrame:  # fmt: skip
    """Sankey rows DataFrame[source, target, value] between consecutive levels of ``path``
    (default account -> plan -> asset_class -> amc). Node names are "dimension: label", so
    flows are conserved at every middle node."""
    dims = _columns(path or ["account", "plan", "asset_class", "amc"])
    cols = ["source", "target", "value"]
    if holdings.empty or len(dims) < 2:
        return pd.DataFrame(columns=cols)
    df = _labelled(holdings, dims)
    df["_v"] = _num(df, value)
    rows = []
    for a, b in itertools.pairwise(dims):
        for (x, y), grp in df.groupby([a, b], sort=True, dropna=False):
            rows.append({"source": f"{a}: {x}", "target": f"{b}: {y}",
                         "value": float(grp["_v"].sum())})  # fmt: skip
    return pd.DataFrame(rows, columns=cols)


def top_bottom(holdings: pd.DataFrame, n: int = 5, by: str = "total_gain"
               ) -> tuple[pd.DataFrame, pd.DataFrame]:  # fmt: skip
    """(top n, bottom n) rows by ``total_gain`` or ``xirr`` (rows without a value left out)."""
    if by not in ("total_gain", "xirr"):
        raise ValueError("by must be 'total_gain' or 'xirr'")
    if by not in holdings.columns:
        raise KeyError(f"no {by!r} column (use fund_metrics for xirr)")
    df = holdings.copy()
    df["_k"] = pd.to_numeric(df[by], errors="coerce")
    df = df[df["_k"].notna()]
    top = df.sort_values(["_k", "fund_key"], ascending=[False, True], kind="stable").head(n)
    bottom = df.sort_values(["_k", "fund_key"], ascending=[True, True], kind="stable").head(n)
    return top.drop(columns="_k").reset_index(drop=True), bottom.drop(columns="_k").reset_index(
        drop=True)  # fmt: skip
