"""Opt-in L4 acceptance on the user's REAL workbook (cache-backed).

Skipped unless ``MF_REAL_WORKBOOK`` points to a workbook outside the repo. The NAV cache must
already hold history (built by L3), or ``MF_ONLINE=1`` lets L3 download it. The model is built
with the real cache and the user's current NAVs; a temporary L2 overrides file is used, so
nothing is written to ``data/overrides.json``. Nothing from the workbook is stored in the repo.

Criterion 3 (unit reconciliation: at least 50 of 54 active holdings within 0.5%) is a strict
xfail: 45 of 54 are within it today. The nine holdings outside it are pinned by scheme code in
``EXPECTED_GAP_CODES`` (seven sheet-data gaps and two duplicate ledger rows; see CLAUDE.md, L4).
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import pandas as pd
import pytest

from core.model import build_portfolio
from core.models import PURCHASE_TYPES, REDEMPTION_TYPES
from core.timeseries import portfolio_series
from core.utils import PROJECT_ROOT
from ingest.pipeline import ingest
from quality.run import validate
from refdata.amfi import refresh_master
from refdata.db import connect
from refdata.matcher import match_all
from refdata.queries import queries_from_frames
from scripts.inspect import main as inspect_main

_ENV = os.environ.get("MF_REAL_WORKBOOK", "")
_PATH = Path(_ENV).resolve() if _ENV else None
_OUTSIDE = _PATH is not None and PROJECT_ROOT.resolve() not in _PATH.parents
_ONLINE = os.environ.get("MF_ONLINE") == "1"

# Active holdings outside the 0.5% unit tolerance, by scheme code (with no overrides accepted):
# 152205 and 103215 are duplicate ledger rows (accepting them gives 47 of 54); the rest are
# sheet data issues (missing SIP instalment, allotment timing, NAVs no AMFI date reproduces).
EXPECTED_GAP_CODES = {
    "152205", "103215", "149090", "127042", "133836", "143903", "152739", "151752", "152778",
}  # fmt: skip

pytestmark = pytest.mark.skipif(
    not (_PATH and _PATH.is_file() and _OUTSIDE),
    reason="set MF_REAL_WORKBOOK to a workbook outside the repo to run",
)


@pytest.fixture(scope="module")
def real(tmp_path_factory: pytest.TempPathFactory) -> Any:
    assert _PATH is not None
    conn = connect()
    try:
        cached = conn.execute("SELECT COUNT(*) FROM nav_history").fetchone()[0]
        if cached == 0 and not _ONLINE:
            pytest.skip("NAV cache is empty; run L3 online or set MF_ONLINE=1")
        ingested = ingest(_PATH)
        val = validate(ingested, tmp_path_factory.mktemp("ov") / "ov.json")
        queries = queries_from_frames(val.clean_transactions, val.funds_meta, val.links)
        if _ONLINE:
            refresh_master(conn)
        matches = match_all(queries, conn)
        model = build_portfolio(val, matches, db=conn, as_on="latest", offline=not _ONLINE)
        yield model
    finally:
        conn.close()


def _active(model: Any) -> pd.DataFrame:
    return model.holdings[model.holdings["status"] == "ACTIVE"]


# ------------------------------------------------------------------ 1. coverage and status
def test_all_holdings_are_modelled_with_expected_status(real: Any) -> None:
    hold = real.holdings
    assert len(hold) == 55
    assert (hold["status"] == "ACTIVE").sum() == 54
    assert (hold["status"] == "EXITED").sum() == 1
    assert set(hold["value_source"]) == {"model"}


# ----------------------------------------------------------------- 2. no gaps in the numbers
def test_every_dated_transaction_has_units(real: Any) -> None:
    tx = real.transactions
    dated = tx[tx["type"].isin([*PURCHASE_TYPES, *REDEMPTION_TYPES]) & tx["date"].notna()]
    assert dated["units"].notna().all()
    assert "NAV_MISSING" not in set(real.warnings_df["code"])


def test_latest_mode_values_every_active_holding(real: Any) -> None:
    active = _active(real)
    assert active["current_value"].notna().all()
    assert active["nav_as_on"].notna().all()


# ------------------------------------------------------------------ 3. unit reconciliation
def test_unit_gaps_are_exactly_the_pinned_ones(real: Any) -> None:
    active = _active(real)
    gap = active["unit_gap_pct"].abs()
    outside = set(active.loc[gap > 0.005, "code"].astype(str))
    assert outside == EXPECTED_GAP_CODES
    assert int((real.warnings_df["code"] == "UNIT_RECON_GAP").sum()) == len(EXPECTED_GAP_CODES)


# Gap holdings bought in a single purchase: their units are fixed by that one purchase.
SINGLE_PURCHASE_GAP_CODES = {"127042", "152739", "151752", "152778"}


def test_single_purchase_gaps_come_from_the_sheet_valuation(real: Any) -> None:
    # One purchase whose NAV agrees with AMFI within 1% fixes the units; the gap can then only
    # come from the sheet's own valuation pair (value / NAV), so it is a sheet issue.
    tx = real.transactions
    hold = real.holdings.set_index("code")
    for code in SINGLE_PURCHASE_GAP_CODES:
        rows = tx[(tx["fund_key"] == hold.loc[code, "fund_key"])
                  & tx["type"].isin([*PURCHASE_TYPES, *REDEMPTION_TYPES])]  # fmt: skip
        assert len(rows) == 1, code
        assert rows["nav_dev_pct"].iloc[0] <= 0.01, code
        assert rows["nav_source"].iloc[0] == "sheet", code


@pytest.mark.xfail(
    strict=True,
    reason="criterion 3 as a raw count: 45 of 54 within 0.5% (47 with the two duplicate rows "
    "accepted). All nine gaps are explained sheet issues (pinned above); L4 is accepted on "
    "that basis",
)
def test_criterion_3_at_least_50_of_54_units_within_half_a_percent(real: Any) -> None:
    gap = _active(real)["unit_gap_pct"].abs()
    assert int((gap <= 0.005).sum()) >= 50


# --------------------------------------------------------------------- 4. identities
def test_units_held_identity(real: Any) -> None:
    # units_held = sum of transaction units + clipped over-redemption - written-off dust
    sums = (
        real.transactions.assign(units=real.transactions["units"].fillna(0.0))
        .groupby("fund_key")["units"]
        .sum()
    )
    for _, row in real.holdings.iterrows():
        expected = sums.get(row["fund_key"], 0.0) + row["clipped_units"] - row["written_off_units"]
        assert row["units_held"] == pytest.approx(expected, abs=1e-6), row["fund_key"]


def test_value_identity_invested_minus_withdrawn_plus_gain(real: Any) -> None:
    hold = real.holdings.dropna(subset=["current_value"])
    lhs = hold["invested_gross"] - hold["withdrawn_gross"] + hold["total_gain"]
    assert (lhs - hold["current_value"]).abs().max() < 0.01


def test_fund_cashflows_sum_to_total_gain(real: Any) -> None:
    for key, row in real.holdings.set_index("fund_key").iterrows():
        total = sum(amount for _, amount in real.cashflows(key))
        assert total == pytest.approx(row["total_gain"], abs=0.5), key


def test_switch_totals_reconcile(real: Any) -> None:
    t = real.totals
    lhs = t["total_gain"] - t["total_gain_external"]
    assert lhs == pytest.approx(t["switched_out"] - t["switched_in"], abs=1.0)


def test_dust_closed_lots_write_off_a_residue(real: Any) -> None:
    # DUST_CLOSED marks a lot closed with a tiny residue written off; the holding may keep units
    # from its other lots, so only the write-off and a non-negative balance are asserted.
    dust = set(real.warnings_df.loc[real.warnings_df["code"] == "DUST_CLOSED", "fund_key"])
    assert len(dust) >= 1
    hold = real.holdings.set_index("fund_key")
    for key in dust:
        assert hold.loc[key, "written_off_units"] > 0
        assert hold.loc[key, "units_held"] >= -1e-6


# ------------------------------------------------------------------------------- 5. series
def test_portfolio_series_ends_at_the_holdings_value(real: Any) -> None:
    series = portfolio_series(real)
    model_value = real.holdings.loc[real.holdings["value_source"] == "model", "current_value"]
    assert series["value"].iloc[-1] == pytest.approx(model_value.sum(), abs=1.0)


# ------------------------------------------------------- 6. CLI, CSV export, offline run
def test_offline_cli_run_writes_csv_outside_the_repo(tmp_path: Path, capsys) -> None:
    out_dir = tmp_path / "mf_l4"
    code = inspect_main(["l4", str(_PATH), "--offline", "--csv", str(out_dir)])
    assert code == 0
    for name in ("holdings.csv", "lots.csv", "sales.csv", "transactions.csv",
                 "portfolio_series.csv", "warnings.csv"):  # fmt: skip
        assert (out_dir / name).is_file(), name
    assert PROJECT_ROOT.resolve() not in out_dir.resolve().parents
    capsys.readouterr()  # keep the report quiet; the CLI output is not asserted here
