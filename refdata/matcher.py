"""Match each holding to an AMFI scheme code, verified against the sheet's own NAVs (L3).

Scheme identification only: the NAVs compared are the historical NAVs of the holding's
transactions (supporting evidence for which scheme it is). The current NAV / valuation is never
checked here; it is entered by the user and used as is (``core.current_nav``).

Candidates come from the scheme master by fund house, option, plan and name similarity; the
NAVs recorded in the ledger are then compared with each candidate's NAV history. A scheme is
accepted only when its NAVs fit (MAPE below ``matching.nav_mape_accept``) and clearly better
than the runner-up. Without NAV points a near-exact name can still match (``name_only``).
"""

from __future__ import annotations

import bisect
import sqlite3
from dataclasses import dataclass, field
from datetime import date
from typing import Any

import pandas as pd
from rapidfuzz import fuzz

from core.utils import get_logger, load_config
from refdata import RefDataError
from refdata.amfi import search_inactive
from refdata.db import now_iso, upsert_match
from refdata.navs import prefetch, read_history
from refdata.normalize import amc_key, base_name, plan_from_name

_log = get_logger(__name__)

MATCHED, NEEDS_CONFIRMATION, UNMATCHED = "MATCHED", "NEEDS_CONFIRMATION", "UNMATCHED"
MATCH_COLUMNS = [
    "fund_key", "status", "code", "scheme_name", "method", "mape", "n_points", "plan",
    "option", "name_score", "sebi_category", "decided_by", "candidates",
]  # fmt: skip
MAX_POINTS = 40
FIRST_STAGE = 5  # candidates verified first (by name score); the rest only if still undecided
FULL_CHECK_POINTS = 3  # holdings with fewer NAV points always verify every candidate
RENAME_SCORE = 80


@dataclass(frozen=True)
class HoldingQuery:
    """What the matcher knows about one holding (no folio or personal data)."""

    fund_key: str
    name: str
    nav_points: tuple[tuple[date, float], ...] = ()
    plan_hint: str | None = None
    option_hint: str = "Growth"


@dataclass
class MatchResult:
    """Outcome for one holding. ``code`` is None unless MATCHED; ``candidates`` holds the
    best three (code, scheme_name, plan, option, name_score, mape, n_points)."""

    fund_key: str
    status: str
    code: str | None
    scheme_name: str | None
    method: str
    mape: float | None
    n_points: int
    plan: str | None
    option: str | None
    name_score: float | None
    candidates: list[dict[str, Any]] = field(default_factory=list)
    sebi_category: str | None = None
    decided_by: str = "auto"

    def as_row(self) -> dict[str, Any]:
        return {c: getattr(self, c) for c in MATCH_COLUMNS}


def matching_settings() -> dict[str, float]:
    """``settings.matching`` with defaults."""
    cfg = dict(load_config("settings").get("matching") or {})
    defaults = {"name_min_score": 60, "max_candidates": 15, "nav_mape_accept": 0.01,
                "ambiguity_margin": 0.002, "name_only_accept": 90, "nav_window_days": 3}  # fmt: skip
    return {k: float(cfg.get(k, v)) for k, v in defaults.items()}


_SCHEMES_MEMO: list[Any] = []  # [connection, stamp, frame]: one slot


def load_schemes(conn: sqlite3.Connection) -> pd.DataFrame:
    """All cached schemes with ``amc_key`` and ``base`` (normalised name) columns.

    Memoised for the last connection until any write: this connection's ``total_changes`` or
    another connection's commit (``PRAGMA data_version``) invalidates it. Callers get a copy."""
    stamp = (conn.total_changes, conn.execute("PRAGMA data_version").fetchone()[0])
    if _SCHEMES_MEMO and _SCHEMES_MEMO[0] is conn and _SCHEMES_MEMO[1] == stamp:
        return _SCHEMES_MEMO[2].copy()
    df = _read_schemes(conn)
    _SCHEMES_MEMO[:] = [conn, stamp, df]
    return df.copy()


def _read_schemes(conn: sqlite3.Connection) -> pd.DataFrame:
    df = pd.read_sql_query(
        "SELECT code, amc, name, plan, option, sebi_category, active, latest_nav FROM schemes",
        conn,
    )
    df["amc_key"] = [amc_key(a) if isinstance(a, str) and a else amc_key(n)
                     for a, n in zip(df["amc"], df["name"], strict=True)]  # fmt: skip
    df["base"] = [base_name(n) for n in df["name"]]
    return df


