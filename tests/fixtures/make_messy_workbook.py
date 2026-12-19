"""Synthetic messy MF workbook for L1 tests (never the user's real data).

``build(path)`` writes an .xlsx (values only, no formulas) and returns an ``expected`` dict
derived from the same specification, so tests never hard-code numbers that could drift.

CLI: ``python -m tests.fixtures.make_messy_workbook out.xlsx [--csv ledger.csv]``
"""

from __future__ import annotations

import argparse
import csv
import re
from collections import Counter
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

from openpyxl import Workbook

from ingest.ledger import fund_slug
from tests.fixtures.refdata_fixture import ledger_nav

AS_ON = date(2025, 4, 6)
LEDGER_SHEET, SUMMARY_SHEET, OTHER_SHEET = "Txns", "Summary", "NPS"
LEDGER_HEADER_ROW = 3  # 1-based; two junk title rows above it
HELPER_COL = 25  # column Y
HELPER_COPIES = 4  # full 7-column copies at Y, AG, AO, AW (one empty header column between)
HELPER_STRIDE = len(["MF Name", "Folio No.", "Date", "Amount", "NAV", "MF Code", "XIRR"]) + 1
JUNK_WIDTH = 300
JUNK_VALUE = 45000

# Fake credentials: they must never appear in any ingestion output.
SECRETS: tuple[str, ...] = (
    "FAKE-PASSWORD-123",
    "PIN-0000",
    "FAKE-OTP-4321",
    "https://fake-login.example.com/alpha",
    "https://fake-login.example.com/beta",
    "fake.user.alpha",
    "fake.user.beta",
)

LEDGER_HEADERS = ["MF Name", "Folio No.", "Date", "Amount", "NAV", "MF Code", "XIRR"]
SUMMARY_HEADERS: list[str | None] = [
    "MF Type",
    "URN",
    "Folio No.",
    "SIP Amount (Rs)",
    "Monthly Payment Day",
    "Start Date",
    "No. of Monthly Installments",
    "Current Investment",
    "Current Value",
    "Interest",
    "Equivalent Recurring Rate of Compund Interest",
    "Agent (BM/KB)",
    "Type",
    "url",
    "userid",
    "password",
    None,  # unnamed column holding PINs / OTPs
    "Target",
    "Additional Remarks CAMS",
]


def _dt(d: date) -> datetime:
    return datetime(d.year, d.month, d.day)


def _serial(d: date) -> int:
    return (d - date(1899, 12, 30)).days


def _row(d: Any, amount: Any, nav: Any, code: Any, kind: str | None, note: bool = False) -> dict:
    return {"date": d, "amount": amount, "nav": nav, "code": code, "type": kind, "note": note}


