"""L4 cash flows: signs, switches, terminal values, groups (synthetic and fixture)."""

from __future__ import annotations

import pytest

from core.cashflows import fund_cashflows, group_cashflows, portfolio_cashflows
from core.models import ModelError
from tests.l4_helpers import d, fixture_model, frame, navs_db, stand_in, txn

CODE, KEY = "900003", "cf__1"


@pytest.fixture(scope="module")
def fx(tmp_path_factory):
    out = fixture_model(tmp_path_factory.mktemp("cf"))
    yield out
    out[3].close()  # L9: the cache connection was left open (ResourceWarning)


def test_fund_flows_have_invested_negative_and_received_positive(tmp_path) -> None:
    rows = [txn(KEY, d("2024-01-02"), "BUY", -1000, 100.0, 2),
            txn(KEY, d("2024-02-01"), "REDEEM", 500, 110.0, 3)]  # fmt: skip
    conn = navs_db(tmp_path / "c.db", {CODE: [(d("2024-01-02"), 100.0), (d("2024-02-01"), 110.0)]})
    from core.model import build_portfolio
    from tests.l4_helpers import matches as m

    model = build_portfolio(stand_in(frame(rows)), m({KEY: CODE}), db=conn, as_on=d("2024-02-01"),
                            offline=True, current_navs_path=tmp_path / "cn.json")  # fmt: skip
    flows = fund_cashflows(KEY, model)
    assert flows[0] == (d("2024-01-02"), -1000.0)
    assert flows[1][0] == d("2024-02-01")
    assert sum(a for _, a in flows) == pytest.approx(model.holdings.iloc[0]["total_gain"], abs=0.01)
    conn.close()


def test_every_fund_sums_to_its_total_gain(fx) -> None:
    _, _, model, _ = fx
    for key in model.holdings["fund_key"]:
        flows = fund_cashflows(key, model)
        total = model.holdings.set_index("fund_key").loc[key, "total_gain"]
        assert sum(a for _, a in flows) == pytest.approx(total, abs=0.01), key


def test_the_terminal_value_is_on_the_as_on_date(fx) -> None:
    _, _, model, _ = fx
    key = model.holdings.loc[model.holdings["value_source"] == "model", "fund_key"].iloc[0]
    flows = fund_cashflows(key, model)
    assert flows[-1][0] == model.as_on and flows[-1][1] > 0


def test_an_exited_fund_has_no_terminal_value(fx) -> None:
    _, _, model, _ = fx
    exited = model.holdings.loc[model.holdings["status"] == "EXITED", "fund_key"]
    for key in exited:
        flows = fund_cashflows(key, model)
        assert all(a != 0 for _, a in flows)
        assert sum(a for _, a in flows) == pytest.approx(
            model.holdings.set_index("fund_key").loc[key, "total_gain"], abs=0.01
        )


def test_portfolio_flows_leave_out_the_switch_pair(fx) -> None:
    _, _, model, _ = fx
    switch_types = model.transactions["type"].isin(["SWITCH_IN", "SWITCH_OUT"])
    assert switch_types.sum() == 2  # the Delta pair
    ext = portfolio_cashflows(model)
    total_out = sum(a for _, a in ext if a > 0) - model.totals["current_value"]
    assert total_out == pytest.approx(model.totals["external_withdrawn"], abs=0.01)
    assert sum(a for _, a in ext if a < 0) == pytest.approx(
        -model.totals["external_invested"], abs=0.01
    )


def test_group_flows_merge_and_sort_the_funds(fx) -> None:
    _, _, model, _ = fx
    keys = list(model.holdings["fund_key"][:3])
    merged = group_cashflows(model, keys)
    dates = [x[0] for x in merged]
    assert dates == sorted(dates)
    assert sum(a for _, a in merged) == pytest.approx(
        sum(model.holdings.set_index("fund_key").loc[k, "total_gain"] for k in keys), abs=0.01
    )


def test_unknown_fund_is_refused(fx) -> None:
    _, _, model, _ = fx
    with pytest.raises(ModelError):
        fund_cashflows("no-such-fund", model)
