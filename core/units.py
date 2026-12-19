"""Units for every transaction (L4).

``units = round(|amount| x (1 - stamp_duty) / nav, 3)`` for purchases on/after the stamp-duty
start date (no stamp duty before it); redemptions ``-round(amount / nav, 3)``. Rounding is
ROUND_HALF_UP through Decimal, as AMCs allot units.

NAV choice (sheet NAV compared with the AMFI NAV of the same date, the smaller error of
on-or-before / on-or-after):
- deviation > ``nav_deviation_replace`` -> AMFI NAV (``amfi_replaced``), NAV_REPLACED;
- deviation > ``nav_deviation_warn`` -> keep the sheet NAV, SHEET_NAV_DEVIATES;
- sheet NAV missing -> AMFI NAV by ``txn_nav_policy`` (``amfi``), NAV_FILLED;
- no code, or no NAV at all -> ``missing``, units NaN, NAV_MISSING.

VALUATION rows carry no units (0) and their NAV is the user's own (``sheet``) — never checked.
"""

from __future__ import annotations

import math
from bisect import bisect_left
from collections.abc import Mapping
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

import pandas as pd

from core.models import PURCHASE_TYPES, REDEMPTION_TYPES, ModelWarning, warning
from core.navbook import NavBook

NEW_COLUMNS = ["nav_used", "nav_source", "amfi_nav", "nav_dev_pct", "units"]


def positive_number(value: Any) -> float | None:
    """A positive finite number, or None (blank, NaN, zero, negative, text)."""
    try:
        x = float(value)
    except (TypeError, ValueError):
        return None
    return x if math.isfinite(x) and x > 0 else None


def _quantize(value: Decimal, decimals: int) -> Decimal:
    return value.quantize(Decimal(1).scaleb(-decimals), rounding=ROUND_HALF_UP)


def units_for(kind: str, amount: float, nav: float, day: Any, cfg: Mapping[str, Any]) -> float:
    """Signed units of one transaction (see module docstring)."""
    dec = int(cfg["unit_decimals"])
    size = Decimal(str(abs(float(amount))))
    price = Decimal(str(float(nav)))
    if kind in PURCHASE_TYPES:
        if day >= cfg["stamp_duty_from"]:
            size = size * (1 - Decimal(str(cfg["stamp_duty_rate"])))
        return float(_quantize(size / price, dec))
    if kind in REDEMPTION_TYPES:
        return -float(_quantize(size / price, dec))
    raise ValueError(f"no units for transaction type {kind!r}")


NFO_PRICE = 10.0  # new fund offers are allotted at Rs 10
NFO_LEAD_DAYS = 14  # the first AMFI NAV follows the NFO allotment by about this much


def _choose_nav(
    book: NavBook, code: str, day: Any, sheet: float, cfg: Mapping[str, Any]
) -> tuple[float, str, float | None, float | None, str | None]:
    """(nav_used, nav_source, amfi_nav, deviation, warning code) for a sheet NAV.

    The test is the L3 one: a sheet NAV may be the allotment NAV of a day up to
    ``nav_window_days`` trading days away, so the deviation is the smallest one against the
    AMFI NAVs of that window. Only when no NAV in the window agrees is the sheet NAV judged:
    above ``nav_deviation_replace`` it is a typo (the AMFI NAV of the date is used); between
    the two thresholds it is kept and flagged. An NFO allotment at Rs 10, dated before the
    scheme's first AMFI NAV, is kept as typed.
    """
    dates, navs = book.series(code)
    if not dates:
        return sheet, "sheet", None, None, None
    i = bisect_left(dates, day)
    if abs(sheet - NFO_PRICE) < 1e-9 and day < dates[0] and (dates[0] - day).days <= NFO_LEAD_DAYS:
        return sheet, "sheet", None, None, "NFO_ALLOTMENT_NAV"
    w = int(cfg.get("nav_window_days", 3))
    window = navs[max(0, i - w) : i + w + 1]
    dev = min(abs(sheet - n) / n for n in window)
    before = book.nav(code, day, "on_or_before")
    after = book.nav(code, day, "on_or_after")
    refs = [p for p in (before, after) if p is not None]
    ref_nav = min((p[1] for p in refs), key=lambda a: abs(sheet - a) / a) if refs else None
    if dev <= cfg["nav_deviation_warn"]:
        return sheet, "sheet", ref_nav, dev, None
    if dev > cfg["nav_deviation_replace"] and ref_nav is not None:
        return ref_nav, "amfi_replaced", ref_nav, dev, "NAV_REPLACED"
    return sheet, "sheet", ref_nav, dev, "SHEET_NAV_DEVIATES"


