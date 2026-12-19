"""Opt-in L5 acceptance on the user's REAL workbook (cache-backed, offline).

Skipped unless ``MF_REAL_WORKBOOK`` points to a workbook outside the repo and the NAV cache
holds history. Runs ``analyze`` offline on the L4 model (``latest`` mode, a temporary L2
overrides file). Nothing from the workbook is printed or stored; assertions use aggregates,
scheme codes and fund keys only.

The 14 checks: (1) analyze runs offline in time; (2) no NaN in rate columns; (3) every active
model-valued holding has an XIRR; (4) the portfolio XIRR / TWR are finite and plausible;
(5) splits conserve value and fund counts; (6) hierarchy and sankey conserve value; (7) the
unrealised tax identity holds within Rs 1; (8) tax outputs are labelled estimates with the
rules version; (9) every equity holding with a proxy has a benchmark XIRR or a BENCH_*
warning; (10) every Regular holding has a cost row with a Direct code or NO_DIRECT_COUNTERPART;
(11) every unreadable exit-load text is a warning (most texts parse); (12) every SIP holding is
reconciled; (13) no advice words and no credential strings in any output; (14) two runs give
identical results and leave the model untouched.
"""

from __future__ import annotations

import dataclasses
import math
import os
import re
import time
from pathlib import Path
from typing import Any

import pandas as pd
import pytest

from analytics.allocation import DIMENSIONS
from analytics.run import RATE_COLUMNS, analyze
from analytics.sip import is_sip
from core.model import build_portfolio
from core.utils import PROJECT_ROOT
from ingest.pipeline import ingest
from quality.run import validate
from refdata import http
from refdata.db import connect
from refdata.matcher import match_all
from refdata.queries import queries_from_frames

_ENV = os.environ.get("MF_REAL_WORKBOOK", "")
_PATH = Path(_ENV).resolve() if _ENV else None
_OUTSIDE = _PATH is not None and PROJECT_ROOT.resolve() not in _PATH.parents
ADVICE = re.compile(r"\b(sell|buy|switch to|you should)\b", re.IGNORECASE)
CREDENTIAL_HEADER = re.compile(r"url|user\s*id|login|password|pin|otp", re.IGNORECASE)
TIME_BUDGET_S = 120

pytestmark = pytest.mark.skipif(
    not (_PATH and _PATH.is_file() and _OUTSIDE),
    reason="set MF_REAL_WORKBOOK to a workbook outside the repo to run",
)


@pytest.fixture(scope="module")
def real(tmp_path_factory: pytest.TempPathFactory) -> Any:
    assert _PATH is not None
    http.set_offline(True)
    conn = connect()
    try:
        if conn.execute("SELECT COUNT(*) FROM nav_history").fetchone()[0] == 0:
            pytest.skip("NAV cache is empty; run L3 online first")
        val = validate(ingest(_PATH), tmp_path_factory.mktemp("ov") / "ov.json")
        queries = queries_from_frames(val.clean_transactions, val.funds_meta, val.links)
        model = build_portfolio(val, match_all(queries, conn), db=conn, as_on="latest",
                                offline=True)  # fmt: skip
        started = time.perf_counter()
        res = analyze(model, db=conn, offline=True)
        elapsed = time.perf_counter() - started
        yield model, res, elapsed, conn, val
    finally:
        http.set_offline(False)
        conn.close()


def _active(model: Any) -> pd.DataFrame:
    return model.holdings[model.holdings["status"] == "ACTIVE"]


def _strings(obj: Any, out: list[str]) -> list[str]:
    if isinstance(obj, str):
        out.append(obj)
    elif isinstance(obj, pd.DataFrame):
        out.extend(str(c) for c in obj.columns)
        for col in obj.columns:
            out.extend(v for v in obj[col] if isinstance(v, str))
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


# 1
def test_01_runs_offline_in_time(real) -> None:
    _, res, elapsed, _, _ = real
    assert elapsed < TIME_BUDGET_S
    assert "ANALYTICS_ERROR" not in set(res.warnings["code"])


# 2
def test_02_no_nan_rates(real) -> None:
    _, res, _, _, _ = real
    for col in RATE_COLUMNS:
        for v in res.fund_metrics[col]:
            assert v is None or (isinstance(v, float) and math.isfinite(v)), col


# 3
def test_03_every_active_holding_has_an_xirr(real) -> None:
    _, res, _, _, _ = real
    fm = res.fund_metrics
    act = fm[(fm["status"] == "ACTIVE") & (fm["value_source"] == "model")]
    assert len(act) > 0 and act["xirr"].map(lambda v: v is not None).all()


# 4
def test_04_portfolio_rates_plausible(real) -> None:
    _, res, _, _, _ = real
    p = res.portfolio
    for key in ("xirr", "twr_annualised"):
        assert p[key] is not None and -0.5 < p[key] < 1.0, key