def _holdings() -> list[dict]:
    """The six holdings. ``type`` is the type L1 must assign; ``None`` rows are skipped."""
    sip_dates = [date(2024, m, 5) for m in range(1, 9)]
    order = [3, 0, 5, 1, 7, 2, 6, 4]  # deliberately out of date order
    bluechip = [_row(_dt(sip_dates[i]), -5000, 50 + i, 120465, "BUY") for i in order]
    bluechip.append(_row(_dt(date(2024, 9, 2)), 30000, 58.4, 120465, "SWITCH_OUT"))

    mfg_dup = _row(_dt(date(2024, 11, 7)), -5000, 30.1, 151234, "BUY")
    manufacturing = [
        _row(_dt(date(2024, 9, 4)), -30000, 29.5, 151234, "SWITCH_IN"),
        _row(_dt(date(2024, 10, 7)), -5000, 29.9, 151234, "BUY"),
        mfg_dup,
        dict(mfg_dup),  # exact duplicate row
        _row(_dt(date(2024, 12, 9)), -6000, 30.8, 151234, "BUY"),  # L2: irregular SIP amount
        _row(_dt(AS_ON), 52000, 31.2, 151234, "VALUATION"),
    ]

    # L2: a 3-month SIP gap (10-Jul -> 10-Oct)
    beta_dates = [date(2024, 7, 10), date(2024, 10, 10), date(2024, 11, 11)]
    beta_dates += [date(2024, 12, 10), date(2025, 1, 10), date(2025, 2, 10)]
    beta = [
        _row(_dt(d), -2000, 100 + i, 125355 if i == 3 else 125354, "BUY")
        for i, d in enumerate(beta_dates)
    ]
    beta.append(_row(_dt(AS_ON), 13500, 112.0, 125354, "VALUATION"))

    gamma = [
        _row(_dt(date(2024, 1, 15)), -20000, 0.0, 145678, "BUY"),  # L2: zero NAV
        _row(_dt(date(2024, 6, 20)), 20215, 34.1, 145678, "REDEEM"),
        _row(_dt(date(2024, 7, 15)), -20000, 33.5, 145678, "BUY"),
        _row(_dt(AS_ON), 24000, 39.9, 145678, "VALUATION"),
    ]

    delta = [
        _row(_dt(date(2023, 5, 10)), -50000, 150.0, 147794, "BUY"),
        _row(_dt(date(2023, 5, 10)), -10000, 150.0, 147794, "BUY"),  # L2: same-day pair
        _row(_dt(date(2025, 5, 5)), -5000, 210.0, 147794, "BUY"),  # L2: after the as-on date
        _row(_dt(AS_ON), 68000, 204.0, 147794, "VALUATION"),
    ]

    epsilon = [
        _row(_serial(date(2024, 4, 8)), "-5,000", 70.1, 122639, "BUY"),
        _row("06/05/2024", "₹-5000", 71.0, 122639, "BUY"),
        None,  # fully empty row inside the block
        _row(_serial(date(2024, 6, 6)), -5000, 72.3, 122639, "BUY"),
        _row(None, "-5,000", 73.0, 122639, "BUY", note=True),
        _row("06/04/2025", "21,500", 75.5, 122639, "VALUATION"),
    ]

    # ``l2`` = the L2 issue codes this holding must produce (each exactly once).
    holdings = [
        {"label": "alpha_bluechip", "name": "Alpha Bluechip Fund - Growth Regular",
         "folio": 701168584048, "rows": bluechip, "blank_after": False, "junk_after": False,
         "l2": ["UNSORTED_BLOCK", "EXITED_HOLDING_HAS_VALUE"]},
        {"label": "alpha_manufacturing", "name": "Alpha Manufacturing Fund Regular Growth",
         "folio": 701168584048, "rows": manufacturing, "blank_after": True, "junk_after": False,
         "l2": ["DUPLICATE_TXN", "IRREGULAR_SIP_AMOUNT", "SUMMARY_TOTAL_MISMATCH",
                "SWITCH_NOTE_MISMATCH"]},
        {"label": "beta", "name": "Beta Small Cap Fund - Direct Growth",
         "folio": "9651543/82", "rows": beta, "blank_after": False, "junk_after": True,
         "l2": ["CODE_MISMATCH", "SIP_GAP", "SUMMARY_VALUE_MISMATCH"]},
        {"label": "gamma", "name": "Gamma Healthcare Fund -Direct - Growth",
         "folio": 6407484, "rows": gamma, "blank_after": False, "junk_after": False,
         "l2": ["ZERO_OR_NEGATIVE_NAV", "SUMMARY_INCLUDES_VALUATION", "SUMMARY_XIRR_SUSPECT",
                "FOLIO_CONFLICT"]},
        {"label": "delta", "name": "DELTA INDEX FUND DIRECT GROWTH ",
         "folio": "70620386 / 58", "rows": delta, "blank_after": True, "junk_after": False,
         "l2": ["SAME_DAY_MULTIPLE", "FUTURE_DATE", "UNLINKED_HOLDING"]},
        # Epsilon shares Beta's folio digits (different fund house) -> FOLIO_SHARED_ACROSS_AMC.
        # The two Alpha funds share a folio within one house, which must NOT be flagged.
        {"label": "epsilon", "name": "Epsilon Flexi Cap Fund",
         "folio": 965154382, "rows": epsilon, "blank_after": False, "junk_after": False,
         "l2": ["MISSING_DATE", "START_DATE_MISMATCH"]},
    ]  # fmt: skip
    # Ledger NAVs come from the same series as the L3 reference data (refdata_fixture), so
    # the matcher can verify them. The injected zero NAV (gamma) and the undated row stay.
    for h in holdings:
        for r in h["rows"]:
            d = None if r is None else _as_date(r["date"])
            if d is not None and r["nav"] != 0.0:
                r["nav"] = ledger_nav(h["label"], d, r["type"])
    return holdings


