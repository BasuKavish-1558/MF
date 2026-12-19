"""L5 tax estimates: classes, regimes by date, realised / unrealised tax, harvesting, ELSS."""

from __future__ import annotations

from datetime import date
from types import SimpleNamespace

import pandas as pd
import pytest

from analytics.tax import (
    TaxClass,
    classify,
    elss_lock_in,
    harvest_headroom,
    lot_class,
    realised_tax,
    rules,
    tax_buckets,
    tax_class,
    unrealised_tax,
)
from core.model import LOT_COLUMNS, SALE_COLUMNS
from tests.l4_helpers import fixture_model

EQ = {"asset_class": "Equity", "sebi_category": "Large Cap Fund", "scheme_name": "Eq Fund"}
ELSS = {"asset_class": "Equity", "sebi_category": "ELSS", "scheme_name": "Tax Saver"}
DEBT = {"asset_class": "Debt", "sebi_category": "Short Duration Fund", "scheme_name": "Debt"}


def holding(key: str, cls: dict, nav: float = 100.0, exit_text: str | None = "Nil") -> dict:
    return {"fund_key": key, "name": key, **cls, "value_source": "model", "nav_as_on": nav,
            "exit_load_text": exit_text}  # fmt: skip


def sale(key: str, opened: date, sold: date, cost: float, proceeds: float) -> dict:
    return {"fund_key": key, "lot_id": f"{key}-1", "open_date": opened, "sale_date": sold,
            "units": cost / 100, "cost": cost, "proceeds": proceeds, "gain": proceeds - cost,
            "holding_days": (sold - opened).days, "kind": "REDEEM"}  # fmt: skip


def lot(key: str, n: int, opened: date, units: float, cost: float) -> dict:
    return {"lot_id": f"{key}-L{n}", "fund_key": key, "open_date": opened, "units": units,
            "cost": cost, "nav": cost / units, "source": "BUY", "remaining_units": units,
            "remaining_cost": cost}  # fmt: skip


def stand_in(holdings: list[dict], sales: list[dict] = (), lots: list[dict] = (),
             as_on: date = date(2025, 3, 3)) -> SimpleNamespace:  # fmt: skip
    return SimpleNamespace(holdings=pd.DataFrame(holdings), as_on=as_on,
                           sales_df=pd.DataFrame(list(sales), columns=SALE_COLUMNS),
                           lots_df=pd.DataFrame(list(lots), columns=LOT_COLUMNS))  # fmt: skip


# ----------------------------------------------------------------------- anchors
def test_equity_short_term_new_regime() -> None:
    m = stand_in(
        [holding("e", EQ)], [sale("e", date(2024, 9, 2), date(2025, 3, 3), 100000, 120000)]
    )
    out = realised_tax(m, "2024-25")
    assert out["est_tax"] == pytest.approx(4160)  # 20,000 x 20% x 1.04
    row = out["rows"].iloc[0]
    assert row["term"] == "ST" and row["rate"] == 0.20 and row["regime"] == "2024-07-23+"
    assert out["is_estimate"] is True and out["rules_version"] == rules()["version"]


def test_equity_long_term_old_regime_inside_the_exemption() -> None:
    m = stand_in(
        [holding("e", EQ)], [sale("e", date(2023, 1, 10), date(2024, 6, 20), 100000, 150000)]
    )
    out = realised_tax(m, "2024-25")
    row = out["rows"].iloc[0]
    assert row["term"] == "LT" and row["rate"] == 0.10 and row["regime"].endswith("2024-07-22")
    assert out["exemption"] == 125000 and out["exemption_used"] == 50000
    assert out["est_tax"] == 0


def test_equity_short_term_old_regime_fifteen_percent() -> None:
    m = stand_in(
        [holding("e", EQ)], [sale("e", date(2024, 1, 15), date(2024, 6, 20), 50000, 60000)]
    )
    out = realised_tax(m, "2024-25")
    assert out["rows"].iloc[0]["rate"] == 0.15
    assert out["est_tax"] == pytest.approx(1560)  # 10,000 x 15% x 1.04


def test_specified_debt_is_slab_and_never_long_term() -> None:
    m = stand_in(
        [holding("d", DEBT)], [sale("d", date(2023, 5, 1), date(2026, 6, 1), 100000, 110000)]
    )
    out = realised_tax(m, "2026-27")
    row = out["rows"].iloc[0]
    assert row["lot_class"] == "debt_specified" and row["term"] == "ST"
    assert out["est_tax"] == pytest.approx(3120)  # 10,000 x 30% x 1.04
    assert "SLAB_RATE_ASSUMED" in [w.code for w in out["warnings"]]


def test_switches_are_called_taxable_in_the_notes() -> None:
    out = realised_tax(stand_in([holding("e", EQ)]), "2024-25")
    assert any("Switches are taxable sales" in n for n in out["notes"])
    assert out["est_tax"] == 0 and out["rows"].empty


