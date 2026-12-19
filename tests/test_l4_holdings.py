"""L4 holdings: valuation NAV by as-on mode, holding warnings (both directions) and columns."""

from __future__ import annotations

from pathlib import Path

import pandas as pd
import pytest

from core.current_nav import set_manual_nav
from core.holdings import HOLDING_COLUMNS
from core.model import build_portfolio
from core.models import ModelError
from core.timeseries import holding_series, portfolio_series
from tests.l4_helpers import d, frame, matches, navs_db, stand_in, txn

KEY, CODE = "gamma__7", "900002"
HISTORY = [
    (d("2024-03-01"), 100.0),
    (d("2024-03-04"), 102.0),
    (d("2024-03-05"), 104.0),
    (d("2024-06-03"), 110.0),
]  # the newest NAV is 3-Jun-2024


def _rows(with_valuation: bool, value: float = 2000.0, nav: float = 104.0):
    rows = [txn(KEY, d("2024-03-01"), "BUY", -1000, 100.0, 2),
            txn(KEY, d("2024-03-04"), "BUY", -1000, 102.0, 3)]  # fmt: skip
    if with_valuation:
        rows.append(txn(KEY, d("2024-03-05"), "VALUATION", value, nav, 4))
    return rows


@pytest.fixture
def db(tmp_path: Path):
    conn = navs_db(tmp_path / "c.db", {CODE: HISTORY})
    yield conn
    conn.close()


def build(rows, db, tmp_path, as_on="sheet", code=CODE, cn=None):
    return build_portfolio(stand_in(frame(rows)), matches({KEY: code}), db=db, as_on=as_on,
                           offline=True, current_navs_path=cn or tmp_path / "cn.json")  # fmt: skip


def hold(model, key: str = KEY) -> pd.Series:
    return model.holdings.set_index("fund_key").loc[key]


def test_holdings_have_the_documented_columns(db, tmp_path) -> None:
    m = build(_rows(True), db, tmp_path)
    assert list(m.holdings.columns) == HOLDING_COLUMNS


# ------------------------------------------------------------------------- NO_CURRENT_NAV
def test_no_current_nav_in_latest_mode_gives_no_value(db, tmp_path) -> None:
    m = build(_rows(False), db, tmp_path, as_on="latest")
    h = hold(m)
    assert pd.isna(h["current_value"]) and h["value_source"] == "missing"
    assert "NO_CURRENT_NAV" in h["warnings"]
    assert m.totals["n_missing_value"] == 1


def test_a_manual_current_nav_values_the_holding(db, tmp_path) -> None:
    cn = tmp_path / "cn.json"
    set_manual_nav(cn, KEY, 120.0, as_of=d("2024-06-03"))
    m = build(_rows(False), db, tmp_path, as_on="latest", cn=cn)
    h = hold(m)
    assert h["nav_source"] == "manual" and h["nav_as_on"] == 120.0
    assert h["current_value"] == pytest.approx(h["units_held"] * 120.0)
    assert "NO_CURRENT_NAV" not in h["warnings"]


def test_manual_nav_beats_the_workbook_nav_in_latest_mode(db, tmp_path) -> None:
    cn = tmp_path / "cn.json"
    set_manual_nav(cn, KEY, 130.0, as_of=d("2024-06-03"))
    m = build(_rows(True, nav=104.0), db, tmp_path, as_on="latest", cn=cn)
    assert hold(m)["nav_as_on"] == 130.0


def test_the_sheet_mode_ignores_manual_navs(db, tmp_path) -> None:
    cn = tmp_path / "cn.json"
    set_manual_nav(cn, KEY, 130.0, as_of=d("2024-06-03"))
    m = build(_rows(True, nav=104.0), db, tmp_path, as_on="sheet", cn=cn)
    assert hold(m)["nav_source"] == "workbook" and hold(m)["nav_as_on"] == 104.0


# ----------------------------------------------------------------------------- STALE_NAV
def test_stale_nav_is_flagged_when_the_entered_nav_is_old(db, tmp_path) -> None:
    m = build(_rows(True), db, tmp_path, as_on="latest")
    assert "STALE_NAV" in hold(m)["warnings"]


def test_a_current_nav_is_not_stale(db, tmp_path) -> None:
    m = build(_rows(True, nav=104.0), db, tmp_path, as_on=d("2024-03-05"))
    assert "STALE_NAV" not in hold(m)["warnings"]


# -------------------------------------------------------------------------- date mode
def test_a_historical_date_values_with_the_amfi_nav(db, tmp_path) -> None:
    m = build(_rows(False), db, tmp_path, as_on=d("2024-03-04"))
    h = hold(m)
    assert h["nav_source"] == "amfi_history" and h["nav_as_on"] == 102.0
    assert h["current_value"] == pytest.approx(h["units_held"] * 102.0)


# ---------------------------------------------------------------------- UNIT_RECON_GAP
def test_matching_sheet_units_give_no_reconciliation_gap(db, tmp_path) -> None:
    # 2000 at 102 + 1000 at 100 ... the sheet's own units are those of the two buys.
    m = build(_rows(True, value=(1000 / 100 + 1000 / 102) * 104.0, nav=104.0), db, tmp_path)
    h = hold(m)
    assert abs(h["unit_gap_pct"]) < 0.005 and "UNIT_RECON_GAP" not in h["warnings"]


def test_a_large_reconciliation_gap_is_flagged_with_both_unit_counts(db, tmp_path) -> None:
    m = build(_rows(True, value=3000.0, nav=104.0), db, tmp_path)
    h = hold(m)
    assert "UNIT_RECON_GAP" in h["warnings"] and h["unit_gap_pct"] < -0.005
    message = m.warnings_df.loc[m.warnings_df["code"] == "UNIT_RECON_GAP", "message"].iloc[0]
    assert "Units held" in message and "implied" in message


# ------------------------------------------------------------- UNMATCHED / value_source
def test_an_unmatched_holding_is_valued_from_the_sheet_and_left_out_of_the_series(
    db, tmp_path
) -> None:
    m = build(_rows(True, value=2100.0), db, tmp_path, code=None)
    h = hold(m)
    assert h["value_source"] == "sheet" and h["current_value"] == 2100.0
    assert "UNMATCHED_VALUED_FROM_SHEET" in h["warnings"]
    s = portfolio_series(m)
    assert s["value"].iloc[-1] == 0.0  # nothing model-valued
    with pytest.raises(ModelError, match="not modelled"):
        holding_series(m, KEY)


def test_a_matched_holding_is_not_flagged_as_unmatched(db, tmp_path) -> None:
    m = build(_rows(True), db, tmp_path)
    assert "UNMATCHED_VALUED_FROM_SHEET" not in hold(m)["warnings"]
    assert hold(m)["value_source"] == "model"
