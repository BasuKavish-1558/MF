"""L3 scheme matcher on the synthetic fixture (anchors 1-6) and decision unit tests."""

from __future__ import annotations

import sqlite3
import subprocess
import sys
from datetime import date
from pathlib import Path
from typing import Any

import pandas as pd
import pytest

from core.utils import PROJECT_ROOT
from refdata import RefDataError
from refdata.amfi import refresh_master
from refdata.matcher import (
    MATCH_COLUMNS,
    HoldingQuery,
    clear_match,
    decide,
    match_all,
    match_fund,
    nav_error,
    set_match,
    stored_matches,
)
from tests.fixtures.refdata_fixture import series_nav
from tests.l3_helpers import FakeSession


@pytest.fixture
def matched(fake_net: FakeSession, conn: sqlite3.Connection, l3_queries: list) -> pd.DataFrame:
    refresh_master(conn)
    return match_all(l3_queries, conn).set_index("fund_key")


def test_every_holding_matches_expected(matched: pd.DataFrame, refdata_expected: dict[str, Any]) -> None:  # fmt: skip
    """Anchor 1: expected code, status and method for every holding."""
    assert list(matched.reset_index().columns) == MATCH_COLUMNS
    for key, exp in refdata_expected["l3_matches"].items():
        got = matched.loc[key]
        code = None if pd.isna(got["code"]) else got["code"]
        assert (code, got["status"], got["method"]) == (
            exp["code"],
            exp["status"],
            exp["method"],
        ), key


def test_plan_and_option(matched: pd.DataFrame, refdata_expected: dict[str, Any]) -> None:
    """Anchor 2: Regular/Direct picked from the name (over a contradicting agent hint); IDCW
    is never chosen for a Growth holding even though its NAVs are identical."""
    labels = refdata_expected["labels"]
    assert matched.loc[labels["alpha_bluechip"], "plan"] == "Regular"  # agent KB says Direct
    assert matched.loc[labels["gamma"], "plan"] == "Direct"  # agent BM says Regular
    assert matched.loc[labels["epsilon"], "plan"] == "Regular"  # no plan word: agent BM
    ok = matched[matched["status"] == "MATCHED"]
    assert set(ok["option"]) == {"Growth"}
    every_candidate = [c["code"] for cands in matched["candidates"] for c in cands]
    assert "100003" not in every_candidate and "100004" not in every_candidate
    assert (ok["mape"] < 0.0001).all()


def test_rename_detected(matched: pd.DataFrame, refdata_expected: dict[str, Any]) -> None:
    """Anchor 3: 'Beta Small Cap Fund' -> 'Beta Smallcap Opportunities Fund' by NAVs."""
    row = matched.loc[refdata_expected["labels"]["beta"]]
    assert row["method"] == "nav_verified_rename" and row["name_score"] < 80
    assert "Smallcap Opportunities" in row["scheme_name"]
    assert row["sebi_category"] == "Small Cap Fund"
    decoy = next(c for c in row["candidates"] if c["code"] == "200003")
    assert decoy["name_score"] > row["name_score"] and decoy["mape"] > 0.01


def test_near_identical_needs_confirmation(matched: pd.DataFrame, refdata_expected: dict[str, Any]) -> None:  # fmt: skip
    """Anchor 4: two schemes within 0.1% NAV -> NEEDS_CONFIRMATION with both candidates."""
    row = matched.loc[refdata_expected["labels"]["delta"]]
    assert row["status"] == "NEEDS_CONFIRMATION" and pd.isna(row["code"])
    codes = [c["code"] for c in row["candidates"]]
    assert len(codes) >= 2 and set(codes) >= {"400001", "400002"}


def test_inactive_found_via_search(matched: pd.DataFrame, refdata_expected: dict[str, Any],
                                   fake_net: FakeSession, conn: sqlite3.Connection) -> None:  # fmt: skip
    """Anchor 5: Epsilon is not in NAVAll; found through the mfapi search."""
    assert matched.loc[refdata_expected["labels"]["epsilon"], "code"] == "500001"
    assert fake_net.count("search") == 1
    assert conn.execute("SELECT active FROM schemes WHERE code='500001'").fetchone()[0] == 0


