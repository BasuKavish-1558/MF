"""L1 switch pairing rules."""

from __future__ import annotations

from datetime import date

import pandas as pd

from ingest.switches import pair_switches


def _df(rows: list[tuple]) -> pd.DataFrame:
    """rows: (fund_name, fund_key, date, type, amount)."""
    df = pd.DataFrame(
        [
            {"fund_key": k, "fund_name_raw": n, "date": d, "type": t, "amount": a, "src_row": i + 2}
            for i, (n, k, d, t, a) in enumerate(rows)
        ]
    )
    df["date"] = df["date"].astype(object)
    return df


D = date(2024, 2, 26)


def _days(n: int) -> date:
    return date.fromordinal(D.toordinal() + n)


def test_basic_pair() -> None:
    out = pair_switches(
        _df(
            [
                ("Axis Bluechip", "a", D, "REDEEM", 228444.0),
                ("Axis Manufacturing", "b", _days(2), "BUY", -228444.0),
            ]
        )
    )
    assert out["type"].tolist() == ["SWITCH_OUT", "SWITCH_IN"]
    assert out["link_id"].tolist() == [1, 1]


def test_tolerance_and_minimum() -> None:
    ok = _df([("Axis A", "a", D, "REDEEM", 10000.0), ("Axis B", "b", D, "BUY", -10050.0)])
    assert pair_switches(ok)["type"].tolist() == ["SWITCH_OUT", "SWITCH_IN"]
    too_far = _df([("Axis A", "a", D, "REDEEM", 10000.0), ("Axis B", "b", D, "BUY", -10060.0)])
    assert pair_switches(too_far)["type"].tolist() == ["REDEEM", "BUY"]
    small = _df([("Axis A", "a", D, "REDEEM", 999.0), ("Axis B", "b", D, "BUY", -999.0)])
    assert pair_switches(small)["type"].tolist() == ["REDEEM", "BUY"]


def test_date_window() -> None:
    for gap, paired in [(0, True), (5, True), (6, False), (-1, False)]:
        df = _df(
            [("Axis A", "a", D, "REDEEM", 5000.0), ("Axis B", "b", _days(gap), "BUY", -5000.0)]
        )
        assert (pair_switches(df)["type"].iloc[0] == "SWITCH_OUT") is paired, gap


def test_requires_same_house_and_different_fund() -> None:
    other_house = _df([("Axis A", "a", D, "REDEEM", 5000.0), ("DSP B", "b", D, "BUY", -5000.0)])
    assert pair_switches(other_house)["link_id"].isna().all()
    same_fund = _df([("Axis A", "a", D, "REDEEM", 5000.0), ("Axis A", "a", D, "BUY", -5000.0)])
    assert pair_switches(same_fund)["link_id"].isna().all()


def test_closest_date_first_and_each_row_once() -> None:
    out = pair_switches(
        _df(
            [
                ("Axis A", "a", D, "REDEEM", 5000.0),
                ("Axis B", "b", _days(4), "BUY", -5000.0),
                ("Axis C", "c", _days(1), "BUY", -5000.0),
                ("Axis D", "d", _days(1), "REDEEM", 5000.0),
            ]
        )
    )
    # Closest pair first: D(+1) -> C(+1) gap 0; then A -> B gap 4.
    assert out["type"].tolist() == ["SWITCH_OUT", "SWITCH_IN", "SWITCH_IN", "SWITCH_OUT"]
    assert out["link_id"].tolist() == [1, 1, 2, 2]  # numbered by REDEEM date


def test_skips_rows_without_date_or_amount() -> None:
    out = pair_switches(
        _df([("Axis A", "a", None, "REDEEM", 5000.0), ("Axis B", "b", D, "BUY", -5000.0)])
    )
    assert out["type"].tolist() == ["REDEEM", "BUY"]


def test_empty_and_existing_links_and_attrs() -> None:
    empty = _df([("Axis A", "a", D, "BUY", -1.0)]).iloc[0:0]
    assert pair_switches(empty).empty
    df = _df([("Axis A", "a", D, "REDEEM", 5000.0), ("Axis B", "b", D, "BUY", -5000.0)])
    df["link_id"] = pd.array([pd.NA, pd.NA], dtype="Int64")
    df.loc[len(df)] = ["x", "X", D, "SWITCH_OUT", 1.0, 99, 7]
    df.attrs["as_on_date"] = D
    out = pair_switches(df)
    assert out["link_id"].tolist()[:2] == [8, 8]
    assert out.attrs["as_on_date"] == D
    assert df["type"].tolist()[0] == "REDEEM"  # input not mutated
