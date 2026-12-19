"""L9 regression: the app's first load on the real workbook took 16.4 s with a warm NAV cache
(the L7 check allows 15 s); ``analyze`` was the slowest stage (7.2 of 12.6 s). It computed the
portfolio series three times, converted each NAV history frame to a series about six times and
filtered small pandas frames for every fund. The fixes are memos and plain-list access; each
must give exactly what the plain computation gives, and the work must not be repeated.
"""

from __future__ import annotations

import dataclasses
from collections import Counter
from datetime import date, timedelta

import numpy as np
import pandas as pd
import pytest

import core.timeseries as ts
from analytics import common
from analytics.run import analyze
from core.cashflows import FUND_FLOW_TYPES, fund_rows
from core.models import PURCHASE_TYPES
from tests.fixtures.l5_fixture import TODAY, l5_model

CFG = {"today": TODAY}


@pytest.fixture(scope="module")
def fx(tmp_path_factory):
    _bundle, model, conn = l5_model(tmp_path_factory.mktemp("l9speed"))
    yield model, conn
    conn.close()


def _unmemoised(model):
    return ts._portfolio_series(model, None, None, "B")


# ------------------------------------------------------------------ portfolio series memo
def test_analyze_builds_the_portfolio_series_once(fx, monkeypatch) -> None:
    model, conn = fx
    calls: list[int] = []
    real = ts._portfolio_series

    def spy(*args, **kwargs):
        calls.append(1)
        return real(*args, **kwargs)

    monkeypatch.setattr(ts, "_portfolio_series", spy)
    ts._PORTFOLIO_MEMO.clear()
    memo = analyze(model, db=conn, cfg=CFG, offline=True)
    assert len(calls) == 1  # TWR, portfolio returns and the Nifty 50 replay share it

    # the same run with every call computed afresh gives the same figures
    monkeypatch.setattr(ts, "portfolio_series", lambda m, start=None, end=None, freq="B": real(
        m, start, end, freq))  # fmt: skip
    plain = analyze(model, db=conn, cfg=CFG, offline=True)
    for key in ("xirr", "twr", "twr_annualised", "abs_return", "vs_nifty50", "risk"):
        assert memo.portfolio[key] == plain.portfolio[key], key
    pd.testing.assert_frame_equal(memo.portfolio["twr_series"], plain.portfolio["twr_series"])
    pd.testing.assert_frame_equal(memo.fund_metrics, plain.fund_metrics)


def test_portfolio_series_memo_returns_copies_and_follows_the_model(fx) -> None:
    model, _ = fx
    ts._PORTFOLIO_MEMO.clear()
    first = ts.portfolio_series(model)
    first.loc[:, "value"] = 0.0  # a caller changing its copy
    again = ts.portfolio_series(model)
    assert again is not first
    pd.testing.assert_frame_equal(again, _unmemoised(model))

    h = model.holdings
    key, first = next((k, d) for k, d, s, v in zip(h["fund_key"], h["first_date"], h["status"],
                                                    h["value_source"], strict=True)
                      if s == "ACTIVE" and v == "model")  # fmt: skip
    hist = model.histories[key]
    late = hist[hist["date"] > first + timedelta(days=30)].reset_index(
        drop=True
    )  # NAVs start later
    other = dataclasses.replace(model, histories={**model.histories, key: late})
    changed = ts.portfolio_series(other)
    pd.testing.assert_frame_equal(changed, _unmemoised(other))
    assert not changed["value"].equals(again["value"])

    model.histories[key] = late  # the same model, one history replaced in place
    try:
        pd.testing.assert_frame_equal(ts.portfolio_series(model), _unmemoised(model))
    finally:
        model.histories[key] = hist
    pd.testing.assert_frame_equal(ts.portfolio_series(model), again)

    start = model.as_on - timedelta(days=90)  # other arguments are never memoised
    pd.testing.assert_frame_equal(ts.portfolio_series(model, start=start),
                                  ts._portfolio_series(model, start, None, "B"))  # fmt: skip


# --------------------------------------------------------------------------- as_series
def _plain_as_series(nav):
    """as_series before L9 (the reference)."""
    if isinstance(nav, pd.DataFrame):
        s = pd.Series(nav["nav"].to_numpy(float), index=pd.to_datetime(nav["date"]))
    else:
        s = pd.Series(nav.to_numpy(float), index=pd.to_datetime(nav.index))
    s = s[~s.index.duplicated(keep="last")].sort_index()
    return s[s.notna() & (s > 0)]


