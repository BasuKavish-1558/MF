"""Data-health checks (L2). One pure function per check: ``(ctx) -> list[Issue]``.

Checks only read the context; they never modify transactions or funds_meta.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import date
from functools import cached_property
from itertools import pairwise
from typing import Any

import pandas as pd

from core.utils import fmt_inr, parse_money
from ingest.ledger import fund_house
from quality.issues import FixAction, Issue, Severity, make_issue
from quality.link import folio_digits

TOLERANCE_INR = 1.0
START_DATE_TOLERANCE_DAYS = 7
SIP_GAP_DAYS = 40
SWITCH_NOTE_TOLERANCE = 0.005
_CASH_IN = ("BUY", "SWITCH_IN")
_NOTE_AMOUNT_RE = re.compile(r"(?:\brs\.?|\binr|₹)\s*([0-9][0-9,]*(?:\.[0-9]+)?)", re.IGNORECASE)


def _d(value: Any) -> str:
    """Date for messages: ``06-Apr-2025``."""
    return value.strftime("%d-%b-%Y") if hasattr(value, "strftime") else "—"


def _missing(value: Any) -> bool:
    return value is None or (not isinstance(value, str) and pd.isna(value))


@dataclass(frozen=True)
class CheckContext:
    """Read-only inputs shared by all checks."""

    transactions: pd.DataFrame
    funds_meta: pd.DataFrame | None
    links: pd.DataFrame
    as_on_date: date | None

    @cached_property
    def holdings(self) -> dict[str, pd.DataFrame]:
        """fund_key -> that holding's rows, in original order."""
        return {k: g for k, g in self.transactions.groupby("fund_key", sort=False)}

    @cached_property
    def linked_summary(self) -> dict[str, pd.Series]:
        """fund_key -> its linked summary row."""
        if self.funds_meta is None or self.links.empty:
            return {}
        by_row = self.funds_meta.set_index("src_row")
        return {
            r.fund_key: by_row.loc[int(r.summary_src_row)]
            for r in self.links.itertuples(index=False)
        }

    def name(self, fund_key: str) -> str:
        """Display name of a holding."""
        return str(self.holdings[fund_key]["fund_name_raw"].iloc[0]).strip()


def _first_row(rows: pd.DataFrame) -> int:
    return int(rows["src_row"].min())


def _ledger_invested(rows: pd.DataFrame) -> float:
    return float(-rows.loc[rows["type"].isin(_CASH_IN), "amount"].sum())


def _valuation(rows: pd.DataFrame) -> float | None:
    vals = rows.loc[rows["type"] == "VALUATION", "amount"].dropna()
    return float(vals.iloc[-1]) if len(vals) else None


def _non_valuation(rows: pd.DataFrame) -> pd.DataFrame:
    return rows[rows["type"] != "VALUATION"]


def _linked(ctx: CheckContext) -> Iterator[tuple[str, pd.DataFrame, pd.Series]]:
    for key, summary in ctx.linked_summary.items():
        yield key, ctx.holdings[key], summary


# --------------------------------------------------------------------------- ledger checks


def check_duplicates(ctx: CheckContext) -> list[Issue]:
    """DUPLICATE_TXN: same fund_key + date + amount + nav (VALUATION excluded)."""
    df = _non_valuation(ctx.transactions)
    df = df[df["date"].notna() & df["amount"].notna()]
    issues = []
    for (key, d, amount, nav), grp in df.groupby(
        ["fund_key", "date", "amount", "nav"], sort=False, dropna=False
    ):
        if len(grp) < 2:
            continue
        drop = tuple(grp["txn_id"].iloc[1:])
        nav_text = "—" if pd.isna(nav) else f"{nav:g}"
        issues.append(
            make_issue(
                "DUPLICATE_TXN", Severity.WARNING, FixAction.DROP_ROW, False,
                fund_key=key, fund_name=ctx.name(key), src_rows=grp["src_row"], txn_ids=drop,
                key_values=(d, amount, nav_text),
                message=(
                    f"{len(grp)} identical rows on {_d(d)}: {fmt_inr(amount)} at NAV {nav_text}. "
                    f"Fix keeps the first and drops {len(drop)}."
                ),
                details={"keep_txn_id": grp["txn_id"].iloc[0], "related_txn_ids": list(grp["txn_id"]),
                         "count": len(grp)},
            )
        )  # fmt: skip
    return issues