def _options(hint: str) -> set[str]:
    # A scheme name with no option word is usually the growth (only) option.
    return {hint, "Other"} if hint == "Growth" else {hint}


def _with_plan(pool: pd.DataFrame, plan: str | None) -> pd.DataFrame:
    """Rows of ``plan`` plus rows whose plan AMFI does not state (NAVs decide)."""
    return pool if not plan else pool[(pool["plan"] == plan) | pool["plan"].isna()]


def query_plan(q: HoldingQuery) -> str | None:
    """Plan from the ledger name, else the hint (None = both plans)."""
    return plan_from_name(q.name) or q.plan_hint


def select_candidates(q: HoldingQuery, schemes: pd.DataFrame) -> list[dict[str, Any]]:
    """Candidate schemes ranked by name score (before NAV verification)."""
    cfg = matching_settings()
    key, qbase, plan = amc_key(q.name), base_name(q.name), query_plan(q)
    pool = schemes[schemes["amc_key"] == key]
    same_house = not pool.empty
    if not same_house:
        pool = schemes
    pool = _with_plan(pool[pool["option"].isin(_options(q.option_hint))], plan)
    if pool.empty:
        return []
    scores = pd.Series([fuzz.token_set_ratio(qbase, b) for b in pool["base"]], index=pool.index)
    # token_set_ratio scores a subset name 100 ("nifty 50 index" inside "nifty 500 momentum
    # 50 index"); token_sort_ratio breaks such ties.
    sort = pd.Series([fuzz.token_sort_ratio(qbase, b) for b in pool["base"]], index=pool.index)
    pool = pool.assign(name_score=scores, name_sort=sort).sort_values(
        ["name_score", "name_sort", "active"], ascending=[False, False, False], kind="stable"
    )
    limit = int(cfg["max_candidates"])
    chosen = pool[pool["name_score"] >= cfg["name_min_score"]].head(limit)
    if len(chosen) < 3 and same_house:  # renames: same house, any name score
        rest = pool.drop(chosen.index).head(limit - len(chosen))
        chosen = pd.concat([chosen, rest])
    cols = ["code", "name", "plan", "option", "sebi_category", "name_score", "name_sort", "active"]
    return [
        {**r, "name_score": float(r["name_score"]), "name_sort": float(r["name_sort"]),
         "mape": None, "n_points": 0}
        for r in chosen[cols].to_dict("records")
    ]  # fmt: skip


def nav_error(
    points: list[tuple[date, float]], history: pd.DataFrame, window: int | None = None
) -> tuple[float | None, int]:
    """Mean absolute % error of the sheet NAVs against a history (at most the 40 most recent
    points). Each point uses the smallest error among the NAV on-or-before it, on-or-after it
    and up to ``window`` further trading days either side (``matching.nav_window_days``; a
    sheet often records the SIP date while units are allotted at a NAV a few days away;
    ``window=0`` is the strict rule). Points dated before the history starts (e.g. an NFO
    allotment) cannot be checked and are skipped."""
    if history.empty or not points:
        return None, 0
    if window is None:
        window = int(matching_settings()["nav_window_days"])
    dates = history["date"].tolist()
    navs = history["nav"].tolist()
    errors: list[float] = []
    usable = [p for p in sorted(points) if p[0] >= dates[0]]
    for d, nav in usable[-MAX_POINTS:]:
        before = bisect.bisect_right(dates, d) - 1  # on or before (exists: d >= first date)
        after = bisect.bisect_left(dates, d)  # on or after (may be past the end)
        lo, hi = max(before - window, 0), min(after + window, len(navs) - 1)
        errors.append(min(abs(nav - navs[i]) / navs[i] for i in range(lo, hi + 1)))
    if not errors:
        return None, 0
    return sum(errors) / len(errors), len(errors)


def _verify(q: HoldingQuery, cands: list[dict], histories: dict[str, pd.DataFrame]) -> None:
    for c in cands:
        if c["code"] in histories:
            points, hist = list(q.nav_points), histories[c["code"]]
            c["mape"], c["n_points"] = nav_error(points, hist)
            c["mape_strict"] = nav_error(points, hist, window=0)[0]