def test_user_match_persists_and_is_never_overwritten(
    fake_net: FakeSession, conn: sqlite3.Connection, db_path: Path, l3_queries: list,
    refdata_expected: dict[str, Any],
) -> None:  # fmt: skip
    """Anchor 6: set_match survives a new process; match_all never overwrites it."""
    refresh_master(conn)
    delta = refdata_expected["labels"]["delta"]
    res = set_match(delta, "400002", conn)
    assert (res.status, res.method, res.decided_by) == ("MATCHED", "user", "user")
    conn.close()
    code = (
        "import sqlite3,sys; c=sqlite3.connect(sys.argv[1]); "
        'print(c.execute("SELECT code, decided_by FROM matches WHERE fund_key=?", '
        "(sys.argv[2],)).fetchone())"
    )
    out = subprocess.run([sys.executable, "-c", code, str(db_path), delta], cwd=PROJECT_ROOT,
                         capture_output=True, text=True, check=True).stdout  # fmt: skip
    assert out.strip() == "('400002', 'user')"
    from refdata.db import connect

    conn2 = connect(db_path)
    try:
        df = match_all(l3_queries, conn2).set_index("fund_key")
        assert (df.loc[delta, "code"], df.loc[delta, "method"]) == ("400002", "user")
        stored = stored_matches(conn2).set_index("fund_key")
        assert stored.loc[delta, "decided_by"] == "user" and stored.loc[delta, "code"] == "400002"
        assert len(stored) == len(l3_queries)
        assert clear_match(delta, conn2) and not clear_match(delta, conn2)
        again = match_all(l3_queries, conn2).set_index("fund_key")
        assert again.loc[delta, "status"] == "NEEDS_CONFIRMATION"
        with pytest.raises(RefDataError, match="not in the scheme master"):
            set_match(delta, "123", conn2)
    finally:
        conn2.close()


def test_match_fund_single(fake_net: FakeSession, conn: sqlite3.Connection) -> None:
    refresh_master(conn)
    d = date(2024, 3, 1)
    q = HoldingQuery("k", "Gamma Healthcare Fund Direct", ((d, series_nav("300001", d)[1]),))
    res = match_fund(q, conn)
    assert (res.status, res.code, res.method) == ("MATCHED", "300001", "nav_verified")
    assert stored_matches(conn).empty  # match_fund does not persist


# ------------------------------------------------------------------------------ no NAV points


def test_name_only(fake_net: FakeSession, conn: sqlite3.Connection) -> None:
    refresh_master(conn)
    exact = match_fund(HoldingQuery("a", "Gamma Healthcare Fund - Direct Growth"), conn)
    assert (exact.status, exact.method, exact.code) == ("MATCHED", "name_only", "300001")
    no_plan = match_fund(HoldingQuery("b", "Gamma Healthcare Fund"), conn)
    assert (no_plan.status, no_plan.method) == ("NEEDS_CONFIRMATION", "name_weak")
    hinted = match_fund(HoldingQuery("c", "Gamma Healthcare Fund", plan_hint="Regular"), conn)
    assert (hinted.status, hinted.code) == ("MATCHED", "300002")
    weak = match_fund(HoldingQuery("d", "Gamma Pharma Fund Direct"), conn)
    assert weak.status == "NEEDS_CONFIRMATION"


def test_unmatched_and_history_mismatch(fake_net: FakeSession, conn: sqlite3.Connection) -> None:
    refresh_master(conn)
    none = match_fund(
        HoldingQuery("z", "Zeta Liquid Fund Direct", ((date(2024, 1, 2), 10.0),)), conn
    )
    assert (none.status, none.method, none.code) == ("UNMATCHED", "no_candidates", None)
    assert fake_net.count("search") == 1
    bonus = match_fund(HoldingQuery("b", "Alpha Bluechip Fund Direct", option_hint="Bonus"), conn)
    assert bonus.status == "UNMATCHED"  # no Bonus option in the fund house
    off = match_fund(
        HoldingQuery("g", "Gamma Healthcare Fund Direct", ((date(2024, 1, 2), 1.0),)), conn
    )
    assert (off.status, off.method) == ("NEEDS_CONFIRMATION", "history_mismatch")
    assert off.code is None and off.candidates[0]["code"] == "300001"


# ------------------------------------------------------------------------------- unit helpers


