"""Link summary (SIP sheet) rows to ledger holdings (L2).

Name similarity decides; folio agreement only adds a bonus, because real sheets carry wrong or
swapped folios. Links never cross fund houses and are assigned one-to-one, best score first.
"""

from __future__ import annotations

import re
from typing import Any

import pandas as pd
from rapidfuzz import fuzz

from ingest.ledger import fund_house, normalise_name

NOISE_WORDS = frozenset({"growth", "plan", "option", "regular", "direct", "fund", "scheme"})
MIN_NAME_SCORE = 80
FOLIO_BONUS = 15
VARIANT_TIEBREAK = 10
LINK_COLUMNS = ["fund_key", "summary_src_row", "name_score", "folio_match", "fund_house_match"]

_NOTE_RE = re.compile(r"\bswitch", re.IGNORECASE)  # "... switched from X on 28-Feb-24 ..."
_PAREN_RE = re.compile(r"\([^)]*\)")


def core_name(name: Any) -> str:
    """Comparable fund name: text before any switch note, no parentheses, no noise words."""
    text = _PAREN_RE.sub(" ", _NOTE_RE.split(str(name or ""))[0])
    return " ".join(t for t in normalise_name(text).split() if t not in NOISE_WORDS)


def plan_variant(name: Any) -> str | None:
    """``'direct'`` / ``'regular'`` if the name says so (before any switch note), else None."""
    words = set(normalise_name(_NOTE_RE.split(str(name or ""))[0]).split())
    if "direct" in words and "regular" not in words:
        return "direct"
    if "regular" in words and "direct" not in words:
        return "regular"
    return None


def folio_digits(folio: Any) -> str:
    """Digits of a folio (``'1234567/89'`` -> ``'123456789'``); ``''`` if none."""
    if folio is None or (isinstance(folio, float) and pd.isna(folio)):
        return ""
    return re.sub(r"\D", "", str(folio))


def name_score(a: Any, b: Any) -> float:
    """``token_set_ratio`` of the two core names (0..100)."""
    ca, cb = core_name(a), core_name(b)
    return float(fuzz.token_set_ratio(ca, cb)) if ca and cb else 0.0


def link_summary(transactions: pd.DataFrame, funds_meta: pd.DataFrame | None) -> pd.DataFrame:
    """One row per accepted link: ``fund_key, summary_src_row, name_score, folio_match,
    fund_house_match``.

    A pair is a candidate only if both names have the same fund house and ``name_score >= 80``.
    Ranking: name_score + 15 if folio digits are equal, then the regular/direct tie-break
    (+10 same, -10 different), then ``token_sort_ratio``. Assignment is greedy and one-to-one.
    """
    empty = pd.DataFrame(columns=LINK_COLUMNS)
    if funds_meta is None or funds_meta.empty or transactions.empty:
        return empty
    holdings = (
        transactions.groupby("fund_key", sort=False)
        .agg(name=("fund_name_raw", "first"), folio=("folio", "first"))
        .reset_index()
    )
    order = {k: i for i, k in enumerate(holdings["fund_key"])}

    candidates: list[tuple] = []
    for s in funds_meta.itertuples(index=False):
        s_house, s_core = fund_house(core_name(s.name_raw)), core_name(s.name_raw)
        s_folio, s_variant = folio_digits(s.folio), plan_variant(s.name_raw)
        for h in holdings.itertuples(index=False):
            if not s_house or fund_house(core_name(h.name)) != s_house:
                continue
            score = name_score(s.name_raw, h.name)
            if score < MIN_NAME_SCORE:
                continue
            h_folio = folio_digits(h.folio)
            folio_match = bool(s_folio) and s_folio == h_folio
            h_variant = plan_variant(h.name)
            tiebreak = 0
            if s_variant and h_variant:
                tiebreak = VARIANT_TIEBREAK if s_variant == h_variant else -VARIANT_TIEBREAK
            rank = score + (FOLIO_BONUS if folio_match else 0)
            secondary = fuzz.token_sort_ratio(s_core, core_name(h.name))
            candidates.append(
                (-rank, -tiebreak, -secondary, int(s.src_row), order[h.fund_key],
                 h.fund_key, score, folio_match)
            )  # fmt: skip

    used_rows: set[int] = set()
    used_keys: set[str] = set()
    links: list[dict] = []
    for *_, src_row, _o, key, score, folio_match in sorted(candidates):
        if src_row in used_rows or key in used_keys:
            continue
        used_rows.add(src_row)
        used_keys.add(key)
        links.append(
            {
                "fund_key": key,
                "summary_src_row": src_row,
                "name_score": score,
                "folio_match": folio_match,
                "fund_house_match": True,
            }
        )
    if not links:
        return empty
    df = pd.DataFrame(links, columns=LINK_COLUMNS)
    df["_order"] = df["fund_key"].map(order)
    return df.sort_values("_order").drop(columns="_order").reset_index(drop=True)
