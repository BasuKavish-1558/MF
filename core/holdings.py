"""One row per holding (L4): identity, units, cost, cash flows, value, gains, reconciliation.

Valuation NAV by as-on mode (``cfg["as_on_mode"]``):
- ``sheet``: the NAV typed on the holding's latest VALUATION row (the sheet as it stands); if
  the holding has none, the AMFI NAV on or before the as-on date (``amfi_history``);
- ``latest``: the user-entered current NAV (manual store, else the workbook VALUATION NAV);
  a holding without one is ``missing`` (no value) with NO_CURRENT_NAV. AMFI's newest NAV is
  never used as a current value (hard rule 6);
- a date: the AMFI NAV on or before that date (``amfi_history``): a historical valuation.

A holding without a MATCHED code, or with a transaction whose NAV is missing, is not modelled:
its value is the sheet's VALUATION amount (``value_source`` "sheet") and it is excluded from
the time series.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from datetime import date, timedelta
from typing import Any

import numpy as np
import pandas as pd

from core.models import PURCHASE_TYPES, REDEMPTION_TYPES, Lot, ModelWarning, Sale, warning
from core.navbook import NavBook
from core.units import positive_number
from core.utils import to_date
from core.valuation import current_value

HOLDING_COLUMNS = [
    "fund_key",
    "name",
    "short_name",
    "code",
    "scheme_name",
    "amc",
    "sebi_category",
    "asset_class",
    "user_category",
    "plan",
    "option",
    "account",
    "folio",
    "mode",
    "sip_amount",
    "sip_day",
    "status",
    "sip_active",
    "first_date",
    "last_txn_date",
    "units_held",
    "avg_cost_nav",
    "cost_of_holding",
    "invested_gross",
    "external_invested",
    "withdrawn_gross",
    "switched_in",
    "switched_out",
    "nav_as_on",
    "nav_date",
    "nav_source",
    "current_value",
    "unrealised_gain",
    "realised_gain",
    "total_gain",
    "abs_return_pct",
    "sheet_value",
    "sheet_nav",
    "implied_units",
    "unit_gap_pct",
    "written_off_units",
    "written_off_cost",
    "clipped_units",
    "n_lots",
    "n_sales",
    "value_source",
    "warnings",
    "exit_load_text",
    "sip_start",
]
SIP_ACTIVE_DAYS = 45


def _as_map(df: pd.DataFrame | None, key: str) -> dict[str, dict[str, Any]]:
    if df is None or df.empty:
        return {}
    return {str(r[key]): r for r in df.to_dict("records")}


def _summary_row(funds_meta: pd.DataFrame | None, src_row: Any) -> dict[str, Any]:
    if funds_meta is None or src_row is None or pd.isna(src_row):
        return {}
    hit = funds_meta[funds_meta["src_row"] == int(src_row)]
    return hit.iloc[0].to_dict() if len(hit) else {}


def _text(value: Any) -> str | None:
    return None if value is None or (isinstance(value, float) and math.isnan(value)) else str(value)


def _sum_abs(rows: list[dict[str, Any]], types: tuple[str, ...]) -> float:
    return float(sum(abs(float(r["amount"])) for r in rows if r["type"] in types))


def build_holdings(
    txns: pd.DataFrame,
    lots: list[Lot],
    sales: list[Sale],
    links: pd.DataFrame | None,
    funds_meta: pd.DataFrame | None,
    matches: pd.DataFrame,
    schemes: pd.DataFrame | None,
    db: Any,
    as_on: date,
    cfg: Mapping[str, Any],
    current_navs: pd.DataFrame | None = None,
    extra_warnings: list[ModelWarning] | None = None,
) -> tuple[pd.DataFrame, list[ModelWarning]]:
    """One row per fund_key (ledger order), ``HOLDING_COLUMNS``, plus holdings-level warnings.

    ``txns`` must already be units-derived and limited to dates on or before ``as_on``.
    ``extra_warnings`` (transaction and lot warnings) only feed the ``warnings`` column.
    """
    book = NavBook(db, offline=bool(cfg.get("offline", False)))
    dec = int(cfg["unit_decimals"])
    tol = float(cfg["unit_recon_tol"])
    stale_days = int(cfg["stale_nav_business_days"])
    mode = str(cfg["as_on_mode"])
    match_map = _as_map(matches, "fund_key")
    link_map = _as_map(links, "fund_key") if links is not None else {}
    scheme_map = _as_map(schemes, "code") if schemes is not None else {}
    cn_map = _as_map(current_navs, "fund_key") if current_navs is not None else {}
    warnings: list[ModelWarning] = []
    rows: list[dict[str, Any]] = []
    extra = extra_warnings or []

    groups = {str(k): g for k, g in txns.groupby("fund_key", sort=False)}
    for key, frame in groups.items():
        recs = frame.to_dict("records")
        live = [r for r in recs if r["type"] is not None and r["date"] is not None]
        own_lots = [lot for lot in lots if lot.fund_key == key]
        own_sales = [s for s in sales if s.fund_key == key]
        match = match_map.get(key, {})
        code = match.get("code") if match.get("status") == "MATCHED" else None
        code = None if code is None or (isinstance(code, float) and math.isnan(code)) else str(code)
        unusable = [
            r
            for r in live
            if r["type"] in (*PURCHASE_TYPES, *REDEMPTION_TYPES) and pd.isna(r["units"])
        ]
        model = code is not None and not unusable

        units_held = cost_hold = implied = None
        out_warn: list[ModelWarning] = []
        sheet = [r for r in live if r["type"] == "VALUATION"]
        vrow = max(sheet, key=lambda r: int(r["src_row"])) if sheet else None
        sheet_value = None if vrow is None or pd.isna(vrow["amount"]) else float(vrow["amount"])
        sheet_nav = None if vrow is None else positive_number(vrow["nav"])
        sheet_date = None if vrow is None else vrow["date"]

        invested = _sum_abs(live, PURCHASE_TYPES)
        external = _sum_abs(live, ("BUY",))
        withdrawn = _sum_abs(live, REDEMPTION_TYPES)
        sw_in = _sum_abs(live, ("SWITCH_IN",))
        sw_out = _sum_abs(live, ("SWITCH_OUT",))
        buys = [r["date"] for r in live if r["type"] == "BUY"]
        dates = [r["date"] for r in live]
        meta = _summary_row(funds_meta, link_map.get(key, {}).get("summary_src_row"))
        sc = scheme_map.get(code, {}) if code else {}

        nav_val = nav_date = nav_src = None
        value = None
        value_source = "missing"
        realised = written_units = written_cost = clipped = unit_gap = None
        if model:
            units_held = round(sum(lot.remaining_units for lot in own_lots), dec)
            cost_hold = sum(lot.remaining_cost for lot in own_lots)
            realised = sum(s.gain for s in own_sales)
            written_units = round(
                sum(l.units for l in own_lots) - sum(s.units for s in own_sales) - units_held, dec
            )
            written_cost = (
                sum(l.cost for l in own_lots) - sum(s.cost for s in own_sales) - cost_hold
            )
            requested = -sum(
                float(r["units"])
                for r in live
                if r["type"] in REDEMPTION_TYPES and pd.notna(r["units"])
            )
            clipped = round(requested - sum(s.units for s in own_sales), dec)
            if mode == "sheet":
                if sheet_nav is not None and sheet_date is not None:
                    nav_val, nav_date, nav_src = sheet_nav, sheet_date, "workbook"
                else:
                    ref = book.nav(code, as_on, cfg["valuation_nav_policy"])
                    nav_val, nav_date, nav_src = (
                        (ref[1], ref[0], "amfi_history") if ref else (None, None, None)
                    )
            elif mode == "latest":
                cn = cn_map.get(key)
                if cn is not None and positive_number(cn.get("current_nav")) is not None:
                    nav_val, nav_date, nav_src = (
                        float(cn["current_nav"]),
                        to_date(cn["nav_as_of"]),
                        cn["nav_source"],
                    )
            else:
                ref = book.nav(code, as_on, cfg["valuation_nav_policy"])
                nav_val, nav_date, nav_src = (
                    (ref[1], ref[0], "amfi_history") if ref else (None, None, None)
                )
            if abs(units_held) < 1e-9:
                value, value_source = 0.0, "model"
            elif nav_val is None:
                value_source = "missing"
                out_warn.append(
                    warning(
                        "NO_CURRENT_NAV",
                        key,
                        "No NAV to value the units held; enter a current NAV.",
                    )
                )
            else:
                value, value_source = current_value(units_held, nav_val), "model"
                if nav_date is not None and np.busday_count(nav_date, as_on) > stale_days:
                    out_warn.append(
                        warning(
                            "STALE_NAV",
                            key,
                            f"Valued at a NAV of {nav_date.isoformat()}, more than {stale_days} "
                            f"business days before {as_on.isoformat()}.",
                            nav_date=nav_date.isoformat(),
                        )
                    )
            if sheet_value is not None and sheet_value > 0:
                if sheet_nav is not None:
                    implied = sheet_value / sheet_nav
                else:
                    ref = book.nav(code, sheet_date or as_on, cfg["valuation_nav_policy"])
                    implied = sheet_value / ref[1] if ref else None
                if implied:
                    unit_gap = (units_held - implied) / implied
                    if abs(unit_gap) > tol:
                        out_warn.append(_gap_warning(key, units_held, implied, nav_val, unit_gap))
        else:
            if sheet_value is not None:
                value, value_source = sheet_value, "sheet"
            if code is None and sheet_value is not None:
                out_warn.append(
                    warning(
                        "UNMATCHED_VALUED_FROM_SHEET",
                        key,
                        f"No scheme identified; valued at the sheet amount {sheet_value:,.2f}.",
                    )
                )
        total = None if value is None else value + withdrawn - invested
        active_units = (units_held or 0.0) > 1e-9 or (value or 0.0) > 0
        name = (
            _text(frame["fund_name_raw"].dropna().iloc[0])
            if frame["fund_name_raw"].notna().any()
            else key
        )
        folio = frame["folio"].dropna()
        sip_amount = meta.get("sip_amount")
        sip_amount = float(sip_amount) if positive_number(sip_amount) is not None else None
        last_buy = max(buys) if buys else None
        rows.append(
            {
                "fund_key": key,
                "name": name,
                "short_name": name if len(name) <= 40 else name[:39] + "…",
                "code": code,
                "scheme_name": _text(match.get("scheme_name")),
                "amc": _text(sc.get("amc")),
                "sebi_category": _text(sc.get("sebi_category")),
                "asset_class": _text(sc.get("asset_class")),
                "user_category": _text(meta.get("category")),
                "plan": _text(match.get("plan")),
                "option": _text(match.get("option")),
                "account": _text(meta.get("agent")),
                "folio": _text(folio.iloc[0]) if len(folio) else None,
                "mode": None
                if funds_meta is None
                else (
                    "LUMPSUM"
                    if _text(meta.get("mode")) == "LUMPSUM" or not (sip_amount and sip_amount > 0)
                    else "SIP"
                ),
                "sip_amount": sip_amount,
                "sip_day": _text(meta.get("sip_day")),
                "status": "ACTIVE" if active_units else "EXITED",
                "sip_active": bool(
                    last_buy and last_buy >= as_on - timedelta(days=SIP_ACTIVE_DAYS)
                ),
                "first_date": min(dates) if dates else None,
                "last_txn_date": max(dates) if dates else None,
                "units_held": units_held,
                "avg_cost_nav": (cost_hold / units_held) if units_held else None,
                "cost_of_holding": cost_hold,
                "invested_gross": invested,
                "external_invested": external,
                "withdrawn_gross": withdrawn,
                "switched_in": sw_in,
                "switched_out": sw_out,
                "nav_as_on": nav_val,
                "nav_date": nav_date,
                "nav_source": nav_src,
                "current_value": value,
                "unrealised_gain": None
                if value is None or cost_hold is None
                else value - cost_hold,
                "realised_gain": realised,
                "total_gain": total,
                "abs_return_pct": None if total is None or invested <= 0 else total / invested,
                "sheet_value": sheet_value,
                "sheet_nav": sheet_nav,
                "implied_units": implied,
                "unit_gap_pct": unit_gap,
                "written_off_units": written_units,
                "written_off_cost": written_cost,
                "clipped_units": clipped,
                "n_lots": len(own_lots),
                "n_sales": len(own_sales),
                "value_source": value_source,
                "warnings": ", ".join(
                    dict.fromkeys(w.code for w in [*extra, *out_warn] if w.fund_key == key)
                ),
                "exit_load_text": _text(meta.get("exit_load_text")),
                "sip_start": to_date(meta.get("start_date")),
            }
        )
        warnings.extend(out_warn)
    df = pd.DataFrame(rows, columns=HOLDING_COLUMNS)
    return df, warnings


def _gap_warning(
    key: str, units: float, implied: float, nav: float | None, gap: float
) -> ModelWarning:
    rupees = abs(units - implied) * (nav or 0.0)  # shown as an estimate of the gap in rupees
    return warning(
        "UNIT_RECON_GAP",
        key,
        f"Units held {units:,.3f} vs {implied:,.3f} implied by the sheet's valuation "
        f"({gap:+.2%}, about Rs {rupees:,.0f} at the current NAV).",
        units_held=units,
        implied_units=implied,
        gap_pct=gap,
    )