def test_nav_error_window() -> None:
    """Regression (real workbook): SIP rows carry the allotment NAV of a few trading days
    later/earlier; a +/-3 trading-day window finds it, the strict rule (window=0) does not."""
    days = [date(2025, 1, d) for d in (1, 2, 3, 6, 7, 8, 9)]
    hist = pd.DataFrame({"date": days, "nav": [10.0, 10.2, 10.4, 10.6, 10.8, 11.0, 11.2]})
    point = [(date(2025, 1, 2), 10.8)]  # allotted 3 trading days later
    assert nav_error(point, hist)[0] == 0.0
    assert nav_error(point, hist, window=0)[0] == pytest.approx(0.6 / 10.2)
    assert nav_error([(date(2025, 1, 4), 10.4)], hist, window=0)[0] == 0.0  # Sat: before
    assert nav_error([(date(2025, 1, 2), 11.2)], hist)[0] == pytest.approx(0.4 / 10.8)  # 3 days


def test_nav_error() -> None:
    hist = pd.DataFrame({"date": [date(2025, 1, 1), date(2025, 1, 3)], "nav": [10.0, 11.0]})
    assert nav_error([(date(2025, 1, 2), 11.0)], hist) == (0.0, 1)  # on-or-after fits
    assert nav_error([(date(2025, 1, 2), 10.0)], hist) == (0.0, 1)  # on-or-before fits
    err, n = nav_error([(date(2025, 1, 2), 10.5), (date(2025, 2, 1), 11.0)], hist)
    assert n == 2 and err == pytest.approx(0.5 / 11 / 2)  # 10.5 vs 11 (after) and 0
    # before the history starts (an NFO allotment at 10): skipped, not counted
    assert nav_error([(date(2024, 12, 1), 10.0), (date(2025, 2, 1), 11.0)], hist) == (0.0, 1)
    assert nav_error([(date(2024, 12, 1), 10.0)], hist) == (None, 0)
    assert nav_error([], hist) == (None, 0)
    assert nav_error([(date(2025, 1, 2), 1.0)], hist.iloc[:0]) == (None, 0)
    many = [(date(2025, 1, 1), 10.0)] * 50
    assert nav_error(many, hist)[1] == 40


def _cand(code: str, score: float, mape: float | None) -> dict[str, Any]:
    return {"code": code, "name": f"S{code}", "plan": "Direct", "option": "Growth",
            "sebi_category": None, "name_score": score, "mape": mape, "n_points": 3}  # fmt: skip


def test_decide_rules() -> None:
    q = HoldingQuery("k", "X Fund Direct", ((date(2025, 1, 1), 1.0),))
    assert decide(q, [_cand("1", 95, 0.001), _cand("2", 90, 0.004)]).status == "MATCHED"
    amb = decide(q, [_cand("1", 95, 0.001), _cand("2", 90, 0.0025)])
    assert (amb.status, amb.method) == ("NEEDS_CONFIRMATION", "ambiguous")
    assert decide(q, [_cand("1", 70, 0.0)]).method == "nav_verified_rename"
    # Regression (real: SBI Contra vs SBI MNC on one point): close only thanks to the
    # +/-3-day window, 0.77% apart on the recorded date -> not ambiguous.
    near = {**_cand("2", 60, 0.0008), "mape_strict": 0.0077}
    assert decide(q, [{**_cand("1", 100, 0.0), "mape_strict": 0.0}, near]).status == "MATCHED"
    # Regression (real: SAMCO Active Momentum vs Samco ELSS on one noisy point): both fit
    # within 1%; the renamed one fits better but the name-consistent one wins.
    renamed = {**_cand("2", 40, 0.0022), "mape_strict": 0.0044}
    named = {**_cand("1", 100, 0.0052), "mape_strict": 0.0089}
    res = decide(q, [renamed, named])
    assert (res.code, res.method) == ("1", "nav_verified")
    assert res.candidates[0]["code"] == "1"
    twin = {**_cand("2", 94, 0.0003), "mape_strict": 0.0003}
    assert decide(q, [{**_cand("1", 100, 0.0), "mape_strict": 0.0}, twin]).method == "ambiguous"
    assert decide(q, [_cand("1", 95, None)]).method == "history_mismatch"
    assert decide(q, [_cand("1", 95, 0.0), _cand("2", 90, None)]).status == "MATCHED"
    assert len(decide(q, [_cand(str(i), 90, 0.5) for i in range(6)]).candidates) == 3
    nopts = HoldingQuery("k", "X Fund Direct")
    tie = decide(nopts, [_cand("1", 95, None), _cand("2", 95, None)])
    assert tie.status == "NEEDS_CONFIRMATION"