def check_same_day(ctx: CheckContext) -> list[Issue]:
    """SAME_DAY_MULTIPLE: >= 2 non-valuation rows on one day that are not exact duplicates."""
    df = _non_valuation(ctx.transactions)
    df = df[df["date"].notna()]
    # Only (fund, day) groups with 2+ rows can qualify; dropping the rest first keeps the
    # groups' order and avoids building a frame per single-row day.
    size = df.groupby(["fund_key", "date"], sort=False)["date"].transform("size")
    df = df[size.fillna(0).to_numpy() >= 2]
    issues = []
    for (key, d), grp in df.groupby(["fund_key", "date"], sort=False):
        distinct = grp[["amount", "nav"]].astype(str).drop_duplicates()
        if len(grp) < 2 or len(distinct) < 2:
            continue
        amounts = ", ".join(fmt_inr(a) for a in grp["amount"])
        issues.append(
            make_issue(
                "SAME_DAY_MULTIPLE", Severity.INFO, FixAction.CONFIRM, False,
                fund_key=key, fund_name=ctx.name(key), src_rows=grp["src_row"],
                key_values=(d,), message=f"{len(grp)} transactions on {_d(d)}: {amounts}.",
                details={"related_txn_ids": list(grp["txn_id"]), "amounts": list(grp["amount"])},
            )
        )  # fmt: skip
    return issues


def check_code_mismatch(ctx: CheckContext) -> list[Issue]:
    """CODE_MISMATCH: code_raw differs from the holding's most common code."""
    issues = []
    for key, rows in ctx.holdings.items():
        coded = rows[rows["code_raw"].notna()]
        if coded.empty:
            continue
        common = Counter(coded["code_raw"]).most_common(1)[0][0]
        odd = coded[coded["code_raw"] != common]
        if odd.empty:
            continue
        codes = sorted(set(odd["code_raw"]))
        issues.append(
            make_issue(
                "CODE_MISMATCH", Severity.INFO, FixAction.KEEP, True,
                fund_key=key, fund_name=ctx.name(key), src_rows=odd["src_row"],
                txn_ids=odd["txn_id"], key_values=(common, *codes),
                message=(
                    f"{len(odd)} row(s) carry MF code {', '.join(codes)} instead of the "
                    f"holding's usual code {common}."
                ),
                details={"expected_code": common, "codes": codes},
            )
        )  # fmt: skip
    return issues


def check_unsorted(ctx: CheckContext) -> list[Issue]:
    """UNSORTED_BLOCK: dates not ascending in sheet order (VALUATION and blank dates ignored)."""
    issues = []
    for key, rows in ctx.holdings.items():
        dated = _non_valuation(rows)
        dated = dated[dated["date"].notna()]
        dates = list(dated["date"])
        breaks = sum(1 for a, b in pairwise(dates) if b < a)
        if not breaks:
            continue
        issues.append(
            make_issue(
                "UNSORTED_BLOCK", Severity.INFO, FixAction.SORT_BLOCK, True,
                fund_key=key, fund_name=ctx.name(key), src_rows=[_first_row(rows)],
                txn_ids=rows["txn_id"], key_values=(len(rows),),
                message=(
                    f"Rows are not in date order ({breaks} place(s) where a date goes "
                    "backwards). Fix sorts the holding by date, valuation last."
                ),
                details={"breaks": breaks},
            )
        )  # fmt: skip
    return issues


def check_missing(ctx: CheckContext) -> list[Issue]:
    """MISSING_DATE / MISSING_AMOUNT: a null date/amount or an L1 parse note."""
    issues = []
    df = ctx.transactions
    bad = df[df["date"].isna() | df["amount"].isna() | df["parse_note"].notna()]
    for r in bad.itertuples(index=False):
        note = None if _missing(r.parse_note) else str(r.parse_note)
        codes = []
        if _missing(r.date):
            codes.append("MISSING_DATE")
        if _missing(r.amount) or (not codes and note):
            codes.append("MISSING_AMOUNT")
        for code in codes:
            what = "date" if code == "MISSING_DATE" else "usable amount"
            issues.append(
                make_issue(
                    code, Severity.ERROR, FixAction.DROP_ROW, False,
                    fund_key=r.fund_key, fund_name=ctx.name(r.fund_key), src_rows=[r.src_row],
                    txn_ids=[r.txn_id],
                    message=(
                        f"Row {r.src_row} has no {what} (amount {fmt_inr(r.amount)}, date "
                        f"{_d(r.date)}{', note: ' + note if note else ''}). Fix drops the row."
                    ),
                    details={"parse_note": note},
                )
            )  # fmt: skip
    return issues


