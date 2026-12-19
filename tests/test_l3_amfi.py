"""L3 AMFI scheme master, mfapi search and the shared HTTP layer (network mocked)."""

from __future__ import annotations

import sqlite3
from datetime import date
from typing import Any

import pandas as pd
import pytest

from refdata import NetworkError, RefDataError, http
from refdata.amfi import (
    master_stats,
    parse_navall,
    refresh_master,
    response_text,
    search_inactive,
)
from tests.fixtures.refdata_fixture import SCHEMES, navall_text
from tests.l3_helpers import FakeSession

# ------------------------------------------------------------------------------- parse_navall


def test_parse_navall_fixture(refdata_expected: dict[str, Any]) -> None:
    df = parse_navall(navall_text())
    assert len(df) == refdata_expected["listed"]
    assert df.attrs["malformed"] == refdata_expected["malformed"]  # anchor 11
    assert df.attrs["na_navs"] == 1
    na = df[df["code"] == refdata_expected["na_code"]].iloc[0]
    assert pd.isna(na["latest_nav"])
    row = df[df["code"] == "200001"].iloc[0]
    assert row["amc"] == "Beta Mutual Fund" and row["asset_class"] == "Equity"
    assert row["sebi_category"] == "Small Cap Fund"
    assert (row["plan"], row["option"]) == ("Direct", "Growth")
    assert row["latest_date"] == date(2025, 6, 30) and row["latest_nav"] > 0
    idx = df[df["code"] == "900001"].iloc[0]
    assert (idx["asset_class"], idx["sebi_category"]) == ("Other", "Index Funds")
    assert df[df["code"] == "100003"].iloc[0]["option"] == "IDCW"
    assert set(df["code"]) == {c for c, s in SCHEMES.items() if s[5]}


def test_parse_navall_edge_lines() -> None:
    text = "Scheme Code;ISIN Div Payout/ ISIN Growth;ISIN Div Reinvestment;Scheme Name;Net Asset Value;Date\nOpen Ended Schemes(Income)\nSome AMC\n1;-;-;Some Fund - Growth;N.A.;01-Apr-2025\n2;-;-;Bad Date Fund;10;2025-04-01\n3;-;-;;10;01-Apr-2025\n4;-;-;Weird NAV Fund;abc;01-Apr-2025\n5;INF1;INF2;Neg Fund;-5;01-Apr-2025\nClose Ended Schemes(Debt Scheme - FMP)\n6;-;-;FMP Series 1;10.5;01-Apr-2025"  # fmt: skip
    df = parse_navall(text)
    assert df["code"].tolist() == ["1", "4", "5", "6"]
    assert df.attrs["malformed"] == 2
    assert df["latest_nav"].isna().tolist() == [True, True, True, False]
    assert df.iloc[0]["asset_class"] == "Income" and pd.isna(df.iloc[0]["sebi_category"])
    assert df.iloc[2]["isin_growth"] == "INF1" and pd.isna(df.iloc[0]["isin_growth"])
    assert df.iloc[3]["sebi_category"] == "FMP" and df.iloc[3]["asset_class"] == "Debt"


# ----------------------------------------------------------------------------- refresh_master


def test_refresh_master_downloads_then_uses_cache(fake_net: FakeSession, conn: sqlite3.Connection,
                                                 refdata_expected: dict[str, Any]) -> None:  # fmt: skip
    first = refresh_master(conn)
    assert first["downloaded"] and not first["stale"]
    assert first["schemes"] == refdata_expected["listed"] and first["malformed"] == 2
    amcs = {s[0] for s in SCHEMES.values() if s[5]}
    assert first["latest_nav_date"] == date(2025, 6, 30) and first["amcs"] == len(amcs)
    assert fake_net.count("amfi") == 1
    second = refresh_master(conn)
    assert not second["downloaded"] and fake_net.count("amfi") == 1
    refresh_master(conn, force=True)
    assert fake_net.count("amfi") == 2
    assert master_stats(conn)["schemes"] == refdata_expected["listed"]  # no duplicates