def _separated(best: dict, second: dict, margin: float) -> bool:
    """The runner-up is clearly worse: by ``margin`` under the windowed error OR under the
    strict on-the-date error (the window can make a neighbour's NAV look close; an exact fit
    on the recorded date still tells them apart)."""
    if second["mape"] - best["mape"] >= margin:
        return True
    b, s = best.get("mape_strict"), second.get("mape_strict")
    return b is not None and s is not None and s - b >= margin


def _accepted(cands: list[dict], cfg: dict[str, float]) -> bool:
    return any(c["mape"] is not None and c["mape"] < cfg["nav_mape_accept"] for c in cands)


def _ranked(cands: list[dict]) -> list[dict]:
    return sorted(
        cands,
        key=lambda c: (c["mape"] is None, c["mape"] if c["mape"] is not None else 0.0,
                       -c["name_score"], -_sort_score(c)),
    )  # fmt: skip


def _sort_score(c: dict) -> float:
    return float(c.get("name_sort", c["name_score"]))


def _by_name(cands: list[dict]) -> list[dict]:
    return sorted(cands, key=lambda c: (-c["name_score"], -_sort_score(c)))


def _name_first(ranked: list[dict], accept: float) -> list[dict]:
    """NAV ranking with name-consistent fits first: when a candidate whose name matches
    (score >= 80) fits the NAVs, a renamed scheme that fits slightly better does not win
    (one noisy point should not override a clear name); a rename wins only when no
    name-consistent candidate fits."""
    named = [c for c in ranked if c["name_score"] >= RENAME_SCORE
             and c["mape"] is not None and c["mape"] < accept]  # fmt: skip
    return named + [c for c in ranked if c not in named] if named else ranked


def decide(q: HoldingQuery, cands: list[dict]) -> MatchResult:
    """Turn verified candidates into a :class:`MatchResult` (see module docstring)."""
    cfg = matching_settings()
    if q.nav_points:
        ranked = _name_first(_ranked(cands), cfg["nav_mape_accept"])
    else:
        ranked = _by_name(cands)
    top = [
        {k: c[k] for k in ("code", "name", "plan", "option", "name_score", "mape", "n_points")}
        for c in ranked[:3]
    ]
    for t in top:
        t["scheme_name"] = t.pop("name")

    def result(status: str, method: str, best: dict | None) -> MatchResult:
        take = best if status == MATCHED else None
        return MatchResult(
            fund_key=q.fund_key, status=status, method=method,
            code=None if take is None else str(take["code"]),
            scheme_name=None if take is None else take["name"],
            mape=None if best is None else best["mape"],
            n_points=0 if best is None else int(best["n_points"]),
            plan=None if take is None else take["plan"],
            option=None if take is None else take["option"],
            name_score=None if best is None else best["name_score"],
            sebi_category=None if take is None else take.get("sebi_category"),
            candidates=top,
        )  # fmt: skip

    if not ranked:
        return result(UNMATCHED, "no_candidates", None)
    best = ranked[0]
    if not q.nav_points:
        tied = [c for c in ranked if (c["name_score"], _sort_score(c))
                == (best["name_score"], _sort_score(best))]  # fmt: skip
        clear = query_plan(q) is not None and len(tied) == 1 and isinstance(best["plan"], str)
        if best["name_score"] >= cfg["name_only_accept"] and clear:
            return result(MATCHED, "name_only", best)
        return result(NEEDS_CONFIRMATION, "name_weak", best)
    if best["mape"] is None or best["mape"] >= cfg["nav_mape_accept"]:
        return result(NEEDS_CONFIRMATION, "history_mismatch", best)
    named = best["name_score"] >= RENAME_SCORE
    rivals = [c for c in ranked[1:] if c["mape"] is not None
              and (not named or c["name_score"] >= RENAME_SCORE)]  # fmt: skip
    if rivals and not _separated(best, rivals[0], cfg["ambiguity_margin"]):
        return result(NEEDS_CONFIRMATION, "ambiguous", best)
    method = "nav_verified" if named else "nav_verified_rename"
    return result(MATCHED, method, best)


RENAME_POOL = 40
RENAME_NAV_RATIO = 3.0


