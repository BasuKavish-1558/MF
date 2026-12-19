"""L5 projections: SIP / lumpsum future values, goals, scenario fans (all estimates)."""

from __future__ import annotations

import pytest

from analytics.projections import (
    HISTORICAL_LABEL,
    Estimate,
    historical_scenarios,
    lumpsum_fv,
    required_lumpsum,
    required_sip,
    scenario_fan,
    sip_fv,
)
from tests.fixtures import l5_navs as fx


def test_sip_fv_textbook_example() -> None:
    fv = sip_fv(10000, 0.12, 10)  # 1% a month, paid at the start of each month, 120 months
    assert fv == pytest.approx(2323391, abs=1)
    assert isinstance(fv, Estimate) and fv.is_estimate is True


def test_required_sip_inverts_the_future_value() -> None:
    assert required_sip(2323391, 0.12, 10) == pytest.approx(10000, abs=1)


def test_lumpsum_fv_and_its_inverse() -> None:
    assert lumpsum_fv(100000, 0.12, 10) == pytest.approx(310585, abs=1)
    assert required_lumpsum(310584.82, 0.12, 10) == pytest.approx(100000, abs=1)


def test_end_timing_is_one_month_less_growth() -> None:
    assert sip_fv(10000, 0.12, 10, timing="end") == pytest.approx(2323391 / 1.01, abs=1)


def test_effective_compounding_uses_the_twelfth_root() -> None:
    i = 1.12 ** (1 / 12) - 1
    expected = 10000 * ((1 + i) ** 120 - 1) / i * (1 + i)
    assert sip_fv(10000, 0.12, 10, compounding="effective") == pytest.approx(expected)


def test_step_up_raises_each_years_instalments() -> None:
    flat = sip_fv(10000, 0.12, 2)
    stepped = sip_fv(10000, 0.12, 2, step_up=0.10)
    year2_extra = sum(1000 * 1.01 ** (24 - m) for m in range(12, 24))
    assert stepped - flat == pytest.approx(year2_extra)
    assert required_sip(stepped, 0.12, 2, step_up=0.10) == pytest.approx(10000)


@pytest.mark.parametrize("kwargs", [{"timing": "middle"}, {"compounding": "daily"}])
def test_bad_options_are_rejected(kwargs) -> None:
    with pytest.raises(ValueError):
        sip_fv(100, 0.1, 1, **kwargs)


def test_scenario_fan_has_a_yearly_path_per_rate() -> None:
    fan = scenario_fan(100000, 10000, 5, [0.08, 0.12, 0.15])
    assert len(fan) == 3 * 6 and fan["is_estimate"].all()
    year0 = fan[fan["year"] == 0]
    assert (year0["value"] == 100000).all()
    y5 = fan[(fan["year"] == 5) & (fan["rate"] == 0.12)]["value"].iloc[0]
    assert y5 == pytest.approx(lumpsum_fv(100000, 0.12, 5) + sip_fv(10000, 0.12, 5))
    last = fan[fan["year"] == 5].sort_values("rate")["value"]
    assert last.is_monotonic_increasing


def test_historical_scenarios_are_labelled_percentiles() -> None:
    out = historical_scenarios(fx.as_frame(fx.FIX_REGULAR12))
    assert out["label"] == HISTORICAL_LABEL and out["is_estimate"] is True
    assert out["p10"] <= out["p50"] <= out["p90"]
    assert out["p50"] == pytest.approx(0.12, abs=2e-3)


def test_historical_scenarios_without_enough_history() -> None:
    out = historical_scenarios(fx.as_frame(fx.FIX_REGULAR12).head(100))
    assert out["p50"] is None and out["n_windows"] == 0
