"""Build matcher queries from L1/L2 frames (plain DataFrames; no ingest/quality imports)."""

from __future__ import annotations

from typing import Any

import pandas as pd

from refdata.matcher import HoldingQuery

AGENT_PLAN = {"BM": "Regular", "KB": "Direct"}
NFO_NAV = 10.0  # new-fund-offer allotment at face value: fits any new or flat-NAV scheme


def _plan_hints(funds_meta: pd.DataFrame | None, links: pd.DataFrame | None) -> dict[str, str]:
    if funds_meta is None or links is None or funds_meta.empty or links.empty:
        return {}
    agent_by_row = {
        int(r): str(a).strip().upper()
        for r, a in zip(funds_meta["src_row"], funds_meta["agent"], strict=True)
        if pd.notna(r) and isinstance(a, str)
    }
    hints: dict[str, str] = {}
    for key, row in zip(links["fund_key"], links["summary_src_row"], strict=True):
        if pd.isna(row):
            continue
        plan = AGENT_PLAN.get(agent_by_row.get(int(row), ""))
        if plan:
            hints[str(key)] = plan
    return hints


def queries_from_frames(
    transactions: pd.DataFrame,
    funds_meta: pd.DataFrame | None = None,
    links: pd.DataFrame | None = None,
) -> list[HoldingQuery]:
    """One :class:`HoldingQuery` per ``fund_key`` (in ledger order).

    ``nav_points`` are the (date, nav) pairs of dated cash-flow rows with a positive NAV.
    Left out: zero/negative NAVs (an L2 issue), VALUATION snapshots (the sheet's "current"
    NAV is often a stale copy from an earlier date) and a NAV repeated unchanged from the
    holding's previous row (copied forward, not the NAV of that date) and an NFO allotment at
    exactly 10 (it carries no information about which scheme it is). ``plan_hint`` comes
    from the linked summary row's agent: BM -> Regular, KB -> Direct.
    """
    hints = _plan_hints(funds_meta, links)
    out: list[HoldingQuery] = []
    for key, grp in transactions.groupby("fund_key", sort=False):
        names = grp["fund_name_raw"].dropna()
        points: dict[Any, float] = {}
        rows = grp[grp["type"] != "VALUATION"]
        rows = rows[rows["date"].notna() & rows["nav"].notna()]
        rows = rows.sort_values("date", kind="stable")
        previous: float | None = None
        for d, nav in zip(rows["date"], rows["nav"].astype(float), strict=True):
            if nav <= 0 or round(nav, 4) == NFO_NAV:
                continue
            if nav != previous:
                points.setdefault(d, nav)
            previous = nav
        out.append(
            HoldingQuery(
                fund_key=str(key),
                name=str(names.iloc[0]) if not names.empty else str(key),
                nav_points=tuple(sorted(points.items())),
                plan_hint=hints.get(str(key)),
            )
        )
    return out
