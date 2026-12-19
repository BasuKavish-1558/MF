"""L5 SIP calendar: schedule, reconciliation (missed / extra / changed / duplicate), upcoming."""

from __future__ import annotations

from datetime import date, timedelta
from types import SimpleNamespace

import pandas as pd
import pytest

from analytics.sip import (
    RECON_COLUMNS,
    calendar_heatmap,
    expected_schedule,
    is_sip,
    reconcile_sip,
    roll_forward,
    sip_day_of,
    sip_report,
    upcoming_debits,
)
from tests.fixtures.l5_fixture import AS_ON, SIP_EXTRA, SIP_MISSED, TODAY, l5_model


@pytest.fixture(scope="module")
def fixture_model(tmp_path_factory):
    bundle, model, conn = l5_model(tmp_path_factory.mktemp("l5sip"))
    yield bundle, model
    conn.close()


@pytest.mark.parametrize("value, day", [("5th", 5), ("5", 5), (5, 5), (5.0, 5), ("1st", 1),
                                        ("31st", 31), ("One time", None), (None, None),
                                        (float("nan"), None), ("40th", None), ("", None)])  # fmt: skip
def test_sip_day_of(value, day) -> None:
    assert sip_day_of(value) == day


def test_roll_forward_uses_the_calendar_or_weekdays() -> None:
    sat = date(2024, 1, 6)
    assert roll_forward(sat) == date(2024, 1, 8)
    assert roll_forward(date(2024, 1, 5)) == date(2024, 1, 5)
    trading = [date(2024, 1, 5), date(2024, 1, 9)]  # the 8th is a holiday
    assert roll_forward(sat, trading) == date(2024, 1, 9)


def test_is_sip() -> None:
    assert is_sip({"sip_amount": 5000, "mode": "SIP"})
    assert not is_sip({"sip_amount": 5000, "mode": "LUMPSUM"})
    assert not is_sip({"sip_amount": 0, "mode": "SIP"}) and not is_sip({"sip_amount": None})


def _buys(rows: list[tuple[date, float]], key: str = "f") -> pd.DataFrame:
    return pd.DataFrame([{"fund_key": key, "txn_id": f"T{i}", "date": d, "type": "BUY",
                          "amount": -a, "src_row": i} for i, (d, a) in enumerate(rows)])  # fmt: skip


def test_schedule_starts_at_sip_start_and_uses_month_ends() -> None:
    hold = {"sip_amount": 1000, "sip_day": "31st", "sip_start": date(2024, 1, 31), "mode": "SIP"}
    buys = _buys([(date(2024, 1, 31), 1000), (date(2024, 4, 30), 1000)])
    due = expected_schedule(hold, buys, date(2024, 4, 30))
    assert due == [date(2024, 1, 31), date(2024, 2, 29), date(2024, 4, 1), date(2024, 4, 30)]


def test_stopped_sip_is_expected_until_last_purchase_plus_grace() -> None:
    hold = {"sip_amount": 1000, "sip_day": 10, "sip_start": None, "mode": "SIP"}
    buys = _buys([(date(2023, 1, 10), 1000), (date(2023, 2, 10), 1000)])
    due = expected_schedule(hold, buys, date(2024, 6, 1))
    assert due[0] == date(2023, 1, 10) and due[-1] == date(2023, 3, 10)  # last + 45 days


def test_schedule_is_empty_without_a_day_or_amount() -> None:
    buys = _buys([(date(2023, 1, 10), 1000)])
    assert expected_schedule({"sip_amount": 1000, "sip_day": None}, buys, date(2024, 1, 1)) == []
    assert expected_schedule({"sip_amount": None, "sip_day": 5}, buys, date(2024, 1, 1)) == []


def _stand_in(rows: list[tuple[date, float]], day="10th", amount=1000.0, as_on=date(2024, 4, 15)):
    tx = _buys(rows)
    hold = pd.DataFrame([{"fund_key": "f", "name": "F", "sip_amount": amount, "sip_day": day,
                          "sip_start": rows[0][0], "mode": "SIP", "sip_active": True}])  # fmt: skip
    return SimpleNamespace(holdings=hold, transactions=tx, histories={}, as_on=as_on)


def test_reconcile_statuses_and_duplicates() -> None:
    model = _stand_in([(date(2024, 1, 10), 1000), (date(2024, 1, 10), 1000),
                       (date(2024, 2, 12), 1500), (date(2024, 4, 10), 1000)])  # fmt: skip
    df = reconcile_sip(model, "f")
    assert list(df.columns) == RECON_COLUMNS
    got = [(r["month"], r["status"], bool(r["duplicate"])) for r in df.to_dict("records")]
    assert got == [("2024-01", "paid", False), ("2024-01", "extra", True),
                   ("2024-02", "amount_changed", False), ("2024-03", "missed", False),
                   ("2024-04", "paid", False)]  # fmt: skip


def test_unknown_sip_day_warns() -> None:
    model = _stand_in([(date(2024, 1, 10), 1000)], day="monthly")
    warnings: list = []
    assert reconcile_sip(model, "f", warnings=warnings).empty
    assert [w.code for w in warnings] == ["SIP_DAY_UNKNOWN"]


def test_fixture_sip_has_one_missed_and_one_extra(fixture_model) -> None:
    bundle, model = fixture_model
    report, recon, outflow = sip_report(model)
    assert list(report["fund_key"]) == [bundle["keys"]["sip"]]  # lump sums are not SIPs
    row = report.iloc[0]
    assert (row["n_expected"], row["paid"], row["missed"], row["extra"]) == (26, 25, 1, 1)
    assert row["amount_changed"] == 0 and row["duplicates"] == 0
    missed = recon[recon["status"] == "missed"]
    assert list(missed["expected_date"]) == [SIP_MISSED]
    assert list(recon.loc[recon["status"] == "extra", "actual_date"]) == [SIP_EXTRA]
    assert outflow == 5000.0


def test_calendar_heatmap_sums_every_purchase(fixture_model) -> None:
    _, model = fixture_model
    heat = calendar_heatmap(model)
    buys = model.transactions[model.transactions["type"] == "BUY"]
    assert heat["amount"].sum() == pytest.approx(buys["amount"].abs().sum())
    assert set(heat.columns) == {"month", "day", "amount"}


def test_upcoming_debits_are_labelled_projections(fixture_model) -> None:
    bundle, model = fixture_model
    up = upcoming_debits(model, cfg={"today": TODAY})
    assert list(up["date"]) == [date(2027, 1, 5), date(2027, 2, 5)]
    assert set(up["fund_key"]) == {bundle["keys"]["sip"]}
    assert set(up["label"]) == {f"projected — sheet data ends {AS_ON.isoformat()}"}
    short = upcoming_debits(model, start=date(2025, 3, 1), days=10)
    assert list(short["date"]) == [date(2025, 3, 5)]
    assert upcoming_debits(model, start=TODAY, days=0).empty
    assert all(d >= TODAY for d in up["date"]) and max(up["date"]) <= TODAY + timedelta(days=60)