def check_nav(ctx: CheckContext) -> list[Issue]:
    """ZERO_OR_NEGATIVE_NAV: nav <= 0 (a null NAV is fine; L3 fills it)."""
    df = ctx.transactions
    bad = df[df["nav"].notna() & (df["nav"] <= 0)]
    return [
        make_issue(
            "ZERO_OR_NEGATIVE_NAV", Severity.ERROR, FixAction.DROP_ROW, False,
            fund_key=r.fund_key, fund_name=ctx.name(r.fund_key), src_rows=[r.src_row],
            txn_ids=[r.txn_id], key_values=(r.nav,),
            message=(
                f"Row {r.src_row} ({_d(r.date)}, {fmt_inr(r.amount)}) has NAV {r.nav:g}. "
                "Fix drops the row."
            ),
            details={"nav": r.nav},
        )
        for r in bad.itertuples(index=False)
    ]  # fmt: skip


def check_future(ctx: CheckContext) -> list[Issue]:
    """FUTURE_DATE: dated after the portfolio's as-on date."""
    if ctx.as_on_date is None:
        return []
    df = ctx.transactions
    bad = df[df["date"].map(lambda d: d is not None and not _missing(d) and d > ctx.as_on_date)]
    return [
        make_issue(
            "FUTURE_DATE", Severity.ERROR, FixAction.DROP_ROW, False,
            fund_key=r.fund_key, fund_name=ctx.name(r.fund_key), src_rows=[r.src_row],
            txn_ids=[r.txn_id], key_values=(r.date,),
            message=(
                f"Row {r.src_row} is dated {_d(r.date)}, after the as-on date "
                f"{_d(ctx.as_on_date)} ({fmt_inr(r.amount)}). Fix drops the row."
            ),
            details={"date": r.date, "as_on_date": ctx.as_on_date},
        )
        for r in bad.itertuples(index=False)
    ]  # fmt: skip


# --------------------------------------------------------------------------- summary checks


def _summary_issue(
    code: str,
    severity: Severity,
    key: str,
    ctx: CheckContext,
    summary: pd.Series,
    message: str,
    key_values: tuple,
    details: dict[str, Any],
) -> Issue:
    return make_issue(
        code, severity, FixAction.USE_LEDGER_VALUE, True,
        fund_key=key, fund_name=ctx.name(key), src_rows=[int(summary.name)],
        key_values=key_values, message=message, details=details,
    )  # fmt: skip


def check_summary_totals(ctx: CheckContext) -> list[Issue]:
    """SUMMARY_INCLUDES_VALUATION (sheet invested = ledger invested - valuation) or else
    SUMMARY_TOTAL_MISMATCH (sheet invested differs from ledger invested by more than Rs 1)."""
    issues = []
    for key, rows, summary in _linked(ctx):
        sheet = summary["sheet_invested"]
        if _missing(sheet):
            continue
        ledger, val = _ledger_invested(rows), _valuation(rows)
        if val is not None and abs(sheet - (ledger - val)) <= TOLERANCE_INR:
            issues.append(
                _summary_issue(
                    "SUMMARY_INCLUDES_VALUATION", Severity.ERROR, key, ctx, summary,
                    f"Sheet invested {fmt_inr(sheet)} equals ledger invested {fmt_inr(ledger)} "
                    f"minus the valuation {fmt_inr(val)}: the sheet formula summed the valuation "
                    f"row. Using the ledger value {fmt_inr(ledger)}.",
                    (round(sheet, 2), round(ledger, 2), round(val, 2)),
                    {"sheet_value": sheet, "ledger_value": ledger, "valuation": val},
                )
            )  # fmt: skip
        elif abs(sheet - ledger) > TOLERANCE_INR:
            issues.append(
                _summary_issue(
                    "SUMMARY_TOTAL_MISMATCH", Severity.WARNING, key, ctx, summary,
                    f"Sheet invested {fmt_inr(sheet)} vs ledger {fmt_inr(ledger)} "
                    f"(difference {fmt_inr(ledger - sheet)}). Using the ledger value.",
                    (round(sheet, 2), round(ledger, 2)),
                    {"sheet_value": sheet, "ledger_value": ledger, "difference": ledger - sheet},
                )
            )  # fmt: skip
    return issues