# 5
def test_05_splits_conserve(real) -> None:
    model, res, _, _, _ = real
    total = float(pd.to_numeric(model.holdings["current_value"], errors="coerce").fillna(0).sum())
    for dim in DIMENSIONS:
        df = res.splits[dim]
        assert df["current_value"].sum() == pytest.approx(total, abs=1.0), dim
        assert int(df["n_funds"].sum()) == len(model.holdings), dim


# 6
def test_06_hierarchy_and_sankey_conserve(real) -> None:
    model, res, _, _, _ = real
    total = float(pd.to_numeric(model.holdings["current_value"], errors="coerce").fillna(0).sum())
    h = res.splits["hierarchy"]
    assert h.loc[h["parents"] == "", "value"].sum() == pytest.approx(total, abs=1.0)
    s = res.splits["sankey"]
    assert s.loc[s["source"].str.startswith("account:"), "value"].sum() == pytest.approx(
        total, abs=1.0
    )


# 7
def test_07_unrealised_tax_identity(real) -> None:
    model, res, _, _, _ = real
    act = _active(model)
    act = act[act["value_source"] == "model"]
    expected = float((act["current_value"] - act["cost_of_holding"]).sum())
    ut = res.tax_unrealised
    assert ut["st_gain"] + ut["lt_gain"] == pytest.approx(expected, abs=1.0)


# 8
def test_08_tax_outputs_are_labelled_estimates(real) -> None:
    _, res, _, _, _ = real
    for t in [res.tax_unrealised, res.harvest, *res.tax_realised.values()]:
        assert t["is_estimate"] is True and t["rules_version"] == res.rules_version
    assert len(res.tax_realised) == 2


# 9
def test_09_benchmarks_or_a_reason(real) -> None:
    _, res, _, _, _ = real
    fm = res.fund_metrics
    act = fm[(fm["status"] == "ACTIVE") & fm["proxy_key"].notna()]
    explained = set(res.warnings.loc[res.warnings["code"].str.startswith("BENCH"), "fund_key"])
    for r in act.to_dict("records"):
        assert r["bench_xirr"] is not None or r["fund_key"] in explained, r["fund_key"]


# 10
def test_10_regular_plans_have_cost_rows(real) -> None:
    model, res, _, _, _ = real
    regular = set(model.holdings.loc[model.holdings["plan"] == "Regular", "fund_key"])
    assert set(res.cost_df["fund_key"]) == regular
    no_direct = set(res.warnings.loc[res.warnings["code"] == "NO_DIRECT_COUNTERPART", "fund_key"])
    for r in res.cost_df.to_dict("records"):
        assert r["direct_code"] or r["fund_key"] in no_direct
    with_leak = res.cost_df["leak_so_far"].notna().sum()
    assert with_leak >= len(regular) - len(no_direct) - 1  # one may lack enough history


# 11
def test_11_exit_loads_parse_or_warn(real) -> None:
    model, res, _, _, _ = real
    act = _active(model)
    unparsed = set(res.warnings.loc[res.warnings["code"] == "EXIT_LOAD_UNPARSED", "fund_key"])
    loads = res.exit_load_df
    unread = set(loads.loc[loads["rate"].map(lambda r: r is None), "fund_key"])
    assert unread == unparsed & set(act["fund_key"])
    assert len(unparsed) <= len(act) // 4  # most texts are read


# 12
def test_12_every_sip_is_reconciled(real) -> None:
    model, res, _, _, _ = real
    sips = {r["fund_key"] for r in model.holdings.to_dict("records") if is_sip(r)}
    assert set(res.sip_report["fund_key"]) == sips
    assert (res.sip_report["paid"] + res.sip_report["amount_changed"]).sum() > 0


# 13
def test_13_no_advice_and_no_credentials(real) -> None:
    _, res, _, _, val = real
    texts = _strings(res, [])
    for t in texts:
        assert not ADVICE.search(t)
    for col in val.funds_meta.columns:
        assert not CREDENTIAL_HEADER.fullmatch(str(col))
    for f in ("fund_metrics", "flags", "warnings", "cost_df", "sip_report", "exit_load_df"):
        for col in getattr(res, f).columns:
            assert not CREDENTIAL_HEADER.fullmatch(str(col)), (f, col)


# 14
def test_14_deterministic_and_pure(real) -> None:
    model, res, _, conn, _ = real
    before = model.holdings.copy()
    again = analyze(model, db=conn, offline=True)
    pd.testing.assert_frame_equal(model.holdings, before)
    for f in ("fund_metrics", "flags", "warnings", "cost_df", "exit_load_df", "sip_recon"):
        pd.testing.assert_frame_equal(getattr(res, f), getattr(again, f), obj=f)
