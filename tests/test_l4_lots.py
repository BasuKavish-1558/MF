"""L4 FIFO lots, sales and their warnings (synthetic rows, no database)."""

from __future__ import annotations

import random
from datetime import date, timedelta
from typing import Any

import pytest

from core.lots import run_lots
from core.model import model_settings
from core.units import units_for
from tests.l4_helpers import d, frame, txn

CFG = model_settings(offline=True)
FUND = "fund__1"


def lt(
    day: str, kind: str, units: float, amount: float, nav: float, row: int, fund: str = FUND
) -> dict[str, Any]:
    """A units-derived row (what derive_units would produce)."""
    rec = txn(fund, d(day), kind, amount if kind in ("BUY", "SWITCH_IN") else abs(amount),
              nav, row)  # fmt: skip
    rec["units"] = units
    rec["nav_used"] = nav
    return rec


def run(rows: list[dict[str, Any]]):
    return run_lots(
        frame(rows).assign(
            units=[r["units"] for r in rows], nav_used=[r["nav_used"] for r in rows]
        ),
        CFG,
    )


def codes(run_) -> set[str]:
    return {w.code for w in run_.warnings}


# ------------------------------------------------------------------------------ FIFO slices
def test_fifo_consumes_oldest_lot_first_and_allocates_all_proceeds() -> None:
    r = run([lt("2021-01-01", "BUY", 100.0, -1000, 10.0, 1),
             lt("2021-02-01", "BUY", 50.0, -600, 12.0, 2),
             lt("2021-03-01", "REDEEM", -120.0, 2000, 16.6667, 3)])  # fmt: skip
    s1, s2 = r.sales
    assert s1.lot_id == f"{FUND}#1" and s1.units == pytest.approx(100.0)
    assert s1.cost == pytest.approx(1000.0) and s1.proceeds == pytest.approx(2000 * 100 / 120)
    assert s2.lot_id == f"{FUND}#2" and s2.units == pytest.approx(20.0)
    assert s2.cost == pytest.approx(240.0) and s2.proceeds == pytest.approx(2000 * 20 / 120)
    assert sum(s.proceeds for s in r.sales) == pytest.approx(2000.0)
    assert sum(s.gain for s in r.sales) == pytest.approx(760.0 - 0.0, abs=0.01)
    assert [lot.remaining_units for lot in r.lots] == [0.0, 30.0]
    assert r.lots[1].remaining_cost == pytest.approx(360.0)


def test_holding_days_and_kind_are_recorded() -> None:
    r = run([lt("2021-01-04", "BUY", 10.0, -100, 10.0, 1),
             lt("2022-03-01", "SWITCH_OUT", -10.0, 100, 10.0, 2)])  # fmt: skip
    assert r.sales[0].holding_days == (date(2022, 3, 1) - date(2021, 1, 4)).days
    assert r.sales[0].kind == "SWITCH_OUT"


def test_same_day_purchase_is_processed_before_the_redemption() -> None:
    r = run([lt("2021-05-05", "REDEEM", -10.0, 105, 10.5, 1),
             lt("2021-05-05", "BUY", 10.0, -100, 10.0, 2)])  # fmt: skip
    assert codes(r) == set()  # the same-day lot covers the redemption
    assert r.sales[0].lot_id == f"{FUND}#1"


def test_switch_in_opens_a_new_lot_dated_on_the_switch() -> None:
    r = run([lt("2023-03-06", "SWITCH_IN", 20.0, -20000, 1000.0, 5)])
    assert r.lots[0].source == "SWITCH_IN"
    assert r.lots[0].open_date == date(2023, 3, 6) and r.lots[0].cost == 20000.0


def test_sold_with_no_units_held_is_a_slice_without_a_lot() -> None:
    r = run([lt("2021-05-05", "REDEEM", -10.0, 105, 10.5, 1)])
    s = r.sales[0]
    assert s.lot_id == "" and s.cost == 0 and s.proceeds == pytest.approx(105.0)
    assert codes(r) == {"OVER_REDEMPTION"}


def test_lot_ids_and_event_order_are_deterministic() -> None:
    rows = [lt("2021-01-01", "BUY", 10.0, -100, 10.0, 1),
            lt("2021-02-01", "BUY", 10.0, -100, 10.0, 2),
            lt("2021-03-01", "REDEEM", -5.0, 55, 11.0, 3)]  # fmt: skip
    a, b = run(rows), run(rows)
    assert [x.lot_id for x in a.lots] == [f"{FUND}#1", f"{FUND}#2"]
    assert a.events.to_dict("records") == b.events.to_dict("records")
    assert a.events["units_after"].tolist() == [10.0, 20.0, 15.0]