def _cases() -> list:
    days = [date(2024, 1, 1) + timedelta(days=i) for i in range(12) if i % 7 not in (5, 6)]
    values = [10.0 + i / 10 for i in range(len(days))]
    plain_idx = pd.DatetimeIndex(pd.to_datetime(days), name="day")
    clean = pd.Series(values, index=plain_idx, name="nav")  # fast path
    with_freq = pd.Series(values[:5], index=pd.bdate_range("2024-01-01", periods=5))
    messy = pd.Series([3.0, np.nan, 0.0, -1.0, 2.0, 2.5],
                      index=pd.to_datetime(["2024-01-05", "2024-01-01", "2024-01-02",
                                            "2024-01-03", "2024-01-05", "2024-01-04"]))  # fmt: skip
    ints = pd.Series([1, 2, 3], index=plain_idx[:3])
    text_index = pd.Series([1.5, 1.6], index=["2024-01-02", "2024-01-01"])
    frame = pd.DataFrame({"date": days, "nav": values})
    messy_frame = pd.DataFrame({"date": [days[2], days[0], days[2], days[1]],
                                "nav": [11.0, np.nan, 12.0, 10.5]})  # fmt: skip
    return [clean, with_freq, messy, ints, text_index, frame, messy_frame]


@pytest.mark.parametrize("case", range(7))
def test_as_series_equals_the_plain_conversion(case: int) -> None:
    nav = _cases()[case]
    for _ in range(2):  # the second call of a frame comes from the memo
        got = common.as_series(nav)
        pd.testing.assert_series_equal(got, _plain_as_series(nav), check_freq=True)
    assert common.as_series(None).empty and common.as_series(pd.DataFrame()).empty


def test_as_series_parses_a_frame_once_and_notices_a_change(monkeypatch) -> None:
    parsed: list[int] = []
    real = common._clean
    monkeypatch.setattr(common, "_clean", lambda s: parsed.append(len(s)) or real(s))
    frame = pd.DataFrame({"date": [date(2024, 1, d) for d in (1, 2, 3, 4)],
                          "nav": [10.0, 10.5, 11.0, 11.5]})  # fmt: skip
    a, b = common.as_series(frame), common.as_series(frame)
    assert len(parsed) == 1 and a is not b
    a.iloc[0] = -1.0  # a caller changing its copy
    assert common.as_series(frame).iloc[0] == 10.0 and len(parsed) == 1
    frame.loc[frame.index[-1], "nav"] = 12.5  # the frame itself changed
    assert common.as_series(frame).iloc[-1] == 12.5 and len(parsed) == 2


def test_analyze_parses_each_nav_history_frame_once(fx, monkeypatch) -> None:
    model, conn = fx
    reads: list[pd.DataFrame] = []  # every frame read (kept alive: ids stay unique)
    parsed: list[int] = []  # id of the frame being converted, once per real conversion
    inside: list[pd.DataFrame] = []
    real_frame, real_clean = common._frame_series, common._clean

    def frame_spy(nav):
        reads.append(nav)
        inside.append(nav)
        try:
            return real_frame(nav)
        finally:
            inside.pop()

    def clean_spy(s):
        if inside:
            parsed.append(id(inside[-1]))
        return real_clean(s)

    monkeypatch.setattr(common, "_frame_series", frame_spy)
    monkeypatch.setattr(common, "_clean", clean_spy)
    common._FRAME_SERIES.clear()
    analyze(model, db=conn, cfg=CFG, offline=True)
    per_frame = Counter(parsed)
    assert per_frame and max(per_frame.values()) == 1  # each frame converted once ...
    assert len(reads) > 2 * len(per_frame)  # ... though read several times


# --------------------------------------------------------------- per-fund plain lists
def _with_odd_rows(model):
    """The model's ledger plus an untyped and an undated copy of a purchase row."""
    tx = model.transactions
    buy = tx[tx["type"] == "BUY"].iloc[[0]]
    odd = pd.concat([buy.assign(type=None, txn_id="odd-type", src_row=9001),
                     buy.assign(date=None, txn_id="odd-date", src_row=9002)])  # fmt: skip
    tx2 = pd.concat([tx, odd], ignore_index=True)
    return dataclasses.replace(model, transactions=tx2)


