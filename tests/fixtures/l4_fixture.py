"""Synthetic L4 fixture: a ledger workbook with one injected case per L4 rule (a)-(j).

Everything is generated (never committed, never the user's data):
- NAV histories from 2019 for the L4 scheme codes (so the pre-stamp-duty case is real), written
  into a fresh cache database; no network is involved;
- ledger NAVs are the history's NAVs (so sheet NAVs equal AMFI NAVs unless a case injects a
  difference); VALUATION amounts are units x NAV with units from this module's OWN loop
  (:func:`_units`) and its own FIFO (:func:`_fifo`), which do not import ``core``;
- ``expected["l4"]`` lists, per fund_key, the units, cost, realised gain, status, counts and the
  exact warning set the model must produce.

``build_l4(directory, db_path)`` returns a dict with: path, db_path, matches (DataFrame), as_on,
keys (label -> fund_key), expected.
"""

from __future__ import annotations

import math
from bisect import bisect_left, bisect_right
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from typing import Any

import pandas as pd
from openpyxl import Workbook

from ingest.ledger import fund_slug
from refdata.db import connect, store_nav_history

START, END = date(2019, 1, 1), date(2025, 6, 30)
AS_ON = date(2025, 3, 3)  # Monday; the VALUATION date of every valued holding
STAMP_FROM = date(2020, 7, 1)
HOLIDAYS = frozenset({
    date(2019, 8, 12), date(2020, 10, 2), date(2021, 3, 11), date(2022, 1, 26),
    date(2023, 1, 26), date(2023, 8, 15), date(2024, 1, 26), date(2024, 3, 25),
    date(2024, 8, 15), date(2025, 3, 14),
})  # fmt: skip
BASE = {100001: 50.0, 100002: 55.0, 100003: 40.0, 100011: 30.0, 100012: 33.0,
        200001: 80.0, 200002: 25.0, 300001: 60.0, 300002: 66.0, 400001: 150.0}  # fmt: skip
DUST_FRACTION = 0.001
Q = Decimal(1).scaleb(-3)  # units are kept to 3 decimals


@dataclass
class _Series:
    dates: list[date] = field(default_factory=list)
    navs: list[float] = field(default_factory=list)


def _trading_days() -> list[date]:
    days, d = [], START
    while d <= END:
        if d.weekday() < 5 and d not in HOLIDAYS:
            days.append(d)
        d += timedelta(days=1)
    return days


_DAYS = _trading_days()
_SERIES: dict[int, _Series] = {}


def nav_history(code: int) -> _Series:
    """The fixture's NAV history of ``code`` (same values in the cache and the ledger)."""
    if code not in _SERIES:
        k = list(BASE).index(code)
        navs = [round(BASE[code] * 1.0003**t * (1 + 0.04 * math.sin(t / 17 + k)), 4)
                for t in range(len(_DAYS))]  # fmt: skip
        _SERIES[code] = _Series(list(_DAYS), navs)
    return _SERIES[code]


def nav_on(code: int, day: date, policy: str) -> tuple[date, float]:
    s = nav_history(code)
    if policy == "on_or_before":
        i = bisect_right(s.dates, day) - 1
        return s.dates[i], s.navs[i]
    i = bisect_left(s.dates, day)
    return s.dates[i], s.navs[i]


def _units(kind: str, amount: float, nav: float, day: date) -> float:
    """Own loop: purchases carry stamp duty from 1-Jul-2020; units to 3 dp, half-up."""
    size = Decimal(str(amount))
    if kind == "BUY":
        if day >= STAMP_FROM:
            size = size * (Decimal(1) - Decimal("0.00005"))
        return float((size / Decimal(str(nav))).quantize(Q, rounding=ROUND_HALF_UP))
    return -float((size / Decimal(str(nav))).quantize(Q, rounding=ROUND_HALF_UP))


@dataclass
class _Row:
    kind: str  # BUY | REDEEM | VALUATION
    day: date
    amount: float  # signed as in the ledger: BUY negative, REDEEM/VALUATION positive
    nav: float | None
    code: int
    units: float = 0.0
    units_nav: float | None = None  # NAV the units use when it differs from the typed one


