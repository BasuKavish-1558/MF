"""L3 SQLite cache: schema, upserts, user-decision protection."""

from __future__ import annotations

import sqlite3
from datetime import date, datetime, timedelta
from pathlib import Path

from core.utils import PROJECT_ROOT
from refdata.db import (
    SCHEMA_VERSION,
    age_hours,
    connect,
    default_db_path,
    get_meta,
    set_meta,
    store_nav_history,
    upsert_match,
    upsert_schemes,
)

TABLES = {"schemes", "nav_history", "nav_meta", "matches", "benchmarks", "schema_version"}


def _q(conn: sqlite3.Connection, sql: str) -> list[tuple]:
    return [tuple(r) for r in conn.execute(sql).fetchall()]


def _tables(conn: sqlite3.Connection) -> set[str]:
    return {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}


def test_connect_creates_schema(tmp_path: Path) -> None:
    path = tmp_path / "sub" / "c.db"
    conn = connect(path)
    assert path.is_file() and TABLES <= _tables(conn)
    conn.close()
    conn = connect(path)  # idempotent: one schema_version row
    assert _q(conn, "SELECT version FROM schema_version") == [(SCHEMA_VERSION,)]
    conn.close()


def test_default_path_from_settings() -> None:
    assert default_db_path() == PROJECT_ROOT / "data" / "cache.db"


def test_upsert_schemes_updates_and_keep_existing(conn: sqlite3.Connection) -> None:
    upsert_schemes(conn, [{"code": "1", "name": "A", "active": 1, "latest_date": date(2025, 1, 2)}])
    upsert_schemes(conn, [{"code": "1", "name": "A2", "active": 1}])
    assert _q(conn, "SELECT name FROM schemes") == [("A2",)]
    upsert_schemes(conn, [{"code": "1", "name": "Other", "active": 0}], keep_existing=True)
    assert _q(conn, "SELECT name, active FROM schemes") == [("A2", 1)]


def test_store_nav_history_no_duplicates(conn: sqlite3.Connection) -> None:
    d1, d2, d3 = date(2025, 1, 1), date(2025, 1, 2), date(2025, 1, 3)
    assert store_nav_history(conn, "7", [(d1, 1.0), (d2, 2.0)], "t") == 2
    store_nav_history(conn, "7", [(d2, 2.5), (d3, 3.0)], "t")
    rows = _q(conn, "SELECT date, nav FROM nav_history ORDER BY date")
    assert rows == [("2025-01-01", 1.0), ("2025-01-02", 2.5), ("2025-01-03", 3.0)]
    meta = _q(conn, "SELECT first_date, last_date FROM nav_meta")[0]
    assert meta == ("2025-01-01", "2025-01-03")
    assert store_nav_history(conn, "7", [], "t") == 0


def test_upsert_match_protects_user(conn: sqlite3.Connection) -> None:
    upsert_match(conn, {"fund_key": "k", "code": "1", "status": "MATCHED", "decided_by": "user"})
    upsert_match(conn, {"fund_key": "k", "code": "2", "status": "MATCHED"}, protect_user=True)
    assert _q(conn, "SELECT code, decided_by FROM matches")[0] == ("1", "user")
    upsert_match(conn, {"fund_key": "k", "code": "3", "status": "MATCHED"})
    row = _q(conn, "SELECT code, decided_by, at FROM matches")[0]
    assert row[:2] == ("3", "auto") and row[2]


def test_age_hours() -> None:
    assert age_hours(None) is None and age_hours("garbage") is None
    two_h = (datetime.now() - timedelta(hours=2)).isoformat()
    assert 1.9 < age_hours(two_h) < 2.1


def test_get_set_meta(conn: sqlite3.Connection) -> None:
    assert get_meta(conn, "x") is None
    set_meta(conn, "x", "1")
    set_meta(conn, "x", "2")
    assert get_meta(conn, "x") == "2"
