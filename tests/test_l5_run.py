"""L5 analyze(): the fixture acceptance anchors (no NaN rates, conservation, tax identity,
determinism, offline cold cache, no advice words, no credential strings)."""

from __future__ import annotations

import dataclasses
import math
import re
from typing import Any

import pandas as pd
import pytest

from analytics.allocation import DIMENSIONS, FilterSpec, apply_filters
from analytics.run import RATE_COLUMNS, AnalyticsResult, analyze
from refdata.db import connect
from tests.fixtures.l5_fixture import BENCH, TODAY, l5_model

ADVICE = re.compile(r"\b(sell|buy|switch to|you should)\b", re.IGNORECASE)
CFG = {"today": TODAY}


@pytest.fixture(scope="module")
def built(tmp_path_factory):
    base = tmp_path_factory.mktemp("l5run")
    bundle, model, conn = l5_model(base)
    res = analyze(model, db=conn, cfg=CFG, offline=True)
    yield bundle, model, conn, res, base
    conn.close()


def _strings(obj: Any, out: list[str]) -> list[str]:
    if isinstance(obj, str):
        out.append(obj)
    elif isinstance(obj, pd.DataFrame):
        for col in obj.columns:
            out.append(str(col))
            if obj[col].dtype == object or pd.api.types.is_string_dtype(obj[col]):
                out.extend(str(v) for v in obj[col] if isinstance(v, str))
    elif isinstance(obj, dict):
        for k, v in obj.items():
            out.append(str(k))
            _strings(v, out)
    elif isinstance(obj, (list, tuple)):
        for v in obj:
            _strings(v, out)
    elif dataclasses.is_dataclass(obj):
        for f in dataclasses.fields(obj):
            _strings(getattr(obj, f.name), out)
    return out


def test_result_is_frozen(built) -> None:
    *_, res, _ = built
    assert isinstance(res, AnalyticsResult)
    with pytest.raises(dataclasses.FrozenInstanceError):
        res.as_on = None  # type: ignore[misc]
    assert res.rules_version and res.as_on == built[0]["as_on"]


def test_no_nan_in_rate_columns(built) -> None:
    *_, res, _ = built
    fm = res.fund_metrics
    for col in RATE_COLUMNS:
        assert fm[col].dtype == object, col
        for v in fm[col]:
            assert v is None or (isinstance(v, float) and math.isfinite(v)), (col, v)
    active = fm[fm["status"] == "ACTIVE"]
    assert active["xirr"].map(lambda v: v is not None).all()
    for key in ("xirr", "twr", "twr_annualised", "abs_return"):
        v = res.portfolio[key]
        assert v is not None and math.isfinite(v)


def test_splits_conserve_value(built) -> None:
    _, model, _, res, _ = built
    total = float(model.holdings["current_value"].sum())
    for dim in DIMENSIONS:
        df = res.splits[dim]
        assert df["current_value"].sum() == pytest.approx(total), dim
        assert df["n_funds"].sum() == len(model.holdings), dim
    h = res.splits["hierarchy"]
    roots = h[h["parents"] == ""]
    assert roots["value"].sum() == pytest.approx(total)
    sankey = res.splits["sankey"]
    first = sankey[sankey["source"].str.startswith("account:")]
    assert first["value"].sum() == pytest.approx(total)


def test_filters_on_the_fixture(built) -> None:
    bundle, model, _, _res, _ = built
    h = model.holdings
    assert len(apply_filters(h, FilterSpec(plan="Regular"))) == 1
    assert set(apply_filters(h, FilterSpec(profit="loss"))["fund_key"]) == {bundle["keys"]["loss"]}
    eq = apply_filters(h, FilterSpec(asset_class="Equity"))
    assert len(eq) == len(h) - 1


def test_tax_identity_and_labels(built) -> None:
    _, model, _, res, _ = built
    ut = res.tax_unrealised
    active = model.holdings[model.holdings["status"] == "ACTIVE"]
    unrealised = float((active["current_value"] - active["cost_of_holding"]).sum())
    assert ut["st_gain"] + ut["lt_gain"] == pytest.approx(unrealised, abs=1.0)
    for t in [ut, res.harvest, *res.tax_realised.values()]:
        assert t["is_estimate"] is True and t["rules_version"] == res.rules_version
    assert set(res.tax_realised) == {"2024-25", "2023-24"}
    cur = res.tax_realised["2024-25"]
    assert {"equity", "debt_specified"} <= set(cur["rows"]["lot_class"])
    assert set(cur["rows"].loc[cur["rows"]["lot_class"] == "equity", "regime"]) == {
        "2018-04-01..2024-07-22",
        "2024-07-23+",
    }
    assert cur["est_tax"] >= 0 and res.cost_summary["is_estimate"] is True


def test_exit_loads_and_elss(built) -> None:
    bundle, _, _, res, _ = built
    k = bundle["keys"]
    loaded = res.exit_load_df[res.exit_load_df["rate"].map(lambda r: r is not None and r > 0)]
    assert {k["exitload"], k["sip"]} == set(loaded["fund_key"])
    golf = res.exit_load_df[res.exit_load_df["fund_key"] == k["unparsed"]]
    assert golf["rate"].map(lambda r: r is None).all()
    assert list(res.warnings.loc[res.warnings["code"] == "EXIT_LOAD_UNPARSED", "fund_key"]) == [
        k["unparsed"]
    ]
    assert set(res.elss["fund_key"]) == {k["elss"]}