def _ledger_rows() -> list[list[Any] | str | None]:
    """Data rows below the header: a list of 7 cells, ``None`` (blank) or ``'JUNK'``."""
    rows: list[list[Any] | str | None] = []
    for h in _holdings():
        for i, r in enumerate(h["rows"]):
            if r is None:
                rows.append(None)
                continue
            first = i == 0
            xirr = "14.2%" if first else None
            rows.append(
                [h["name"] if first else None, h["folio"] if first else None,
                 r["date"], r["amount"], r["nav"], r["code"], xirr]
            )  # fmt: skip
        if h["junk_after"]:
            rows.append("JUNK")
            rows.append(None)
        if h["blank_after"]:
            rows.append(None)
    return rows


def _as_date(value: Any) -> date | None:
    """Builder-side reading of a ledger date cell (datetime, Excel serial or dd/mm/yyyy)."""
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, int):
        return date(1899, 12, 30) + timedelta(days=value)
    if isinstance(value, str):
        d, m, y = (int(x) for x in value.split("/"))
        return date(y, m, d)
    return None


def _as_amount(value: Any) -> float:
    return float(str(value).replace(",", "").replace("₹", ""))


def _stats(label: str) -> dict[str, Any]:
    """Ledger facts of one holding, as L1 should read them."""
    h = next(x for x in _holdings() if x["label"] == label)
    rows = [r for r in h["rows"] if r is not None]
    dates = [_as_date(r["date"]) for r in rows if r["type"] != "VALUATION"]
    vals = [_as_amount(r["amount"]) for r in rows if r["type"] == "VALUATION"]
    return {
        "invested": -sum(
            _as_amount(r["amount"]) for r in rows if r["type"] in ("BUY", "SWITCH_IN")
        ),
        "valuation": vals[-1] if vals else None,
        "first": min(d for d in dates if d is not None),
        "folio": str(h["folio"]),
    }


def fund_key_of(label: str) -> str:
    """The fund_key L1 must assign to a holding (slug of name + folio digits)."""
    h = next(x for x in _holdings() if x["label"] == label)
    return f"{fund_slug(h['name'])}__{re.sub(r'[^0-9]', '', str(h['folio']))}"


SWITCH_NOTE_AMOUNT = 31000.50  # the real switch-in is 30,000 -> SWITCH_NOTE_MISMATCH


def _summary_rows() -> list[list[Any]]:
    url_a, url_b = SECRETS[3], SECRETS[4]
    user_a, user_b = SECRETS[5], SECRETS[6]
    pwd, pin, otp = SECRETS[0], SECRETS[1], SECRETS[2]
    mfg, beta, gamma = _stats("alpha_manufacturing"), _stats("beta"), _stats("gamma")
    blue, eps = _stats("alpha_bluechip"), _stats("epsilon")
    mfg_name = (
        "Alpha Manufacturing Fund - Regular - Growth switched from Alpha Bluechip Fund on "
        f"02-Sep-24 - amount Rs {SWITCH_NOTE_AMOUNT:.2f}"
    )
    # Injected L2 problems: mfg invested is stale (45,000); beta value is 1,000 too high;
    # gamma invested = invested - valuation, XIRR 0 and folio off by one; Alpha Bluechip has
    # exited but shows a value; Epsilon's start date is 3 months late; Zeta has no holding.
    return [
        [mfg_name, "URN0001", "701168584048", 5000, "5th",
         _dt(mfg["first"]), 7, 45000, mfg["valuation"], 7000, 0.142, "BM", "Sectoral",
         url_a, user_a, pwd, pin, 100000, "1% exit load if redeemed within 1 year"],
        ["Beta Small Cap Direct Growth", "URN0002", "9651543/82", 2000, "10th",
         _dt(beta["first"]), 6, beta["invested"], beta["valuation"] + 1000, 1500, "13.5%", "KB",
         "Small Cap", url_b, user_b, pwd, otp, None, "1% within 365 days"],
        ["Gamma Healthcare Direct Growth", "URN0003", "9033851", 20000, "One time",
         _dt(gamma["first"]), 1, gamma["invested"] - gamma["valuation"], gamma["valuation"],
         4000, 0, "BM", "Sectoral", url_a, user_a, pwd, pin, "Retirement", "Nil"],
        ["Alpha Bluechip Fund", "URN0004", "701168584048", 5000, "5th",
         _dt(blue["first"]), 8, blue["invested"], 30000.0, -10000, 0.11, "KB", "Large Cap",
         url_b, user_b, pwd, otp, None, "1% within 1 year"],
        ["Epsilon Flexi Cap", "URN0005", eps["folio"], 5000, "2nd",
         _dt(eps["first"] + timedelta(days=91)), 4, eps["invested"], eps["valuation"], 1500,
         0.09, "BM", "Flexi Cap", url_a, user_a, pwd, pin, 50000, "1% within 1 year"],
        ["Zeta Liquid Fund - Direct Growth", "URN0006", "77777777", 10000, "One time",
         _dt(date(2024, 2, 1)), 1, 10000, 10500, 500, 0.07, "KB", "Liquid",
         url_b, user_b, pwd, otp, None, "Nil"],
    ]  # fmt: skip


