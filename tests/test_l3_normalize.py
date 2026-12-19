"""L3 name normalisation and plan/option detection."""

from __future__ import annotations

import pytest

from refdata.amfi import detect_option, detect_plan
from refdata.normalize import amc_key, base_name, normalize_name, plan_from_name


@pytest.mark.parametrize(
    ("raw", "out"),
    [("Axis Bluechip Fund - Direct Plan - Growth", "axis bluechip direct growth"),
     ("SBI Small Cap Fund Dir Gr", "sbi small cap direct growth"),
     ("HDFC Mid-Cap Opportunities Fund (G) Reg", "hdfc mid cap opportunities regular"),
     ("quant Small Cap Fund (a Small Cap Fund)-Direct Growth Plan-Growt",
      "quant small cap direct growth growt"),
     ("Kotak Nifty200 Momentum 30 Index", "kotak nifty 200 momentum 30 index"),
     ("XYZ Fund - an open ended equity scheme", "xyz equity"),
     ("Axis India Manufacturing Fund switched from Axis Bluechip on 2-Sep", "axis india manufacturing"),
     (None, ""), ("", "")],
)  # fmt: skip
def test_normalize_name(raw: str | None, out: str) -> None:
    assert normalize_name(raw) == out


def test_base_name_drops_plan_and_option() -> None:
    assert base_name("Axis Bluechip Fund - Direct Plan - Growth") == "axis bluechip"
    assert base_name("Axis Bluechip Fund - Regular Plan - IDCW Reinvestment") == "axis bluechip"
    assert base_name("Axis Bluechip Fund Reg Gr") == "axis bluechip"


@pytest.mark.parametrize(
    ("raw", "key"),
    [("Franklin India Flexi Cap Fund", "franklin templeton"),
     ("Franklin Templeton Mutual Fund", "franklin templeton"),
     ("Aditya Birla Sun Life Mutual Fund", "aditya birla sun life"),
     ("ABSL Frontline Equity", "aditya birla sun life"),
     ("Kotak Emerging Equity", "kotak mahindra"), ("Kotak Mahindra Mutual Fund", "kotak mahindra"),
     ("Parag Parikh Flexi Cap", "ppfas"), ("PPFAS Mutual Fund", "ppfas"),
     ("Axis Mutual Fund", "axis"), ("quant Small Cap", "quant"), ("", "")],
)  # fmt: skip
def test_amc_key(raw: str, key: str) -> None:
    assert amc_key(raw) == key


@pytest.mark.parametrize(
    ("name", "plan", "option"),
    [("X Fund - Direct Plan - Growth", "Direct", "Growth"),
     ("X Fund - Regular Plan - Growth Option", "Regular", "Growth"),
     ("X Fund Dir Gr", "Direct", "Growth"),
     ("X Fund - Growth - IDCW", "Regular", "IDCW"),
     ("X Fund - Direct - Dividend Payout", "Direct", "IDCW"),
     ("X Fund - Regular - Reinvestment", "Regular", "IDCW"),
     ("X Fund - Income Distribution cum Capital Withdrawal", "Regular", "IDCW"),
     ("X Dividend Yield Fund - Direct Plan - Growth", "Direct", "Growth"),
     ("X Fund - Bonus", "Regular", "Bonus"),
     ("X Fund - Regular Plan - Cumulative", "Regular", "Growth"),
     ("X Index Fund - Direct Plan", "Direct", "Other"),
     ("Directors Choice Fund - Growth", "Regular", "Growth")],
)  # fmt: skip
def test_detect_plan_option(name: str, plan: str, option: str) -> None:
    assert detect_plan(name) == plan
    assert detect_option(name) == option


def test_plan_from_name() -> None:
    assert plan_from_name("Gamma Healthcare Fund -Direct - Growth") == "Direct"
    assert plan_from_name("Alpha Fund - Growth Regular") == "Regular"
    assert plan_from_name("Axis Growth Opportunities Fund") is None
