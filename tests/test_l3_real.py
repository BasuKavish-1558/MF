"""Opt-in L3 test against the user's REAL workbook and the REAL AMFI / mfapi.in services.

Skipped unless ``MF_REAL_WORKBOOK`` points to a workbook outside the repo AND ``MF_ONLINE=1``.
Uses the real cache (``settings.cache_db_path``, git-ignored) and a temporary L2 overrides file.
Only scheme codes and scheme-name search text are sent. Run with ``-s`` to see the listings.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import pandas as pd
import pytest

from core.utils import PROJECT_ROOT
from ingest.pipeline import ingest
from quality.run import validate
from refdata.amfi import refresh_master
from refdata.benchmarks import resolve_benchmarks, unresolved
from refdata.counterparts import direct_counterpart
from refdata.db import connect
from refdata.matcher import match_all, query_plan
from refdata.normalize import plan_from_name
from refdata.queries import queries_from_frames

_ENV = os.environ.get("MF_REAL_WORKBOOK", "")
_PATH = Path(_ENV).resolve() if _ENV else None
_OUTSIDE = _PATH is not None and PROJECT_ROOT.resolve() not in _PATH.parents
_ONLINE = os.environ.get("MF_ONLINE") == "1"

pytestmark = pytest.mark.skipif(
    not (_PATH and _PATH.is_file() and _OUTSIDE and _ONLINE),
    reason="set MF_REAL_WORKBOOK (outside the repo) and MF_ONLINE=1 to run",
)


@pytest.fixture(scope="module")
def real(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Any]:
    assert _PATH is not None
    ingested = ingest(_PATH)
    val = validate(ingested, tmp_path_factory.mktemp("ov") / "ov.json")
    queries = queries_from_frames(val.clean_transactions, val.funds_meta, val.links)
    conn = connect()
    master = refresh_master(conn)
    df = match_all(queries, conn)
    bench = resolve_benchmarks(conn)
    agents = {}
    meta = val.funds_meta.set_index("src_row")
    for key, row in zip(val.links["fund_key"], val.links["summary_src_row"], strict=True):
        if pd.notna(row):
            agents[key] = str(meta.loc[int(row), "agent"] or "").strip().upper()
    yield {"queries": queries, "df": df.set_index("fund_key"), "conn": conn, "bench": bench,
           "master": master, "agents": agents, "txns": val.clean_transactions}  # fmt: skip
    conn.close()


def _name(real: dict[str, Any], key: str) -> str:
    return next(q.name for q in real["queries"] if q.fund_key == key)[:60]


def test_counts_and_status(real: dict[str, Any]) -> None:
    df = real["df"]
    print(f"\nMaster: {real['master']['schemes']} schemes, stale={real['master']['stale']}")
    print(
        "Status:",
        df["status"].value_counts().to_dict(),
        "Method:",
        df["method"].value_counts().to_dict(),
    )
    pending = df[df["status"] != "MATCHED"]
    for key, r in pending.iterrows():
        print(f"  {r['status']} ({r['method']}) {_name(real, key)}")
        for c in r["candidates"]:
            print(
                f"     {c['code']} score {c['name_score']:.0f} mape {c['mape']} {c['scheme_name']}"
            )
    assert len(real["queries"]) == 55
    assert (df["status"] == "UNMATCHED").sum() == 0
    assert (df["status"] == "MATCHED").sum() >= 53


def test_mape_below_one_percent(real: dict[str, Any]) -> None:
    df = real["df"]
    ok = df[(df["status"] == "MATCHED") & (df["n_points"] > 0)]
    print("\nMAPE > 0.5%:")
    for key, r in ok[ok["mape"] > 0.005].iterrows():
        print(f"  {r['mape'] * 100:.3f}%  {_name(real, key)} -> {r['code']} {r['scheme_name']}")
    assert (ok["mape"] < 0.01).all()


def test_plan_consistency_and_growth(real: dict[str, Any]) -> None:
    df = real["df"]
    exceptions = []
    for q in real["queries"]:
        r = df.loc[q.fund_key]
        if r["status"] != "MATCHED":
            continue
        by_name, agent = plan_from_name(q.name), real["agents"].get(q.fund_key)
        by_agent = {"BM": "Regular", "KB": "Direct"}.get(agent or "")
        if by_name and by_agent and by_name != by_agent:
            exceptions.append(f"{_name(real, q.fund_key)}: name {by_name}, agent {agent}")
        assert r["plan"] == query_plan(q) or query_plan(q) is None, q.name
        if by_name == "Direct":
            assert r["plan"] == "Direct", q.name
    print("\nPlan exceptions (name vs agent):", exceptions or "none")
    matched = df[df["status"] == "MATCHED"]
    assert set(matched["option"]) <= {"Growth", "Other"}
    print("Option 'Other' (no option word in AMFI name):",
          [r["scheme_name"] for _, r in matched[matched["option"] == "Other"].iterrows()])  # fmt: skip


def test_axis_manufacturing_same_code(real: dict[str, Any]) -> None:
    keys = [q.fund_key for q in real["queries"] if "manufactur" in q.name.lower()
            and q.name.lower().startswith("axis")]  # fmt: skip
    assert len(keys) == 2
    codes = {real["df"].loc[k, "code"] for k in keys}
    print("\nAxis India Manufacturing ->", codes)
    assert len(codes) == 1 and None not in codes


def test_identification_ignores_current_navs(real: dict[str, Any]) -> None:
    """Scheme identification never looks at the user's current (VALUATION) NAV: changing it
    leaves every matcher query unchanged. (The workbook's current NAVs are often months old;
    that is the user's input and is not validated against AMFI.)"""
    txns = real["txns"].copy()
    is_val = txns["type"] == "VALUATION"
    txns.loc[is_val, "nav"] = txns.loc[is_val, "nav"] * 3.0
    again = queries_from_frames(txns)
    before = {q.fund_key: q.nav_points for q in real["queries"]}
    assert {q.fund_key: q.nav_points for q in again} == before


def test_benchmarks_resolved(real: dict[str, Any]) -> None:
    print("\nBenchmarks:", real["bench"])
    assert unresolved(real["bench"]) == []


def test_direct_counterpart_for_regular(real: dict[str, Any]) -> None:
    df = real["df"]
    missing, found = [], 0
    for key, agent in real["agents"].items():
        r = df.loc[key]
        if agent != "BM" or r["status"] != "MATCHED":
            continue
        cp = direct_counterpart(r["code"], real["conn"])
        if cp is None:
            missing.append(f"{_name(real, key)} ({r['code']} {r['scheme_name']})")
        else:
            found += 1
    print(f"\nDirect counterparts found {found}; missing: {missing or 'none'}")
    assert missing == []
