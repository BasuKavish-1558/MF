"""L4 end to end on the synthetic fixture (tests/fixtures/l4_fixture.py).

Expectations are written by the fixture's own loop, not by core. Also: identities, portfolio
totals, as-on modes, offline behaviour, determinism and the L4 import guards.
"""

from __future__ import annotations

import ast
import copy
from pathlib import Path

import pandas as pd
import pytest

import refdata.navs as navs_module
from core.cashflows import fund_cashflows
from core.model import build_portfolio
from core.models import ModelError
from core.timeseries import portfolio_series
from ingest.pipeline import ingest
from quality.overrides import set_decision
from quality.run import validate
from refdata.db import connect
from tests.fixtures.l4_fixture import build_l4
from tests.l4_helpers import d

ROOT = Path(__file__).resolve().parents[1]
UNITS_TOL, MONEY_TOL = 0.001, 0.01


@pytest.fixture(scope="module")
def l4(tmp_path_factory: pytest.TempPathFactory) -> dict:
    base = tmp_path_factory.mktemp("l4fixture")
    return build_l4(base / "wb", base / "cache.db")


@pytest.fixture(scope="module")
def clean_result(l4: dict, tmp_path_factory: pytest.TempPathFactory):
    ov = tmp_path_factory.mktemp("l4ov") / "ov.json"
    return validate(ingest(l4["path"]), overrides_path=ov)


@pytest.fixture(scope="module")
def db(l4: dict):
    conn = connect(l4["db_path"])
    yield conn
    conn.close()


@pytest.fixture(scope="module")
def model(clean_result, l4: dict, db, tmp_path_factory: pytest.TempPathFactory):
    cn = tmp_path_factory.mktemp("l4cn") / "cn.json"
    return build_portfolio(clean_result, l4["matches"], db=db, as_on="sheet", offline=True,
                           current_navs_path=cn)  # fmt: skip


def _row(model, key: str) -> pd.Series:
    return model.holdings.set_index("fund_key").loc[key]


def _keys(l4: dict) -> list[str]:
    return list(l4["expected"])


# --------------------------------------------------------------- per-fund expectations
def test_every_fund_matches_the_expectation_table(model, l4: dict) -> None:
    for key, exp in l4["expected"].items():
        row = _row(model, key)
        assert row["value_source"] == exp["value_source"], key
        assert row["status"] == exp["status"], key
        assert (row["n_lots"], row["n_sales"]) == (exp["n_lots"], exp["n_sales"]), key
        got_warn = set(filter(None, str(row["warnings"]).split(", ")))
        assert got_warn == exp["warnings"], key
        if exp["units_held"] is None:
            assert pd.isna(row["units_held"]), key
        else:
            assert row["units_held"] == pytest.approx(exp["units_held"], abs=UNITS_TOL), key
            assert row["cost_of_holding"] == pytest.approx(exp["cost_of_holding"], abs=MONEY_TOL), (
                key
            )
            assert row["realised_gain"] == pytest.approx(exp["realised_gain"], abs=MONEY_TOL), key
        assert row["current_value"] == pytest.approx(exp["current_value"], abs=MONEY_TOL), key
        if "written_off_units" in exp:
            assert row["written_off_units"] == pytest.approx(
                exp["written_off_units"], abs=UNITS_TOL
            )


def test_the_dust_case_writes_off_the_residue(model, l4: dict) -> None:
    key = next(k for k in _keys(l4) if k.startswith("charlie"))
    row = _row(model, key)
    assert row["units_held"] == 0 and row["status"] == "EXITED"
    assert 0 < row["written_off_units"] < 1.0  # the 0.04% residue, in units
    assert row["written_off_cost"] >= 0


# ---------------------------------------------------------------------- identities
def test_units_identity_for_every_modelled_fund(model) -> None:
    tx = model.transactions
    for _, row in model.holdings[model.holdings["value_source"] == "model"].iterrows():
        units = tx[(tx["fund_key"] == row["fund_key"]) & tx["units"].notna()]["units"].sum()
        expected = units + row["clipped_units"] - row["written_off_units"]
        assert row["units_held"] == pytest.approx(expected, abs=UNITS_TOL), row["fund_key"]


def test_gain_identities_for_every_modelled_fund(model) -> None:
    for _, row in model.holdings[model.holdings["value_source"] == "model"].iterrows():
        total = row["realised_gain"] + row["unrealised_gain"] - row["written_off_cost"]
        assert row["total_gain"] == pytest.approx(total, abs=MONEY_TOL), row["fund_key"]
        back = row["invested_gross"] - row["withdrawn_gross"] + row["total_gain"]
        assert back == pytest.approx(row["current_value"], abs=MONEY_TOL), row["fund_key"]


