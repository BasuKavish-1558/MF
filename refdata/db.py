"""SQLite cache for L3 (scheme master, NAV history, matches, benchmarks).

All writes are upserts, so re-running never creates duplicate rows.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterable
from datetime import date, datetime
from pathlib import Path
from typing import Any

from core.utils import PROJECT_ROOT, load_config

SCHEMA_VERSION = 1

_DDL = (
    """CREATE TABLE IF NOT EXISTS schema_version (version INTEGER NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS schemes (
        code TEXT PRIMARY KEY, amc TEXT, name TEXT NOT NULL, plan TEXT, option TEXT,
        asset_class TEXT, sebi_category TEXT, isin_growth TEXT, isin_reinvest TEXT,
        latest_nav REAL, latest_date TEXT, active INTEGER NOT NULL DEFAULT 1, source TEXT,
        fetched_at TEXT)""",
    """CREATE TABLE IF NOT EXISTS nav_history (
        code TEXT NOT NULL, date TEXT NOT NULL, nav REAL, PRIMARY KEY (code, date))""",
    """CREATE TABLE IF NOT EXISTS nav_meta (
        code TEXT PRIMARY KEY, first_date TEXT, last_date TEXT, fetched_at TEXT, source TEXT)""",
    """CREATE TABLE IF NOT EXISTS matches (
        fund_key TEXT PRIMARY KEY, code TEXT, scheme_name TEXT, status TEXT NOT NULL,
        method TEXT, mape REAL, n_points INTEGER, plan TEXT, option TEXT, name_score REAL,
        decided_by TEXT NOT NULL DEFAULT 'auto', at TEXT)""",
    """CREATE TABLE IF NOT EXISTS benchmarks (
        category TEXT PRIMARY KEY, code TEXT, scheme_name TEXT, resolved_at TEXT)""",
    """CREATE TABLE IF NOT EXISTS cache_meta (key TEXT PRIMARY KEY, value TEXT)""",
)

SCHEME_COLUMNS = [
    "code", "amc", "name", "plan", "option", "asset_class", "sebi_category", "isin_growth",
    "isin_reinvest", "latest_nav", "latest_date", "active", "source", "fetched_at",
]  # fmt: skip
MATCH_TABLE_COLUMNS = [
    "fund_key", "code", "scheme_name", "status", "method", "mape", "n_points", "plan", "option",
    "name_score", "decided_by", "at",
]  # fmt: skip


def now_iso() -> str:
    """Current local time, ISO format (seconds)."""
    return datetime.now().isoformat(timespec="seconds")


def default_db_path() -> Path:
    """``settings.cache_db_path`` resolved against the project root."""
    return PROJECT_ROOT / load_config("settings")["cache_db_path"]


def connect(path: str | Path | None = None) -> sqlite3.Connection:
    """Open (and create if needed) the cache database; tables are created if missing."""
    target = Path(path) if path is not None else default_db_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(target)
    conn.row_factory = sqlite3.Row
    with conn:
        for ddl in _DDL:
            conn.execute(ddl)
        if conn.execute("SELECT COUNT(*) FROM schema_version").fetchone()[0] == 0:
            conn.execute("INSERT INTO schema_version (version) VALUES (?)", (SCHEMA_VERSION,))
    return conn


def _iso(value: Any) -> Any:
    return value.isoformat() if isinstance(value, (date, datetime)) else value


def upsert_schemes(
    conn: sqlite3.Connection, rows: Iterable[dict], keep_existing: bool = False
) -> int:
    """Insert or update schemes by code. ``keep_existing`` leaves known codes untouched (used
    for inactive search results, which must never overwrite master rows). Returns rows sent."""
    rows = [{c: _iso(r.get(c)) for c in SCHEME_COLUMNS} for r in rows]
    cols = ", ".join(SCHEME_COLUMNS)
    marks = ", ".join(f":{c}" for c in SCHEME_COLUMNS)
    if keep_existing:
        conflict = "DO NOTHING"
    else:
        conflict = "DO UPDATE SET " + ", ".join(f"{c}=excluded.{c}" for c in SCHEME_COLUMNS[1:])
    sql = f"INSERT INTO schemes ({cols}) VALUES ({marks}) ON CONFLICT(code) {conflict}"
    with conn:
        conn.executemany(sql, rows)
    return len(rows)


def store_nav_history(
    conn: sqlite3.Connection, code: str, points: Iterable[tuple[date, float | None]], source: str
) -> int:
    """Upsert a scheme's NAV points and refresh its ``nav_meta`` row, in one transaction."""
    rows = [(str(code), d.isoformat(), nav) for d, nav in points]
    if not rows:
        return 0
    dates = [r[1] for r in rows]
    with conn:
        conn.executemany(
            "INSERT INTO nav_history (code, date, nav) VALUES (?, ?, ?) "
            "ON CONFLICT(code, date) DO UPDATE SET nav=excluded.nav",
            rows,
        )
        conn.execute(
            "INSERT INTO nav_meta (code, first_date, last_date, fetched_at, source) "
            "VALUES (?, ?, ?, ?, ?) ON CONFLICT(code) DO UPDATE SET "
            "first_date=MIN(nav_meta.first_date, excluded.first_date), "
            "last_date=MAX(nav_meta.last_date, excluded.last_date), "
            "fetched_at=excluded.fetched_at, source=excluded.source",
            (str(code), min(dates), max(dates), now_iso(), source),
        )
    return len(rows)


def upsert_match(conn: sqlite3.Connection, row: dict, protect_user: bool = False) -> None:
    """Insert or replace one ``matches`` row. With ``protect_user`` an existing row decided
    by the user is left untouched."""
    data = {c: _iso(row.get(c)) for c in MATCH_TABLE_COLUMNS}
    data["at"] = data["at"] or now_iso()
    data["decided_by"] = data["decided_by"] or "auto"
    cols = ", ".join(MATCH_TABLE_COLUMNS)
    marks = ", ".join(f":{c}" for c in MATCH_TABLE_COLUMNS)
    updates = ", ".join(f"{c}=excluded.{c}" for c in MATCH_TABLE_COLUMNS[1:])
    guard = " WHERE matches.decided_by != 'user'" if protect_user else ""
    sql = (
        f"INSERT INTO matches ({cols}) VALUES ({marks}) "
        f"ON CONFLICT(fund_key) DO UPDATE SET {updates}{guard}"
    )
    with conn:
        conn.execute(sql, data)


def get_meta(conn: sqlite3.Connection, key: str) -> str | None:
    """Read a ``cache_meta`` value."""
    row = conn.execute("SELECT value FROM cache_meta WHERE key = ?", (key,)).fetchone()
    return None if row is None else row[0]


def set_meta(conn: sqlite3.Connection, key: str, value: str) -> None:
    """Write a ``cache_meta`` value."""
    with conn:
        conn.execute(
            "INSERT INTO cache_meta (key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, value),
        )


def age_hours(timestamp: str | None) -> float | None:
    """Hours since an ISO timestamp (None if missing or unparseable)."""
    if not timestamp:
        return None
    try:
        then = datetime.fromisoformat(timestamp)
    except ValueError:
        return None
    return (datetime.now() - then).total_seconds() / 3600
