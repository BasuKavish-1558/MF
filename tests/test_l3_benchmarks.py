"""L3 benchmark resolution (anchor 10a)."""

from __future__ import annotations

import sqlite3
from typing import Any

import pytest

import refdata.benchmarks as bm
from refdata.amfi import refresh_master
from refdata.benchmarks import resolve_benchmarks, unresolved
from tests.l3_helpers import FakeSession


def test_every_category_resolved(fake_net: FakeSession, conn: sqlite3.Connection,
                                 refdata_expected: dict[str, Any]) -> None:  # fmt: skip
    refresh_master(conn)
    got = resolve_benchmarks(conn)
    assert got == refdata_expected["benchmarks"]  # Next 50 / Regular decoys rejected
    assert unresolved(got) == []
    stored = dict(conn.execute("SELECT category, code FROM benchmarks").fetchall())
    assert stored == got
    name = conn.execute("SELECT scheme_name FROM benchmarks WHERE category='mid_cap'").fetchone()
    assert name[0].startswith("Motilal Oswal Nifty Midcap 150")
    assert fake_net.count("nav") == 0  # name-only: no NAV downloads


def test_pinned_and_unresolved(fake_net: FakeSession, conn: sqlite3.Connection,
                               monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    refresh_master(conn)
    cfg = {"benchmarks": {
        "pinned": {"name": "anything", "scheme_code": 123456},
        "missing": {"name": "Nonexistent Nifty Alpha Index Fund - Direct Plan - Growth"},
        "blank": {"name": None},
        # Regression (real config): a name that does not exist must not fall back to a fund
        # tracking another index (Midcap 150 scores ~90 against "Midcap 100").
        "other_index": {"name": "Motilal Oswal Nifty Midcap 100 Index Fund - Direct Plan - Growth"},
    }}  # fmt: skip
    monkeypatch.setattr(bm, "load_config", lambda _n: cfg)
    got = resolve_benchmarks(conn)
    assert got == {"pinned": "123456", "missing": None, "blank": None, "other_index": None}
    assert unresolved(got) == ["blank", "missing", "other_index"]