def test_refresh_master_deactivates_dropped_schemes(fake_net: FakeSession, conn: sqlite3.Connection) -> None:  # fmt: skip
    refresh_master(conn)
    keep = "\n".join(line for line in navall_text().splitlines() if not line.startswith("200003;"))
    fake_net.overrides["NAVAll.txt"] = (200, keep)
    refresh_master(conn, force=True)
    assert conn.execute("SELECT active FROM schemes WHERE code='200003'").fetchone()[0] == 0


def test_refresh_master_offline(fake_net: FakeSession, conn: sqlite3.Connection) -> None:
    fake_net.offline = True
    with pytest.raises(RefDataError, match="no cached copy"):
        refresh_master(conn)
    fake_net.offline = False
    refresh_master(conn)
    fake_net.offline = True
    stats = refresh_master(conn, force=True)
    assert stats["stale"] and stats["schemes"] > 0


def test_refresh_master_empty_file(fake_net: FakeSession, conn: sqlite3.Connection) -> None:
    fake_net.overrides["NAVAll.txt"] = (200, "nothing useful here\n")
    with pytest.raises(RefDataError, match="empty or unreadable"):
        refresh_master(conn)


# ----------------------------------------------------------------------------- search_inactive


def test_search_inactive(fake_net: FakeSession, conn: sqlite3.Connection) -> None:
    refresh_master(conn)
    found = search_inactive("epsilon flexi cap", conn)
    assert found["code"].tolist() == ["500001", "500002"]
    assert found["plan"].tolist() == ["Regular", "Direct"]
    rows = conn.execute("SELECT code, active, source FROM schemes WHERE code LIKE '5%'").fetchall()
    assert [tuple(r) for r in rows] == [
        ("500001", 0, "mfapi_search"),
        ("500002", 0, "mfapi_search"),
    ]
    call = next(c for c in fake_net.calls if c.params)
    assert call.params == {"q": "epsilon flexi cap"}
    assert search_inactive("epsilon flexi cap", conn).empty  # cached: no second call
    assert fake_net.count("search") == 1
    assert search_inactive("   ", conn).empty


def test_search_never_overwrites_master(fake_net: FakeSession, conn: sqlite3.Connection) -> None:
    refresh_master(conn)
    fake_net.overrides["/search"] = (200, [{"schemeCode": 100001, "schemeName": "Renamed"}])
    search_inactive("alpha", conn)
    row = conn.execute("SELECT name, active FROM schemes WHERE code='100001'").fetchone()
    assert tuple(row) == ("Alpha Bluechip Fund - Regular Plan - Growth", 1)


@pytest.mark.parametrize("body", [(500, "oops"), (200, {"not": "a list"}), (200, [1, {"x": 1}])])
def test_search_failures_are_empty(fake_net: FakeSession, conn: sqlite3.Connection, body: tuple) -> None:  # fmt: skip
    fake_net.overrides["/search"] = body
    assert search_inactive("zeta", conn).empty


# ---------------------------------------------------------------------------------------- http


def test_session_user_agent_and_timeout(fake_net: FakeSession) -> None:
    http.fetch("https://api.mfapi.in/mf/100001")
    assert fake_net.calls[0].headers == {"User-Agent": "mf-analyzer/0.1"}
    assert http.get_session() is fake_net


def test_fetch_retries_with_backoff(fake_net: FakeSession, monkeypatch: pytest.MonkeyPatch) -> None:
    sleeps: list[float] = []
    monkeypatch.setattr(http, "_sleep", sleeps.append)
    fake_net.overrides["/100001"] = (503, "busy")
    with pytest.raises(NetworkError, match="after 3 attempts"):
        http.fetch("https://api.mfapi.in/mf/100001")
    assert fake_net.count() == 3 and sleeps == [1.0, 2.0]


