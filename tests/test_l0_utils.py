"""L0 tests: core.utils parsing and formatting helpers."""

from datetime import date, datetime

import pandas as pd
import pytest

from core.utils import fmt_inr, fmt_pct, get_logger, parse_money, to_date

# --------------------------------------------------------------------------- to_date


def test_to_date_excel_serials():
    assert to_date(44223) == date(2021, 1, 27)
    assert to_date(45753) == date(2025, 4, 6)
    assert to_date(45753.0) == date(2025, 4, 6)
    assert to_date(45753.75) == date(2025, 4, 6)  # time fraction ignored


@pytest.mark.parametrize(
    "text",
    ["2025-04-06", "06/04/2025", "06-Apr-2025", "6 Apr 25", "6-4-2025", "6/4/25", "06-apr-2025"],
)
def test_to_date_strings(text):
    assert to_date(text) == date(2025, 4, 6)


def test_to_date_two_digit_year_month_name():
    assert to_date("28-Feb-24") == date(2024, 2, 28)


def test_to_date_datetime_like():
    assert to_date(datetime(2025, 4, 6, 15, 30)) == date(2025, 4, 6)
    assert to_date(date(2025, 4, 6)) == date(2025, 4, 6)
    assert to_date(pd.Timestamp("2025-04-06 10:00")) == date(2025, 4, 6)
    assert to_date("06/04/2025 10:30:00") == date(2025, 4, 6)
    assert to_date("2025-04-06T10:30:00") == date(2025, 4, 6)


@pytest.mark.parametrize(
    "value", [None, "", "   ", float("nan"), "hello", pd.NaT, "31/02/2025", True, -5, [1]]
)
def test_to_date_invalid_returns_none(value):
    assert to_date(value) is None


def test_to_date_is_day_first():
    assert to_date("03/04/2025") == date(2025, 4, 3)


# --------------------------------------------------------------------------- parse_money


def test_parse_money_spec_values():
    assert parse_money("₹1,00,000") == 100000
    assert parse_money("Rs. 5,000") == 5000
    assert parse_money("5k") == 5000
    assert parse_money("1.2L") == 120000
    assert parse_money("2 crore") == 20000000
    assert parse_money("(5,000)") == -5000
    assert parse_money("-5000") == -5000
    assert parse_money(228444) == 228444
    assert parse_money("-") is None
    assert parse_money("abc") is None


@pytest.mark.parametrize(
    "text, expected",
    [
        ("INR 5000", 5000),
        ("5000.50", 5000.5),
        ("5K", 5000),
        ("1.2 lakh", 120000),
        ("2cr", 20000000),
        ("-₹1,794.91", -1794.91),
        ("(₹5,000)", -5000),
        (" ₹ 49,30,389.51 ", 4930389.51),
        (1794.91, 1794.91),
    ],
)
def test_parse_money_variants(text, expected):
    assert parse_money(text) == pytest.approx(expected)


@pytest.mark.parametrize("value", [None, "", float("nan"), "5x", "1.2.3", "₹", True, "12abc"])
def test_parse_money_invalid_returns_none(value):
    assert parse_money(value) is None


# --------------------------------------------------------------------------- fmt_inr / fmt_pct


def test_fmt_inr_spec_values():
    assert fmt_inr(4930389.51) == "₹49,30,389.51"
    assert fmt_inr(-1794.91) == "-₹1,794.91"
    assert fmt_inr(5000, compact=True) == "₹5,000"
    assert fmt_inr(4930389.51, compact=True) == "₹49.30 L"
    assert fmt_inr(123456789, compact=True) == "₹12.35 Cr"
    assert fmt_inr(None) == "—"
    assert fmt_inr(100, decimals=0) == "₹100"


@pytest.mark.parametrize(
    "amount, kwargs, expected",
    [
        (0, {}, "₹0.00"),
        (999, {}, "₹999.00"),
        (1000, {}, "₹1,000.00"),
        (100000, {}, "₹1,00,000.00"),
        (12345678901, {"decimals": 0}, "₹12,34,56,78,901"),
        (-0.001, {}, "₹0.00"),
        (-250000, {"compact": True}, "-₹2.50 L"),
        (9999999.99, {"compact": True}, "₹1.00 Cr"),
        (float("nan"), {}, "—"),
    ],
)
def test_fmt_inr_edge_cases(amount, kwargs, expected):
    assert fmt_inr(amount, **kwargs) == expected


def test_fmt_pct():
    assert fmt_pct(0.1407) == "14.07%"
    assert fmt_pct(-0.16896) == "-16.90%"
    assert fmt_pct(None) == "—"
    assert fmt_pct(0.5, decimals=0) == "50%"
    assert fmt_pct(-0.00001) == "0.00%"


# --------------------------------------------------------------------------- logger


def test_get_logger_no_duplicate_handlers():
    first = get_logger("mf.test")
    second = get_logger("mf.test")
    assert first is second
    assert len(second.handlers) == 1