def _l2_issues() -> list[tuple[str, str]]:
    """(code, fund_key) of every issue L2 must report: no more, no less."""
    issues = [(code, fund_key_of(h["label"])) for h in _holdings() for code in h["l2"]]
    issues.append(("FOLIO_SHARED_ACROSS_AMC", ""))  # beta + epsilon
    issues.append(("UNLINKED_SUMMARY_ROW", ""))  # Zeta
    return sorted(issues)


def _sip_day(text: str) -> int | None:
    match = re.match(r"^(\d+)", text)
    return int(match.group(1)) if match else None


def _expected() -> dict[str, Any]:
    funds: dict[str, dict[str, Any]] = {}
    total_types: Counter[str] = Counter()
    for h in _holdings():
        rows = [r for r in h["rows"] if r is not None]
        types = Counter(r["type"] for r in rows)
        total_types.update(types)
        buy_total = 0.0
        valuation = None
        for r in rows:
            amount = _as_amount(r["amount"])
            if r["type"] == "BUY":
                buy_total += -amount
            if r["type"] == "VALUATION":
                valuation = amount
        funds[h["label"]] = {
            "name": h["name"],
            "folio": str(h["folio"]),
            "fund_key": fund_key_of(h["label"]),
            "rows": len(rows),
            "types": dict(types),
            "buy_total": buy_total,
            "valuation": valuation,
            "noted_rows": sum(r["note"] for r in rows),
            "empty_rows_inside": sum(r is None for r in h["rows"]),
        }
    data_rows = _ledger_rows()
    summary = _summary_rows()
    return {
        "as_on": AS_ON,
        "holdings": len(funds),
        "funds": funds,
        "rows_kept": sum(f["rows"] for f in funds.values()),
        "rows_read": len(data_rows),
        "skipped_blank": sum(r is None for r in data_rows),
        "skipped_junk": sum(r == "JUNK" for r in data_rows),
        "counts_by_type": dict(total_types),
        "switch_pairs": total_types["SWITCH_OUT"],
        "switch_amount": 30000.0,
        "ledger_sheet": LEDGER_SHEET,
        "summary_sheet": SUMMARY_SHEET,
        "ledger_header_row": LEDGER_HEADER_ROW,
        "summary_header_row": 2,
        "dropped_credential_columns": sum(
            h in ("url", "userid", "password") for h in SUMMARY_HEADERS
        ),
        "dropped_unnamed_columns": sum(h is None for h in SUMMARY_HEADERS),
        "summary_rows": len(summary),
        "summary_names": [r[0] for r in summary],
        "summary_sip_days": [_sip_day(r[4]) for r in summary],
        "summary_modes": ["LUMPSUM" if r[4] == "One time" else "SIP" for r in summary],
        "secrets": list(SECRETS),
        "l2_issues": _l2_issues(),
        "linked_holdings": [h["label"] for h in _holdings() if "UNLINKED_HOLDING" not in h["l2"]],
        "switch_note_amount": SWITCH_NOTE_AMOUNT,
    }


