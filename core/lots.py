"""FIFO purchase lots and realised sales (L4).

Each fund is processed in (date, purchases before redemptions on the same day, src_row) order.
BUY / SWITCH_IN open a lot whose cost is ``|amount|`` (stamp duty included). REDEEM /
SWITCH_OUT consume the oldest lots first; each consumed slice is a :class:`Sale` with cost
pro-rata to the lot's remaining cost and proceeds pro-rata to the units sold, so the slices
always add up to the full transaction amount.

Over-redemption is clipped to the units held: up to ``over_redeem_tol`` of the holding is
rounding (DUST_CLIPPED, INFO); more is OVER_REDEMPTION (WARNING). After a sale, remaining units
below ``dust_fraction`` x the fund's peak units are written off and every lot is closed
(DUST_CLOSED, INFO); the written-off units and cost are reported on the holding.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Any

import pandas as pd

from core.models import PURCHASE_TYPES, REDEMPTION_TYPES, Lot, ModelWarning, Sale, warning


@dataclass
class _Open:
    """Mutable lot state while a fund is processed."""

    lot_id: str
    fund_key: str
    open_date: date
    source: str
    nav: float
    units: Decimal
    cost: float
    rem: Decimal
    rem_cost: float


@dataclass
class LotRun:
    """Everything :func:`run_lots` produces."""

    lots: list[Lot] = field(default_factory=list)
    sales: list[Sale] = field(default_factory=list)
    warnings: list[ModelWarning] = field(default_factory=list)
    events: Any = field(default_factory=list)  # list of dicts, then a DataFrame


EVENT_COLUMNS = ["fund_key", "seq", "date", "units_after", "cost_after"]


def _held(lots: list[_Open]) -> Decimal:
    return sum((lot.rem for lot in lots), Decimal(0))


def _cost_held(lots: list[_Open]) -> float:
    return sum(lot.rem_cost for lot in lots)


def _redeem(
    fund: str,
    rec: Mapping[str, Any],
    lots: list[_Open],
    cfg: Mapping[str, Any],
    sales: list[Sale],
    warnings: list[ModelWarning],
) -> None:
    """Consume ``lots`` FIFO for one redemption row, appending sales and warnings."""
    requested = Decimal(str(-float(rec["units"])))
    amount = abs(float(rec["amount"]))
    held = _held(lots)
    sold = min(requested, held)
    excess = requested - sold
    if excess > 0:
        frac = float(excess / held) if held > 0 else math.inf
        detail = {"requested_units": float(requested), "held_units": float(held),
                  "txn_id": rec["txn_id"], "src_row": int(rec["src_row"])}  # fmt: skip
        text = (
            f"{rec['date'].isoformat()}: redemption of {float(requested):.3f} units but only "
            f"{float(held):.3f} held"
        )
        if frac <= cfg["over_redeem_tol"]:
            warnings.append(
                warning(
                    "DUST_CLIPPED",
                    fund,
                    f"{text}; the difference is rounding and was clipped.",
                    **detail,
                )
            )
        else:
            warnings.append(
                warning("OVER_REDEMPTION", fund, f"{text}; clipped to the units held.", **detail)
            )
    if sold <= 0:
        sales.append(Sale(fund, "", None, rec["date"], 0.0, 0.0, amount, amount, None,
                          rec["type"]))  # fmt: skip
        return
    left = sold
    for lot in lots:
        if left <= 0:
            break
        if lot.rem <= 0:
            continue
        take = min(lot.rem, left)
        share = float(take / lot.rem)
        cost = lot.rem_cost * share
        proceeds = amount * float(take / sold)
        sales.append(Sale(
            fund, lot.lot_id, lot.open_date, rec["date"], float(take), cost, proceeds,
            proceeds - cost, (rec["date"] - lot.open_date).days, rec["type"],
        ))  # fmt: skip
        lot.rem -= take
        lot.rem_cost = 0.0 if lot.rem == 0 else lot.rem_cost - cost
        left -= take


def _process_fund(
    fund: str, rows: list[dict[str, Any]], cfg: Mapping[str, Any], run: LotRun
) -> None:
    dust = float(cfg["dust_fraction"])
    open_lots: list[_Open] = []
    peak = Decimal(0)
    seq = 0
    for rec in rows:
        if rec["type"] in PURCHASE_TYPES:
            seq += 1
            units = Decimal(str(float(rec["units"])))
            cost = abs(float(rec["amount"]))
            lot = _Open(f"{fund}#{seq}", fund, rec["date"], rec["type"], float(rec["nav_used"]),
                        units, cost, units, cost)  # fmt: skip
            open_lots.append(lot)
            run.lots.append(lot)  # type: ignore[arg-type]  # frozen Lot built at the end
            peak = max(peak, _held(open_lots))
        else:
            _redeem(fund, rec, open_lots, cfg, run.sales, run.warnings)
            held = _held(open_lots)
            if 0 < held < Decimal(str(dust)) * peak:
                for lot in open_lots:
                    lot.rem, lot.rem_cost = Decimal(0), 0.0
                run.warnings.append(warning(
                    "DUST_CLOSED", fund,
                    f"{rec['date'].isoformat()}: {float(held):.3f} units left after the sale "
                    f"(under {dust:.1%} of the peak {float(peak):.3f}); the holding is closed.",
                    written_off_units=float(held), txn_id=rec["txn_id"]))  # fmt: skip
        run.events.append({"fund_key": fund, "seq": len(run.events), "date": rec["date"],
                           "units_after": float(_held(open_lots)),
                           "cost_after": _cost_held(open_lots)})  # fmt: skip


def run_lots(txns: pd.DataFrame, cfg: Mapping[str, Any]) -> LotRun:
    """Lots, sales, warnings and per-event unit/cost states for a units-derived frame.

    Only rows with a type, a date and derived units take part (missing-NAV rows do not).
    """
    run = LotRun()
    live = txns[
        txns["type"].isin([*PURCHASE_TYPES, *REDEMPTION_TYPES])
        & txns["date"].notna()
        & txns["units"].notna()
    ]
    by_fund: dict[str, list[dict[str, Any]]] = {}
    for rec in live.to_dict("records"):
        by_fund.setdefault(rec["fund_key"], []).append(rec)
    for fund, rows in by_fund.items():
        rows.sort(key=lambda r: (r["date"], 0 if r["type"] in PURCHASE_TYPES else 1,
                                 int(r["src_row"])))  # fmt: skip
        _process_fund(fund, rows, cfg, run)
    run.lots = [_freeze(x) for x in run.lots]
    run.events = pd.DataFrame(run.events, columns=EVENT_COLUMNS)
    return run


def _freeze(lot: Any) -> Lot:
    return Lot(lot.lot_id, lot.fund_key, lot.open_date, float(lot.units), lot.cost, lot.nav,
               lot.source, float(lot.rem), lot.rem_cost)  # fmt: skip


def build_lots(
    txns: pd.DataFrame, cfg: Mapping[str, Any]
) -> tuple[list[Lot], list[Sale], list[ModelWarning]]:
    """``(lots, sales, warnings)``; see :func:`run_lots` for the event table as well."""
    run = run_lots(txns, cfg)
    return run.lots, run.sales, run.warnings
