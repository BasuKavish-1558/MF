"""L4 time series: steps on transaction dates, NAV forward-fill rules, portfolio sums."""

from __future__ import annotations

import pandas as pd
import pytest

from core.models import ModelError
from core.timeseries import holding_series, portfolio_series
from tests.l4_helpers import d, fixture_model

pytestmark = pytest.mark.filterwarnings("ignore::FutureWarning")


@pytest.fixture(scope="module")
def fx(tmp_path_factory):
    out = fixture_model(tmp_path_factory.mktemp("ts"))
    yield out
    out[3].close()  # L9: the cache connection was left open (ResourceWarning)


def _first_model_key(model) -> str:
    return model.holdings.loc[model.holdings["value_source"] == "model", "fund_key"].iloc[0]


def test_units_step_on_transaction_dates(fx) -> None:
    _, _, model, _ = fx
    key = next(k for k in model.holdings["fund_key"] if k.startswith("bravo"))
    s = holding_series(model, key).set_index("date")
    first, bought_again = s.loc[d("2021-01-04"), "units"], s.loc[d("2021-06-01"), "units"]
    assert first > 0 and bought_again > first  # the second purchase steps units up
    assert s.loc[d("2022-03-01"), "units"] < s.loc[d("2022-02-28"), "units"]  # redemption


def test_value_is_zero_before_the_first_purchase_and_units_times_nav_after(fx) -> None:
    _, _, model, _ = fx
    key = _first_model_key(model)
    early = holding_series(model, key, start=d("2019-01-01"))
    assert (early.loc[early["date"] < d("2019-06-03"), "value"] == 0).all()
    s = holding_series(model, key)
    tail = s.dropna(subset=["nav"]).iloc[-1]
    assert tail["value"] == pytest.approx(tail["units"] * tail["nav"], abs=1e-6)


def test_net_invested_is_the_running_sum_of_flows(fx) -> None:
    _, _, model, _ = fx
    key = next(k for k in model.holdings["fund_key"] if k.startswith("bravo"))
    s = holding_series(model, key).set_index("date")
    assert s["net_invested_cum"].iloc[-1] == pytest.approx(20000 - 15000, abs=0.01)


def test_the_series_starts_on_the_first_transaction_and_ends_on_as_on(fx) -> None:
    _, _, model, _ = fx
    key = _first_model_key(model)
    s = holding_series(model, key)
    assert (
        s["date"].iloc[0]
        == model.transactions.loc[model.transactions["fund_key"] == key, "date"].min()
    )
    assert s["date"].iloc[-1] == model.as_on


def test_nav_is_forward_filled_never_back_filled(fx) -> None:
    _, _, model, _ = fx
    key = _first_model_key(model)
    hist = model.histories[key]
    model.histories[key] = hist[hist["date"] >= d("2023-01-02")].reset_index(drop=True)
    try:
        s = holding_series(model, key)
        first_nav_day = d("2023-01-02")
        early = s[s["date"] < first_nav_day]
        assert early["nav"].isna().all() or (early["units"] == 0).all()
        late = s[s["date"] >= first_nav_day]
        assert late["nav"].notna().all()
    finally:
        model.histories[key] = hist


def test_portfolio_last_row_equals_the_sum_of_the_holdings(fx) -> None:
    _, _, model, _ = fx
    s = portfolio_series(model)
    modelled = model.holdings[model.holdings["value_source"] == "model"]
    assert s["value"].iloc[-1] == pytest.approx(modelled["current_value"].sum(), abs=0.01)


def test_gain_and_pct_follow_the_net_external_invested(fx) -> None:
    _, _, model, _ = fx
    s = portfolio_series(model)
    assert (s["gain"] - (s["value"] - s["external_invested_cum"])).abs().max() < 1e-6
    positive = s["external_invested_cum"] > 0
    assert s.loc[positive, "gain_pct"].notna().all()
    assert s.loc[~positive, "gain_pct"].isna().all()


def test_only_model_valued_holdings_count(fx) -> None:
    _, _, model, _ = fx
    s = portfolio_series(model)
    assert s["n_holdings"].max() <= int((model.holdings["value_source"] == "model").sum())


def test_sheet_valued_holding_has_no_series(fx) -> None:
    _, _, model, _ = fx
    juliet = next(k for k in model.holdings["fund_key"] if k.startswith("juliet"))
    with pytest.raises(ModelError, match="not modelled"):
        holding_series(model, juliet)


def test_unknown_holding_is_refused(fx) -> None:
    _, _, model, _ = fx
    with pytest.raises(ModelError):
        holding_series(model, "nope")


def test_daily_frequency_is_supported(fx) -> None:
    _, _, model, _ = fx
    key = _first_model_key(model)
    daily = holding_series(model, key, freq="D")
    business = holding_series(model, key)
    assert len(daily) > len(business)
    assert isinstance(daily, pd.DataFrame)