# ------------------------------------------------------------------- over-redemption & dust
def test_over_redemption_within_tolerance_is_dust_clipped_info() -> None:
    r = run(
        [
            lt("2021-01-01", "BUY", 100.0, -1000, 10.0, 1),
            lt("2021-02-01", "REDEEM", -100.4, 1004, 10.0, 2),
        ]
    )  # 0.4% more than held
    assert codes(r) == {"DUST_CLIPPED"}
    assert r.warnings[0].severity == "INFO"
    assert r.sales[0].units == pytest.approx(100.0)


def test_over_redemption_beyond_tolerance_is_a_warning() -> None:
    r = run(
        [
            lt("2021-01-01", "BUY", 100.0, -1000, 10.0, 1),
            lt("2021-02-01", "REDEEM", -105.0, 1050, 10.0, 2),
        ]
    )  # 5% more than held
    assert codes(r) == {"OVER_REDEMPTION"}
    assert r.warnings[0].severity == "WARNING"
    assert r.warnings[0].details["requested_units"] == pytest.approx(105.0)
    assert r.warnings[0].details["held_units"] == pytest.approx(100.0)


def test_dust_left_below_the_threshold_closes_the_holding() -> None:
    r = run(
        [
            lt("2021-01-01", "BUY", 1000.0, -10000, 10.0, 1),
            lt("2021-02-01", "REDEEM", -999.6, 9996, 10.0, 2),
        ]
    )  # 0.4 left: 0.04% of peak
    assert codes(r) == {"DUST_CLOSED"}
    assert r.warnings[0].severity == "INFO"
    assert all(lot.remaining_units == 0 and lot.remaining_cost == 0 for lot in r.lots)


def test_a_residue_above_the_threshold_stays_open() -> None:
    r = run(
        [
            lt("2021-01-01", "BUY", 1000.0, -10000, 10.0, 1),
            lt("2021-02-01", "REDEEM", -900.0, 9000, 10.0, 2),
        ]
    )  # 100 left: 10% of peak
    assert codes(r) == set()
    assert r.lots[0].remaining_units == pytest.approx(100.0)


def test_redeem_exactly_all_units_has_no_warning_and_no_residue() -> None:
    r = run([lt("2021-01-01", "BUY", 100.0, -1000, 10.0, 1),
             lt("2021-02-01", "REDEEM", -100.0, 1000, 10.0, 2)])  # fmt: skip
    assert codes(r) == set() and r.lots[0].remaining_units == 0


# --------------------------------------------------------------------- property test (200)
def _random_sequence(rng: random.Random, start: date) -> list[dict[str, Any]]:
    rows, day, held = [], start, 0.0
    for i in range(rng.randint(3, 14)):
        day = day + timedelta(days=rng.randint(0, 40))
        nav = round(rng.uniform(8, 120), 4)
        if held <= 0 or rng.random() < 0.6:
            amount = round(rng.uniform(500, 20000), 2)
            units = units_for("BUY", amount, nav, day, CFG)
            held += units
            rows.append(lt(day.isoformat(), "BUY", units, -amount, nav, i + 1))
        else:
            amount = round(rng.uniform(100, held * nav * 1.1), 2)  # may over-redeem
            units = units_for("REDEEM", amount, nav, day, CFG)
            held = max(0.0, held + units)
            rows.append(lt(day.isoformat(), "REDEEM", units, amount, nav, i + 1))
    return rows


@pytest.mark.parametrize("seed", range(200))
def test_random_sequences_keep_every_identity(seed: int) -> None:
    rng = random.Random(seed)
    rows = _random_sequence(rng, date(2020, 1, 1))
    r = run(rows)
    bought = sum(lot.units for lot in r.lots)
    sold = sum(s.units for s in r.sales)
    left = sum(lot.remaining_units for lot in r.lots)
    cost_in = sum(lot.cost for lot in r.lots)
    cost_out = sum(s.cost for s in r.sales) + sum(lot.remaining_cost for lot in r.lots)
    written_units = bought - sold - left
    written_cost = cost_in - cost_out
    assert all(lot.remaining_units >= -1e-9 for lot in r.lots)
    assert all(e["units_after"] >= -1e-9 for e in r.events.to_dict("records"))
    assert written_units >= -1e-6 and written_cost >= -0.01
    assert sum(s.proceeds for s in r.sales) == pytest.approx(
        sum(abs(x["amount"]) for x in rows if x["type"] == "REDEEM"), abs=0.01)  # fmt: skip
    if "DUST_CLOSED" not in codes(r):
        assert written_units == pytest.approx(0.0, abs=1e-6)
        assert written_cost == pytest.approx(0.0, abs=0.01)
