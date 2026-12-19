"""L8 common helpers: settings, masking, scrubbing, footer, manifest, text formats, listing."""

from __future__ import annotations

import os
import time
from dataclasses import FrozenInstanceError
from datetime import date, datetime
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from core.utils import PROJECT_ROOT, fmt_inr
from export import common as E


def test_settings_block_is_in_the_yaml() -> None:
    s = E.settings()
    assert s["dir"] == "data/exports"
    assert s["max_rows_excel"] == 50000 and s["pdf_page_size"] == "A4" and s["pdf_dpi"] == 150
    assert s["include_charts_excel"] is True and s["include_charts_pdf"] is True
    assert s["mask_folio_last"] == 4 and s["keep_last_n"] == 50


def test_settings_overrides_top_level_and_nested() -> None:
    assert E.settings({"pdf_dpi": 72})["pdf_dpi"] == 72
    assert E.settings({"export": {"max_rows_excel": 5}})["max_rows_excel"] == 5
    assert E.settings({"unrelated": 1})["dir"] == "data/exports"


def test_exports_dir_is_under_the_project(tmp_path) -> None:
    assert E.exports_dir() == (PROJECT_ROOT / "data" / "exports").resolve()
    assert E.exports_dir({"dir": str(tmp_path / "x")}) == (tmp_path / "x").resolve()


# ----------------------------------------------------------------------------- masking
@pytest.mark.parametrize(("folio", "masked"), [
    ("12345678", "XXXX5678"), ("1234567/89", "XXXX6789"), (12345678, "XXXX5678"),
    (12345678.0, "XXXX5678"), ("ABC-99887766", "XXXX7766"), ("5001", "XXXX"), ("12", "XXXX"),
    ("", "XXXX"), (None, ""), (float("nan"), ""), (pd.NA, ""),
])  # fmt: skip
def test_mask_folio(folio, masked) -> None:
    assert E.mask_folio(folio) == masked


def test_mask_folio_keep_setting() -> None:
    assert E.mask_folio("12345678", keep=2) == "XXXX78"
    assert E.mask_folio("12345678", keep=0) == "XXXX"


def test_scrub_text_masks_identifiers_on_token_boundaries() -> None:
    ids = ["1234567890", "alpha-fund__5001"]
    text = "Folio 1234567890 and key alpha-fund__5001; not 11234567890 or 1234567890.5"
    out = E.scrub_text(text, ids)
    # the key's digits (4) are not more than the 4 kept, so none show; other numbers stay
    assert out == "Folio XXXX7890 and key XXXX; not 11234567890 or 1234567890.5"
    assert E.scrub_text(None, ids) == "" and E.scrub_text(float("nan"), ids) == ""


def test_scrub_text_removes_links_and_emails() -> None:
    out = E.scrub_text("see https://example.com/login?id=1 or www.example.org, mail a.b@c.com")
    assert "example" not in out and "@" not in out
    assert "[link removed]" in out and "[e-mail removed]" in out


@pytest.mark.parametrize("col", [
    "URN", "urn", "Login URL", "Website", "User ID", "user_name", "Password", "passwd", "PWD",
    "PIN", "MPIN", "TPIN", "OTP", "E-mail", "Email", "login", "fund_key", "Fund keys",
    "txn_id", "src_row", "Src Sheet", "raw", "Cell", "credentials", "API key", "token",
    "Secret", "Links", "MF Code", "mf_code", "MF codes",
])  # fmt: skip
def test_dropped_columns(col) -> None:
    assert E.is_dropped_column(col)


@pytest.mark.parametrize("col", ["Fund", "Pinnacle Fund", "Opinion", "Value", "Folio", "Date",
                                 "AMFI code", "AMFI codes", "Gain", "Spinoff", "Turnover"])  # fmt: skip
def test_kept_columns(col) -> None:
    assert not E.is_dropped_column(col)


def test_privacy_scrub_drops_masks_and_never_mutates() -> None:
    df = pd.DataFrame({
        "Fund": ["Alpha 1234567890 note", "Bravo"], "Folio": ["1234567890", 98765432.0],
        "URN": ["U1", "U2"], "Password": ["x", "y"], "fund_key": ["a__1", "b__2"],
        "Value": [1.5, np.nan], "Note": ["mail a@b.co", None],
    })  # fmt: skip
    before = df.copy()
    out = E.privacy_scrub(df, ["1234567890"])
    pd.testing.assert_frame_equal(df, before)
    assert list(out.columns) == ["Fund", "Folio", "Value", "Note"]
    assert list(out["Folio"]) == ["XXXX7890", "XXXX5432"]
    assert out.at[0, "Fund"] == "Alpha XXXX7890 note"
    assert out.at[0, "Note"] == "mail [e-mail removed]" and pd.isna(out.at[1, "Note"])
    assert out["Value"].dtype == float


def test_privacy_scrub_scrubs_column_names() -> None:
    out = E.privacy_scrub(pd.DataFrame({"Fund 1234567890": [1]}), ["1234567890"])
    assert list(out.columns) == ["Fund XXXX7890"]


