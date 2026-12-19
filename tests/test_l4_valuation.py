"""L4 valuation: Current Value = Units Held x User-Entered Current NAV."""

from __future__ import annotations

from datetime import date

import pandas as pd
import pytest

from core.current_nav import CURRENT_NAV_COLUMNS
from core.valuation import (
    MISSING_NAV,
    NO_UNITS,
    VALUATION_COLUMNS,
    VALUED,
    current_value,
    value_holdings,
)


def _navs(rows: list[list]) -> pd.DataFrame:
    return pd.DataFrame(rows, columns=CURRENT_NAV_COLUMNS).astype({"current_nav": object})


def test_current_value_formula() -> None:
    assert current_value(100.5, 12.0) == pytest.approx(1206.0)
    assert current_value(0, 12.0) == 0.0
    assert current_value(10, None) is None and current_value(None, 10) is None
    assert current_value(float("nan"), 10) is None
    with pytest.raises(ValueError, match="negative"):
        current_value(-1, 10)
    with pytest.raises(ValueError, match="greater than 0"):
        current_value(1, 0)


def test_value_holdings_uses_only_user_navs() -> None:
    navs = _navs([
        ["a", 12.0, date(2025, 1, 3), "workbook", None],
        ["b", 21.5, date(2025, 4, 4), "manual", "2025-04-05T10:00:00"],
        ["c", None, None, None, None],
        ["d", 9.0, date(2025, 4, 4), "manual", "x"],
        ["e", float("nan"), None, None, None],
    ])  # fmt: skip
    df = value_holdings({"a": 100.0, "b": 10.0, "c": 50.0, "d": 0.0, "e": 5.0, "z": 3.0}, navs)
    assert list(df.columns) == VALUATION_COLUMNS
    s = df.set_index("fund_key")
    assert s.loc["a", "current_value"] == pytest.approx(1200.0) and s.loc["a", "status"] == VALUED
    assert s.loc["a", "nav_source"] == "workbook"  # an old workbook NAV is used as entered
    assert s.loc["b", "current_value"] == pytest.approx(215.0)
    for key in ("c", "e", "z"):  # no user NAV: never substituted
        assert s.loc[key, "status"] == MISSING_NAV and s.loc[key, "current_value"] is None
    assert s.loc["d", "status"] == NO_UNITS and s.loc["d", "current_value"] == 0.0
    assert df.attrs["total"] == pytest.approx(1415.0)
    assert df.attrs["missing"] == ["c", "e", "z"] and not df.attrs["complete"]


def test_value_holdings_complete_and_series_input() -> None:
    navs = _navs([["a", 10.0, None, "manual", None]])
    df = value_holdings(pd.Series({"a": 2.0}), navs)
    assert df.attrs["complete"] and df.attrs["total"] == 20.0
    with pytest.raises(ValueError, match="missing columns"):
        value_holdings({"a": 1.0}, navs.drop(columns=["nav_source"]))
