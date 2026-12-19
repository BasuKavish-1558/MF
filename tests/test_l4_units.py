"""L4 units and NAV choice (derive_units), with the NAV cache built in tmp_path."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pandas as pd
import pytest

import refdata.navs as navs_module
from core.model import model_settings
from core.models import SEVERITY, ModelError
from core.navbook import NavBook
from core.units import derive_units, units_for
from tests.l4_helpers import d, frame, navs_db, txn

CODE = "900001"
KEY = "scheme__1"
# A small history: trading days in January 2024 (Friday 12th is the last point).
HISTORY = [
    (d("2024-01-08"), 100.0),
    (d("2024-01-09"), 101.0),
    (d("2024-01-10"), 102.0),
    (d("2024-01-11"), 103.0),
    (d("2024-01-12"), 104.0),
    (d("2024-01-15"), 105.0),
]


@pytest.fixture
def cfg():
    return model_settings(offline=False)


@pytest.fixture
def conn(tmp_path: Path):
    c = navs_db(tmp_path / "c.db", {CODE: HISTORY})
    yield c
    c.close()


def derive(rows, conn, cfg, codes=None):
    return derive_units(frame(rows), {KEY: CODE} if codes is None else codes, conn, cfg)


def codes_of(out) -> list[str]:
    return [w.code for w in out.attrs["warnings"]]


# -------------------------------------------------------------------------------- units rule
def test_units_after_stamp_duty_are_reduced_by_the_duty() -> None:
    cfg = model_settings(offline=True)
    assert units_for("BUY", 10000, 50.0, d("2021-01-04"), cfg) == 199.990  # 9999.5 / 50


def test_units_before_stamp_duty_start_carry_no_duty() -> None:
    cfg = model_settings(offline=True)
    assert units_for("BUY", 10000, 50.0, d("2020-06-15"), cfg) == 200.0


def test_redemption_has_no_stamp_duty_and_is_negative() -> None:
    cfg = model_settings(offline=True)
    assert units_for("REDEEM", 15000, 60.0, d("2022-03-01"), cfg) == -250.0


def test_units_round_half_up_to_three_decimals() -> None:
    cfg = model_settings(offline=True)
    # 10000 x (1 - 0.00005) / 40 = 249.9875 -> 249.988 (half-up, not banker's rounding)
    assert units_for("BUY", 10000, 40.0, d("2021-06-01"), cfg) == 249.988


# ---------------------------------------------------------------------------- NAV choice
def test_exact_sheet_nav_is_kept_without_warnings(conn, cfg) -> None:
    out = derive([txn(KEY, d("2024-01-09"), "BUY", -10100, 101.0, 2)], conn, cfg)
    assert out.loc[0, "nav_used"] == 101.0 and out.loc[0, "nav_source"] == "sheet"
    assert codes_of(out) == []


def test_deviation_under_one_percent_is_silent(conn, cfg) -> None:
    # 101.90 vs AMFI 101.00: 0.89% < 1%, so the sheet NAV is kept with no warning.
    out = derive([txn(KEY, d("2024-01-09"), "BUY", -10000, 101.90, 2)], conn, cfg)
    assert out.loc[0, "nav_used"] == 101.90 and out.loc[0, "nav_source"] == "sheet"
    assert codes_of(out) == []


def test_nav_far_from_the_window_is_kept_with_warning(conn, cfg) -> None:
    # 96.50 is 3.5% below the nearest AMFI NAV in the window (100): flagged, not replaced.
    out = derive([txn(KEY, d("2024-01-09"), "BUY", -10000, 96.5, 2)], conn, cfg)
    assert out.loc[0, "nav_used"] == 96.5 and out.loc[0, "nav_source"] == "sheet"
    assert codes_of(out) == ["SHEET_NAV_DEVIATES"]
    assert out.loc[0, "units"] == units_for("BUY", 10000, 96.5, d("2024-01-09"), cfg)


def test_allotment_nav_from_a_few_days_away_is_not_a_deviation(conn, cfg) -> None:
    # A SIP dated 9-Jan carries the 12-Jan NAV (3 trading days later), as L3 allows.
    out = derive([txn(KEY, d("2024-01-09"), "BUY", -10000, 104.0, 2)], conn, cfg)
    assert out.loc[0, "nav_used"] == 104.0 and codes_of(out) == []


def test_a_typo_nav_is_replaced_by_the_amfi_nav(conn, cfg) -> None:
    out = derive([txn(KEY, d("2024-01-09"), "BUY", -10000, 1010.0, 2)], conn, cfg)  # x10
    assert out.loc[0, "nav_source"] == "amfi_replaced"
    assert out.loc[0, "nav_used"] == 101.0 and out.loc[0, "amfi_nav"] == 101.0
    assert codes_of(out) == ["NAV_REPLACED"]


NFO_HISTORY = [(d("2024-01-15"), 10.74), (d("2024-01-16"), 10.8)]


def test_nfo_allotment_at_ten_before_the_first_nav_is_kept(tmp_path, cfg) -> None:
    conn = navs_db(tmp_path / "nfo.db", {"900005": NFO_HISTORY})
    try:
        out = derive_units(frame([txn(KEY, d("2024-01-10"), "BUY", -10000, 10.0, 2)]),
                           {KEY: "900005"}, conn, cfg)  # fmt: skip
        assert out.loc[0, "nav_used"] == 10.0 and out.loc[0, "nav_source"] == "sheet"
        assert codes_of(out) == ["NFO_ALLOTMENT_NAV"]
        assert out.loc[0, "units"] == units_for("BUY", 10000, 10.0, d("2024-01-10"), cfg)
    finally:
        conn.close()


def test_a_ten_rupee_nav_inside_the_history_is_still_a_typo(conn, cfg) -> None:
    out = derive([txn(KEY, d("2024-01-09"), "BUY", -10000, 10.0, 2)], conn, cfg)
    assert out.loc[0, "nav_source"] == "amfi_replaced" and codes_of(out) == ["NAV_REPLACED"]


def test_blank_sheet_nav_on_a_saturday_uses_the_monday_nav(conn, cfg) -> None:
    out = derive([txn(KEY, d("2024-01-13"), "BUY", -10000, None, 2)], conn, cfg)  # Saturday
    assert out.loc[0, "nav_source"] == "amfi" and out.loc[0, "nav_used"] == 105.0
    assert codes_of(out) == ["NAV_FILLED"]
    assert SEVERITY["NAV_FILLED"] == "INFO"


def test_blank_nav_with_no_later_nav_is_missing(conn, cfg) -> None:
    out = derive([txn(KEY, d("2025-01-06"), "BUY", -10000, None, 2)], conn, cfg)
    assert out.loc[0, "nav_source"] == "missing" and pd.isna(out.loc[0, "units"])
    assert codes_of(out) == ["NAV_MISSING"]


def test_no_matched_scheme_is_missing_even_with_a_sheet_nav(conn, cfg) -> None:
    out = derive([txn(KEY, d("2024-01-09"), "BUY", -10000, 101.0, 2)], conn, cfg,
                 codes={KEY: None})  # fmt: skip
    assert pd.isna(out.loc[0, "units"]) and codes_of(out) == ["NAV_MISSING"]


def test_valuation_rows_carry_no_units_and_are_never_checked(conn, cfg) -> None:
    out = derive([txn(KEY, d("2024-01-15"), "VALUATION", 10500, 999.0, 2)], conn, cfg)
    assert out.loc[0, "units"] == 0.0 and out.loc[0, "nav_source"] == "sheet"
    assert codes_of(out) == []


def test_rows_without_type_or_date_are_skipped_silently(conn, cfg) -> None:
    out = derive([txn(KEY, None, "BUY", -100, 101.0, 2), txn(KEY, d("2024-01-09"), None, None, None, 3)],
                 conn, cfg)  # fmt: skip
    assert list(out["units"]) == [0.0, 0.0] and codes_of(out) == []


# ----------------------------------------------------------- offline, purity, severities
def test_offline_cold_cache_raises_and_never_downloads(tmp_path, monkeypatch, cfg) -> None:
    from refdata.db import connect

    def no_network(self, code):  # pragma: no cover - must not run
        raise AssertionError("network call attempted in offline mode")

    monkeypatch.setattr(navs_module.MfapiSource, "fetch_history", no_network)
    cold = connect(tmp_path / "cold.db")
    try:
        with pytest.raises(ModelError, match="no cached NAV history"):
            derive([txn(KEY, d("2024-01-09"), "BUY", -10000, 101.0, 2)],
                   cold, model_settings(offline=True))  # fmt: skip
    finally:
        cold.close()


def test_derive_units_never_modifies_its_input(conn, cfg) -> None:
    clean = frame([txn(KEY, d("2024-01-09"), "BUY", -10000, 101.0, 2)])
    before = clean.copy()
    derive_units(clean, {KEY: CODE}, conn, cfg)
    pd.testing.assert_frame_equal(clean, before)


def test_navbook_latest_date_reads_the_cache_only(conn) -> None:
    assert NavBook(conn).latest_date([CODE]) == date(2024, 1, 15)
    assert NavBook(conn).latest_date([]) is None


def test_every_warning_code_has_a_severity() -> None:
    assert set(SEVERITY.values()) <= {"INFO", "WARNING", "ERROR"}
    assert {"NAV_MISSING"} <= {c for c, s in SEVERITY.items() if s == "ERROR"}
