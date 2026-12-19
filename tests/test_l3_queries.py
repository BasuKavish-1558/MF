"""L3 queries_from_frames: holdings -> matcher queries."""

from __future__ import annotations

from datetime import date
from typing import Any

import pandas as pd

from refdata.queries import queries_from_frames
from tests.l2_helpers import meta, txn, txns


def test_queries_from_fixture(l3_queries: list, expected: dict[str, Any],
                              refdata_expected: dict[str, Any]) -> None:  # fmt: skip
    labels = refdata_expected["labels"]
    by_key = {q.fund_key: q for q in l3_queries}
    assert list(by_key) == [f["fund_key"] for f in expected["funds"].values()]
    gamma = by_key[labels["gamma"]]
    assert len(gamma.nav_points) == 2  # the zero-NAV row and the VALUATION are left out
    eps = by_key[labels["epsilon"]]
    assert len(eps.nav_points) == 3  # the undated row and the VALUATION are left out
    assert all(isinstance(d, date) and nav > 0 for q in l3_queries for d, nav in q.nav_points)
    assert eps.nav_points == tuple(sorted(eps.nav_points))
    hints = {k: q.plan_hint for k, q in by_key.items()}
    assert hints[labels["alpha_bluechip"]] == "Direct"  # summary agent KB
    assert hints[labels["alpha_manufacturing"]] == "Regular"  # BM
    assert hints[labels["delta"]] is None  # no summary row
    assert all(q.option_hint == "Growth" for q in l3_queries)
    assert by_key[labels["beta"]].name == expected["funds"]["beta"]["name"]


def test_queries_without_meta_and_duplicate_dates() -> None:
    df = txns([txn(d=date(2025, 1, 1), nav=12.0), txn(d=date(2025, 1, 1), nav=12.0),
               txn(d=date(2025, 1, 2), nav=None)])  # fmt: skip
    (q,) = queries_from_frames(df)
    assert q.nav_points == ((date(2025, 1, 1), 12.0),) and q.plan_hint is None


def test_queries_skip_valuation_and_copied_navs() -> None:
    """Regression (real workbook): VALUATION NAVs were stale snapshots and some rows repeat
    the previous row's NAV; an NFO allotment at exactly 10 fits any new scheme. None of them
    identifies the scheme."""
    df = txns([txn(d=date(2024, 12, 2), nav=10.0), txn(d=date(2025, 1, 6), nav=12.5),
               txn(d=date(2025, 2, 5), nav=12.5), txn(d=date(2025, 3, 5), nav=11.0),
               txn(d=date(2025, 4, 1), nav=0.0),
               txn(d=date(2025, 4, 6), t="VALUATION", amount=5000.0, nav=9.0)])  # fmt: skip
    (q,) = queries_from_frames(df)
    assert q.nav_points == ((date(2025, 1, 6), 12.5), (date(2025, 3, 5), 11.0))
    links = pd.DataFrame({"fund_key": [q.fund_key], "summary_src_row": [None]})
    (q2,) = queries_from_frames(df, meta([{"src_row": 3, "agent": "KB"}]), links)
    assert q2.plan_hint is None
    links.loc[0, "summary_src_row"] = 3
    (q3,) = queries_from_frames(df, meta([{"src_row": 3, "agent": " kb "}]), links)
    assert q3.plan_hint == "Direct"