def test_exemption_once_across_funds_highest_rate_first() -> None:
    m = stand_in([holding("a", EQ), holding("b", EQ)], [
        sale("a", date(2022, 1, 3), date(2024, 6, 3), 100000, 150000),   # LT 10% (old)
        sale("b", date(2022, 1, 3), date(2024, 9, 2), 100000, 200000),   # LT 12.5% (new)
    ])  # fmt: skip
    out = realised_tax(m, "2024-25")
    # 1,25,000 covers the 12.5% gain (1,00,000) first, then 25,000 of the 10% gain.
    assert out["est_tax"] == pytest.approx(25000 * 0.10 * 1.04)
    assert out["exemption_used"] == 125000


def test_bucket_netting_keeps_losses_inside_their_bucket() -> None:
    gains = pd.DataFrame([
        {"lot_class": "equity", "term": "ST", "regime": "r", "rate": 0.2, "rate_label": "0.2", "gain": 10000},
        {"lot_class": "equity", "term": "ST", "regime": "r", "rate": 0.2, "rate_label": "0.2", "gain": -4000},
        {"lot_class": "debt_specified", "term": "ST", "regime": "s", "rate": 0.3, "rate_label": "slab", "gain": -5000},
    ])  # fmt: skip
    b = tax_buckets(gains, 0)
    assert b["tax"].sum() == pytest.approx(6000 * 0.2 * 1.04)


def test_elss_unlocks_after_exactly_1095_days() -> None:
    m = stand_in([holding("x", ELSS)], lots=[lot("x", 1, date(2023, 3, 10), 100, 8000)],
                 as_on=date(2025, 3, 3))  # fmt: skip
    df = elss_lock_in(m)
    assert df.iloc[0]["unlock_date"] == date(2026, 3, 9)
    assert df.iloc[0]["locked_units"] == 100 and df.iloc[0]["locked_value"] == 10000
    later = elss_lock_in(m, as_on=date(2026, 3, 9))
    assert later.iloc[0]["locked_units"] == 0 and later.iloc[0]["unlocked_units"] == 100


def test_non_elss_holdings_have_no_lock_in_rows() -> None:
    m = stand_in([holding("e", EQ)], lots=[lot("e", 1, date(2023, 3, 10), 100, 8000)])
    assert elss_lock_in(m).empty


def test_harvest_headroom_skips_locked_and_exit_load_lots() -> None:
    hold = [holding("a", EQ, nav=200), holding("x", ELSS, nav=200),
            holding("y", EQ, nav=200, exit_text="1% if redeemed within 3 years")]  # fmt: skip
    lots = [lot("a", 1, date(2020, 1, 6), 500, 50000),   # gain 50,000
            lot("a", 2, date(2021, 1, 4), 500, 50000),   # gain 50,000
            lot("x", 1, date(2023, 1, 9), 500, 50000),   # LT but ELSS-locked
            lot("y", 1, date(2023, 1, 9), 500, 50000)]  # LT but under exit load  # fmt: skip
    m = stand_in(hold, [sale("a", date(2022, 1, 3), date(2024, 8, 1), 60000, 100000)], lots)
    out = harvest_headroom(m, "2024-25")
    assert out["realised_equity_ltcg"] == 40000 and out["headroom"] == 85000
    assert out["gain_realised"] <= 85000 and out["gain_realised"] == pytest.approx(85000, abs=1)
    assert list(out["rows"]["fund_key"]) == ["a"]
    assert out["rows"].iloc[0]["units"] == pytest.approx(850, abs=0.001)  # 500 + 350
    assert out["label"] == "information, not advice" and out["is_estimate"] is True


def test_harvest_headroom_is_zero_when_the_exemption_is_used() -> None:
    m = stand_in([holding("a", EQ)], [sale("a", date(2022, 1, 3), date(2024, 8, 1), 50000, 200000)],
                 [lot("a", 1, date(2020, 1, 6), 500, 50000)])  # fmt: skip
    out = harvest_headroom(m, "2024-25")
    assert out["headroom"] == 0 and out["rows"].empty


# ------------------------------------------------------------------- classes, rules
@pytest.mark.parametrize("asset, cat, name, cls, elss", [
    ("Equity", "ELSS", "X Tax Saver", "equity", True),
    ("Equity", "Large Cap Fund", "X", "equity", False),
    ("Other", "Index Funds", "UTI Nifty 50 Index Fund", "equity", False),
    ("Other", "Index Funds", "Bharat Bond Index Fund", "debt", False),
    ("Other", "Index Funds", "Nifty SDL Plus G-Sec Index Fund", "debt", False),
    ("Other", "Index Funds", "Gold Index Fund", "other", False),
    ("Hybrid", "Arbitrage Fund", "X", "equity", False),
    ("Hybrid", "Aggressive Hybrid Fund", "X", "equity", False),
    ("Hybrid", "Balanced Advantage", "X", "equity", False),
    ("Hybrid", "Conservative Hybrid Fund", "X", "other", False),
    ("Other", "FoF Domestic", "X", "other", False),
    ("Debt", "Liquid Fund", "X", "debt", False),
])  # fmt: skip
def test_tax_class_map(asset, cat, name, cls, elss) -> None:
    warnings: list = []
    tc = tax_class({"asset_class": asset, "sebi_category": cat, "scheme_name": name}, warnings)
    assert (tc.tax_class, tc.elss) == (cls, elss) and warnings == []


