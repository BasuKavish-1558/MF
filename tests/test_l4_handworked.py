"""L4 hand-worked anchor (no fixture): every number below was worked out by hand.

| Date | Txn | Amount | NAV |
| 2021-01-04 | BUY | -10,000 | 50 |
| 2021-06-01 | BUY | -10,000 | 40 |
| 2022-03-01 | REDEEM | +15,000 | 60 |   as_on NAV = 60
"""

from __future__ import annotations

from pathlib import Path

import pytest

from core.cashflows import fund_cashflows
from core.lots import run_lots
from core.model import build_portfolio, model_settings
from core.units import units_for
from tests.l4_helpers import d, frame, matches, navs_db, stand_in, txn

KEY, CODE = "anchor__1", "900000"


@pytest.fixture
def anchor(tmp_path: Path):
    rows = [
        txn(KEY, d("2021-01-04"), "BUY", -10000, 50.0, 2),
        txn(KEY, d("2021-06-01"), "BUY", -10000, 40.0, 3),
        txn(KEY, d("2022-03-01"), "REDEEM", 15000, 60.0, 4),
    ]
    conn = navs_db(tmp_path / "c.db", {CODE: [
        (d("2021-01-04"), 50.0), (d("2021-06-01"), 40.0), (d("2022-03-01"), 60.0)]})  # fmt: skip
    model = build_portfolio(stand_in(frame(rows)), matches({KEY: CODE}), db=conn,
                            as_on=d("2022-03-01"), offline=True,
                            current_navs_path=tmp_path / "cn.json")  # fmt: skip
    yield model
    conn.close()


def test_units_of_the_anchor_purchases_and_redemption() -> None:
    cfg = model_settings(offline=True)
    assert units_for("BUY", 10000, 50.0, d("2021-01-04"), cfg) == 199.990
    assert units_for("BUY", 10000, 40.0, d("2021-06-01"), cfg) == 249.988
    assert units_for("REDEEM", 15000, 60.0, d("2022-03-01"), cfg) == -250.000


def test_anchor_lots_and_fifo_sale_slices(anchor) -> None:
    lots = anchor.lots_df.set_index("lot_id")
    assert lots.loc[f"{KEY}#1", "remaining_units"] == 0
    assert lots.loc[f"{KEY}#2", "remaining_units"] == pytest.approx(199.978, abs=1e-6)
    sales = anchor.sales_df.reset_index(drop=True)
    s1, s2 = sales.iloc[0], sales.iloc[1]
    assert s1["lot_id"] == f"{KEY}#1"
    assert s1["units"] == pytest.approx(199.990, abs=1e-6)
    assert s1["cost"] == pytest.approx(10000.00, abs=0.01)
    assert s1["proceeds"] == pytest.approx(11999.40, abs=0.01)
    assert s1["gain"] == pytest.approx(1999.40, abs=0.01)
    assert s1["holding_days"] == 421
    assert s2["lot_id"] == f"{KEY}#2"
    assert s2["units"] == pytest.approx(50.010, abs=1e-6)
    assert s2["cost"] == pytest.approx(2000.50, abs=0.01)
    assert s2["proceeds"] == pytest.approx(3000.60, abs=0.01)
    assert s2["gain"] == pytest.approx(1000.10, abs=0.01)


def test_anchor_holding_gains_and_value(anchor) -> None:
    h = anchor.holdings.iloc[0]
    assert h["units_held"] == pytest.approx(199.978, abs=0.001)
    assert h["realised_gain"] == pytest.approx(2999.50, abs=0.01)
    assert h["cost_of_holding"] == pytest.approx(7999.50, abs=0.01)
    assert h["current_value"] == pytest.approx(11998.68, abs=0.01)
    assert h["unrealised_gain"] == pytest.approx(3999.18, abs=0.01)
    assert h["total_gain"] == pytest.approx(6998.68, abs=0.01)
    assert h["status"] == "ACTIVE" and h["value_source"] == "model"
    assert h["written_off_units"] == pytest.approx(0.0, abs=1e-9)


def test_anchor_cashflows_sum_to_total_gain(anchor) -> None:
    flows = fund_cashflows(KEY, anchor)
    assert [a for _, a in flows[:-1]] == pytest.approx([-10000.0, -10000.0, 15000.0])
    assert sum(a for _, a in flows) == pytest.approx(6998.68, abs=0.01)


def test_purchase_before_stamp_duty_has_no_stamp_duty() -> None:
    cfg = model_settings(offline=True)
    assert units_for("BUY", 10000, 50.0, d("2020-06-15"), cfg) == 200.000
    assert units_for("BUY", 10000, 50.0, d("2020-07-01"), cfg) == 199.990  # stamp from here


def test_run_lots_on_the_anchor_without_a_database() -> None:
    cfg = model_settings(offline=True)
    df = frame([txn(KEY, d("2021-01-04"), "BUY", -10000, 50.0, 2),
                txn(KEY, d("2021-06-01"), "BUY", -10000, 40.0, 3),
                txn(KEY, d("2022-03-01"), "REDEEM", 15000, 60.0, 4)])  # fmt: skip
    df["units"] = [199.990, 249.988, -250.0]
    df["nav_used"] = [50.0, 40.0, 60.0]
    run = run_lots(df, cfg)
    assert sum(s.gain for s in run.sales) == pytest.approx(2999.50, abs=0.01)
    assert [e["units_after"] for e in run.events.to_dict("records")] == pytest.approx(
        [199.990, 449.978, 199.978], abs=1e-6)  # fmt: skip
