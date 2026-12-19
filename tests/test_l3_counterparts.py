"""L3 Direct-plan counterparts (anchor 10b)."""

from __future__ import annotations

import sqlite3
from typing import Any

from refdata.amfi import refresh_master, search_inactive
from refdata.counterparts import direct_counterpart
from tests.l3_helpers import FakeSession


def test_direct_counterparts(fake_net: FakeSession, conn: sqlite3.Connection,
                             refdata_expected: dict[str, Any]) -> None:  # fmt: skip
    refresh_master(conn)
    search_inactive("epsilon flexi cap", conn)
    got = {code: direct_counterpart(code, conn) for code in refdata_expected["counterparts"]}
    assert got == refdata_expected["counterparts"]
    assert direct_counterpart("424242", conn) is None  # unknown code


def test_no_counterpart_when_category_differs(fake_net: FakeSession, conn: sqlite3.Connection) -> None:  # fmt: skip
    refresh_master(conn)
    with conn:
        conn.execute("UPDATE schemes SET sebi_category='Large Cap Fund' WHERE code='100012'")
    assert direct_counterpart("100011", conn) is None
    with conn:
        conn.execute("DELETE FROM schemes WHERE code='100002'")
    assert direct_counterpart("100001", conn) is None  # 100004 is IDCW: option must match