def test_unknown_category_is_other_with_a_warning() -> None:
    warnings: list = []
    tc = tax_class({"fund_key": "z", "asset_class": None, "sebi_category": None}, warnings)
    assert tc == TaxClass("other", known=False)
    assert [w.code for w in warnings] == ["UNKNOWN_TAX_CLASS"]


def test_debt_is_decided_per_lot_by_purchase_date() -> None:
    assert lot_class(TaxClass("debt"), date(2023, 3, 31)) == "debt_old_and_other"
    assert lot_class(TaxClass("debt"), date(2023, 4, 1)) == "debt_specified"
    assert lot_class(TaxClass("other"), date(2024, 1, 1)) == "debt_old_and_other"


def test_old_debt_long_term_rates_by_regime_and_indexation_warning() -> None:
    old = classify("debt_old_and_other", date(2020, 1, 1), date(2024, 1, 2))
    assert (old.term, old.rate) == ("LT", 0.20)
    new = classify("debt_old_and_other", date(2022, 1, 3), date(2025, 1, 6))
    assert (new.term, new.rate) == ("LT", 0.125)
    short = classify("debt_old_and_other", date(2024, 1, 1), date(2025, 1, 6))
    assert (short.term, short.rate_label) == ("ST", "slab")
    m = stand_in([holding("d", DEBT)], [sale("d", date(2020, 1, 1), date(2024, 1, 2), 100, 150)])
    assert "INDEXATION_NOT_MODELLED" in [w.code for w in realised_tax(m, "2023-24")["warnings"]]


def test_equity_held_exactly_365_days_is_still_short_term() -> None:
    assert classify("equity", date(2024, 1, 1), date(2024, 12, 31)).term == "ST"  # 365 days
    assert classify("equity", date(2024, 1, 1), date(2025, 1, 1)).term == "LT"  # 366 days


def test_grandfathering_warning_only_for_pre_2018_equity_lots() -> None:
    m = stand_in([holding("e", EQ)], [sale("e", date(2017, 6, 1), date(2024, 6, 3), 100, 300)])
    assert "GRANDFATHERING_NOT_MODELLED" in [w.code for w in realised_tax(m, "2024-25")["warnings"]]
    m2 = stand_in([holding("e", EQ)], [sale("e", date(2019, 6, 3), date(2024, 6, 3), 100, 300)])
    codes = [w.code for w in realised_tax(m2, "2024-25")["warnings"]]
    assert "GRANDFATHERING_NOT_MODELLED" not in codes and "SLAB_RATE_ASSUMED" not in codes


def test_legacy_rule_keys_match_the_current_regime() -> None:
    r = rules()
    last = r["equity"]["regimes"][-1]
    assert r["equity"]["stcg_rate"] == last["stcg"] and r["equity"]["ltcg_rate"] == last["ltcg"]
    assert r["equity"]["ltcg_exemption"] == r["equity"]["ltcg_exemption_by_fy"]["2025-26"]
    assert r["elss"]["lock_in_years"] * 365 == r["elss_lock_in_days"]


# ------------------------------------------------------------------- unrealised
def test_unrealised_gains_split_st_lt_and_sum_to_l4(tmp_path) -> None:
    _, _, model, conn = fixture_model(tmp_path)
    try:
        out = unrealised_tax(model)
        l4 = pd.to_numeric(model.holdings["unrealised_gain"], errors="coerce").fillna(0).sum()
        assert out["st_gain"] + out["lt_gain"] == pytest.approx(l4, abs=1)
        assert set(out["lots"]["term"]) <= {"ST", "LT"} and out["is_estimate"] is True
        pf = out["per_fund"]
        assert (pf["st_gain"] + pf["lt_gain"]).sum() == pytest.approx(l4, abs=1)
        assert out["est_tax"] >= 0
    finally:
        conn.close()


def test_unrealised_tax_uses_the_remaining_exemption() -> None:
    m = stand_in(
        [holding("a", EQ, nav=200)],
        [sale("a", date(2022, 1, 3), date(2024, 8, 1), 60000, 100000)],
        [lot("a", 1, date(2020, 1, 6), 1000, 100000)],
    )  # unrealised LT gain 1,00,000
    out = unrealised_tax(m)
    assert out["exemption_left"] == 85000
    assert out["est_tax"] == pytest.approx(15000 * 0.125 * 1.04)
