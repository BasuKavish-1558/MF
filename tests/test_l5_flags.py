"""L5 flags: every rule on the fixture, thresholds at the edges, factual wording."""

from __future__ import annotations

import re
from datetime import date

import pandas as pd
import pytest

from analytics.common import settings
from analytics.flags import (
    FLAG_COLUMNS,
    FLAG_SEVERITY,
    Flag,
    concentration,
    flags_frame,
    holding_rules,
    redundant_categories,
    sip_rules,
    stale_data,
    underperformers,
)
from analytics.run import analyze
from tests.fixtures.l5_fixture import TODAY, l5_model

ADVICE = re.compile(r"\b(sell|buy|switch to|you should)\b", re.IGNORECASE)


@pytest.fixture(scope="module")
def result(tmp_path_factory):
    bundle, model, conn = l5_model(tmp_path_factory.mktemp("l5flags"))
    res = analyze(model, db=conn, cfg={"today": TODAY}, offline=True)
    yield bundle, res
    conn.close()


def test_fixture_flags(result) -> None:
    bundle, res = result
    k = bundle["keys"]
    got = {(r["code"], r["fund_key"]) for r in res.flags.to_dict("records")}
    expected = {
        ("UNDERPERFORMER", k["loss"]), ("LOSS_MAKING", k["loss"]), ("SMALL_HOLDING", k["loss"]),
        ("REGULAR_PLAN", k["regular"]), ("SIP_MISSED", k["sip"]), ("ELSS_LOCKED", k["elss"]),
        ("EXIT_LOAD_ACTIVE", k["exitload"]), ("EXIT_LOAD_ACTIVE", k["sip"]),
        ("HIGH_CORRELATION_PAIR", k["eq_sales"]),
    }  # fmt: skip
    assert expected <= got
    codes = set(res.flags["code"])
    assert {"REDUNDANT_CATEGORY", "STALE_DATA", "CONCENTRATION_FUND"} <= codes
    assert "SIP_DUPLICATE" not in codes  # the fixture has none
    assert ("UNDERPERFORMER", k["regular"]) not in got  # 0.43 pp behind: under 2 pp
    assert all(k["exited"] != f for _, f in got)  # exited holdings are not flagged
    assert list(res.flags.columns) == FLAG_COLUMNS
    assert set(res.flags["severity"]) <= {"INFO", "WARNING"}


def test_flag_text_is_factual(result) -> None:
    _, res = result
    for text in [*res.flags["title"], *res.flags["detail"]]:
        assert not ADVICE.search(text), text


def _holdings(values: dict[str, float], **cols) -> pd.DataFrame:
    rows = []
    for i, (key, v) in enumerate(values.items()):
        row = {
            "fund_key": key,
            "name": key,
            "status": "ACTIVE",
            "current_value": v,
            "amc": f"AMC{i}",
            "plan": "Direct",
            "total_gain": 1.0,
            "sebi_category": "Cat",
        }
        row.update({c: vals[i] for c, vals in cols.items()})
        rows.append(row)
    return pd.DataFrame(rows)


def test_concentration_thresholds_are_strict() -> None:
    cfg = settings()
    h = _holdings({"a": 15.0, "b": 85.0 / 6, **{f"c{i}": 85.0 / 6 for i in range(5)}})
    assert [f.fund_key for f in concentration(h, cfg) if f.code == "CONCENTRATION_FUND"] == []
    h2 = _holdings({"a": 16.0, "b": 84.0}, amc=["X", "X"])
    flags = concentration(h2, cfg)
    assert {(f.code, f.fund_key) for f in flags} == {
        ("CONCENTRATION_FUND", "a"),
        ("CONCENTRATION_FUND", "b"),
        ("CONCENTRATION_AMC", None),
    }
    amc = next(f for f in flags if f.code == "CONCENTRATION_AMC")
    assert amc.metric == pytest.approx(1.0) and amc.threshold == pytest.approx(0.30)


def test_small_loss_and_regular_rules() -> None:
    h = _holdings({"a": 0.5, "b": 99.5}, plan=["Regular", "Direct"], total_gain=[-1.0, 2.0])
    got = {(f.code, f.fund_key) for f in holding_rules(h, settings())}
    assert got == {("REGULAR_PLAN", "a"), ("LOSS_MAKING", "a"), ("SMALL_HOLDING", "a")}


def test_redundancy_needs_three_active_funds() -> None:
    h = _holdings({"a": 1.0, "b": 1.0})
    assert redundant_categories(h, settings()) == []
    h3 = _holdings({"a": 1.0, "b": 1.0, "c": 1.0}, status=["ACTIVE", "ACTIVE", "EXITED"])
    assert redundant_categories(h3, settings()) == []
    h4 = _holdings({"a": 1.0, "b": 1.0, "c": 1.0})
    assert [f.metric for f in redundant_categories(h4, settings())] == [3.0]


def test_underperformer_needs_a_year_and_two_points() -> None:
    m = pd.DataFrame([
        {"fund_key": "a", "alpha_pp": -0.021, "holding_days": 400, "xirr": 0.1, "bench_xirr": 0.121},
        {"fund_key": "b", "alpha_pp": -0.019, "holding_days": 400, "xirr": 0.1, "bench_xirr": 0.119},
        {"fund_key": "c", "alpha_pp": -0.05, "holding_days": 300, "xirr": 0.1, "bench_xirr": 0.15},
        {"fund_key": "d", "alpha_pp": None, "holding_days": 900, "xirr": None, "bench_xirr": None},
    ])  # fmt: skip
    assert [f.fund_key for f in underperformers(m, settings())] == ["a"]


def test_sip_duplicate_and_stale_rules() -> None:
    recon = pd.DataFrame([
        {"fund_key": "f", "month": "2024-01", "status": "paid", "actual_date": date(2024, 1, 10),
         "duplicate": False},
        {"fund_key": "f", "month": "2024-01", "status": "extra", "actual_date": date(2024, 1, 10),
         "duplicate": True},
    ])  # fmt: skip
    assert [f.code for f in sip_rules(recon)] == ["SIP_DUPLICATE"]
    assert sip_rules(pd.DataFrame()) == []
    cfg = settings({"today": date(2025, 3, 10)})
    assert stale_data(date(2025, 3, 3), cfg) == []
    stale = stale_data(date(2025, 1, 1), cfg)
    assert stale[0].code == "STALE_DATA" and stale[0].metric == 68.0


def test_flags_frame_and_severity() -> None:
    f = Flag("STALE_DATA", FLAG_SEVERITY["STALE_DATA"], None, "t", "d", 1.0, 2.0)
    df = flags_frame([f])
    assert list(df.columns) == FLAG_COLUMNS and df.iloc[0]["severity"] == "WARNING"
    assert flags_frame([]).empty