def test_sale_and_cost_identity_for_every_modelled_fund(model) -> None:
    for _, row in model.holdings[model.holdings["value_source"] == "model"].iterrows():
        key = row["fund_key"]
        sale_cost = model.sales_df.loc[model.sales_df["fund_key"] == key, "cost"].sum()
        assert sale_cost + row["cost_of_holding"] + row["written_off_cost"] == pytest.approx(
            row["invested_gross"], abs=MONEY_TOL), key  # fmt: skip


def test_cash_flows_sum_to_total_gain_for_every_fund(model, l4: dict) -> None:
    for key in _keys(l4):
        flows = fund_cashflows(key, model)
        assert sum(a for _, a in flows) == pytest.approx(
            _row(model, key)["total_gain"], abs=MONEY_TOL
        ), key


def test_portfolio_totals_and_switch_mismatch(model, clean_result) -> None:
    live = clean_result.clean_transactions
    external_invested = live.loc[live["type"] == "BUY", "amount"].abs().sum()
    assert model.totals["external_invested"] == pytest.approx(external_invested, abs=MONEY_TOL)
    h = model.holdings
    assert h["total_gain"].sum() - model.totals["total_gain_external"] == pytest.approx(
        model.totals["switched_out"] - model.totals["switched_in"], abs=MONEY_TOL
    )
    assert model.totals["n_exited"] == 2 and model.totals["n_sheet_valued"] == 1  # fmt: skip


def test_the_switch_pair_is_internal_to_the_portfolio_flows(model) -> None:
    ext = model.cashflows()
    assert sum(a for _, a in ext[:-1] if a < 0) == pytest.approx(
        -model.totals["external_invested"], abs=MONEY_TOL
    )


# ------------------------------------------------------------------------- warnings
def test_warnings_frame_matches_the_expectation_table(model, l4: dict) -> None:
    expected = {(k, w) for k, e in l4["expected"].items() for w in e["warnings"]}
    got = set(zip(model.warnings_df["fund_key"], model.warnings_df["code"], strict=True))
    assert got == expected
    assert set(model.warnings_df["severity"]) <= {"INFO", "WARNING", "ERROR"}


def test_no_warning_text_leaks_a_credential_string(model) -> None:
    text = " ".join(model.warnings_df["message"]).lower()
    assert "password" not in text and "otp" not in text and "pin" not in text.split()


# ---------------------------------------------------------------------- as-on modes
def test_as_on_before_a_redemption_excludes_it_and_counts_it(
    clean_result, l4, db, tmp_path
) -> None:
    m = build_portfolio(clean_result, l4["matches"], db=db, as_on=d("2022-08-31"), offline=True,
                        current_navs_path=tmp_path / "cn.json")  # fmt: skip
    later = int((clean_result.clean_transactions["date"] > d("2022-08-31")).sum())
    assert any("dated after the as-on date" in n for n in m.notes)
    assert later > 0 and m.transactions["date"].max() <= d("2022-08-31")
    hotel = next(k for k in _keys(l4) if k.startswith("hotel"))
    assert _row(m, hotel)["status"] == "ACTIVE"  # the redemption is not yet known


def test_latest_mode_values_with_the_entered_navs_and_flags_staleness(
    clean_result, l4, db, tmp_path
) -> None:
    m = build_portfolio(clean_result, l4["matches"], db=db, as_on="latest", offline=True,
                        current_navs_path=tmp_path / "cn.json")  # fmt: skip
    assert m.as_on_mode == "latest" and m.as_on > d("2025-03-03")
    active = m.holdings[(m.holdings["value_source"] == "model") & (m.holdings["units_held"] > 0)]
    assert active["current_value"].notna().all()
    assert set(active["nav_source"]) == {"workbook"}  # the NAVs the user typed
    assert active["warnings"].str.contains("STALE_NAV").all()


def test_an_unknown_as_on_mode_is_refused(clean_result, l4, db) -> None:
    from core.models import ModelError as Err

    with pytest.raises(Err):
        build_portfolio(clean_result, l4["matches"], db=db, as_on="tomorrow", offline=True)