def check_summary_value(ctx: CheckContext) -> list[Issue]:
    """SUMMARY_VALUE_MISMATCH (vs the VALUATION row) and EXITED_HOLDING_HAS_VALUE."""
    issues = []
    for key, rows, summary in _linked(ctx):
        sheet = summary["sheet_value"]
        if _missing(sheet):
            continue
        val = _valuation(rows)
        if val is None and sheet > 0:
            issues.append(
                _summary_issue(
                    "EXITED_HOLDING_HAS_VALUE", Severity.WARNING, key, ctx, summary,
                    f"The holding has no valuation row (fully switched out or redeemed) but the "
                    f"sheet shows a current value of {fmt_inr(sheet)}. Using the ledger (no "
                    "current value).",
                    (round(sheet, 2),),
                    {"sheet_value": sheet, "ledger_value": None},
                )
            )  # fmt: skip
        elif val is not None and abs(sheet - val) > TOLERANCE_INR:
            issues.append(
                _summary_issue(
                    "SUMMARY_VALUE_MISMATCH", Severity.WARNING, key, ctx, summary,
                    f"Sheet current value {fmt_inr(sheet)} vs valuation row {fmt_inr(val)} "
                    f"(difference {fmt_inr(val - sheet)}). Using the ledger value.",
                    (round(sheet, 2), round(val, 2)),
                    {"sheet_value": sheet, "ledger_value": val, "difference": val - sheet},
                )
            )  # fmt: skip
    return issues


def check_summary_xirr(ctx: CheckContext) -> list[Issue]:
    """SUMMARY_XIRR_SUSPECT: sheet XIRR is 0 or blank for a holding with buys and a valuation."""
    issues = []
    for key, rows, summary in _linked(ctx):
        xirr = summary["sheet_xirr"]
        if not (_missing(xirr) or xirr == 0):
            continue
        if (rows["type"] == "BUY").any() and _valuation(rows) is not None:
            shown = "blank" if _missing(xirr) else "0"
            issues.append(
                _summary_issue(
                    "SUMMARY_XIRR_SUSPECT", Severity.WARNING, key, ctx, summary,
                    f"Sheet XIRR is {shown} although the holding has purchases and a current "
                    "value. XIRR will be computed from the ledger.",
                    (shown,),
                    {"sheet_value": None if _missing(xirr) else xirr},
                )
            )  # fmt: skip
    return issues


def check_start_date(ctx: CheckContext) -> list[Issue]:
    """START_DATE_MISMATCH: sheet start date vs first ledger date, more than 7 days apart."""
    issues = []
    for key, rows, summary in _linked(ctx):
        start = summary["start_date"]
        dates = _non_valuation(rows)["date"].dropna()
        if _missing(start) or dates.empty:
            continue
        first = min(dates)
        gap = abs((start - first).days)
        if gap > START_DATE_TOLERANCE_DAYS:
            issues.append(
                _summary_issue(
                    "START_DATE_MISMATCH", Severity.WARNING, key, ctx, summary,
                    f"Sheet start date {_d(start)} vs first ledger transaction {_d(first)} "
                    f"({gap} days apart). Using the ledger date.",
                    (start, first),
                    {"sheet_value": start, "ledger_value": first, "difference_days": gap},
                )
            )  # fmt: skip
    return issues


