"""L8 privacy: no folio (unmasked), URN, fund key or credential in any exported file.

Each file is read back the way a recipient could: the .xlsx unzipped (every XML text node and
attribute), the PDF through pypdf. Every table of every export passes ``privacy_scrub``.
"""

from __future__ import annotations

import pandas as pd
import pytest

from export import common as E
from export import excel as XL
from export import pdf as PDF
from export import views as V
from ingest.columns import is_credential_header
from tests.l8_helpers import (
    NO_CHARTS,
    PAGE_IDS,
    build,
    found,
    frame_text,
    identifiers,
    load_workbook_quiet,
    pdf_pages,
    pdf_reader,
    xlsx_strings,
    xlsx_text,
)

RAW_COLUMNS = {"fund_key", "txn_id", "src_row", "src_sheet", "code_raw", "quality_flags",
               "parse_note", "block_id", "link_id", "urn", "folio", "fund_name_raw"}  # fmt: skip


def _long(idents: set[str]) -> set[str]:
    return {i for i in idents if len(i) > 4}


@pytest.mark.parametrize("page", PAGE_IDS)
def test_no_identifier_in_the_excel_file(l7_env, l7_bundle, l8_files, page) -> None:
    idents = identifiers(l7_env, l7_bundle)
    data = l8_files[page]["xlsx"]
    assert found(xlsx_strings(data), idents) == []  # what a reader sees, 4-digit folios too
    assert found(xlsx_text(data), _long(idents)) == []  # every XML text node and attribute


@pytest.mark.parametrize("page", PAGE_IDS)
def test_no_identifier_in_the_pdf(l7_env, l7_bundle, l8_files, page) -> None:
    idents = identifiers(l7_env, l7_bundle)
    data = l8_files[page]["pdf"]
    text = "\n".join(pdf_pages(data))
    assert found(text, idents) == []
    info = pdf_reader(data).metadata
    assert found(" ".join(str(v) for v in info.values()), idents) == []


@pytest.mark.parametrize("page", PAGE_IDS)
def test_tables_hold_no_raw_or_credential_column(l8_files, page) -> None:
    view = l8_files[page]["view"]
    for name, df in view.tables.items():
        cols = {str(c).lower() for c in df.columns}
        assert not cols & RAW_COLUMNS - {"folio"}, (page, name, cols & RAW_COLUMNS)
        assert not [c for c in df.columns if is_credential_header(c)], (page, name)
        assert not [c for c in df.columns if E.is_dropped_column(c)], (page, name)


def test_fund_detail_shows_only_the_masked_folio(l7_bundle, l8_files) -> None:
    view = l8_files["fund_detail"]["view"]
    detail = view.tables["Fund"].set_index("Field")["Detail"]
    key = min(l7_bundle.view["fund_key"], key=lambda k: l7_bundle.names[k])
    folio = l7_bundle.view.set_index("fund_key").at[key, "folio"]
    assert detail["Folio"] == E.mask_folio(folio)
    assert detail["Folio"].startswith("XXXX")


def test_long_folios_keep_the_last_four_in_every_format(l7_bundle, tmp_path) -> None:
    """Real folios are longer than the fixture's: XXXX + the last 4 digits, everywhere."""
    folio = "9876543210"
    view = E.ExportView(
        page="fund_detail", title=f"Fund Detail: Alpha (folio {folio})",
        tables={"Fund": pd.DataFrame({"Field": ["Folio", "Note"],
                                      "Detail": [E.mask_folio(folio), f"folio {folio} noted"]}),
                "Ledger": pd.DataFrame({"Folio": [folio], "Amount": [1.0]})},
        kpis={"Folio": folio}, charts=(), filter_text=f'Name contains "{folio}"',
        identifiers=frozenset({folio}), footer="f")  # fmt: skip
    x = XL.workbook_bytes(view, NO_CHARTS)
    p = PDF.pdf_bytes(view, NO_CHARTS)
    for text in (xlsx_text(x), "\n".join(pdf_pages(p))):
        assert folio not in text
        assert "XXXX3210" in text


def test_every_table_passes_privacy_scrub(l7_bundle, monkeypatch) -> None:
    seen: list[int] = []
    real = V.privacy_scrub

    def spy(df, identifiers=()):
        out = real(df, identifiers)
        seen.append(id(out))
        return out

    monkeypatch.setattr(V, "privacy_scrub", spy)
    for page in PAGE_IDS:
        seen.clear()
        view = build(l7_bundle, page)
        assert {id(df) for df in view.tables.values()} <= set(seen), page


def test_the_writers_scrub_again(monkeypatch) -> None:
    calls: list[str] = []
    real = E.privacy_scrub

    def spy(df, identifiers=()):
        calls.append(",".join(map(str, df.columns)))
        return real(df, identifiers)

    monkeypatch.setattr(XL, "privacy_scrub", spy)
    monkeypatch.setattr(PDF, "privacy_scrub", spy)
    df = pd.DataFrame({"Fund": ["a"], "URN": ["U-1"], "Folio": ["12345678"]})
    view = E.ExportView(page="overview", title="t", tables={"T": df}, kpis={}, charts=(),
                        filter_text="")  # fmt: skip
    x = XL.workbook_bytes(view, NO_CHARTS)
    p = PDF.pdf_bytes(view, NO_CHARTS)
    assert calls and all("URN" in c for c in calls)
    for text in (xlsx_text(x), "\n".join(pdf_pages(p))):
        assert "U-1" not in text and "12345678" not in text and "XXXX5678" in text