# --------------------------------------------------------------- series & cash flows
def test_portfolio_series_last_row_equals_the_holdings_value(model) -> None:
    s = portfolio_series(model)
    modelled = model.holdings[model.holdings["value_source"] == "model"]
    assert s["value"].iloc[-1] == pytest.approx(modelled["current_value"].sum(), abs=MONEY_TOL)
    assert s["date"].iloc[-1] == model.as_on
    first = min(model.transactions["date"])
    assert s["date"].iloc[0] == first
    assert not s["value"].isna().any() and not s["external_invested_cum"].isna().any()


def test_portfolio_series_is_fast_on_the_fixture(model) -> None:
    import time

    started = time.perf_counter()
    portfolio_series(model)
    assert time.perf_counter() - started < 3.0


# ------------------------------------------------------------- acceptance properties
def test_building_twice_gives_identical_frames(clean_result, l4, db, tmp_path) -> None:
    a = build_portfolio(clean_result, l4["matches"], db=db, as_on="sheet", offline=True,
                        current_navs_path=tmp_path / "cn.json")  # fmt: skip
    b = build_portfolio(clean_result, l4["matches"], db=db, as_on="sheet", offline=True,
                        current_navs_path=tmp_path / "cn.json")  # fmt: skip
    pd.testing.assert_frame_equal(a.holdings, b.holdings)
    pd.testing.assert_frame_equal(a.lots_df, b.lots_df)
    pd.testing.assert_frame_equal(a.sales_df, b.sales_df)
    pd.testing.assert_frame_equal(portfolio_series(a), portfolio_series(b))


def test_inputs_are_not_modified(clean_result, l4, db, tmp_path) -> None:
    before = copy.deepcopy(clean_result.clean_transactions)
    matches_before = l4["matches"].copy()
    build_portfolio(clean_result, l4["matches"], db=db, as_on="sheet", offline=True,
                    current_navs_path=tmp_path / "cn.json")  # fmt: skip
    pd.testing.assert_frame_equal(clean_result.clean_transactions, before)
    pd.testing.assert_frame_equal(l4["matches"], matches_before)


def test_offline_with_a_cold_cache_fails_clearly_and_never_downloads(
    clean_result, l4, tmp_path, monkeypatch
) -> None:
    def no_network(self, code):  # pragma: no cover - must not run
        raise AssertionError("network call attempted in offline mode")

    monkeypatch.setattr(navs_module.MfapiSource, "fetch_history", no_network)
    cold = connect(tmp_path / "cold.db")
    try:
        with pytest.raises(ModelError, match="no cached NAV history"):
            build_portfolio(clean_result, l4["matches"], db=cold, as_on="sheet", offline=True,
                            current_navs_path=tmp_path / "cn.json")  # fmt: skip
    finally:
        cold.close()


def test_accepting_the_duplicate_removes_the_unit_gap(l4, tmp_path, db) -> None:
    ov = tmp_path / "ov.json"
    first = validate(ingest(l4["path"]), overrides_path=ov)
    dup = next(i for i in first.issues if i.code in ("DUPLICATE_TXN", "SAME_DAY_MULTIPLE"))
    set_decision(ov, dup.issue_id, "accept")
    second = validate(ingest(l4["path"]), overrides_path=ov)
    m = build_portfolio(second, l4["matches"], db=db, as_on="sheet", offline=True,
                        current_navs_path=tmp_path / "cn.json")  # fmt: skip
    india = next(k for k in _keys(l4) if k.startswith("india"))
    assert _row(m, india)["warnings"] == "" or pd.isna(_row(m, india)["warnings"])
    assert _row(m, india)["units_held"] == pytest.approx(142.307, abs=UNITS_TOL)


# ------------------------------------------------------------------------- guards
def _imports(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    out: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            out.update(a.name.split(".")[0] for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            out.add(node.module.split(".")[0])
    return out


L4_MODULES = ["models", "navbook", "units", "lots", "holdings", "cashflows", "timeseries",
              "model"]  # fmt: skip


@pytest.mark.parametrize("name", L4_MODULES)
def test_l4_modules_import_no_presentation_or_later_layers(name: str) -> None:
    forbidden = {"streamlit", "analytics", "ai", "app", "export"}
    assert not (_imports(ROOT / "core" / f"{name}.py") & forbidden), name


def test_core_utils_does_not_import_the_new_modules() -> None:
    assert not (_imports(ROOT / "core" / "utils.py") & set(L4_MODULES))


def test_model_settings_agree_with_the_top_level_stamp_duty() -> None:
    from core.utils import load_config

    top = load_config("settings")
    model = top["model"]
    assert model["stamp_duty_rate"] == top["stamp_duty_rate"]
    assert model["stamp_duty_from"] == str(top["stamp_duty_start"])
