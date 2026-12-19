"""The L4 portfolio model: :func:`build_portfolio` and the :class:`PortfolioModel` result.

Pipeline: validated transactions -> limit to the as-on date -> units -> FIFO lots and sales
-> holdings (value, cost, gains, reconciliation) -> totals. Cash flows and series are methods.

As-on modes (``as_on``): ``"sheet"`` (the latest VALUATION date in the ledger), ``"latest"``
(the newest cached NAV date of the matched schemes; values use the user-entered current NAVs,
see :mod:`core.holdings`), or a date (historical valuation with AMFI NAVs).
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import date
from typing import Any

import pandas as pd

from core.cashflows import fund_cashflows, portfolio_cashflows
from core.current_nav import current_navs
from core.holdings import build_holdings
from core.lots import run_lots
from core.models import ModelError, ModelWarning
from core.navbook import NavBook
from core.units import derive_units
from core.utils import get_logger, load_config, to_date

_log = get_logger(__name__)
LOT_COLUMNS = ["lot_id", "fund_key", "open_date", "units", "cost", "nav", "source",
               "remaining_units", "remaining_cost"]  # fmt: skip
SALE_COLUMNS = ["fund_key", "lot_id", "open_date", "sale_date", "units", "cost", "proceeds",
                "gain", "holding_days", "kind"]  # fmt: skip
WARNING_COLUMNS = ["code", "severity", "fund_key", "message"]


def model_settings(offline: bool = False) -> dict[str, Any]:
    """The ``model`` block of settings.yaml, with dates parsed and ``offline`` set."""
    cfg = dict(load_config("settings")["model"])
    cfg["stamp_duty_from"] = to_date(cfg["stamp_duty_from"])
    cfg["nav_window_days"] = int(load_config("settings")["matching"]["nav_window_days"])
    cfg["offline"] = bool(offline)
    return cfg


@dataclass
class PortfolioModel:
    """Everything later layers need. Build with :func:`build_portfolio`; do not mutate."""

    as_on: date
    as_on_mode: str
    transactions: pd.DataFrame
    lots_df: pd.DataFrame
    sales_df: pd.DataFrame
    holdings: pd.DataFrame
    warnings: list[ModelWarning]
    warnings_df: pd.DataFrame
    notes: list[str]
    totals: dict[str, Any]
    events_df: pd.DataFrame
    histories: dict[str, pd.DataFrame] = field(default_factory=dict)
    settings: dict[str, Any] = field(default_factory=dict)

    def cashflows(self, fund_key: str | None = None) -> list[tuple[date, float]]:
        """Fund flows with its terminal value (``fund_key``), or the portfolio's external flows."""
        if fund_key is None:
            return portfolio_cashflows(self)
        return fund_cashflows(fund_key, self)

    def series(self, fund_key: str | None = None) -> pd.DataFrame:
        """Holding series for ``fund_key``, or the portfolio series."""
        from core.timeseries import holding_series, portfolio_series

        return portfolio_series(self) if fund_key is None else holding_series(self, fund_key)


def _resolve_as_on(
    as_on: Any, sheet_day: date, codes: list[str], book: NavBook
) -> tuple[str, date]:
    if isinstance(as_on, str) and as_on.lower() == "sheet":
        return "sheet", sheet_day
    if isinstance(as_on, str) and as_on.lower() == "latest":
        newest = book.latest_date(codes)
        return "latest", max(newest, sheet_day) if newest else sheet_day
    day = to_date(as_on)
    if day is None:
        raise ModelError(f"as_on must be 'sheet', 'latest' or a date, not {as_on!r}")
    return "date", day