def test_fetch_client_error_not_retried(fake_net: FakeSession) -> None:
    with pytest.raises(RefDataError, match="HTTP 404"):
        http.fetch("https://api.mfapi.in/mf/999999")
    assert fake_net.count() == 1


def test_fetch_connection_error_and_offline(fake_net: FakeSession) -> None:
    fake_net.offline = True
    with pytest.raises(NetworkError):
        http.fetch("https://api.mfapi.in/mf/1")
    fake_net.reset()
    http.set_offline(True)
    try:
        assert http.is_offline()
        with pytest.raises(NetworkError, match="Offline"):
            http.fetch("https://api.mfapi.in/mf/1")
        assert fake_net.count() == 0
    finally:
        http.set_offline(False)


def test_http_settings_from_yaml() -> None:
    cfg = http.http_settings()
    assert (cfg["timeout"], cfg["retries"], cfg["max_workers"]) == (30, 3, 4)


def test_parse_navall_current_layout_regression() -> None:
    """Regression (real AMFI file, Dec 2026): 8 columns with Plan/Option after the name; the
    columns win, blank ones fall back to the name; the old 6-column layout still parses."""
    header = ("Scheme Code;ISIN Div Payout/ ISIN Growth;ISIN Div Reinvestment;Scheme Name;Plan;"
              "Option;Net Asset Value;Date")  # fmt: skip
    lines = [
        header, " ", "Open Ended Schemes(Equity Scheme - Sectoral/ Thematic)", " ", "Axis Mutual Fund",
        "1;INF1;-;Axis India Manufacturing Fund;Direct Plan;Growth Option;15.1;11-Dec-2026",
        "2;INF2;-;Axis India Manufacturing Fund;Regular Plan;IDCW Option;14.0;11-Dec-2026",
        "3;INF3;-;ABSL Manufacturing Equity Fund;Regular Plan;GROWTH;39.9;11-Dec-2026",
        "4;INF4;-;X Fund;Direct Plan;IDCW (Income Distribution CUM Capital Withdrawal);9;11-Dec-2026",
        "5;INF5;-;Y Fund - Direct Plan - Growth;;;12;11-Dec-2026",
        "6;INF6;-;Z Fund;Regular Plan;Bonus;12;11-Dec-2026",
        "7;INF7;-;W Fund Direct Growth;;Something;12;11-Dec-2026",
        "8;-;-;Old Layout Line;10;11-Dec-2026",
    ]  # fmt: skip
    text = "\r\n".join(lines)
    df = parse_navall(text).set_index("code")
    assert df.attrs["malformed"] == 1  # the 6-field line under an 8-field header
    assert df.loc["1", ["name", "plan", "option"]].tolist() == [
        "Axis India Manufacturing Fund - Direct Plan - Growth Option",
        "Direct",
        "Growth",
    ]
    assert df.loc["2", ["plan", "option"]].tolist() == ["Regular", "IDCW"]
    assert df.loc["3", "option"] == "Growth" and df.loc["4", "option"] == "IDCW"
    assert df.loc["5", ["name", "plan", "option"]].tolist() == [
        "Y Fund - Direct Plan - Growth",
        "Direct",
        "Growth",
    ]
    assert df.loc["6", "option"] == "Bonus"
    assert df.loc["7", ["plan", "option"]].tolist() == ["Direct", "Growth"]  # name fallback
    assert df.loc["1", "sebi_category"] == "Sectoral/ Thematic"


def test_parse_navall_unknown_header_uses_legacy_layout() -> None:
    text = (
        "Scheme Code;Something;Else\nAMC X\n7;-;-;Old Fund - Direct Plan - Growth;12.5;01-Apr-2025"
    )
    df = parse_navall(text)
    assert df["code"].tolist() == ["7"] and df.iloc[0]["plan"] == "Direct"


def test_response_text_decodes_utf8() -> None:
    class R:
        content = "Children’s Fund".encode()
        text = "mangled"

    assert response_text(R()) == "Children’s Fund"
    assert response_text(type("T", (), {"text": "plain"})()) == "plain"