def rename_candidates(q: HoldingQuery, schemes: pd.DataFrame, known: set[str]) -> list[dict]:
    """Fallback when no candidate fits the NAVs: every other active scheme of the same fund
    house, option and plan whose latest NAV is within 3x of the sheet's latest NAV (catches
    renames such as "Bluechip" -> "Large Cap"); at most 40, best names first."""
    key = amc_key(q.name)
    pool = schemes[(schemes["amc_key"] == key) & (schemes["active"] == 1)
                   & ~schemes["code"].isin(known)]  # fmt: skip
    pool = _with_plan(pool[pool["option"].isin(_options(q.option_hint))], query_plan(q))
    if pool.empty or not q.nav_points:
        return []
    last = max(q.nav_points)[1]
    ratio = pool["latest_nav"] / last
    pool = pool[ratio.between(1 / RENAME_NAV_RATIO, RENAME_NAV_RATIO)]
    qbase = base_name(q.name)
    pool = pool.assign(
        name_score=[float(fuzz.token_set_ratio(qbase, b)) for b in pool["base"]],
        name_sort=[float(fuzz.token_sort_ratio(qbase, b)) for b in pool["base"]],
    )
    pool = pool.sort_values(["name_score", "name_sort"], ascending=False, kind="stable")
    pool = pool.head(RENAME_POOL)
    cols = ["code", "name", "plan", "option", "sebi_category", "name_score", "name_sort", "active"]
    return [{**r, "mape": None, "n_points": 0} for r in pool[cols].to_dict("records")]


def _search_text(q: HoldingQuery) -> str:
    return base_name(q.name)


def _run(
    queries: list[HoldingQuery], conn: sqlite3.Connection, refresh: bool
) -> tuple[list[MatchResult], dict[str, Any]]:
    """Select, prefetch (staged), verify and decide for many holdings."""
    cfg = matching_settings()
    schemes = load_schemes(conn)
    cands = {q.fund_key: select_candidates(q, schemes) for q in queries}
    info: dict[str, Any] = {"downloaded": 0, "failed": {}, "searched": [], "stale_codes": [],
                            "unavailable": []}  # fmt: skip
    histories: dict[str, pd.DataFrame] = {}

    def fetch(codes: set[str]) -> None:
        need = sorted(c for c in codes if c not in histories)
        if not need:
            return
        stats = prefetch(need, conn, refresh=refresh)
        info["downloaded"] += len(stats["downloaded"])
        info["failed"].update(stats["failed"])
        for code in need:
            histories[code] = read_history(conn, code)
            if code in stats["failed"]:
                info["stale_codes" if not histories[code].empty else "unavailable"].append(code)

    def stage(qs: list[HoldingQuery], first: bool) -> None:
        wanted: set[str] = set()
        for q in qs:
            picked = cands[q.fund_key][:FIRST_STAGE] if first else cands[q.fund_key]
            wanted.update(c["code"] for c in picked)
        fetch(wanted)
        for q in qs:
            _verify(q, cands[q.fund_key], histories)

    with_points = [q for q in queries if q.nav_points]
    stage(with_points, first=True)
    # Stage 2: undecided holdings, and holdings with few points (a coincidental fit is likely
    # there, so every candidate is checked for ambiguity).
    stage([q for q in with_points
           if len(q.nav_points) < FULL_CHECK_POINTS or not _accepted(cands[q.fund_key], cfg)],
          first=False)  # fmt: skip
    widen = [q for q in with_points if not _accepted(cands[q.fund_key], cfg)]
    for q in widen:
        known = {c["code"] for c in cands[q.fund_key]}
        cands[q.fund_key].extend(rename_candidates(q, schemes, known))
    stage(widen, first=False)

    # Last resort: the scheme may be inactive (merged / renamed) and absent from NAVAll.
    for q in queries:
        if cands[q.fund_key] and (not q.nav_points or _accepted(cands[q.fund_key], cfg)):
            continue
        text = _search_text(q)
        found = search_inactive(text, conn, refresh=refresh)
        info["searched"].append(text)
        if found.empty:
            continue
        schemes = load_schemes(conn)
        known = {c["code"] for c in cands[q.fund_key]}
        extra = [c for c in select_candidates(q, schemes) if c["code"] not in known]
        extra += [c for c in _search_candidates(q, schemes, found) if c["code"] not in known]
        extra = list({c["code"]: c for c in extra}.values())
        cands[q.fund_key].extend(extra)
        if q.nav_points:
            fetch({c["code"] for c in extra})
            _verify(q, cands[q.fund_key], histories)
    info["stale"] = bool(info["stale_codes"])  # results rest on an old cached copy
    return [decide(q, cands[q.fund_key]) for q in queries], info