@dataclass
class _Fund:
    label: str
    name: str
    folio: int
    code: int | None  # None = no matched scheme
    rows: list[_Row] = field(default_factory=list)
    warnings: set[str] = field(default_factory=set)
    valuation: bool = True
    duplicate: bool = False


def _buy(f: _Fund, day: date, amount: float, nav: float | None | str = "series") -> None:
    if f.code is None:  # unmatched holding: the sheet NAV is kept as typed
        price = 41.25 if nav == "series" else nav
        f.rows.append(_Row("BUY", day, -amount, price, 0))
        return
    price = nav_on(f.code, day, "on_or_after")[1] if nav == "series" else nav
    f.rows.append(_Row("BUY", day, -amount, price, f.code))


def _redeem(f: _Fund, day: date, amount: float, nav: float | None = None) -> None:
    price = nav if nav is not None else nav_on(f.code, day, "on_or_after")[1]
    f.rows.append(_Row("REDEEM", day, amount, price, f.code))


def _valuation(f: _Fund, units: float) -> None:
    _, nav = nav_on(f.code, AS_ON, "on_or_before")
    f.rows.append(_Row("VALUATION", AS_ON, round(units * nav, 2), nav, f.code))


def _rows_units(f: _Fund) -> None:
    for r in f.rows:
        if r.kind in ("BUY", "REDEEM"):
            nav = r.units_nav if r.units_nav is not None else r.nav
            if nav is None:  # blank in the sheet: the model fills the next trading day's NAV
                nav = nav_on(r.code, r.day, "on_or_after")[1]
            r.units = _units(r.kind, abs(r.amount), nav, r.day)


def _fifo(rows: list[_Row]) -> dict[str, Any]:
    """Independent FIFO with the L4 rules, for the expected table (floats, no core import)."""
    lots: list[dict[str, Any]] = []
    realised = 0.0
    sales = 0
    peak = 0.0
    written_units = written_cost = 0.0
    for r in sorted(rows, key=lambda x: (x.day, 0 if x.kind == "BUY" else 1)):
        if r.kind == "BUY":
            lots.append({"units": r.units, "rem": r.units, "cost": -r.amount, "rem_cost": -r.amount})  # fmt: skip
            peak = max(peak, sum(x["rem"] for x in lots))
        elif r.kind == "REDEEM":
            held = sum(x["rem"] for x in lots)
            req = -r.units
            sold = min(req, held)
            if sold <= 0:
                sales += 1
                realised += r.amount
                continue
            left = sold
            for lot in lots:
                if left <= 1e-12 or lot["rem"] <= 0:
                    continue
                take = min(lot["rem"], left)
                share = take / lot["rem"]
                cost = lot["rem_cost"] * share
                proceeds = r.amount * take / sold
                realised += proceeds - cost
                sales += 1
                lot["rem"] = round(lot["rem"] - take, 3)
                lot["rem_cost"] = lot["rem_cost"] - cost
                left -= take
            held = sum(x["rem"] for x in lots)
            if 0 < held < DUST_FRACTION * peak:
                written_units += held
                written_cost += sum(x["rem_cost"] for x in lots)
                for lot in lots:
                    lot["rem"], lot["rem_cost"] = 0.0, 0.0
    held = sum(x["rem"] for x in lots)
    cost = sum(x["rem_cost"] for x in lots)
    return {
        "units": round(held, 3),
        "cost": cost,
        "realised": realised,
        "lots": len(lots),
        "sales": sales,
        "written_units": round(written_units, 3),
    }


