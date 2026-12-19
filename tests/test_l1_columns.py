"""L1 column mapping: synonyms, fuzzy matching, whitelist and credential detection."""

from __future__ import annotations

import pytest

from ingest.columns import (
    CANONICAL,
    LEDGER,
    SUMMARY,
    is_credential_header,
    map_columns,
    normalise_header,
)
from tests.fixtures.make_messy_workbook import LEDGER_HEADERS, SUMMARY_HEADERS


def test_canonical_names() -> None:
    assert set(CANONICAL[LEDGER]) == {
        "name", "folio", "date", "amount", "nav", "code", "units", "txn_type",
    }  # fmt: skip
    assert set(CANONICAL[SUMMARY]) == {
        "name", "urn", "folio", "sip_amount", "sip_day", "start_date", "sheet_installments",
        "sheet_invested", "sheet_value", "sheet_interest", "sheet_xirr", "agent", "category",
        "target", "exit_load_text",
    }  # fmt: skip


def test_normalise_header() -> None:
    assert normalise_header(" Folio No. ") == "foliono"
    assert normalise_header("Amount (Rs)") == "amountrs"


def test_real_ledger_header() -> None:
    cmap = map_columns(LEDGER_HEADERS, LEDGER)
    assert cmap.columns == {"name": 0, "folio": 1, "date": 2, "amount": 3, "nav": 4, "code": 5}
    assert cmap.unmapped == 1  # XIRR is not a ledger column


def test_real_summary_header() -> None:
    cmap = map_columns(SUMMARY_HEADERS, SUMMARY)
    assert len(cmap.columns) == 15
    assert cmap.columns["name"] == 0 and cmap.columns["exit_load_text"] == 18
    assert cmap.columns["category"] == 12 and cmap.columns["sheet_xirr"] == 10
    assert cmap.dropped_credential == 3 and cmap.dropped_unnamed == 1
    assert sorted(cmap.discarded_indices) == [13, 14, 15, 16]
    assert not {13, 14, 15, 16} & set(cmap.columns.values())


@pytest.mark.parametrize(
    ("header", "canon"),
    [("Scheme", "name"), ("Fund Name", "name"), ("Amt", "amount"), ("Amount (Rs)", "amount"),
     ("Txn Date", "date"), ("Purchase NAV", "nav"), ("Units", "units"),
     ("Transaction Type", "txn_type"), ("Folio Numbr", "folio"), ("Amout", "amount")],
)  # fmt: skip
def test_ledger_variants(header: str, canon: str) -> None:
    assert map_columns([header], LEDGER).columns == {canon: 0}


@pytest.mark.parametrize(
    ("header", "canon"),
    [("MF Type", "name"), ("Additional Remarks CAMS", "exit_load_text"),
     ("Remarks", "exit_load_text"), ("Exit Load", "exit_load_text"), ("XIRR", "sheet_xirr"),
     ("Equivalent Recurring Rate of Compund Interest", "sheet_xirr"),
     ("Monthly Payment Day", "sip_day"), ("Type", "category"), ("Agent", "agent")],
)  # fmt: skip
def test_summary_variants(header: str, canon: str) -> None:
    assert map_columns([header], SUMMARY).columns == {canon: 0}


def test_unrelated_headers_discarded() -> None:
    cmap = map_columns(["Notes", "XIRR", 45000, "Comments"], LEDGER)
    assert cmap.columns == {} and cmap.unmapped == 4


def test_leftmost_duplicate_wins_and_start_offset() -> None:
    cmap = map_columns(["Date", "Amount", "Date", "MF Name"], LEDGER, start=10)
    assert cmap.columns == {"date": 10, "amount": 11, "name": 13}
    assert cmap.unmapped == 1
    assert "date" in cmap and cmap.get("nav") is None


def test_exact_beats_fuzzy_regardless_of_order() -> None:
    cmap = map_columns(["Amout", "Amount"], LEDGER)
    assert cmap.columns["amount"] == 1


def test_unnamed_and_whitespace_headers() -> None:
    cmap = map_columns([None, "  ", "Date"], LEDGER)
    assert cmap.dropped_unnamed == 2 and cmap.discarded_indices == [0, 1]


def test_credential_header_text_never_stored() -> None:
    cmap = map_columns(["MF Name", "password", "userid", "url", "Date", "Amount"], LEDGER)
    joined = " ".join(cmap.headers.values()).lower()
    assert "password" not in joined and "userid" not in joined and "url" not in joined
    assert cmap.dropped_credential == 3


def test_is_credential_header_none() -> None:
    assert not is_credential_header(None)


def test_unknown_kind() -> None:
    with pytest.raises(ValueError, match="Unknown column kind"):
        map_columns(["Date"], "nps")