def _plain_flow_rows(model, key):
    tx = model.transactions[model.transactions["fund_key"] == key]
    rows = tx[tx["type"].isin(FUND_FLOW_TYPES) & tx["date"].notna()]
    recs = rows.to_dict("records")
    recs.sort(key=lambda r: (r["date"], 0 if r["type"] in PURCHASE_TYPES else 1, r["src_row"]))
    return [{"date": r["date"], "type": r["type"], "amount": float(r["amount"]),
             "units": float(r["units"])} for r in recs]  # fmt: skip


def _plain_ledger_flows(tx, key):
    rows = tx[(tx["fund_key"] == key) & tx["date"].notna()]
    flows = [(r["date"], float(r["amount"])) for r in rows.to_dict("records")
             if r["type"] in FUND_FLOW_TYPES and pd.notna(r["amount"])]  # fmt: skip
    vals = [r for r in rows.to_dict("records") if r["type"] == "VALUATION"]
    if vals:
        last = max(vals, key=lambda r: (r["date"], r["src_row"]))
        if pd.notna(last["amount"]):
            flows.append((last["date"], float(last["amount"])))
    return sorted(flows, key=lambda x: x[0])


def _plain_first_and_lump(model, key):
    tx = model.transactions
    rows = tx[(tx["fund_key"] == key) & tx["type"].notna() & tx["date"].notna()]
    flows = rows[rows["type"].isin(FUND_FLOW_TYPES)]
    first = min(flows["date"]) if len(flows) else None
    single = len(flows) == 1 and flows.iloc[0]["type"] == "BUY"
    return first, (abs(float(flows.iloc[0]["amount"])) if single else None)


@pytest.mark.parametrize("odd", [False, True])
def test_per_fund_lists_equal_the_pandas_filters(fx, odd: bool) -> None:
    from analytics.benchmark import fund_flow_rows
    from analytics.returns import cagr, fund_returns, ledger_flows
    from core.cashflows import _terminal
    from core.models import ModelError

    model, _ = fx
    m = _with_odd_rows(model) if odd else model
    for key in m.holdings["fund_key"]:
        assert fund_flow_rows(m, key) == _plain_flow_rows(m, key)
        assert ledger_flows(m.transactions, key) == _plain_ledger_flows(m.transactions, key)
        first, lump_amount = _plain_first_and_lump(m, key)
        fr = fund_returns(m, key)
        assert fr["holding_days"] == ((m.as_on - first).days if first else None)
        row = m.holdings[m.holdings["fund_key"] == key].iloc[0]
        value = float(row["current_value"]) if pd.notna(row["current_value"]) else 0.0
        expect = cagr(lump_amount, value, fr["holding_days"]) if lump_amount else None
        assert fr["cagr_lumpsum"] == expect
        assert _terminal(m, key) == value
    assert len(fund_rows(m.transactions, "no-such-fund")) == 0
    with pytest.raises(ModelError):
        _terminal(m, "no-such-fund")


def test_xirr_day_limits_equal_the_merged_settings() -> None:
    from analytics.common import settings
    from analytics.returns import _xirr_days

    full = settings(None)
    for cfg in (None, full, CFG, {"analytics": {"min_days_for_xirr": 3}},
                {"analytics": {"min_days_for_xirr": 3, "short_xirr_days": 40}}):  # fmt: skip
        a = settings(cfg)["analytics"]
        assert _xirr_days(cfg) == (int(a["min_days_for_xirr"]), int(a["short_xirr_days"]))


def test_replay_without_the_series_gives_the_same_money() -> None:
    from analytics.benchmark import replay

    days = pd.bdate_range("2023-01-02", periods=300)
    nav = pd.Series(100 * np.cumprod(np.full(len(days), 1.0004)), index=days)
    flows = [{"date": date(2023, 1, 2), "type": "BUY", "amount": -10000.0, "units": 100.0},
             {"date": date(2023, 4, 3), "type": "BUY", "amount": -5000.0, "units": 48.0},
             {"date": date(2023, 9, 1), "type": "REDEEM", "amount": 4000.0, "units": -37.0}]  # fmt: skip
    as_on = date(2024, 2, 23)
    full, lean = replay(flows, nav, as_on), replay(flows, nav, as_on, series=False)
    for f in ("flows", "bench_value", "bench_xirr", "proceeds", "invested", "events"):
        assert getattr(full, f) == getattr(lean, f), f
    assert lean.bench_series.empty
    assert list(lean.bench_series.columns) == ["date", "units", "nav", "value"]
    expected_days = [d.date() for d in pd.bdate_range(flows[0]["date"], as_on)]
    assert full.bench_series["date"].tolist() == expected_days
    assert all(type(d) is date for d in full.bench_series["date"])
