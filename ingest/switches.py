"""Switch pairing (L1): a REDEEM in fund A + a BUY in fund B of the same fund house ->
``SWITCH_OUT`` / ``SWITCH_IN`` sharing one ``link_id``."""

from __future__ import annotations

import pandas as pd

from ingest.ledger import fund_house

MAX_DAYS = 5
AMOUNT_TOLERANCE = 0.005
MIN_AMOUNT = 1_000.0


def pair_switches(
    df: pd.DataFrame,
    max_days: int = MAX_DAYS,
    tolerance: float = AMOUNT_TOLERANCE,
    min_amount: float = MIN_AMOUNT,
) -> pd.DataFrame:
    """Return a copy of ``df`` with switch pairs re-typed and linked.

    A REDEEM row and a BUY row are paired when all hold: same fund house (first word of the
    normalised name), different ``fund_key``, absolute amounts within ``tolerance`` (0.5%) of
    each other and at least ``min_amount``, and the BUY dated 0..``max_days`` days on/after the
    REDEEM. Each row is used once; the closest dates are paired first. ``link_id`` values are
    numbered 1, 2, ... in REDEEM date order.
    """
    out = df.copy()
    out.attrs = dict(df.attrs)
    if "link_id" not in out.columns:
        out["link_id"] = pd.array([pd.NA] * len(out), dtype="Int64")
    if out.empty:
        return out

    valid = out["date"].notna() & out["amount"].notna()
    redeems = out.index[(out["type"] == "REDEEM") & valid].tolist()
    buys = out.index[(out["type"] == "BUY") & valid].tolist()
    houses = out["fund_name_raw"].map(fund_house)

    candidates: list[tuple[int, float, int, int, int]] = []
    for i in redeems:
        r_amt, r_date = abs(float(out.at[i, "amount"])), out.at[i, "date"]
        if r_amt < min_amount:
            continue
        for j in buys:
            if houses[i] != houses[j] or out.at[i, "fund_key"] == out.at[j, "fund_key"]:
                continue
            gap = (out.at[j, "date"] - r_date).days
            if not 0 <= gap <= max_days:
                continue
            b_amt = abs(float(out.at[j, "amount"]))
            diff = abs(r_amt - b_amt)
            if b_amt < min_amount or diff > tolerance * max(r_amt, b_amt):
                continue
            candidates.append((gap, diff, int(out.at[i, "src_row"]), i, j))

    used: set[int] = set()
    pairs: list[tuple[int, int]] = []
    for _gap, _diff, _row, i, j in sorted(candidates):
        if i in used or j in used:
            continue
        used.update((i, j))
        pairs.append((i, j))

    pairs.sort(key=lambda p: (out.at[p[0], "date"], int(out.at[p[0], "src_row"])))
    start = int(out["link_id"].max()) + 1 if out["link_id"].notna().any() else 1
    for link, (i, j) in enumerate(pairs, start=start):
        out.at[i, "type"] = "SWITCH_OUT"
        out.at[j, "type"] = "SWITCH_IN"
        out.at[i, "link_id"] = link
        out.at[j, "link_id"] = link
    return out