@pytest.mark.parametrize("header", [
    "URL", "Login URL", "Website", "Web site", "Link", "Links", "User ID", "UserID", "User-Id",
    "user.name", "Username", "Login", "Log-in", "E-mail", "Email ID", "Password", "Passwords",
    "Pass word", "passwd", "pwd", "PIN", "MPIN", "TPIN", "OTP", "Txn PIN",
])  # fmt: skip
def test_export_drops_every_header_ingest_calls_a_credential(header) -> None:
    assert is_credential_header(header)
    assert E.is_dropped_column(header)


def test_credential_values_never_reach_a_file(l7_env) -> None:
    secrets = list(l7_env.fixture["secrets"])
    df = pd.DataFrame({"Fund": ["Alpha"], "Note": [f"see {secrets[3]}"], "Password": [secrets[0]],
                       "OTP": [secrets[2]], "User ID": [secrets[5]]})  # fmt: skip
    view = E.ExportView(page="overview", title="t", tables={"T": df}, kpis={}, charts=(),
                        filter_text="")  # fmt: skip
    for text in (xlsx_text(XL.workbook_bytes(view, NO_CHARTS)),
                 "\n".join(pdf_pages(PDF.pdf_bytes(view, NO_CHARTS)))):  # fmt: skip
        assert found(text, secrets) == []
        assert "fake-login" not in text


def test_formula_injection_stays_text(tmp_path) -> None:
    df = pd.DataFrame({"Fund": ["=cmd|' /C calc'!A0", "=1+1"], "Value": [1.0, 2.0]})
    view = E.ExportView(page="overview", title="t", tables={"T": df}, kpis={"Note": "=2+2"},
                        charts=(), filter_text="")  # fmt: skip
    wb, warns = load_workbook_quiet(XL.workbook_bytes(view, NO_CHARTS))
    assert warns == []
    for cell in (wb["T"]["A2"], wb["T"]["A3"], wb["Summary"]["B5"]):
        assert cell.data_type == "s" and str(cell.value).startswith("=")


def test_amfi_code_is_exported_and_named_and_the_mf_code_is_not(l7_bundle, l8_files) -> None:
    view = l8_files["explorer"]["view"]
    funds = view.tables["Funds"]
    assert E.AMFI_CODE_COLUMN in funds.columns and "MF Code" not in funds.columns  # L9
    assert funds[E.AMFI_CODE_COLUMN].notna().any()
    readme = xlsx_strings(l8_files["explorer"]["xlsx"])
    assert E.AMFI_CODE_NOTE in readme


def _flat(text: str) -> str:
    return " ".join(text.split())


def test_fund_detail_names_its_amfi_code_field(l8_files) -> None:
    """Regression (real-data file check): Fund Detail exports the AMFI code as a row of its
    Field / Detail table, not as a column; its README and PDF name it all the same. (Its MF
    Code row was removed in L9: no MF Code in an export.)"""
    f = l8_files["fund_detail"]
    fund = f["view"].tables["Fund"]
    assert E.AMFI_CODE_COLUMN in list(fund["Field"]) and E.AMFI_CODE_COLUMN not in fund.columns
    assert "MF Code" not in list(fund["Field"])
    assert E.AMFI_CODE_NOTE in xlsx_strings(f["xlsx"])
    assert _flat(E.AMFI_CODE_NOTE) in _flat(pdf_pages(f["pdf"])[-1])
    for page in ("explorer", "fund_detail"):  # the PDF's last page names the column too
        assert _flat(E.AMFI_CODE_NOTE) in _flat(pdf_pages(l8_files[page]["pdf"])[-1]), page
    for page in ("overview", "tax"):  # pages without the AMFI code do not mention it
        assert E.AMFI_CODE_NOTE not in xlsx_strings(l8_files[page]["xlsx"]), page
        assert _flat(E.AMFI_CODE_NOTE) not in _flat(pdf_pages(l8_files[page]["pdf"])[-1]), page


def test_has_amfi_code() -> None:
    col = pd.DataFrame({"Fund": ["A"], E.AMFI_CODE_COLUMN: ["100001"]})
    field = pd.DataFrame({"Field": ["Fund", E.AMFI_CODE_COLUMN], "Detail": ["A", "100001"]})
    other = pd.DataFrame({"Field": ["Fund", "Plan"], "Detail": ["A", "Direct"]})
    assert E.has_amfi_code({"T": col}) and E.has_amfi_code({"T": other, "U": field})
    assert not E.has_amfi_code({"T": other}) and not E.has_amfi_code({})
    assert not E.has_amfi_code({"T": pd.DataFrame({"Fund": ["AMFI code"]})})  # a value only


def test_view_text_is_scrubbed(l7_env, l7_bundle) -> None:
    """A search text holding a folio-like identifier is masked in the filter line and name."""
    from analytics.allocation import FilterSpec

    idents = identifiers(l7_env, l7_bundle)
    key = max(idents, key=len)  # a fund key: the longest identifier
    view = build(l7_bundle, "overview", FilterSpec(text=key))
    assert key not in view.filter_text and key not in V.describe_filter(None)
    for df in view.tables.values():
        assert found(frame_text(df), idents) == []


def test_the_scan_catches_an_unmasked_value(l7_env) -> None:
    """Negative control: a value the view was not told to mask is found by the same scans."""
    secret = "FAKE-OTP-4321"
    assert secret in l7_env.fixture["secrets"]
    view = E.ExportView(page="overview", title="t", tables={"T": pd.DataFrame({"Note": [secret]})},
                        kpis={}, charts=(), filter_text="")  # fmt: skip
    assert found(xlsx_strings(XL.workbook_bytes(view, NO_CHARTS)), [secret]) == [secret]
    assert found("\n".join(pdf_pages(PDF.pdf_bytes(view, NO_CHARTS))), [secret]) == [secret]