# ------------------------------------------------- regressions found on the real workbook
def _seed(conn: sqlite3.Connection, schemes: list[tuple], series: dict[str, list]) -> None:
    """Insert schemes (code, name, plan, option, latest_nav) of 'Kappa Mutual Fund' and
    their NAV histories straight into the cache (fresh, so nothing is downloaded)."""
    from refdata.db import store_nav_history, upsert_schemes

    upsert_schemes(conn, [
        {"code": c, "amc": "Kappa Mutual Fund", "name": n, "plan": p, "option": o,
         "latest_nav": nav, "active": 1, "source": "amfi"} for c, n, p, o, nav in schemes
    ])  # fmt: skip
    for code, points in series.items():
        store_nav_history(conn, code, points, "test")


def _walk(start: float, step: float, n: int = 60) -> list[tuple[date, float]]:
    days = pd.bdate_range("2024-01-01", periods=n).date
    return [(d, round(start + step * i, 4)) for i, d in enumerate(days)]


def test_rename_found_beyond_three_name_candidates(fake_net: FakeSession, conn: sqlite3.Connection) -> None:  # fmt: skip
    """Real: 'Axis Bluechip Fund' is now 'Axis Large Cap Fund' while >= 3 other Axis schemes
    (Liquid, Gilt, ...) pass the name floor, so the '<3 candidates' rule never added it."""
    true = _walk(50.0, 0.2)
    decoys = [(str(930 + i), f"Kappa Bluechip Fixed Term Series {i} - Regular Plan - Growth",
               "Regular", "Growth", 10.0 + i) for i in range(16)]  # fmt: skip
    _seed(conn, decoys, {c: _walk(10.0 + i, 0.01) for i, (c, *_) in enumerate(decoys)})
    _seed(conn, [
        ("901", "Kappa Liquid Fund - Regular Plan - Growth", "Regular", "Growth", 2500.0),
        ("902", "Kappa Gilt Fund - Regular Plan - Growth", "Regular", "Growth", 25.0),
        ("903", "Kappa Short Term Fund - Regular Plan - Growth", "Regular", "Growth", 30.0),
        ("904", "Kappa Large Cap Fund - Regular Plan - Growth", "Regular", "Growth", 64.0),
        ("905", "Kappa Large Cap Fund - Regular Plan - IDCW", "Regular", "IDCW", 20.0),
    ], {"901": _walk(2400.0, 1.0), "902": _walk(24.0, 0.01), "903": _walk(28.0, 0.01),
        "904": true, "905": _walk(19.0, 0.05)})  # fmt: skip
    q = HoldingQuery("k", "Kappa Bluechip Fund - Growth Regular", tuple(true[::10]))
    from refdata.matcher import load_schemes, select_candidates

    assert "904" not in {c["code"] for c in select_candidates(q, load_schemes(conn))}
    res = match_fund(q, conn)
    assert (res.status, res.code, res.method) == ("MATCHED", "904", "nav_verified_rename")


def test_unknown_plan_rows_and_name_tie_break(fake_net: FakeSession, conn: sqlite3.Connection) -> None:  # fmt: skip
    """Real: ~40% of NAVAll rows have blank Plan/Option and no plan in the name; a subset
    name ('Nifty 50 Index') scored 100 like the exact one ('Nifty 500 Momentum 50 Index')."""
    from refdata.amfi import parse_navall
    from refdata.db import upsert_schemes

    header = (
        "Scheme Code;ISIN Div Payout/ ISIN Growth;ISIN Div Reinvestment;Scheme Name;Plan;Option;"
        "Net Asset Value;Date"
    )
    lines = [
        header,
        "Open Ended Schemes(Equity Scheme - Mid Cap Fund)", "Kappa Mutual Fund",
        "911;INF1;-;Kappa Midcap Fund;;;100.0000;11-Dec-2026",
        "912;INF2;-;Kappa Midcap Fund;;;101.5000;11-Dec-2026",
        "913;INF3;INF4;Kappa Midcap Fund;;;40.0000;11-Dec-2026",
        "914;INF5;-;Kappa Nifty 50 Index Fund;Direct Plan;Growth;20.0000;11-Dec-2026",
        "915;INF6;-;Kappa Nifty 500 Momentum 50 Index Fund;Direct Plan;Growth;9.0000;11-Dec-2026",
        "916;INF7;-;Kappa Flexi Fund;;;30.0000;11-Dec-2026",
    ]  # fmt: skip
    text = "\n".join(lines)
    df = parse_navall(text).set_index("code")
    assert df.loc["912", "plan"] == "Direct" and df.loc["911", "plan"] == "Regular"  # inferred
    assert df.loc["913", "option"] == "IDCW"  # reinvestment ISIN
    assert pd.isna(df.loc["916", "plan"]) and df.attrs["plan_unknown"] == 2
    upsert_schemes(conn, [{**r, "code": c, "active": 1} for c, r in df.to_dict("index").items()])
    named = match_fund(
        HoldingQuery("m", "Kappa Nifty 500 Momentum 50 Index Fund Direct Growth"), conn
    )
    assert (named.status, named.code, named.method) == ("MATCHED", "915", "name_only")
    unknown = match_fund(HoldingQuery("f", "Kappa Flexi Fund Direct Growth"), conn)
    assert unknown.status == "NEEDS_CONFIRMATION"  # plan of 916 is not stated: NAVs must decide
    assert unknown.candidates[0]["code"] == "916"


