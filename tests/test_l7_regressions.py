"""Regressions found in the L7 real-data run, reproduced on synthetic data.

- The Home issue table showed the summary sheet's full folio (L2 messages quote it; the
  ledger-based L5 identifier set did not hold it): ``data.scrub`` now masks summary folios/URNs.
- The SIP calendar showed no marker for an L2 ``DUPLICATE_TXN`` row of a holding the summary
  calls LUMPSUM (no L5 SIP schedule): ``data.sip_markers`` now marks it.
- First load was 50 s: memos were added below L7; they must refresh after a write and give the
  same results as before.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import date
from itertools import combinations

import numpy as np
import pandas as pd
import pytest

from app.components import data as D


# ------------------------------------------------------------------------------- privacy
def test_scrub_masks_a_summary_only_folio_and_urn(l7_bundle) -> None:
    fm = l7_bundle.validation.funds_meta.copy()
    fm.loc[fm.index[0], "folio"] = "98765432101"
    fm.loc[fm.index[0], "urn"] = "UR55512345"
    fm.loc[fm.index[1], "urn"] = "Total"  # a label row, not an identifier
    b = replace(l7_bundle, validation=replace(l7_bundle.validation, funds_meta=fm), extras={})
    text = "Summary folio 98765432101 differs; URN UR55512345; Total gain"
    out = D.scrub(text, b)
    assert "98765432101" not in out and "UR55512345" not in out
    assert "••••2101" in out and "••••2345" in out
    assert out.endswith("Total gain")


# ------------------------------------------------------------------------------- SIP calendar
def _with_duplicate_issue(bundle, key: str, txn_id: str, times: int = 1):
    issue = {c: None for c in bundle.validation.issues_df.columns}
    issue.update(code="DUPLICATE_TXN", severity="WARNING", fund_key=key, txn_ids=[txn_id],
                 src_rows=[1], message="dup")  # fmt: skip
    extra = pd.DataFrame([issue] * times, columns=bundle.validation.issues_df.columns)
    iss = pd.concat([bundle.validation.issues_df, extra], ignore_index=True)
    return replace(bundle, validation=replace(bundle.validation, issues_df=iss), extras={})


def test_l2_duplicate_row_is_a_calendar_marker_once(l7_bundle) -> None:
    tx = l7_bundle.validation.clean_transactions
    buy = tx[(tx["type"] == "BUY") & tx["date"].notna()].iloc[0]
    key, d = buy["fund_key"], buy["date"]
    before = D.sip_markers(l7_bundle, l7_bundle.view)
    b = _with_duplicate_issue(l7_bundle, key, buy["txn_id"], times=2)
    m = D.sip_markers(b, b.view)
    name = b.names[key]
    hits = m[(m["kind"] == "duplicate") & (m["name"] == name) & (m["date"] == d)]
    assert len(hits) == 1  # one marker per fund and date, however many issues
    assert len(m) == len(before) + (0 if ((before["kind"] == "duplicate")
                                          & (before["name"] == name)
                                          & (before["date"] == d)).any() else 1)  # fmt: skip
    # filtered out -> no marker; a dropped row (not in the clean ledger) -> no marker
    assert D.sip_markers(b, b.view[b.view["fund_key"] != key]).query("name == @name").empty
    gone = _with_duplicate_issue(l7_bundle, key, "no-such-txn")
    assert len(D.sip_markers(gone, gone.view)) == len(before)


# ------------------------------------------------------------------------------- memos
def test_load_schemes_memo_refreshes_after_a_write(tmp_path) -> None:
    from refdata.db import connect, upsert_schemes
    from refdata.matcher import load_schemes

    conn = connect(tmp_path / "c.db")
    try:
        upsert_schemes(conn, [{"code": "1", "amc": "Alpha", "name": "Alpha Equity Fund Growth",
                               "plan": "Regular", "option": "Growth", "active": 1}])  # fmt: skip
        a = load_schemes(conn)
        a.loc[0, "name"] = "mutated by a caller"
        assert load_schemes(conn).loc[0, "name"] == "Alpha Equity Fund Growth"  # a copy
        upsert_schemes(conn, [{"code": "2", "amc": "Alpha", "name": "Alpha Equity Fund Direct",
                               "plan": "Direct", "option": "Growth", "active": 1}])  # fmt: skip
        assert sorted(load_schemes(conn)["code"]) == ["1", "2"]
    finally:
        conn.close()


def test_read_history_memo_refreshes_after_a_write(tmp_path) -> None:
    from refdata.db import connect, store_nav_history
    from refdata.navs import read_history

    conn = connect(tmp_path / "c.db")
    try:
        store_nav_history(conn, "7", [(date(2024, 1, 1), 10.0)], "test")
        h = read_history(conn, "7")
        assert h["date"].tolist() == [date(2024, 1, 1)] and h["nav"].tolist() == [10.0]
        assert isinstance(h["date"].iloc[0], date) and h.attrs["stale"] is False
        store_nav_history(conn, "7", [(date(2024, 1, 2), 11.5)], "test")
        assert read_history(conn, "7")["nav"].tolist() == [10.0, 11.5]
        assert read_history(conn, "none").empty
    finally:
        conn.close()


def test_fund_rows_and_flows_match_a_plain_filter(l7_bundle) -> None:
    from core.cashflows import FUND_FLOW_TYPES, _flows, fund_rows

    model = l7_bundle.model
    tx = model.transactions
    for key in tx["fund_key"].unique():
        plain = tx[tx["fund_key"] == key]
        assert fund_rows(tx, key).index.tolist() == plain.index.tolist()
        ref = [(r["date"], float(r["amount"])) for r in plain.to_dict("records")
               if r["type"] in FUND_FLOW_TYPES and r["date"] is not None
               and r["date"] <= model.as_on]  # fmt: skip
        assert _flows(model, FUND_FLOW_TYPES, model.as_on, key) == ref
    assert fund_rows(tx, "no-such-fund").empty


def test_correlation_pairs_match_pairwise_pandas() -> None:
    from analytics.common import settings
    from analytics.flags import correlation_pairs

    cfg = settings(None)
    rng = np.random.default_rng(7)
    days = pd.bdate_range("2023-01-02", periods=400)
    base = rng.normal(0, 0.01, len(days))
    navs, rows = {}, []
    for i in range(5):
        noise = rng.normal(0, 0.01 * (0.1 if i < 3 else 2.0), len(days))
        s = pd.Series(100 * np.cumprod(1 + base + noise), index=days)
        if i == 1:
            s = s.iloc[50:]  # a later start: pairs use the common days only
        if i == 2:
            s = s.drop(s.index[::7])  # gaps
        key = f"f{i}"
        navs[key] = s
        rows.append({"fund_key": key, "status": "ACTIVE", "current_value": 1.0,
                     "code": str(100 + i)})  # fmt: skip
    holdings = pd.DataFrame(rows)
    as_on = days[-1].date()
    got = {(f.fund_key, round(f.metric, 12)) for f in correlation_pairs(holdings, navs, as_on, cfg)}

    rets = {k: s.pct_change().dropna() for k, s in navs.items()}
    want = set()
    for k1, k2 in combinations(sorted(rets), 2):
        df = pd.concat([rets[k1], rets[k2]], axis=1, join="inner").dropna()
        corr = float(df.iloc[:, 0].corr(df.iloc[:, 1]))
        if corr >= float(cfg["flags"]["redundancy_corr"]):
            want.add((k1, round(corr, 12)))
    assert got == want and len(want) >= 1


def test_fund_vs_benchmark_memo_keeps_results_and_warnings(l7_bundle) -> None:
    from analytics.benchmark import BenchContext, benchmark_codes, fund_vs_benchmark
    from analytics.common import NavSource
    from refdata.db import connect

    conn = connect(l7_bundle.db_path)
    try:
        navs = NavSource(conn, offline=True)
        codes = benchmark_codes(conn)
        model = l7_bundle.model
        for key in model.holdings["fund_key"]:
            fresh = fund_vs_benchmark(model, key, BenchContext(NavSource(conn, True), codes, []))
            w1: list = []
            first = fund_vs_benchmark(model, key, BenchContext(navs, codes, w1))
            w2: list = []
            again = fund_vs_benchmark(model, key, BenchContext(navs, codes, w2))
            for r in (first, again):
                assert {k: v for k, v in r.items() if k not in ("bench_series", "bench_flows")} \
                    == pytest.approx({k: v for k, v in fresh.items()
                                      if k not in ("bench_series", "bench_flows")}, nan_ok=True)  # fmt: skip
            assert [w.code for w in w1] == [w.code for w in w2]
    finally:
        conn.close()


def test_holding_lookup_errors_are_unchanged(l7_bundle) -> None:
    from analytics import benchmark, returns

    with pytest.raises(KeyError):
        returns._holding(l7_bundle.model, "missing")
    with pytest.raises(IndexError):
        benchmark._holding(l7_bundle.model, "missing")


# ------------------------------------------------------------------------------- names
def test_display_names_drop_a_switch_note_and_stay_unique() -> None:
    raw = ("Gamma Manufacturing Fund Regular Growth  switched from Gamma Bluechip Fund on "
           "28-Feb-24 after 38 SIPs - amount Rs 288455.01 (switch initiated on 25-Feb-24)")  # fmt: skip
    h = pd.DataFrame({"fund_key": ["a__1", "b__2", "c__3"],
                      "name": [raw, "Gamma Manufacturing Fund Regular Growth", "Switchless"]})  # fmt: skip
    names = D.fund_names(h)
    assert names["a__1"] == "Gamma Manufacturing Fund Regular Growth"
    assert names["b__2"] == "Gamma Manufacturing Fund Regular Growth #2"
    assert names["c__3"] == "Switchless"  # nothing before the cut: kept as typed
    assert D.clean_fund_name("switched from X") == "switched from X"  # nothing left: as typed
    assert D.clean_fund_name(None) == "Fund"
