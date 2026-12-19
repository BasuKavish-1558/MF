"""Synthetic L3 reference data: an AMFI NAVAll sample and mfapi.in JSON files.

Every scheme has a deterministic NAV series on a trading calendar (weekdays minus holidays).
The messy workbook builder takes its ledger NAVs from THE SAME series (:func:`ledger_nav`), so
NAV verification in the matcher is exercised end to end.

Traps: (a) Regular vs Direct 1.5% apart; (b) an IDCW option with the Growth NAVs; (c) a
rename (ledger "Beta Small Cap Fund" vs AMFI "Beta Smallcap Opportunities Fund"); (d) two
Delta schemes within 0.1% -> NEEDS_CONFIRMATION; (e) Epsilon exists only via mfapi search;
(f) benchmark index funds for every category; (g) a malformed NAVAll line and an N.A. NAV.
"""

from __future__ import annotations

import json
import math
from datetime import date, timedelta
from functools import cache
from pathlib import Path
from typing import Any

SERIES_START = date(2023, 1, 2)
SERIES_END = date(2025, 6, 30)
MASTER_DATE = date(2025, 6, 30)  # NAVAll "latest" date
HOLIDAYS = frozenset({
    date(2023, 1, 26), date(2023, 8, 15), date(2024, 1, 26), date(2024, 3, 25),
    date(2024, 8, 15), date(2024, 10, 2), date(2025, 3, 14), date(2025, 3, 31),
})  # fmt: skip
DIRECT_PREMIUM = 1.015
NEAR_TWIN = 1.0008  # Delta decoy: within 0.1%

# code -> (amc, name, section, series id, factor, listed in NAVAll)
_EQ = "Open Ended Schemes(Equity Scheme - {})"
_IDX = "Open Ended Schemes(Other Scheme - Index Funds)"
SCHEMES: dict[str, tuple[str, str, str, str, float, bool]] = {
    "100001": ("Alpha Mutual Fund", "Alpha Bluechip Fund - Regular Plan - Growth",
               _EQ.format("Large Cap Fund"), "A", 1.0, True),
    "100002": ("Alpha Mutual Fund", "Alpha Bluechip Fund - Direct Plan - Growth",
               _EQ.format("Large Cap Fund"), "A", DIRECT_PREMIUM, True),
    "100003": ("Alpha Mutual Fund", "Alpha Bluechip Fund - Regular Plan - IDCW",
               _EQ.format("Large Cap Fund"), "A", 1.0, True),
    "100004": ("Alpha Mutual Fund", "Alpha Bluechip Fund - Direct Plan - IDCW Payout",
               _EQ.format("Large Cap Fund"), "A", DIRECT_PREMIUM, True),  # N.A. NAV in NAVAll
    "100011": ("Alpha Mutual Fund", "Alpha Manufacturing Fund - Regular Plan - Growth",
               _EQ.format("Sectoral/ Thematic"), "M", 1.0, True),
    "100012": ("Alpha Mutual Fund", "Alpha Manufacturing Fund - Direct Plan - Growth",
               _EQ.format("Sectoral/ Thematic"), "M", DIRECT_PREMIUM, True),
    "200001": ("Beta Mutual Fund", "Beta Smallcap Opportunities Fund - Direct Plan - Growth",
               _EQ.format("Small Cap Fund"), "B", 1.0, True),
    "200002": ("Beta Mutual Fund", "Beta Smallcap Opportunities Fund - Regular Plan - Growth",
               _EQ.format("Small Cap Fund"), "B", 1 / DIRECT_PREMIUM, True),
    "200003": ("Beta Mutual Fund", "Beta Large Cap Fund - Direct Plan - Growth",
               _EQ.format("Large Cap Fund"), "X", 1.0, True),
    "300001": ("Gamma Mutual Fund", "Gamma Healthcare Fund - Direct Plan - Growth",
               _EQ.format("Sectoral/ Thematic"), "G", 1.0, True),
    "300002": ("Gamma Mutual Fund", "Gamma Healthcare Fund - Regular Plan - Growth",
               _EQ.format("Sectoral/ Thematic"), "G", 1 / DIRECT_PREMIUM, True),
    "400001": ("Delta Mutual Fund", "Delta Index Fund - Direct Plan - Growth",
               _IDX, "D", 1.0, True),
    "400002": ("Delta Mutual Fund", "Delta Nifty Index Fund - Direct Plan - Growth",
               _IDX, "D", NEAR_TWIN, True),
    "500001": ("", "Epsilon Flexi Cap Fund - Regular Plan - Growth", "", "E", 1.0, False),
    "500002": ("", "Epsilon Flexi Cap Fund - Direct Plan - Growth", "", "E", DIRECT_PREMIUM,
               False),
    "900001": ("UTI Mutual Fund", "UTI Nifty 50 Index Fund - Direct Plan - Growth",
               _IDX, "N50", 1.0, True),
    "900002": ("UTI Mutual Fund", "UTI Nifty Next 50 Index Fund - Direct Plan - Growth",
               _IDX, "NN50", 1.0, True),
    "900003": ("UTI Mutual Fund", "UTI Nifty 50 Index Fund - Regular Plan - Growth",
               _IDX, "N50", 1 / DIRECT_PREMIUM, True),
    "900011": ("Motilal Oswal Mutual Fund", "Motilal Oswal Nifty Midcap 150 Index Fund - Direct Plan",
               _IDX, "MID", 1.0, True),  # no option word -> "Other"
    "900012": ("Motilal Oswal Mutual Fund",
               "Motilal Oswal Nifty Smallcap 250 Index Fund - Direct Plan - Growth",
               _IDX, "SML", 1.0, True),
    "900013": ("Zerodha Mutual Fund",
               "Zerodha CASE Nifty LargeMidcap 250 Index Fund - Direct Plan - Growth",
               _IDX, "LMID", 1.0, True),
    "900014": ("Motilal Oswal Mutual Fund", "Motilal Oswal Nifty 500 Index Fund - Direct Plan - Growth",
               _IDX, "N500", 1.0, True),
    "900015": ("Motilal Oswal Mutual Fund", "Motilal Oswal Nifty 500 Index Fund - Regular Plan - Growth",
               _IDX, "N500", 1 / DIRECT_PREMIUM, True),
}  # fmt: skip
_SERIES_BASE = {"A": 50.0, "M": 29.5, "B": 100.0, "X": 80.0, "G": 34.0, "D": 150.0, "E": 70.0,
                "N50": 140.0, "NN50": 60.0, "MID": 20.0, "SML": 25.0, "LMID": 18.0,
                "N500": 35.0}  # fmt: skip