def _write_ledger(ws: Any) -> None:
    ws.cell(row=1, column=1, value="My Mutual Fund Tracker")
    ws.cell(row=2, column=1, value="Updated on 06-Apr-2025 (do not edit)")
    for c, h in enumerate(LEDGER_HEADERS, start=1):
        ws.cell(row=LEDGER_HEADER_ROW, column=c, value=h)
    for col in _helper_starts():  # wide helper copies of the table, like the real sheet
        for c, h in enumerate(LEDGER_HEADERS):
            ws.cell(row=LEDGER_HEADER_ROW, column=col + c, value=h)
    r = LEDGER_HEADER_ROW
    for row in _ledger_rows():
        r += 1
        if row is None:
            continue
        if row == "JUNK":
            for c in range(1, JUNK_WIDTH + 1):
                ws.cell(row=r, column=c, value=JUNK_VALUE)
            continue
        for start in [1, *_helper_starts()]:
            for c, v in enumerate(row):
                if v is not None:
                    ws.cell(row=r, column=start + c, value=v)


def _helper_starts() -> list[int]:
    """1-based start columns of the helper copies."""
    return [HELPER_COL + i * HELPER_STRIDE for i in range(HELPER_COPIES)]


def _write_summary(ws: Any) -> None:
    ws.cell(row=1, column=1, value="Autopay Options")
    for c, h in enumerate(SUMMARY_HEADERS, start=1):
        if h is not None:
            ws.cell(row=2, column=c, value=h)
    rows = _summary_rows()
    for r, row in enumerate(rows, start=3):
        for c, v in enumerate(row, start=1):
            if v is not None:
                ws.cell(row=r, column=c, value=v)
    totals = len(rows) + 4  # one blank row, then totals and a pivot
    ws.cell(row=totals, column=1, value="Total")
    ws.cell(row=totals, column=8, value=sum(r[7] for r in rows))
    ws.cell(row=totals, column=9, value=sum(r[8] for r in rows))
    ws.cell(row=totals + 2, column=1, value="Row Labels")
    ws.cell(row=totals + 2, column=2, value="Sum of Current Value")
    ws.cell(row=totals + 3, column=1, value="BM")
    ws.cell(row=totals + 3, column=2, value=97500)


def build(path: str | Path) -> dict[str, Any]:
    """Write the messy workbook to ``path`` and return the ``expected`` dict."""
    wb = Workbook()
    summary = wb.active
    summary.title = SUMMARY_SHEET
    _write_summary(summary)
    _write_ledger(wb.create_sheet(LEDGER_SHEET))  # ledger is the SECOND sheet
    nps = wb.create_sheet(OTHER_SHEET)
    for r, row in enumerate([["NPS Holdings"], ["Scheme", "Units", "NAV", "Value"],
                             ["Tier I", 100, 30.5, 3050]], start=1):  # fmt: skip
        for c, v in enumerate(row, start=1):
            nps.cell(row=r, column=c, value=v)
    wb.save(path)
    return _expected()


def _csv_cell(v: Any) -> str:
    if v is None:
        return ""
    if isinstance(v, datetime):
        return v.strftime("%d/%m/%Y")
    return str(v)


def write_ledger_csv(path: str | Path) -> dict[str, Any]:
    """Write only the ledger sheet as CSV (as a Google Sheets / Excel export would)."""
    lines: list[list[str]] = [["My Mutual Fund Tracker"], ["Updated on 06-Apr-2025"]]
    width = _helper_starts()[-1] + len(LEDGER_HEADERS) - 1

    def spread(cells: list[str]) -> list[str]:
        line = [""] * width
        for start in [1, *_helper_starts()]:
            line[start - 1 : start - 1 + len(cells)] = cells
        return line

    lines.append(spread(list(LEDGER_HEADERS)))
    for row in _ledger_rows():
        if row is None:
            lines.append([])
        elif row == "JUNK":
            lines.append([str(JUNK_VALUE)] * JUNK_WIDTH)
        else:
            lines.append(spread([_csv_cell(v) for v in row]))
    with open(path, "w", newline="", encoding="utf-8") as fh:
        csv.writer(fh).writerows(lines)
    expected = _expected()
    expected["summary_sheet"] = None
    expected["ledger_sheet"] = Path(path).stem
    return expected


def main(argv: list[str] | None = None) -> int:
    """CLI entry point."""
    parser = argparse.ArgumentParser(description="Write the synthetic messy MF workbook.")
    parser.add_argument("out", help="output .xlsx path")
    parser.add_argument("--csv", help="also write the ledger alone as this .csv path")
    args = parser.parse_args(argv)
    expected = build(args.out)
    print(f"Wrote {args.out}: {expected['holdings']} holdings, {expected['rows_kept']} rows")
    if args.csv:
        write_ledger_csv(args.csv)
        print(f"Wrote {args.csv}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
