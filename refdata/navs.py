"""NAV history: download from mfapi.in, cache in SQLite, look up a NAV on a date (L3).

Only scheme codes are sent. Downloads may run in parallel threads; every SQLite write happens
in the calling thread.
"""

from __future__ import annotations

import sqlite3
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime
from typing import Any, Protocol

import numpy as np
import pandas as pd

from core.utils import get_logger, load_config, to_date
from refdata import RefDataError
from refdata import http as _http
from refdata.db import age_hours, get_meta, now_iso, set_meta, store_nav_history

_log = get_logger(__name__)
POLICIES = ("on_or_before", "on_or_after", "nearest")
FAIL_META_PREFIX = "navfail:"  # negative cache: a failed code is not retried until stale


class NavSource(Protocol):
    """Somewhere NAV histories come from."""

    name: str

    def fetch_history(self, code: str) -> list[tuple[date, float]]:
        """All (date, nav) points of a scheme. Raises RefDataError on any failure."""
        ...


class MfapiSource:
    """``GET {mfapi}/{code}`` -> ``{"meta": {...}, "data": [{"date", "nav"}], "status"}``."""

    name = "mfapi"

    def __init__(self, base_url: str | None = None) -> None:
        base = base_url or load_config("settings")["nav_sources"]["mfapi"]
        self.base_url = base.rstrip("/") + "/"

    def fetch_history(self, code: str) -> list[tuple[date, float]]:
        if not str(code).strip().isdigit():
            raise RefDataError(f"Not a scheme code: {code!r}")
        resp = _http.fetch(f"{self.base_url}{str(code).strip()}")
        try:
            payload = resp.json()
        except ValueError as exc:
            raise RefDataError(f"Scheme {code}: the NAV service did not return JSON.") from exc
        return parse_mfapi(code, payload)


def parse_mfapi(code: str, payload: Any) -> list[tuple[date, float]]:
    """Validate an mfapi payload; every point must parse or nothing is returned."""
    if not isinstance(payload, dict) or not isinstance(payload.get("data"), list):
        raise RefDataError(f"Scheme {code}: unexpected NAV payload shape.")
    status = payload.get("status")
    if status is not None and str(status).upper() != "SUCCESS":
        raise RefDataError(f"Scheme {code}: NAV service status {status!r}.")
    points: dict[date, float] = {}
    for item in payload["data"]:
        try:
            d = datetime.strptime(str(item["date"]), "%d-%m-%Y").date()
            nav = float(item["nav"])
        except (KeyError, TypeError, ValueError) as exc:
            raise RefDataError(f"Scheme {code}: malformed NAV point {item!r}.") from exc
        if nav > 0:
            points[d] = nav
    if not points:
        raise RefDataError(f"Scheme {code}: the NAV service returned no NAV history.")
    return sorted(points.items())


def _refresh_hours() -> float:
    return float(load_config("settings").get("nav_refresh_hours", 20))


def _meta(conn: sqlite3.Connection, code: str) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM nav_meta WHERE code = ?", (str(code),)).fetchone()


def is_fresh(conn: sqlite3.Connection, code: str) -> bool:
    """True if the cached history of ``code`` was fetched within ``nav_refresh_hours``."""
    meta = _meta(conn, code)
    age = age_hours(meta["fetched_at"]) if meta is not None else None
    return age is not None and age < _refresh_hours()


_HISTORY_MEMO: dict = {}  # {(db file, code): (fingerprint, frame)}


def read_history(conn: sqlite3.Connection, code: str) -> pd.DataFrame:
    """Cached history of ``code`` (no network): DataFrame[date, nav], oldest first.

    Memoised by database file and code; every call checks a cheap fingerprint of the stored
    rows (count, first and last date, NAV sum), so any write to that code's history, by any
    connection, is seen. Callers get a copy."""
    code = str(code)
    fp = tuple(conn.execute(
        "SELECT COUNT(*), MIN(date), MAX(date), TOTAL(nav) FROM nav_history "
        "WHERE code = ? AND nav IS NOT NULL", (code,)).fetchone())  # fmt: skip
    db = conn.execute("PRAGMA database_list").fetchone()[2] or f"memory:{id(conn)}"
    key = (db, code)
    hit = _HISTORY_MEMO.get(key)
    if hit is None or hit[0] != fp:
        if len(_HISTORY_MEMO) > 4096:
            _HISTORY_MEMO.clear()
        hit = (fp, _read_history(conn, code))
        _HISTORY_MEMO[key] = hit
    return hit[1].copy()


def _read_history(conn: sqlite3.Connection, code: str) -> pd.DataFrame:
    cur = conn.cursor()
    cur.row_factory = None  # plain tuples: thousands of points per scheme
    rows = cur.execute(
        "SELECT date, nav FROM nav_history WHERE code = ? AND nav IS NOT NULL ORDER BY date",
        (str(code),),
    ).fetchall()
    # ISO dates parsed in C; .astype(object) gives datetime.date values, as before.
    days = np.array([r[0] for r in rows], dtype="datetime64[D]").astype(object)
    navs = np.array([r[1] for r in rows], dtype=float)
    df = pd.DataFrame({"date": days, "nav": navs}, columns=["date", "nav"])
    df.attrs["stale"] = False
    return df