def derive_units(
    txns: pd.DataFrame, codes: Mapping[str, str | None], db: Any, cfg: Mapping[str, Any]
) -> pd.DataFrame:
    """Add ``NEW_COLUMNS`` to a copy of ``txns``. Warnings are in ``attrs["warnings"]``.

    ``codes`` maps fund_key -> scheme code (None when not MATCHED). ``cfg`` is the ``model``
    settings plus ``offline``. The input frame is never modified.
    """
    book = NavBook(db, offline=bool(cfg.get("offline", False)))
    warnings: list[ModelWarning] = []
    rows: list[dict[str, Any]] = []
    for rec in txns.to_dict("records"):
        kind, day, key = rec["type"], rec["date"], rec["fund_key"]
        sheet = positive_number(rec["nav"])
        row: dict[str, Any] = {"nav_used": None, "nav_source": None, "amfi_nav": None,
                               "nav_dev_pct": None, "units": 0.0}  # fmt: skip
        if kind is None or day is None or kind not in (
            *PURCHASE_TYPES, *REDEMPTION_TYPES, "VALUATION"):  # fmt: skip
            rows.append(row)
            continue
        if kind == "VALUATION":
            row["nav_used"] = sheet
            row["nav_source"] = "sheet" if sheet is not None else "missing"
            rows.append(row)
            continue
        code = codes.get(key)
        amount = float(rec["amount"])
        if code is None:
            row["nav_source"] = "missing"
            row["units"] = math.nan
            warnings.append(
                warning(
                    "NAV_MISSING",
                    key,
                    _missing_text(rec, "no MATCHED scheme"),
                    txn_id=rec["txn_id"],
                    src_row=int(rec["src_row"]),
                )
            )
            rows.append(row)
            continue
        if sheet is not None:
            nav, source, ref, dev, code_w = _choose_nav(book, code, day, sheet, cfg)
            row.update(nav_used=nav, nav_source=source, amfi_nav=ref, nav_dev_pct=dev)
            if code_w:
                warnings.append(_nav_warning(code_w, key, rec, sheet, ref, dev))
        else:
            ref = book.nav(code, day, cfg["txn_nav_policy"])
            if ref is None:
                row["nav_source"] = "missing"
                row["units"] = math.nan
                warnings.append(
                    warning(
                        "NAV_MISSING",
                        key,
                        _missing_text(rec, "no NAV in the sheet or the cache"),
                        txn_id=rec["txn_id"],
                        src_row=int(rec["src_row"]),
                    )
                )
                rows.append(row)
                continue
            row.update(nav_used=ref[1], nav_source="amfi", amfi_nav=ref[1])
            warnings.append(
                warning(
                    "NAV_FILLED",
                    key,
                    f"{_when(rec)}: the sheet has no NAV; used the AMFI NAV "
                    f"{ref[1]:.4f} of {ref[0].isoformat()}.",
                    txn_id=rec["txn_id"],
                    src_row=int(rec["src_row"]),
                )
            )
        row["units"] = units_for(kind, amount, row["nav_used"], day, cfg)
        rows.append(row)
    out = txns.copy()
    for col in NEW_COLUMNS:
        out[col] = pd.Series(
            [r[col] for r in rows], index=out.index, dtype=object if col == "nav_source" else float
        )
    out.attrs = {**dict(txns.attrs), "warnings": warnings}
    return out


def _when(rec: Mapping[str, Any]) -> str:
    return f"Row {int(rec['src_row'])} ({rec['date'].isoformat()})"


def _missing_text(rec: Mapping[str, Any], reason: str) -> str:
    return f"{_when(rec)}: {reason}; its units cannot be derived."


def _nav_warning(
    code: str, key: str, rec: Mapping[str, Any], sheet: float, ref: float | None, dev: float | None
) -> ModelWarning:
    if code == "NFO_ALLOTMENT_NAV":
        msg = f"{_when(rec)}: NAV {sheet:.2f} is the new-fund-offer allotment price; kept."
        return warning(code, key, msg, txn_id=rec["txn_id"], src_row=int(rec["src_row"]))
    ref_text = "no AMFI NAV on that date" if ref is None else f"AMFI {ref:.4f} on that date"
    head = (
        f"{_when(rec)}: sheet NAV {sheet:.4f} is {dev:.2%} away from every AMFI NAV "
        f"within the matching window ({ref_text})"
    )
    if code == "NAV_REPLACED":
        msg = f"{head}; treated as a typo and the AMFI NAV is used."
    else:
        msg = f"{head}; the sheet NAV is kept."
    return warning(code, key, msg, txn_id=rec["txn_id"], src_row=int(rec["src_row"]),
                   sheet_nav=sheet, amfi_nav=ref, deviation=dev)  # fmt: skip