def test_few_points_check_every_candidate(fake_net: FakeSession, conn: sqlite3.Connection) -> None:  # fmt: skip
    """Real: one NAV point; the near-twin (0.03% apart that day) ranked 6th by name, so the
    first verification stage never downloaded it and the ambiguity went unseen."""
    base = _walk(18.0, 0.01)
    names = ["Kappa Nifty Next 50 Index Fund",
             *[f"Kappa Nifty Next 50 Index Fund Series {i}" for i in range(1, 6)],
             "Kappa Nifty 50 Equal Weight Index Fund"]  # fmt: skip
    codes = [str(921 + i) for i in range(len(names))]
    navs = {codes[0]: base, codes[-1]: [(d, round(v * 1.0003, 4)) for d, v in base]}
    navs.update({c: _walk(5.0 + i, 0.5) for i, c in enumerate(codes[1:-1])})
    _seed(conn, [(c, f"{n} - Direct Plan - Growth", "Direct", "Growth", 20.0)
                 for c, n in zip(codes, names, strict=True)], navs)  # fmt: skip
    q = HoldingQuery("n", "Kappa Nifty Next 50 Index Fund Direct-Growth", (base[30],))
    from refdata.matcher import FIRST_STAGE, load_schemes, select_candidates

    ranked = [c["code"] for c in select_candidates(q, load_schemes(conn))]
    assert ranked.index(codes[-1]) >= FIRST_STAGE
    res = match_fund(q, conn)
    assert (res.status, res.method) == ("NEEDS_CONFIRMATION", "ambiguous")
    assert {c["code"] for c in res.candidates[:2]} == {codes[0], codes[-1]}


def test_all_user_decided_needs_no_downloads(fake_net: FakeSession, conn: sqlite3.Connection) -> None:  # fmt: skip
    refresh_master(conn)
    set_match("k", "300001", conn)
    df = match_all(
        [HoldingQuery("k", "Gamma Healthcare Fund Direct", ((date(2024, 3, 1), 1.0),))], conn
    )
    assert df.loc[0, "code"] == "300001" and df.loc[0, "decided_by"] == "user"
    assert df.attrs["downloaded"] == 0 and not df.attrs["stale"] and fake_net.count("nav") == 0


def test_outdated_current_nav_never_affects_identification(
    fake_net: FakeSession, conn: sqlite3.Connection, result: Any, tmp_path: Path,
    refdata_expected: dict[str, Any],
) -> None:  # fmt: skip
    """The user's current NAV (VALUATION rows) is valuation input, not identification evidence:
    a badly outdated one changes no match and never causes NEEDS_CONFIRMATION."""
    from quality.run import validate
    from refdata.queries import queries_from_frames

    val = validate(result, overrides_path=tmp_path / "ov.json")
    stale = val.clean_transactions.copy()
    is_val = stale["type"] == "VALUATION"
    stale.loc[is_val, "nav"] = stale.loc[is_val, "nav"] * 0.5  # 50% off: hopelessly outdated
    refresh_master(conn)
    cols = ["fund_key", "status", "code", "method"]
    base = match_all(queries_from_frames(val.clean_transactions, val.funds_meta, val.links), conn)
    old = match_all(queries_from_frames(stale, val.funds_meta, val.links), conn)
    pd.testing.assert_frame_equal(base[cols], old[cols])
    for key, exp in refdata_expected["l3_matches"].items():
        assert old.set_index("fund_key").loc[key, "status"] == exp["status"]