def check_folio_conflict(ctx: CheckContext) -> list[Issue]:
    """FOLIO_CONFLICT: linked summary folio digits differ from the ledger folio digits."""
    issues = []
    for key, rows, summary in _linked(ctx):
        s_folio, l_folio = folio_digits(summary["folio"]), folio_digits(rows["folio"].iloc[0])
        if s_folio and l_folio and s_folio != l_folio:
            issues.append(
                make_issue(
                    "FOLIO_CONFLICT", Severity.WARNING, FixAction.CONFIRM, False,
                    fund_key=key, fund_name=ctx.name(key), src_rows=[int(summary.name)],
                    key_values=(s_folio, l_folio),
                    message=(
                        f"Summary folio {summary['folio']} differs from ledger folio "
                        f"{rows['folio'].iloc[0]}. Please confirm which is right."
                    ),
                    details={"sheet_value": summary["folio"], "ledger_value": rows["folio"].iloc[0]},
                )
            )  # fmt: skip
    return issues


def check_folio_shared(ctx: CheckContext) -> list[Issue]:
    """FOLIO_SHARED_ACROSS_AMC: one folio number in holdings of different fund houses."""
    by_folio: dict[str, list[str]] = {}
    for key, rows in ctx.holdings.items():
        digits = folio_digits(rows["folio"].iloc[0])
        if digits:
            by_folio.setdefault(digits, []).append(key)
    issues = []
    for digits, keys in by_folio.items():
        houses = {fund_house(ctx.name(k)) for k in keys}
        if len(houses) < 2:
            continue
        names = [ctx.name(k) for k in keys]
        issues.append(
            make_issue(
                "FOLIO_SHARED_ACROSS_AMC", Severity.WARNING, FixAction.CONFIRM, False,
                fund_key="", fund_name=" + ".join(names),
                src_rows=[_first_row(ctx.holdings[k]) for k in keys], key_values=(digits,),
                message=(
                    f"Folio {digits} is used by {len(keys)} holdings of different fund houses "
                    f"({', '.join(sorted(houses))}). A folio belongs to one fund house; please "
                    "confirm."
                ),
                details={"folio": digits, "fund_keys": keys},
            )
        )  # fmt: skip
    return issues


def _note_amount(text: Any) -> float | None:
    if not isinstance(text, str) or "switch" not in text.lower():
        return None
    match = _NOTE_AMOUNT_RE.search(text)
    return parse_money(match.group(1)) if match else None


def check_switch_note(ctx: CheckContext) -> list[Issue]:
    """SWITCH_NOTE_MISMATCH: a summary note's switch amount matches no SWITCH_IN nor their sum."""
    issues = []
    for key, rows, summary in _linked(ctx):
        note = next(
            (a for f in ("name_raw", "target", "exit_load_text")
             if (a := _note_amount(summary.get(f))) is not None),
            None,
        )  # fmt: skip
        if note is None:
            continue
        ins = [abs(a) for a in rows.loc[rows["type"] == "SWITCH_IN", "amount"].dropna()]
        total = sum(ins)
        options = [*ins, total] if ins else []
        if any(abs(note - x) <= SWITCH_NOTE_TOLERANCE * max(note, x) for x in options if x):
            continue
        ins_text = " / ".join(fmt_inr(a) for a in ins) or "none"
        issues.append(
            make_issue(
                "SWITCH_NOTE_MISMATCH", Severity.WARNING, FixAction.CONFIRM, False,
                fund_key=key, fund_name=ctx.name(key), src_rows=[int(summary.name)],
                key_values=(round(note, 2), round(total, 2)),
                message=(
                    f"Sheet note says {fmt_inr(note)} was switched in, but the ledger's "
                    f"switch-ins are {ins_text} (total {fmt_inr(total)}). Please confirm."
                ),
                details={"note_amount": note, "switch_in_amounts": ins, "switch_in_total": total},
            )
        )  # fmt: skip
    return issues


def _sip_holdings(ctx: CheckContext) -> Iterator[tuple[str, pd.DataFrame]]:
    for key, rows, summary in _linked(ctx):
        if summary["mode"] == "SIP":
            yield key, rows