def _funds() -> list[_Fund]:
    """The ten injected cases. Labels match ``expected`` keys."""
    A = _Fund("a_pre_stamp", "Alpha Bluechip Fund - Growth", 1001, 100001)
    _buy(A, date(2019, 6, 3), 10000)  # (a) before 1-Jul-2020: no stamp duty
    B = _Fund("b_fifo_spans", "Bravo Equity Fund - Growth", 1002, 100002)
    _buy(B, date(2021, 1, 4), 10000)
    _buy(B, date(2021, 6, 1), 10000)
    _redeem(B, date(2022, 3, 1), 15000)  # (b) consumes lot 1 and part of lot 2
    C = _Fund("c_dust_exit", "Charlie Liquid Fund - Growth", 1003, 100003, valuation=False)
    _buy(C, date(2022, 1, 10), 50000)
    units_c = _units("BUY", 50000, nav_on(100003, date(2022, 1, 10), "on_or_after")[1],
                     date(2022, 1, 10))  # fmt: skip
    keep = units_c * DUST_FRACTION * 0.4  # leftover is 0.04% of the peak: dust
    nav_c = nav_on(100003, date(2022, 6, 1), "on_or_after")[1]
    _redeem(C, date(2022, 6, 1), round((units_c - keep) * nav_c, 2))  # (c)
    C.warnings = {"DUST_CLOSED"}
    DO = _Fund("d_switch_out", "Delta Manufacturing Fund - Regular Growth", 1004, 100011)
    _buy(DO, date(2022, 2, 1), 30000)
    _redeem(DO, date(2023, 3, 6), 20000)  # (d) switch out (paired with the buy below)
    DI = _Fund("d_switch_in", "Delta Manufacturing Fund - Direct Growth", 1005, 100012)
    _buy(DI, date(2023, 3, 6), 20000)  # (d) switch in: new lot on the switch date
    E = _Fund("e_saturday_nav", "Echo Fund - Growth", 1006, 200001)
    _buy(E, date(2023, 7, 3), 10000)
    _buy(E, date(2024, 3, 16), 10000, nav=None)  # (e) Saturday, no NAV typed
    E.warnings = {"NAV_FILLED"}
    F = _Fund("f_nav_x10", "Foxtrot Fund - Growth", 1007, 200002)
    _buy(F, date(2022, 5, 2), 10000, nav=nav_on(200002, date(2022, 5, 2), "on_or_after")[1] * 10)  # (f)  # fmt: skip
    F.rows[0].units_nav = nav_on(200002, date(2022, 5, 2), "on_or_after")[1]  # the typo is replaced
    _buy(F, date(2022, 8, 1), 10000)
    F.warnings = {"NAV_REPLACED"}
    G = _Fund("g_nav_2pct", "Golf Fund - Growth", 1008, 300001)
    _buy(G, date(2022, 3, 1), 10000, nav=nav_on(300001, date(2022, 3, 1), "on_or_after")[1] * 1.02)  # (g)  # fmt: skip
    _buy(G, date(2022, 9, 1), 10000)
    G.warnings = {"SHEET_NAV_DEVIATES"}
    H = _Fund("h_over_redeem", "Hotel Fund - Growth", 1009, 300002, valuation=False)
    _buy(H, date(2022, 2, 1), 10000)
    units_h = _units("BUY", 10000, nav_on(300002, date(2022, 2, 1), "on_or_after")[1],
                     date(2022, 2, 1))  # fmt: skip
    nav_h = nav_on(300002, date(2022, 9, 1), "on_or_after")[1]
    _redeem(H, date(2022, 9, 1), round(1.03 * units_h * nav_h, 2))  # (h) 3% more than held
    H.warnings = {"OVER_REDEMPTION"}
    I = _Fund("i_dup_pending", "India Delta Index Fund - Growth", 1010, 400001)
    _buy(I, date(2023, 1, 16), 10000)
    _buy(I, date(2023, 4, 3), 10000)
    _buy(I, date(2023, 7, 3), 10000)
    I.duplicate = True  # (i) an exact duplicate of the 3-Apr-2023 purchase is added below
    I.warnings = {"UNIT_RECON_GAP"}
    J = _Fund("j_unmatched", "Juliet Fund - Growth", 1011, None)
    _buy(J, date(2022, 3, 1), 20000)
    _buy(J, date(2022, 10, 3), 20000)
    J.warnings = {"NAV_MISSING", "UNMATCHED_VALUED_FROM_SHEET"}
    funds = [A, B, C, DO, DI, E, F, G, H, I, J]
    for f in funds:
        _rows_units(f)
        if f.valuation and f.code is not None:
            _valuation(f, sum(r.units for r in f.rows if r.kind in ("BUY", "REDEEM")))
        if f.valuation and f.code is None:
            f.rows.append(_Row("VALUATION", AS_ON, 55000.0, 41.25, 0))
    return funds