def test_costs_and_benchmarks(built) -> None:
    bundle, _, _, res, _ = built
    assert list(res.cost_df["fund_key"]) == [bundle["keys"]["regular"]]
    row = res.cost_df.iloc[0]
    assert row["leak_so_far"] > 0 and row["agent_agrees"]
    bench = res.benchmark_df.set_index("fund_key")
    assert bench.loc[bundle["keys"]["debt_new"], "bench_xirr"] is None
    assert bench.loc[bundle["keys"]["unparsed"], "alpha_pp"] == pytest.approx(0, abs=1e-4)


def test_deterministic_and_inputs_untouched(built) -> None:
    _, model, conn, res, _ = built
    before_h, before_t = model.holdings.copy(), model.transactions.copy()
    again = analyze(model, db=conn, cfg=CFG, offline=True)
    pd.testing.assert_frame_equal(model.holdings, before_h)
    pd.testing.assert_frame_equal(model.transactions, before_t)
    for f in (
        "fund_metrics",
        "flags",
        "warnings",
        "cost_df",
        "exit_load_df",
        "sip_recon",
        "benchmark_df",
        "elss",
        "upcoming",
    ):
        pd.testing.assert_frame_equal(getattr(res, f), getattr(again, f), obj=f)
    assert {k: v for k, v in res.portfolio.items() if k != "twr_series"} == {
        k: v for k, v in again.portfolio.items() if k != "twr_series"
    }


def test_offline_cold_cache_gives_none_and_warnings(built) -> None:
    _, model, _, _, base = built
    cold = connect(base / "cold.db")
    try:
        with cold:
            cold.executemany(
                "INSERT INTO benchmarks (category, code, scheme_name, resolved_at) "
                "VALUES (?,?,?,?)",
                [(k, c, "x", "2026-01-01") for k, c in BENCH.items()],
            )
        res = analyze(model, db=cold, cfg=CFG, offline=True)
    finally:
        cold.close()
    assert res.fund_metrics["bench_xirr"].map(lambda v: v is None).all()
    assert res.fund_metrics["xirr"].map(lambda v: v is not None).any()  # ledger-only metrics
    assert "NAV_UNAVAILABLE" in set(res.warnings["code"])
    assert "ANALYTICS_ERROR" not in set(res.warnings["code"])


def test_no_db_at_all(built) -> None:
    _, model, _, _, _ = built
    res = analyze(model, db=None, cfg=CFG, offline=True)
    assert res.fund_metrics["bench_xirr"].map(lambda v: v is None).all()
    assert len(res.fund_metrics) == len(model.holdings)


def test_a_failing_metric_becomes_a_warning(built, monkeypatch) -> None:
    _, model, conn, _, _ = built
    from analytics import run

    def boom(*a, **k):
        raise ZeroDivisionError("synthetic")

    monkeypatch.setattr(run, "fund_risk", boom)
    res = analyze(model, db=conn, cfg=CFG, offline=True)
    err = res.warnings[res.warnings["code"] == "ANALYTICS_ERROR"]
    assert len(err) == int((model.holdings["status"] == "ACTIVE").sum())
    assert res.fund_metrics["volatility"].map(lambda v: v is None).all()


def test_no_advice_words_and_no_credentials(built) -> None:
    bundle, _, _, res, _ = built
    texts = _strings(res, [])
    assert texts
    for t in texts:
        assert not ADVICE.search(t), t
        for secret in bundle["secrets"]:
            assert secret not in t


def test_l5_cli_on_the_fixture(built, tmp_path, monkeypatch, capsys) -> None:
    from scripts import inspect as cli

    bundle, *_ = built
    monkeypatch.setattr(cli, "connect", lambda: connect(bundle["db_path"]))
    monkeypatch.setattr(cli, "match_all", lambda queries, conn: bundle["matches"])
    ov = tmp_path / "ov.json"
    args = ["l5", str(bundle["path"]), "--offline", "--as-on", "sheet", "--overrides", str(ov)]
    assert cli.main(args) == 0
    out = capsys.readouterr().out
    assert "== L5 Analytics ==" in out and "Flags (" in out
    for extra in (
        ["--tax", "--sip", "--costs", "--warnings", "--split", "amc"],
        ["--fund", "echo"],
    ):
        assert cli.main(args + extra) == 0
    out = capsys.readouterr().out
    assert "Realised FY 2024-25" in out and "Upcoming (projected)" in out
    for secret in bundle["secrets"]:
        assert secret not in out
    assert cli.main([*args, "--csv", str(tmp_path / "csv")]) == 0
    assert (tmp_path / "csv" / "fund_metrics.csv").is_file()
    assert cli.main([*args, "--csv", str(cli.PROJECT_ROOT / "analytics_out")]) == 2
    assert not (cli.PROJECT_ROOT / "analytics_out").exists()
    capsys.readouterr()