def check_sip_gap(ctx: CheckContext) -> list[Issue]:
    """SIP_GAP: SIP holding with > 40 days between consecutive BUYs."""
    issues = []
    for key, rows in _sip_holdings(ctx):
        buys = rows[(rows["type"] == "BUY") & rows["date"].notna()].sort_values(
            "date", kind="stable"
        )
        dates = list(buys["date"])
        gaps = [(a, b) for a, b in pairwise(dates) if (b - a).days > SIP_GAP_DAYS]
        if not gaps:
            continue
        text = "; ".join(f"{_d(a)} → {_d(b)} ({(b - a).days} days)" for a, b in gaps)
        issues.append(
            make_issue(
                "SIP_GAP", Severity.INFO, FixAction.KEEP, True,
                fund_key=key, fund_name=ctx.name(key), src_rows=[_first_row(rows)],
                key_values=tuple(f"{a}>{b}" for a, b in gaps),
                message=f"SIP has {len(gaps)} gap(s) longer than {SIP_GAP_DAYS} days: {text}.",
                details={"gaps": [(a, b, (b - a).days) for a, b in gaps]},
            )
        )  # fmt: skip
    return issues


def check_irregular_sip(ctx: CheckContext) -> list[Issue]:
    """IRREGULAR_SIP_AMOUNT: SIP holding BUYs that differ from its most common BUY amount."""
    issues = []
    for key, rows in _sip_holdings(ctx):
        buys = rows[(rows["type"] == "BUY") & rows["amount"].notna()]
        if buys.empty:
            continue
        common = Counter(buys["amount"]).most_common(1)[0][0]
        odd = buys[buys["amount"] != common]
        if odd.empty:
            continue
        amounts = ", ".join(
            f"{fmt_inr(a)} on {_d(d)}" for a, d in zip(odd["amount"], odd["date"], strict=True)
        )
        issues.append(
            make_issue(
                "IRREGULAR_SIP_AMOUNT", Severity.INFO, FixAction.KEEP, True,
                fund_key=key, fund_name=ctx.name(key), src_rows=odd["src_row"],
                txn_ids=odd["txn_id"], key_values=(common,),
                message=f"Usual SIP is {fmt_inr(common)}; {len(odd)} purchase(s) differ: {amounts}.",
                details={"usual_amount": common, "amounts": list(odd["amount"])},
            )
        )  # fmt: skip
    return issues


def check_unlinked(ctx: CheckContext) -> list[Issue]:
    """UNLINKED_HOLDING / UNLINKED_SUMMARY_ROW: linking found no partner."""
    issues = []
    linked_keys = set(ctx.links["fund_key"]) if not ctx.links.empty else set()
    for key, rows in ctx.holdings.items():
        if key not in linked_keys and ctx.funds_meta is not None:
            issues.append(
                make_issue(
                    "UNLINKED_HOLDING", Severity.WARNING, FixAction.CONFIRM, False,
                    fund_key=key, fund_name=ctx.name(key), src_rows=[_first_row(rows)],
                    message="No row in the summary sheet matches this holding (by name).",
                    details={"folio": rows["folio"].iloc[0]},
                )
            )  # fmt: skip
    if ctx.funds_meta is None:
        return issues
    linked_rows = set(ctx.links["summary_src_row"]) if not ctx.links.empty else set()
    for s in ctx.funds_meta.itertuples(index=False):
        if int(s.src_row) not in linked_rows:
            issues.append(
                make_issue(
                    "UNLINKED_SUMMARY_ROW", Severity.WARNING, FixAction.CONFIRM, False,
                    fund_key="", fund_name=str(s.name_raw).strip(), src_rows=[s.src_row],
                    key_values=(str(s.name_raw).strip(),),
                    message=(
                        f"Summary row {s.src_row} matches no ledger holding; its figures are "
                        "not used."
                    ),
                    details={"folio": s.folio},
                )
            )  # fmt: skip
    return issues


ALL_CHECKS: tuple[Callable[[CheckContext], list[Issue]], ...] = (
    check_duplicates,
    check_same_day,
    check_code_mismatch,
    check_unsorted,
    check_missing,
    check_nav,
    check_future,
    check_summary_totals,
    check_summary_value,
    check_summary_xirr,
    check_start_date,
    check_folio_conflict,
    check_folio_shared,
    check_switch_note,
    check_sip_gap,
    check_irregular_sip,
    check_unlinked,
)


def run_checks(ctx: CheckContext) -> list[Issue]:
    """Run every check and return all issues (unsorted)."""
    return [issue for check in ALL_CHECKS for issue in check(ctx)]