def _search_candidates(q: HoldingQuery, schemes: pd.DataFrame, found: pd.DataFrame) -> list[dict]:
    """Search results that fit the holding's plan and option (any fund house)."""
    plan = query_plan(q)
    rows = schemes[schemes["code"].isin(found["code"])]
    rows = _with_plan(rows[rows["option"].isin(_options(q.option_hint))], plan)
    qbase = base_name(q.name)
    return [
        {"code": r["code"], "name": r["name"], "plan": r["plan"], "option": r["option"],
         "sebi_category": r["sebi_category"], "active": r["active"],
         "name_score": float(fuzz.token_set_ratio(qbase, r["base"])),
         "name_sort": float(fuzz.token_sort_ratio(qbase, r["base"])), "mape": None,
         "n_points": 0}
        for r in rows.to_dict("records")
    ]  # fmt: skip


def match_fund(q: HoldingQuery, conn: sqlite3.Connection, refresh: bool = False) -> MatchResult:
    """Match one holding (nothing is persisted; see :func:`match_all`)."""
    return _run([q], conn, refresh)[0][0]


def _user_rows(conn: sqlite3.Connection) -> dict[str, dict[str, Any]]:
    rows = conn.execute(
        "SELECT m.*, s.sebi_category FROM matches m LEFT JOIN schemes s ON s.code = m.code "
        "WHERE m.decided_by = 'user'"
    ).fetchall()
    return {r["fund_key"]: dict(r) for r in rows}


def match_all(
    queries: list[HoldingQuery], conn: sqlite3.Connection, refresh: bool = False
) -> pd.DataFrame:
    """Match every holding, persist to ``matches`` and return one row per query
    (:data:`MATCH_COLUMNS`). Rows decided by the user are returned as stored and never
    overwritten. ``attrs``: ``stale`` (a refresh failed and an older cached history was
    used; codes in ``stale_codes``), ``unavailable`` (failed with nothing cached),
    ``downloaded``, ``failed``, ``searched``."""
    user = _user_rows(conn)
    todo = [q for q in queries if q.fund_key not in user]
    if todo:
        results, info = _run(todo, conn, refresh)
    else:
        results, info = [], {"downloaded": 0, "failed": {}, "searched": [], "stale_codes": [],
                             "unavailable": [], "stale": False}  # fmt: skip
    by_key = {r.fund_key: r for r in results}
    rows: list[dict[str, Any]] = []
    for q in queries:
        if q.fund_key in user:
            u = user[q.fund_key]
            rows.append(
                {c: u.get(c) for c in MATCH_COLUMNS if c != "candidates"} | {"candidates": []}
            )
            continue
        r = by_key[q.fund_key]
        upsert_match(
            conn,
            {**r.as_row(), "decided_by": "auto", "at": now_iso()},
            protect_user=True,
        )
        rows.append(r.as_row())
    df = pd.DataFrame(rows, columns=MATCH_COLUMNS)
    df.attrs.update(info)
    _log.info("Matched %d holdings (%d downloads)", len(df), info["downloaded"])
    return df


def _scheme(conn: sqlite3.Connection, code: str) -> sqlite3.Row:
    row = conn.execute("SELECT * FROM schemes WHERE code = ?", (str(code),)).fetchone()
    if row is None:
        raise RefDataError(f"Scheme code {code} is not in the scheme master.")
    return row


def set_match(fund_key: str, code: str, conn: sqlite3.Connection) -> MatchResult:
    """Record the user's choice: ``fund_key`` is ``code`` (status MATCHED, method user)."""
    s = _scheme(conn, code)
    res = MatchResult(
        fund_key=fund_key, status=MATCHED, code=str(code), scheme_name=s["name"],
        method="user", mape=None, n_points=0, plan=s["plan"], option=s["option"],
        name_score=None, sebi_category=s["sebi_category"], decided_by="user",
    )  # fmt: skip
    upsert_match(conn, {**res.as_row(), "at": now_iso()})
    return res


def clear_match(fund_key: str, conn: sqlite3.Connection) -> bool:
    """Forget any stored match for ``fund_key`` (the next ``match_all`` decides again)."""
    with conn:
        cur = conn.execute("DELETE FROM matches WHERE fund_key = ?", (fund_key,))
    return cur.rowcount > 0


def stored_matches(conn: sqlite3.Connection) -> pd.DataFrame:
    """The ``matches`` table as a DataFrame."""
    return pd.read_sql_query("SELECT * FROM matches ORDER BY fund_key", conn)
