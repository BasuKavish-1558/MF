"""Header -> canonical column mapping (L1).

Whitelist rule: only headers that map to a canonical name are kept. Every other column,
including credential-like columns (url, user id, password, PIN, OTP, ...) and unnamed columns,
is discarded. Discarded columns are only *counted*; their header text and values are never
stored, logged or reported.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from rapidfuzz import fuzz, process

LEDGER = "ledger"
SUMMARY = "summary"
FUZZY_CUTOFF = 85

CANONICAL: dict[str, dict[str, tuple[str, ...]]] = {
    LEDGER: {
        "name": (
            "MF Name",
            "Scheme",
            "Scheme Name",
            "Fund Name",
            "Fund",
            "Mutual Fund",
            "Mutual Fund Name",
        ),
        "folio": ("Folio No.", "Folio", "Folio Number", "Folio No", "Folio #"),
        "date": ("Date", "Txn Date", "Transaction Date", "Trade Date", "Investment Date"),
        "amount": (
            "Amount",
            "Amt",
            "Amount (Rs)",
            "Amount (Rs.)",
            "Amount (INR)",
            "Amount Rs",
            "Txn Amount",
            "Transaction Amount",
            "Value",
        ),
        "nav": ("NAV", "Purchase NAV", "NAV (Rs)", "Price", "Rate"),
        "code": ("MF Code", "Scheme Code", "AMFI Code", "Fund Code", "Code"),
        "units": ("Units", "Unit", "No. of Units", "Quantity", "Qty"),
        "txn_type": ("Type", "Transaction Type", "Txn Type", "Transaction", "Description"),
    },
    SUMMARY: {
        "name": (
            "MF Type",
            "MF Name",
            "Scheme",
            "Scheme Name",
            "Fund Name",
            "Fund",
            "Mutual Fund",
        ),
        "urn": ("URN", "SIP URN", "URN No", "URN Number", "Mandate URN"),
        "folio": ("Folio No.", "Folio", "Folio Number", "Folio No"),
        "sip_amount": (
            "SIP Amount (Rs)",
            "SIP Amount",
            "SIP Amt",
            "SIP Amount (Rs.)",
            "Installment Amount",
            "Monthly Amount",
        ),
        "sip_day": (
            "Monthly Payment Day",
            "SIP Day",
            "SIP Date",
            "Debit Day",
            "Payment Day",
            "Debit Date",
        ),
        "start_date": ("Start Date", "SIP Start Date", "Start", "Commencement Date"),
        "sheet_installments": (
            "No. of Monthly Installments",
            "No of Monthly Installments",
            "Installments",
            "No. of Installments",
            "Instalments",
        ),
        "sheet_invested": (
            "Current Investment",
            "Invested",
            "Total Invested",
            "Investment",
            "Amount Invested",
            "Invested Amount",
        ),
        "sheet_value": ("Current Value", "Market Value", "Present Value", "Value"),
        "sheet_interest": ("Interest", "Gain", "Gain/Loss", "Profit", "Returns"),
        "sheet_xirr": (
            "Equivalent Recurring Rate of Compund Interest",
            "Equivalent Recurring Rate of Compound Interest",
            "XIRR",
            "XIRR %",
        ),
        "agent": ("Agent (BM/KB)", "Agent", "Broker", "Distributor", "Advisor"),
        "category": ("Type", "Category", "Fund Type", "Scheme Type", "Fund Category"),
        "target": ("Target", "Goal", "Target Amount", "Target Value"),
        "exit_load_text": (
            "Additional Remarks CAMS",
            "Additional Remarks",
            "Remarks",
            "Exit Load",
            "Exit Load Remarks",
        ),
    },
}

_CREDENTIAL_RE = re.compile(
    r"(?<![a-z])("
    r"url|links?|web\s*site|"
    r"user\s*[-_.]?\s*id|user\s*[-_.]?\s*name|log\s*-?\s*in|e\s*-?\s*mail|"
    r"pass\s*words?|passwd|pwd|[mt]?pin|otp"
    r")(?![a-z])"
)


def normalise_header(header: Any) -> str:
    """Lower-case a header and strip everything except letters and digits."""
    return re.sub(r"[^a-z0-9]", "", str(header).lower())


def is_credential_header(header: Any) -> bool:
    """True if a header looks like it holds credentials (url, user id, password, PIN, OTP...)."""
    if header is None:
        return False
    return bool(_CREDENTIAL_RE.search(str(header).lower()))


def _is_blank(value: Any) -> bool:
    return value is None or (isinstance(value, str) and not value.strip())


_EXACT: dict[str, dict[str, str]] = {
    kind: {normalise_header(s): canon for canon, syns in table.items() for s in syns}
    for kind, table in CANONICAL.items()
}


@dataclass
class ColumnMap:
    """Result of mapping one header row.

    Attributes:
        kind: ``"ledger"`` or ``"summary"``.
        columns: canonical name -> absolute 0-based column index (whitelisted columns only).
        headers: canonical name -> the (non-credential) header text that was mapped.
        dropped_credential: number of credential-like columns discarded.
        dropped_unnamed: number of unnamed (blank header) columns discarded.
        unmapped: number of other named columns discarded.
        discarded_indices: absolute indices of credential and unnamed columns (for redaction).
        bounds: inclusive (first_col, last_col) of the table, when known.
    """

    kind: str
    columns: dict[str, int] = field(default_factory=dict)
    headers: dict[str, str] = field(default_factory=dict)
    dropped_credential: int = 0
    dropped_unnamed: int = 0
    unmapped: int = 0
    discarded_indices: list[int] = field(default_factory=list)
    bounds: tuple[int, int] | None = None

    def __contains__(self, canonical: object) -> bool:
        return canonical in self.columns

    def get(self, canonical: str) -> int | None:
        """Absolute column index of ``canonical``, or ``None`` if not mapped."""
        return self.columns.get(canonical)


def map_columns(headers: list, kind: str = LEDGER, start: int = 0) -> ColumnMap:
    """Map a header row to canonical names for ``kind`` (``"ledger"`` or ``"summary"``).

    Exact match after normalising first, then ``rapidfuzz`` (ratio >= 85) for the rest. Each
    canonical name is taken by its leftmost match. ``start`` is added to every index, so a
    slice of a row can be mapped while keeping absolute column numbers.

    Raises:
        ValueError: if ``kind`` is unknown.
    """
    if kind not in CANONICAL:
        raise ValueError(f"Unknown column kind {kind!r}; expected 'ledger' or 'summary'.")
    exact = _EXACT[kind]
    result = ColumnMap(kind=kind)
    pending: list[tuple[int, str, str]] = []  # (index, normalised, original) for fuzzy pass

    for offset, header in enumerate(headers):
        index = start + offset
        if _is_blank(header):
            result.dropped_unnamed += 1
            result.discarded_indices.append(index)
            continue
        if is_credential_header(header):
            result.dropped_credential += 1
            result.discarded_indices.append(index)
            continue
        norm = normalise_header(header)
        canon = exact.get(norm)
        if canon is not None and canon not in result.columns:
            result.columns[canon] = index
            result.headers[canon] = str(header).strip()
        else:
            pending.append((index, norm, str(header).strip()))

    choices = list(exact)
    for index, norm, original in pending:
        match = process.extractOne(norm, choices, scorer=fuzz.ratio, score_cutoff=FUZZY_CUTOFF)
        canon = exact[match[0]] if match and norm else None
        if canon is not None and canon not in result.columns:
            result.columns[canon] = index
            result.headers[canon] = original
        else:
            result.unmapped += 1
    return result
