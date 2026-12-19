"""L5 exit loads: the parser table, loads per lot, timeline."""

from __future__ import annotations

from datetime import date
from types import SimpleNamespace

import pandas as pd
import pytest

from analytics.exitload import (
    LOT_COLUMNS,
    ExitLoadRule,
    exit_load_now,
    exit_load_timeline,
    lot_loads,
    parse_exit_load,
    under_exit_load,
)
from core.model import LOT_COLUMNS as MODEL_LOT_COLUMNS

# text -> (tiers, free_fraction, free_basis)
PARSER_TABLE = [
    ("Nil", (), 0.0, None),
    ("NIL.", (), 0.0, None),
    ("0", (), 0.0, None),
    ("0%", (), 0.0, None),
    ("", (), 0.0, None),
    (None, (), 0.0, None),
    ("No exit load", (), 0.0, None),
    ("1% if redeemed within 1 year", ((365, 0.01),), 0.0, None),
    ("1% if redeemed within 12 months", ((365, 0.01),), 0.0, None),
    ("1% if redeemed within 365 days", ((365, 0.01),), 0.0, None),
    ("0.25% if redeemed within 15 days", ((15, 0.0025),), 0.0, None),
    ("1% if redeemed within 3 months", ((90, 0.01),), 0.0, None),
    ("1% within 1 year, 0.5% within 2 years", ((365, 0.01), (730, 0.005)), 0.0, None),
    ("Nil for 10% of units, 1% for rest within 1 year", ((365, 0.01),), 0.10, "units"),
    ("1% if redeemed within 1 year in excess of 10% of the investment", ((365, 0.01),), 0.10,
     "investment"),
    ("Upto 10% of units: Nil; above that 1% if redeemed within 365 days", ((365, 0.01),), 0.10,
     "units"),
    ("1% if redeemed on or before 30 days", ((30, 0.01),), 0.0, None),
    # SID-style wording
    ("2% within one year", ((365, 0.02),), 0.0, None),
    ("1 per cent if redeemed within 1 (one) year from the date of allotment", ((365, 0.01),),
     0.0, None),
    ("If redeemed within 12 months from the date of allotment: 1%; Nil thereafter",
     ((365, 0.01),), 0.0, None),
    ("Exit load: 1.00% if redeemed/switched out; Nil if redeemed after 365 days from allotment",
     ((365, 0.01),), 0.0, None),
    ("Exit Load - NIL (w.e.f. 01 April)", (), 0.0, None),
    ("0% after 1 year", (), 0.0, None),
    ("For units in excess of 10% of the units allotted: 1% if redeemed within 1 year",
     ((365, 0.01),), 0.10, "units"),
    (("Up to 10% of the original investment: nil; in excess, 1% if redeemed within 1 year; "
      "nil after 1 year"), ((365, 0.01),), 0.10, "investment"),
]  # fmt: skip
UNPARSEABLE = ["Exit load as per the scheme information document", "1% after 1 year", "1%",
               "2% within a few years",
               "0.0070% on day 1, 0.0065% on day 2, 0.0060% on day 3 and so on"]  # fmt: skip


@pytest.mark.parametrize("text, tiers, free, basis", PARSER_TABLE)
def test_parser_forms(text, tiers, free, basis) -> None:
    warnings: list = []
    rule = parse_exit_load(text, warnings)
    assert rule is not None and warnings == []
    assert rule.tiers == tiers and rule.free_fraction == pytest.approx(free)
    assert rule.free_basis == basis


@pytest.mark.parametrize("text", UNPARSEABLE)
def test_unparseable_text_is_none_with_a_warning(text) -> None:
    warnings: list = []
    assert parse_exit_load(text, warnings, "f__1") is None
    assert [w.code for w in warnings] == ["EXIT_LOAD_UNPARSED"]
    assert warnings[0].fund_key == "f__1" and text in warnings[0].message


def test_rule_rates_by_holding_period() -> None:
    rule = parse_exit_load("1% within 1 year, 0.5% within 2 years")
    assert rule.rate_for(10) == 0.01 and rule.rate_for(364) == 0.01
    assert rule.rate_for(365) == 0.005 and rule.rate_for(729) == 0.005
    assert rule.rate_for(730) == 0.0 and rule.free_after_days == 730
    assert ExitLoadRule(()).is_nil and ExitLoadRule(()).rate_for(1) == 0.0


def test_under_exit_load_counts_unreadable_rules_as_loaded() -> None:
    rule = parse_exit_load("1% within 1 year")
    assert under_exit_load(rule, date(2024, 6, 1), date(2025, 1, 1))
    assert not under_exit_load(rule, date(2023, 6, 1), date(2025, 1, 1))
    assert under_exit_load(None, date(2015, 1, 1), date(2025, 1, 1))


def _lots(key: str = "f") -> pd.DataFrame:
    rows = [
        {"lot_id": f"{key}-1", "fund_key": key, "open_date": date(2023, 1, 2), "units": 100.0,
         "cost": 10000.0, "nav": 100.0, "source": "BUY", "remaining_units": 100.0,
         "remaining_cost": 10000.0},
        {"lot_id": f"{key}-2", "fund_key": key, "open_date": date(2024, 9, 2), "units": 50.0,
         "cost": 6000.0, "nav": 120.0, "source": "BUY", "remaining_units": 50.0,
         "remaining_cost": 6000.0},
        {"lot_id": f"{key}-3", "fund_key": key, "open_date": date(2024, 10, 1), "units": 10.0,
         "cost": 1300.0, "nav": 130.0, "source": "BUY", "remaining_units": 0.0,
         "remaining_cost": 0.0},  # sold: ignored
    ]  # fmt: skip
    return pd.DataFrame(rows, columns=MODEL_LOT_COLUMNS)


def test_lot_loads_with_free_units() -> None:
    rule = parse_exit_load("Nil for 10% of units, 1% for rest within 1 year")
    df = lot_loads(_lots(), rule, 150.0, date(2025, 3, 3))
    assert list(df.columns) == LOT_COLUMNS and len(df) == 2
    old, new = df.iloc[0], df.iloc[1]
    assert old["rate"] == 0 and old["load_value"] == 0
    assert new["rate"] == 0.01 and new["load_value"] == pytest.approx(0.01 * 45 * 150)
    assert new["free_date"] == date(2025, 9, 2)


def test_exit_load_now_and_timeline_on_a_stand_in_model() -> None:
    hold = pd.DataFrame(
        [
            {"fund_key": "f", "nav_as_on": 150.0, "exit_load_text": "1% if redeemed within 1 year"},
            {"fund_key": "g", "nav_as_on": 10.0, "exit_load_text": "see SID"},
        ]
    )
    lots = pd.concat([_lots("f"), _lots("g")], ignore_index=True)
    model = SimpleNamespace(holdings=hold, lots_df=lots, as_on=date(2025, 3, 3))
    out = exit_load_now(model, "f")
    assert out["total"] == pytest.approx(0.01 * 50 * 150) and out["free_date"] == date(2025, 9, 2)
    warnings: list = []
    unread = exit_load_now(model, "g", warnings=warnings)
    assert unread["rule"] is None and unread["total"] is None
    assert unread["lots"]["load_value"].isna().all()
    assert [w.code for w in warnings] == ["EXIT_LOAD_UNPARSED"]
    tl = exit_load_timeline(model)
    assert list(tl["fund_key"]) == ["f", "f"]  # g is unreadable; the sold lot is left out
    assert list(tl["end"]) == [date(2024, 1, 2), date(2025, 9, 2)]