# ----------------------------------------------------------------------------- footer
def test_footer_text_exact() -> None:
    res = SimpleNamespace(as_on=date(2025, 3, 3), rules_version="FY25-26-v1")
    text = E.footer_text(res, "overview", datetime(2026, 12, 16, 9, 5))
    assert text == ("Generated 16-Dec-2026 09:05 · as-on 03-Mar-2025 · rules FY25-26-v1 · "
                    "Facts from your sheet and cached NAVs. Not investment advice.")  # fmt: skip


def test_footer_text_refuses_an_unknown_page() -> None:
    res = SimpleNamespace(as_on=date(2025, 3, 3), rules_version="v")
    with pytest.raises(E.ExportError):
        E.footer_text(res, "nope")


def test_manifest_lists_every_table_and_column() -> None:
    frames = {"Funds": pd.DataFrame(columns=["Fund", "Value"]), "Flags": pd.DataFrame({"Code": []})}
    assert E.manifest(frames) == [("Funds", ["Fund", "Value"]), ("Flags", ["Code"])]


# ----------------------------------------------------------------------------- formats
@pytest.mark.parametrize("x", [0, 1, 999.5, 1234567, -1234567, 12345678901.25, 99999.99])
def test_money_text_is_the_indian_format(x) -> None:
    assert E.money_text(x) == fmt_inr(x, decimals=0)
    assert E.money_text(x, 2) == fmt_inr(x, decimals=2)


def test_money_text_examples() -> None:
    assert E.money_text(1234567) == "₹12,34,567"
    assert E.money_text(None) == "—" and E.money_text(float("inf")) == "—"


@pytest.mark.parametrize(("value", "kind", "text"), [
    (0.1234, "rate", "12.34%"), (-0.00001, "rate", "0.00%"), (None, "rate", "—"),
    (date(2024, 6, 20), "date", "20-Jun-2024"), (pd.Timestamp("2024-06-20"), "date", "20-Jun-2024"),
    (12.3456789, "units", "12.346"), (45.123456, "nav", "45.1235"), (1234567, "money", "₹12,34,567"),
    (1234.5, "money2", "₹1,234.50"), ("text", "money", "text"), (float("nan"), "count", "—"),
])  # fmt: skip
def test_format_value(value, kind, text) -> None:
    assert E.format_value(value, kind) == text


def test_day_text() -> None:
    assert E.day_text(date(2025, 3, 3)) == "03-Mar-2025"
    assert E.day_text(datetime(2025, 3, 3, 10)) == "03-Mar-2025"
    assert E.day_text(None) == "—"


# ----------------------------------------------------------------------------- names, slugs
def test_slugify_and_view_slug() -> None:
    assert E.slugify("AMC: Axis; Status: ACTIVE") == "amc-axis-status-active"
    assert E.slugify("") == "all" and len(E.slugify("x" * 100)) == 40
    v = E.ExportView(page="overview", title="t", tables={}, kpis={}, charts=(),
                     filter_text="All funds (no filter) · 9 of 9 funds · ₹1 value")  # fmt: skip
    assert E.view_slug(v) == "all-funds"
    v2 = E.ExportView(page="overview", title="t", tables={}, kpis={}, charts=(),
                      filter_text="AMC: Axis · 2 of 9 funds · ₹1 value")  # fmt: skip
    assert E.view_slug(v2) == "AMC: Axis"


def test_export_stem_format() -> None:
    assert E.export_stem("tax", "FY 2024-25", datetime(2026, 12, 16, 1, 2, 3)) == (
        "20261216-010203_tax_fy-2024-25"
    )


def test_view_and_chart_spec_are_frozen() -> None:
    v = E.ExportView(page="overview", title="t", tables={}, kpis={}, charts=(), filter_text="")
    with pytest.raises(FrozenInstanceError):
        v.title = "x"  # type: ignore[misc]
    c = E.ChartSpec("k", "title")
    with pytest.raises(FrozenInstanceError):
        c.key = "y"  # type: ignore[misc]
    assert "identifiers" not in repr(v)


# ----------------------------------------------------------------------------- listing
def test_recent_exports_newest_first_and_nothing_deleted(tmp_path) -> None:
    cfg = {"dir": str(tmp_path)}
    assert E.recent_exports(cfg) == [] and E.count_exports(cfg) == 0
    now = time.time()
    for i in range(14):
        p = tmp_path / f"f{i:02d}.{'pdf' if i % 2 else 'xlsx'}"
        p.write_bytes(b"x" * (i + 1))
        os.utime(p, (now - 1000 + i, now - 1000 + i))
    (tmp_path / "notes.txt").write_text("not an export")
    files = E.recent_exports(cfg, 10)
    assert [f["name"] for f in files] == [f"f{i:02d}.{'pdf' if i % 2 else 'xlsx'}"
                                          for i in range(13, 3, -1)]  # fmt: skip
    assert files[0]["size"] == 14 and isinstance(files[0]["modified"], datetime)
    assert E.count_exports(cfg) == 14
    assert len(list(tmp_path.iterdir())) == 15  # listing never deletes


def test_recent_exports_of_a_missing_folder(tmp_path) -> None:
    assert E.recent_exports({"dir": str(tmp_path / "none")}) == []
    assert E.count_exports({"dir": str(tmp_path / "none")}) == 0