def get_nav_history(
    code: str, conn: sqlite3.Connection, refresh: bool = False, source: NavSource | None = None
) -> pd.DataFrame:
    """History of ``code`` as DataFrame[date, nav] (oldest first).

    Served from the cache when fresh; otherwise downloaded and upserted. If the download
    fails, the cache is served with ``attrs["stale"] = True``.

    Raises:
        RefDataError: the download failed and nothing is cached.
    """
    code = str(code)
    if not refresh and is_fresh(conn, code):
        return read_history(conn, code)
    src = source or MfapiSource()
    try:
        points = src.fetch_history(code)
    except RefDataError as exc:
        cached = read_history(conn, code)
        if cached.empty:
            raise RefDataError(
                f"No NAV history for scheme {code}: the download failed and nothing is cached. "
                f"({exc})"
            ) from exc
        _log.warning("Scheme %s: serving cached NAVs (%s)", code, exc)
        cached.attrs["stale"] = True
        return cached
    store_nav_history(conn, code, points, src.name)
    return read_history(conn, code)


def prefetch(
    codes: Any, conn: sqlite3.Connection, refresh: bool = False, source: NavSource | None = None
) -> dict[str, Any]:
    """Make sure every code's history is cached, downloading stale ones in parallel
    (at most ``settings.http.max_workers`` at a time).

    Returns ``{"downloaded": [...], "cached": [...], "failed": {code: message}}``. A failed
    code with an older cached copy is still usable (stale); see :func:`read_history`. A code
    that failed within ``nav_refresh_hours`` (e.g. a segregated portfolio whose NAVs are all
    zero) is not retried unless ``refresh``; it is reported in ``failed`` again.
    """
    unique = list(dict.fromkeys(str(c) for c in codes if c is not None and str(c).strip()))
    todo = [c for c in unique if refresh or not is_fresh(conn, c)]
    stats: dict[str, Any] = {"downloaded": [], "cached": [c for c in unique if c not in todo],
                             "failed": {}}  # fmt: skip
    if not refresh:
        for code in list(todo):
            age = age_hours(get_meta(conn, FAIL_META_PREFIX + code))
            if age is not None and age < _refresh_hours():
                todo.remove(code)
                stats["failed"][code] = "failed recently; not retried until the cache is stale"
    if not todo:
        return stats
    src = source or MfapiSource()

    def job(code: str) -> tuple[str, list[tuple[date, float]] | None, str | None]:
        try:
            return code, src.fetch_history(code), None
        except RefDataError as exc:
            return code, None, str(exc)

    workers = min(_http.http_settings()["max_workers"], len(todo))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        results = list(pool.map(job, todo))
    for code, points, error in results:  # SQLite writes stay in this thread
        if points is None:
            stats["failed"][code] = error
            if not _http.is_offline():
                set_meta(conn, FAIL_META_PREFIX + code, now_iso())
        else:
            store_nav_history(conn, code, points, src.name)
            stats["downloaded"].append(code)
    if stats["failed"]:
        _log.warning("NAV download failed for %d scheme(s)", len(stats["failed"]))
    return stats


def nav_on(
    code: str, d: Any, conn: sqlite3.Connection, policy: str = "on_or_before"
) -> tuple[date, float] | None:
    """The NAV of ``code`` on date ``d`` under ``policy``.

    ``on_or_before``: the last NAV on or before ``d`` (a Sunday or holiday gives the previous
    trading day); ``on_or_after``: the first on or after; ``nearest``: whichever is closer
    (ties go to the earlier). Returns None if no such NAV exists. Downloads the history first
    if it was never cached.
    """
    if policy not in POLICIES:
        raise ValueError(f"policy must be one of {POLICIES}")
    day = to_date(d)
    if day is None:
        raise ValueError(f"not a date: {d!r}")
    code = str(code)
    if _meta(conn, code) is None:
        get_nav_history(code, conn)
    iso = day.isoformat()
    before = conn.execute(
        "SELECT date, nav FROM nav_history WHERE code = ? AND date <= ? AND nav IS NOT NULL "
        "ORDER BY date DESC LIMIT 1",
        (code, iso),
    ).fetchone()
    after = conn.execute(
        "SELECT date, nav FROM nav_history WHERE code = ? AND date >= ? AND nav IS NOT NULL "
        "ORDER BY date LIMIT 1",
        (code, iso),
    ).fetchone()
    pick = {"on_or_before": before, "on_or_after": after}.get(policy)
    if policy == "nearest":
        if before is None or after is None:
            pick = before or after
        else:
            gap_b = (day - date.fromisoformat(before[0])).days
            gap_a = (date.fromisoformat(after[0]) - day).days
            pick = before if gap_b <= gap_a else after
    return None if pick is None else (date.fromisoformat(pick[0]), float(pick[1]))
