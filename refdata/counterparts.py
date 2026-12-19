"""Direct-plan counterpart of a Regular-plan scheme (L3)."""

from __future__ import annotations

import sqlite3

from rapidfuzz import fuzz

from refdata.matcher import load_schemes
from refdata.normalize import base_name

MIN_SCORE = 95


def direct_counterpart(code: str, conn: sqlite3.Connection) -> str | None:
    """The Direct plan of the same scheme: same fund house and option, base-name
    token_set_ratio >= 95 and the same SEBI category when both are known. Ties prefer the
    closest token_sort_ratio, then active schemes. A Direct code is returned as is.
    """
    schemes = load_schemes(conn)
    me = schemes[schemes["code"] == str(code)]
    if me.empty:
        return None
    s = me.iloc[0]
    if s["plan"] == "Direct":
        return str(code)
    pool = schemes[
        (schemes["amc_key"] == s["amc_key"])
        & (schemes["option"] == s["option"])
        & (schemes["plan"] == "Direct")
    ]
    if isinstance(s["sebi_category"], str):
        pool = pool[pool["sebi_category"].isna() | (pool["sebi_category"] == s["sebi_category"])]
    best: tuple | None = None
    mine = base_name(s["name"])
    for r in pool.to_dict("records"):
        score = fuzz.token_set_ratio(mine, r["base"])
        if score < MIN_SCORE:
            continue
        rank = (score, fuzz.token_sort_ratio(mine, r["base"]), int(r["active"]))
        if best is None or rank > best[0]:
            best = (rank, r["code"])
    return None if best is None else str(best[1])