def _key(f: _Fund) -> str:
    return f"{fund_slug(f.name)}__{f.folio}"


def _write_ledger(path: Path, funds: list[_Fund]) -> None:
    wb = Workbook()
    ws = wb.active
    ws.title = "Txns"
    ws.cell(row=1, column=1, value="My Mutual Fund Tracker")
    ws.cell(row=2, column=1, value="Updated on 03-Mar-2025 (do not edit)")
    for c, h in enumerate(["MF Name", "Folio No.", "Date", "Amount", "NAV", "MF Code", "XIRR"], 1):
        ws.cell(row=3, column=c, value=h)
    r = 3
    for f in funds:
        for i, row in enumerate(f.rows):
            r += 1
            day = datetime(row.day.year, row.day.month, row.day.day)
            amount = row.amount
            values = [f.name if i == 0 else None, str(f.folio) if i == 0 else None, day,
                      amount, row.nav, str(f.code) if f.code else None, None]  # fmt: skip
            for c, v in enumerate(values, 1):
                if v is not None:
                    ws.cell(row=r, column=c, value=v)
            if f.duplicate and i == 1:  # (i) exact duplicate of the second purchase
                r += 1
                for c, v in enumerate([None, None, day, amount, row.nav, str(f.code), None], 1):
                    if v is not None:
                        ws.cell(row=r, column=c, value=v)
        r += 1  # blank row between blocks
    wb.save(path)


def _expected(funds: list[_Fund]) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for f in funds:
        rows = [x for x in f.rows if x.kind in ("BUY", "REDEEM")]
        if f.duplicate:
            rows = rows + [rows[1]]
        fifo = _fifo(rows) if f.code is not None else None
        if f.code is None:
            value, source = 55000.0, "sheet"
            entry = {
                "units_held": None,
                "cost_of_holding": None,
                "realised_gain": None,
                "status": "ACTIVE",
                "n_lots": 0,
                "n_sales": 0,
                "value_source": source,
                "current_value": value,
            }
        else:
            nav = nav_on(f.code, AS_ON, "on_or_before")[1]
            units = fifo["units"]
            value = round(units * nav, 2) if units > 0 else 0.0
            entry = {"units_held": units, "cost_of_holding": fifo["cost"],
                     "realised_gain": fifo["realised"],
                     "status": "ACTIVE" if units > 0 else "EXITED",
                     "n_lots": fifo["lots"], "n_sales": fifo["sales"],
                     "value_source": "model", "current_value": value,
                     "written_off_units": fifo["written_units"]}  # fmt: skip
        entry["warnings"] = set(f.warnings)
        out[_key(f)] = entry
    return out


def build_l4(directory: Path, db_path: Path) -> dict[str, Any]:
    """Write the workbook and the NAV cache for every L4 code; return the expectations."""
    directory.mkdir(parents=True, exist_ok=True)
    funds = _funds()
    path = directory / "l4_messy.xlsx"
    _write_ledger(path, funds)
    conn = connect(db_path)
    try:
        for code in BASE:
            s = nav_history(code)
            store_nav_history(conn, str(code), zip(s.dates, s.navs, strict=True), "fixture")
    finally:
        conn.close()
    matches = pd.DataFrame([{
        "fund_key": _key(f), "status": "MATCHED" if f.code else "NEEDS_CONFIRMATION",
        "code": str(f.code) if f.code else None, "scheme_name": f.name if f.code else None,
        "plan": "Direct" if f.code else None, "option": "Growth" if f.code else None,
    } for f in funds])  # fmt: skip
    return {
        "path": path,
        "db_path": db_path,
        "matches": matches,
        "as_on": AS_ON,
        "keys": {f.label: _key(f) for f in funds},
        "expected": _expected(funds),
    }