NA_NAV_CODE = "100004"
MALFORMED_LINES = (
    "This line;has;the wrong;number of fields",
    "ABC12;INF000000001;-;Alpha Broken Code Fund;Regular Plan;Growth;10.0000;30-Jun-2025",
)

# Ledger holding label -> the scheme whose NAVs the ledger records.
HOLDING_CODES = {
    "alpha_bluechip": "100001", "alpha_manufacturing": "100011", "beta": "200001",
    "gamma": "300001", "delta": "400001", "epsilon": "500001",
}  # fmt: skip
SEARCH_RESULTS = [("500001", SCHEMES["500001"][1]), ("500002", SCHEMES["500002"][1])]


@cache
def trading_days() -> tuple[date, ...]:
    """Weekdays from SERIES_START to SERIES_END minus HOLIDAYS."""
    days, d = [], SERIES_START
    while d <= SERIES_END:
        if d.weekday() < 5 and d not in HOLIDAYS:
            days.append(d)
        d += timedelta(days=1)
    return tuple(days)


@cache
def _base_series(series: str) -> tuple[float, ...]:
    base, phase = _SERIES_BASE[series], sum(map(ord, series)) % 17
    return tuple(
        base * (1.0004**t) * (1 + 0.03 * math.sin(t / 23 + phase))
        for t in range(len(trading_days()))
    )


@cache
def nav_series(code: str) -> tuple[tuple[date, float], ...]:
    """(date, nav) of a scheme on every trading day, rounded to 4 decimals."""
    _, _, _, series, factor, _ = SCHEMES[code]
    return tuple(
        (d, round(v * factor, 4)) for d, v in zip(trading_days(), _base_series(series), strict=True)
    )


def series_nav(code: str, d: date, policy: str = "on_or_before") -> tuple[date, float]:
    """NAV of ``code`` on ``d`` from the series (previous / next trading day if closed)."""
    points = nav_series(code)
    if policy == "on_or_before":
        return [p for p in points if p[0] <= d][-1]
    return next(p for p in points if p[0] >= d)


def ledger_nav(label: str, d: date, kind: str) -> float:
    """The NAV the workbook ledger records for a holding's row: purchases on a closed day get
    the next trading day's NAV, valuations the previous one."""
    policy = "on_or_before" if kind == "VALUATION" else "on_or_after"
    return series_nav(HOLDING_CODES[label], d, policy)[1]


# Rows written the legacy way (blank Plan/Option columns; the name carries them), as AMFI
# still does for part of the file.
LEGACY_ROWS = frozenset({"400002", "900001", "900002", "900003", "900011", "900012", "900013",
                         "900014", "900015"})  # fmt: skip


