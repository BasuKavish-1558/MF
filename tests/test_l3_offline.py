"""L3 caching, offline behaviour and privacy of outgoing requests (anchors 7, 8, 12)."""

from __future__ import annotations

import re
import sqlite3
from typing import Any

import pandas as pd
import pytest

from refdata import RefDataError, http
from refdata.amfi import refresh_master
from refdata.benchmarks import resolve_benchmarks
from refdata.matcher import match_all
from refdata.navs import get_nav_history
from refdata.normalize import base_name
from tests.fixtures.make_messy_workbook import SECRETS, _summary_rows
from tests.l3_helpers import FakeSession

COMPARE = ["fund_key", "status", "code", "method", "plan", "option"]


def _pipeline(conn: sqlite3.Connection, queries: list, refresh: bool = False) -> pd.DataFrame:
    refresh_master(conn, force=refresh)
    df = match_all(queries, conn, refresh=refresh)
    resolve_benchmarks(conn)
    return df


def _age_cache(conn: sqlite3.Connection) -> None:
    old = "2000-01-01T00:00:00"
    with conn:
        conn.execute("UPDATE nav_meta SET fetched_at = ?", (old,))
        conn.execute("UPDATE cache_meta SET value = ?", (old,))


def _dupes(conn: sqlite3.Connection) -> int:
    return conn.execute(
        "SELECT COUNT(*) FROM (SELECT code, date FROM nav_history GROUP BY code, date "
        "HAVING COUNT(*) > 1)"
    ).fetchone()[0]


def test_second_run_makes_no_http_calls(fake_net: FakeSession, conn: sqlite3.Connection,
                                        l3_queries: list) -> None:  # fmt: skip
    """Anchor 7."""
    first = _pipeline(conn, l3_queries)
    rows = conn.execute("SELECT COUNT(*) FROM nav_history").fetchone()[0]
    assert fake_net.count() > 0
    fake_net.reset()
    second = _pipeline(conn, l3_queries)
    assert fake_net.count() == 0
    pd.testing.assert_frame_equal(first[COMPARE], second[COMPARE])
    third = _pipeline(conn, l3_queries, refresh=True)
    assert fake_net.count("amfi") == 1 and fake_net.count("nav") >= 6
    assert third.attrs["downloaded"] == fake_net.count("nav")
    assert conn.execute("SELECT COUNT(*) FROM nav_history").fetchone()[0] == rows
    assert _dupes(conn) == 0
    pd.testing.assert_frame_equal(first[COMPARE], third[COMPARE])


@pytest.mark.parametrize("mode", ["connection_error", "offline_flag"])
def test_offline_warm_cache(fake_net: FakeSession, conn: sqlite3.Connection, l3_queries: list,
                            mode: str) -> None:  # fmt: skip
    """Anchor 8 (warm): same results, marked stale."""
    online = _pipeline(conn, l3_queries)
    assert not online.attrs["stale"]
    _age_cache(conn)
    fake_net.reset()
    if mode == "connection_error":
        fake_net.offline = True
    else:
        http.set_offline(True)
    try:
        stats = refresh_master(conn)
        df = match_all(l3_queries, conn)
        hist = get_nav_history("100001", conn)
    finally:
        http.set_offline(False)
    assert stats["stale"] and df.attrs["stale"] and hist.attrs["stale"]
    pd.testing.assert_frame_equal(online[COMPARE], df[COMPARE])
    if mode == "offline_flag":
        assert fake_net.count() == 0


def test_offline_cold_cache(fake_net: FakeSession, conn: sqlite3.Connection) -> None:
    """Anchor 8 (cold): a clear RefDataError."""
    fake_net.offline = True
    with pytest.raises(RefDataError, match="Could not download the AMFI scheme master"):
        refresh_master(conn)
    with pytest.raises(RefDataError, match="No NAV history for scheme 100001"):
        get_nav_history("100001", conn)


def test_requests_carry_no_personal_data(fake_net: FakeSession, conn: sqlite3.Connection,
                                         l3_queries: list, expected: dict[str, Any]) -> None:  # fmt: skip
    """Anchor 12: only scheme codes and search text go out."""
    _pipeline(conn, l3_queries, refresh=True)
    forbidden: set[str] = set(SECRETS)
    for f in expected["funds"].values():
        forbidden |= {f["fund_key"], f["name"].strip(), re.sub(r"\D", "", f["folio"]), f["folio"]}
    for row in _summary_rows():
        forbidden |= {str(v) for v in row[:3] if v}  # names, URNs, folios
    search_terms = {base_name(q.name) for q in l3_queries}
    assert fake_net.calls
    for call in fake_net.calls:
        assert set(call.headers) == {"User-Agent"}
        blob = (call.url + " " + " ".join(call.headers.values())).lower()
        for item in forbidden:
            assert item.lower() not in blob, f"{item!r} sent in {call.url}"
        if call.params is not None:
            assert set(call.params) == {"q"} and call.params["q"] in search_terms
            assert call.url.endswith("/search")
        else:
            assert re.fullmatch(r"https://api\.mfapi\.in/mf/\d+|https://www\.amfiindia\.com/\S+",
                                call.url), call.url  # fmt: skip