def build_portfolio(
    validation_result: Any,
    matches_df: pd.DataFrame,
    db: Any = None,
    as_on: Any = "latest",
    offline: bool = False,
    cfg: dict[str, Any] | None = None,
    current_navs_path: Any = None,
) -> PortfolioModel:
    """Build the portfolio model from an L2 result and L3 matches.

    ``matches_df`` is the L3 match table (fund_key, status, code, scheme_name, plan, option).
    Only MATCHED codes are used. ``db`` is the L3 cache connection; with ``offline=True`` no
    network call is made and a missing cached scheme raises :class:`ModelError`.
    Never modifies its inputs.
    """
    from refdata.navs import prefetch

    settings = dict(cfg) if cfg is not None else model_settings(offline)
    settings["offline"] = bool(offline)
    clean = validation_result.clean_transactions.copy()
    notes: list[str] = []
    matches = matches_df.copy() if matches_df is not None else pd.DataFrame()
    codes = _matched_codes(matches, clean)
    book = NavBook(db, offline=offline)

    if not offline and db is not None:
        stats = prefetch(sorted({c for c in codes.values() if c}), db)
        notes.append(f"NAV cache: {len(stats['downloaded'])} scheme(s) downloaded, "
                     f"{len(stats['failed'])} failed.")  # fmt: skip

    valuation_days = [
        d
        for d, t in zip(clean["date"], clean["type"], strict=True)
        if t == "VALUATION" and d is not None
    ]
    all_days = [d for d in clean["date"] if d is not None]
    sheet_day = max(valuation_days or all_days) if (valuation_days or all_days) else None
    mode, day = _resolve_as_on(as_on, sheet_day, [c for c in codes.values() if c], book)
    settings["as_on_mode"] = mode

    keep = [d is None or d <= day for d in clean["date"]]
    later = int((~pd.Series(keep)).sum())
    txns = clean[keep].reset_index(drop=True)
    undated = int(txns["date"].isna().sum())
    notes.append(f"As-on {day.isoformat()} ({_mode_text(mode)}).")
    if later:
        notes.append(f"{later} transaction(s) dated after the as-on date were excluded.")
    if undated:
        notes.append(f"{undated} row(s) without a date are kept but cannot be placed.")

    current = current_navs(txns, current_navs_path)
    units_df = derive_units(txns, codes, db, settings)
    txn_warnings = list(units_df.attrs.get("warnings", []))
    units_df.attrs = {}  # pandas deep-copies attrs on every operation; keep the frame lean
    run = run_lots(units_df, settings)
    schemes = _schemes(db)
    holdings, holding_warnings = build_holdings(
        units_df, run.lots, run.sales, validation_result.links, validation_result.funds_meta,
        matches, schemes, db, day, settings, current_navs=current,
        extra_warnings=txn_warnings + run.warnings,
    )  # fmt: skip
    warnings = txn_warnings + run.warnings + holding_warnings
    histories = {
        str(r["fund_key"]): book.history(codes[str(r["fund_key"])])
        for _, r in holdings.iterrows()
        if r["value_source"] == "model" and codes.get(str(r["fund_key"]))
    }
    totals = _totals(holdings, units_df, day)
    notes.extend(_mode_notes(mode, holdings))
    return PortfolioModel(
        as_on=day, as_on_mode=mode, transactions=units_df, lots_df=_frame(run.lots, LOT_COLUMNS),
        sales_df=_frame(run.sales, SALE_COLUMNS), holdings=holdings, warnings=warnings,
        warnings_df=_warnings_frame(warnings), notes=notes, totals=totals,
        events_df=run.events, histories=histories, settings=settings,
    )  # fmt: skip


def _mode_text(mode: str) -> str:
    return {"sheet": "the sheet's valuation date",
            "latest": "latest NAV; values use the NAVs you entered",
            "date": "historical valuation with AMFI NAVs"}[mode]  # fmt: skip


def _mode_notes(mode: str, holdings: pd.DataFrame) -> list[str]:
    if mode != "latest":
        return []
    return (
        "Valued at the latest NAV date, but with your entered current NAVs. Transactions "
        "after the sheet's as-on date are unknown."
    )


def _matched_codes(matches: pd.DataFrame, clean: pd.DataFrame) -> dict[str, str | None]:
    out: dict[str, str | None] = {str(k): None for k in clean["fund_key"].unique()}
    if matches.empty:
        return out
    for rec in matches.to_dict("records"):
        key = str(rec["fund_key"])
        code = rec.get("code")
        if rec.get("status") == "MATCHED" and isinstance(code, str) and code:
            out[key] = code
    return out


def _schemes(db: Any) -> pd.DataFrame | None:
    if db is None:
        return None
    return pd.read_sql_query("SELECT code, amc, sebi_category, asset_class FROM schemes", db)


def _frame(items: list, columns: list[str]) -> pd.DataFrame:
    rows = [asdict(x) for x in items]
    return pd.DataFrame(rows, columns=columns)


def _warnings_frame(warnings: list[ModelWarning]) -> pd.DataFrame:
    rows = [{"code": w.code, "severity": w.severity, "fund_key": w.fund_key, "message": w.message}
            for w in warnings]  # fmt: skip
    return pd.DataFrame(rows, columns=WARNING_COLUMNS)


def _totals(holdings: pd.DataFrame, units_df: pd.DataFrame, day: date) -> dict[str, Any]:
    live = units_df[units_df["type"].notna() & units_df["date"].notna()]

    def gross(kind: str) -> float:
        return float(live.loc[live["type"] == kind, "amount"].abs().sum())

    value = holdings["current_value"].dropna()
    external_invested = gross("BUY")
    external_withdrawn = gross("REDEEM")
    current = float(value.sum())
    return {
        "invested_gross": float(holdings["invested_gross"].sum()),
        "external_invested": external_invested,
        "withdrawn_gross": float(holdings["withdrawn_gross"].sum()),
        "external_withdrawn": external_withdrawn,
        "switched_in": float(holdings["switched_in"].sum()),
        "switched_out": float(holdings["switched_out"].sum()),
        "current_value": current,
        "cost_of_holding": float(holdings["cost_of_holding"].fillna(0.0).sum()),
        "unrealised": float(holdings["unrealised_gain"].fillna(0.0).sum()),
        "realised": float(holdings["realised_gain"].fillna(0.0).sum()),
        "total_gain": float(holdings["total_gain"].fillna(0.0).sum()),
        "total_gain_external": current + external_withdrawn - external_invested,
        "n_active": int((holdings["status"] == "ACTIVE").sum()),
        "n_exited": int((holdings["status"] == "EXITED").sum()),
        "n_sheet_valued": int((holdings["value_source"] == "sheet").sum()),
        "n_missing_value": int((holdings["value_source"] == "missing").sum()),
        "as_on": day.isoformat(),
    }
