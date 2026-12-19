"""L3 NAV history: mfapi parsing, cache, prefetch and nav_on (network mocked)."""

from __future__ import annotations

import sqlite3
import threading
import time
from datetime import date

import pytest

from refdata import RefDataError
from refdata.navs import (
    MfapiSource,
    get_nav_history,
    nav_on,
    parse_mfapi,
    prefetch,
    read_history,
)
from tests.fixtures.refdata_fixture import nav_series, series_nav
from tests.l3_helpers import FakeSession

SUNDAY = date(2025, 4, 6)
HOLIDAY = date(2024, 8, 15)  # Thursday, market closed


def _count(conn: sqlite3.Connection, code: str) -> int:
    return conn.execute("SELECT COUNT(*) FROM nav_history WHERE code=?", (code,)).fetchone()[0]


def test_parse_mfapi_valid_and_sorted() -> None:
    payload = {"meta": {}, "status": "SUCCESS",
               "data": [{"date": "03-01-2025", "nav": "12.5"}, {"date": "02-01-2025", "nav": "12.0"},
                        {"date": "01-01-2025", "nav": "0.0"}]}  # fmt: skip
    assert parse_mfapi("1", payload) == [(date(2025, 1, 2), 12.0), (date(2025, 1, 3), 12.5)]


@pytest.mark.parametrize(
    "payload",
    [[], {"data": "x"}, {"status": "FAIL", "data": [{"date": "01-01-2025", "nav": "1"}]},
     {"data": [{"date": "2025-01-01", "nav": "1"}]}, {"data": [{"nav": "1"}]},
     {"data": [{"date": "01-01-2025", "nav": "abc"}]}, {"data": []}],
)  # fmt: skip
def test_parse_mfapi_rejects_bad_shapes(payload: object) -> None:
    with pytest.raises(RefDataError):
        parse_mfapi("1", payload)


def test_get_nav_history_download_then_cache(fake_net: FakeSession, conn: sqlite3.Connection) -> None:  # fmt: skip
    df = get_nav_history("100001", conn)
    assert list(df.columns) == ["date", "nav"] and not df.attrs["stale"]
    assert len(df) == len(nav_series("100001")) == _count(conn, "100001")
    assert df["date"].is_monotonic_increasing
    get_nav_history("100001", conn)
    assert fake_net.count("nav") == 1  # fresh cache: no download
    get_nav_history("100001", conn, refresh=True)
    assert fake_net.count("nav") == 2
    assert _count(conn, "100001") == len(nav_series("100001"))  # no duplicate (code, date)


def test_bad_payload_no_partial_writes(fake_net: FakeSession, conn: sqlite3.Connection) -> None:
    good = {"date": "02-01-2025", "nav": "10"}
    fake_net.overrides["/100001"] = (200, {"status": "SUCCESS", "data": [good, {"date": "bad"}]})
    with pytest.raises(RefDataError, match="nothing is cached"):
        get_nav_history("100001", conn)
    assert _count(conn, "100001") == 0
    fake_net.overrides["/100001"] = (200, "<html>not json</html>")
    with pytest.raises(RefDataError, match="did not return JSON"):
        MfapiSource().fetch_history("100001")
    with pytest.raises(RefDataError, match="Not a scheme code"):
        MfapiSource().fetch_history("12; DROP")


def test_failure_serves_stale_cache(fake_net: FakeSession, conn: sqlite3.Connection) -> None:
    get_nav_history("100001", conn)
    fake_net.offline = True
    df = get_nav_history("100001", conn, refresh=True)
    assert df.attrs["stale"] and len(df) == len(nav_series("100001"))


def test_nav_on_policies(fake_net: FakeSession, conn: sqlite3.Connection) -> None:
    code = "100001"
    assert nav_on(code, SUNDAY, conn) == series_nav(code, date(2025, 4, 4))  # anchor 9
    assert nav_on(code, SUNDAY, conn, "on_or_after") == series_nav(code, date(2025, 4, 7))
    assert nav_on(code, HOLIDAY, conn)[0] == date(2024, 8, 14)
    assert nav_on(code, HOLIDAY, conn, "on_or_after")[0] == date(2024, 8, 16)
    assert nav_on(code, "15/08/2024", conn, "nearest")[0] == date(2024, 8, 14)  # tie -> earlier
    assert nav_on(code, date(2024, 8, 17), conn, "nearest")[0] == date(2024, 8, 16)
    assert nav_on(code, date(2024, 8, 14), conn, "nearest")[0] == date(2024, 8, 14)
    assert nav_on(code, date(2020, 1, 1), conn) is None
    assert nav_on(code, date(2020, 1, 1), conn, "nearest")[0] == date(2023, 1, 2)
    assert nav_on(code, date(2030, 1, 1), conn, "on_or_after") is None
    assert fake_net.count("nav") == 1  # downloaded once, on first use
    with pytest.raises(ValueError, match="policy"):
        nav_on(code, SUNDAY, conn, "closest")
    with pytest.raises(ValueError, match="not a date"):
        nav_on(code, "someday", conn)


def test_prefetch_parallel_and_cached(fake_net: FakeSession, conn: sqlite3.Connection) -> None:
    codes = ["100001", "100002", "100011", "100012", "200001", "200002", "300001", "300002"]
    stats = prefetch(codes + ["100001", None, ""], conn)
    assert sorted(stats["downloaded"]) == sorted(codes) and not stats["failed"]
    again = prefetch(codes, conn)
    assert again["downloaded"] == [] and sorted(again["cached"]) == sorted(codes)
    assert fake_net.count("nav") == len(codes)
    assert all(not read_history(conn, c).empty for c in codes)
    bad = prefetch(["999999"], conn)
    assert list(bad["failed"]) == ["999999"]
    calls = fake_net.count("nav")
    # Regression (real: segregated portfolios whose NAVs are all zero): a failed code is not
    # retried on the next run within nav_refresh_hours, only with refresh=True.
    again_bad = prefetch(["999999"], conn)
    assert "not retried" in again_bad["failed"]["999999"] and fake_net.count("nav") == calls
    prefetch(["999999"], conn, refresh=True)
    assert fake_net.count("nav") == calls + 1


class _SlowSource:
    name = "slow"

    def __init__(self) -> None:
        self.active = self.peak = 0
        self.lock = threading.Lock()

    def fetch_history(self, code: str) -> list[tuple[date, float]]:
        with self.lock:
            self.active += 1
            self.peak = max(self.peak, self.active)
        time.sleep(0.05)
        with self.lock:
            self.active -= 1
        return [(date(2025, 1, 1), float(code))]


def test_prefetch_respects_max_workers(conn: sqlite3.Connection) -> None:
    src = _SlowSource()
    stats = prefetch([str(i) for i in range(1, 13)], conn, source=src)
    assert len(stats["downloaded"]) == 12
    assert 1 < src.peak <= 4