def _split_name(code: str, name: str) -> tuple[str, str, str]:
    """(scheme name, Plan column, Option column) in the current NAVAll layout."""
    parts = name.rsplit(" - ", 2)
    if code in LEGACY_ROWS or len(parts) != 3:
        return name, "", ""
    return parts[0], parts[1], parts[2]


def navall_text() -> str:
    """The NAVAll sample in AMFI's current 8-column layout (header, sections, AMC lines, data
    rows with and without Plan/Option columns, a malformed line, an N.A. NAV)."""
    header = (
        "Scheme Code;ISIN Div Payout/ ISIN Growth;ISIN Div Reinvestment;Scheme Name;Plan;"
        "Option;Net Asset Value;Date"
    )
    lines = [header, ""]
    current: tuple[str, str] | None = None
    listed = [(c, s) for c, s in SCHEMES.items() if s[5]]
    listed.sort(key=lambda cs: (cs[1][2], cs[1][0], cs[0]))
    for n, (code, (amc, name, section, _, _, _)) in enumerate(listed):
        if current is None or current[0] != section:
            lines += ["", section, ""]
        if current != (section, amc):
            lines += [amc, ""]
        current = (section, amc)
        nav = "N.A." if code == NA_NAV_CODE else f"{series_nav(code, MASTER_DATE)[1]:.4f}"
        scheme, plan, option = _split_name(code, name)
        lines.append(f"{code};INF{n:09d}01;-;{scheme};{plan};{option};{nav};{MASTER_DATE:%d-%b-%Y}")
        if n == 2:
            lines.extend(MALFORMED_LINES)
    return "\r\n".join(lines) + "\r\n"


def mfapi_payload(code: str) -> dict[str, Any]:
    """The mfapi.in JSON of a scheme (newest first, dd-mm-yyyy dates, NAV as text)."""
    amc, name, *_ = SCHEMES[code]
    return {
        "meta": {"fund_house": amc, "scheme_type": "Open Ended Schemes", "scheme_code": int(code),
                 "scheme_name": name},
        "data": [{"date": f"{d:%d-%m-%Y}", "nav": f"{v:.5f}"} for d, v in reversed(nav_series(code))],
        "status": "SUCCESS",
    }  # fmt: skip


def build_refdata(directory: str | Path, workbook_expected: dict[str, Any]) -> dict[str, Any]:
    """Write ``navall_sample.txt``, ``mfapi/<code>.json`` and ``mfapi/search.json`` under
    ``directory``; return what L3 must conclude from them."""
    root = Path(directory)
    (root / "mfapi").mkdir(parents=True, exist_ok=True)
    (root / "navall_sample.txt").write_text(navall_text(), encoding="utf-8")
    for code in SCHEMES:
        (root / "mfapi" / f"{code}.json").write_text(json.dumps(mfapi_payload(code)), "utf-8")
    search = [{"schemeCode": int(c), "schemeName": n} for c, n in SEARCH_RESULTS]
    (root / "mfapi" / "search.json").write_text(json.dumps(search), encoding="utf-8")
    keys = {label: f["fund_key"] for label, f in workbook_expected["funds"].items()}
    m = "MATCHED"
    matches = {
        keys["alpha_bluechip"]: {"code": "100001", "status": m, "method": "nav_verified"},
        keys["alpha_manufacturing"]: {"code": "100011", "status": m, "method": "nav_verified"},
        keys["beta"]: {"code": "200001", "status": m, "method": "nav_verified_rename"},
        keys["gamma"]: {"code": "300001", "status": m, "method": "nav_verified"},
        keys["delta"]: {"code": None, "status": "NEEDS_CONFIRMATION", "method": "ambiguous",
                        "candidates": ["400001", "400002"]},
        keys["epsilon"]: {"code": "500001", "status": m, "method": "nav_verified"},
    }  # fmt: skip
    nifty50 = "900001"
    return {
        "dir": root,
        "l3_matches": matches,
        "labels": keys,
        "benchmarks": {"large_cap": nifty50, "flexi_cap": nifty50, "focused": nifty50,
                       "value": nifty50, "elss": nifty50, "mid_cap": "900011",
                       "small_cap": "900012", "large_and_mid": "900013", "thematic": "900014",
                       "sectoral": "900014", "default": "900014"},
        "counterparts": {"100001": "100002", "100011": "100012", "200001": "200001",
                         "300001": "300001", "500001": "500002", "200002": "200001",
                         "900015": "900014", "100003": "100004"},
        "listed": sum(1 for s in SCHEMES.values() if s[5]),
        "malformed": len(MALFORMED_LINES),
        "na_code": NA_NAV_CODE,
        "inactive_code": "500001",
        "search_codes": [c for c, _ in SEARCH_RESULTS],
    }  # fmt: skip
