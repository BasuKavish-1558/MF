"""Helpers for the L8 tests: fixture views and files, and reading the files back.

Everything runs on the synthetic L5 fixture (``l7_env`` / ``l7_bundle``); files are written
under a temporary exports folder, never under ``data/exports``.
"""

from __future__ import annotations

import hashlib
import io
import re
import warnings
import zipfile
from collections.abc import Iterable
from html import unescape
from pathlib import Path
from typing import Any

import pandas as pd

from export.common import PAGES

PAGE_IDS: tuple[str, ...] = tuple(PAGES)
PAGE_FILES: dict[str, str] = {
    "home": "Home.py", "overview": "1_Overview.py", "explorer": "2_Fund_Explorer.py",
    "fund_detail": "3_Fund_Detail.py", "allocation": "4_Allocation.py",
    "benchmark": "5_Benchmark_and_Costs.py", "tax": "6_Tax_and_Exit_Load.py",
    "projections": "7_Projections.py", "sip_calendar": "8_SIP_Calendar.py",
    "ai_insights": "9_AI_Insights.py",
}  # fmt: skip
NO_CHARTS = {"include_charts_excel": False, "include_charts_pdf": False}


def first_fund(bundle: Any, keys: Iterable[str] | None = None) -> str:
    """The fund Fund Detail selects first: the first by display name."""
    pool = list(keys if keys is not None else bundle.view["fund_key"])
    return min(pool, key=lambda k: (bundle.names.get(k, "Fund"), k))


def page_state(bundle: Any, page: str, **over: Any) -> dict[str, Any]:
    """The state a page passes to ``export_section`` with its widgets at their defaults."""
    from app.components import data as D

    state: dict[str, Any] = {}
    if page == "fund_detail":
        state["fund_key"] = first_fund(bundle)
    elif page == "allocation":
        state["group_by"] = D.dims_available(bundle.view)[0]
    elif page == "tax":
        years = D.tax_years(bundle)
        state["fy"] = years[0] if years else None
    elif page == "explorer":
        state["sort"] = "Current value"
    elif page == "projections":
        state["projection"] = {"sip": 10000.0, "years": 10, "rate": 12.0, "step_up": 0.0,
                               "goal": 5000000.0}  # fmt: skip
    state.update(over)
    return state


def build(bundle: Any, page: str, spec: Any = None, state: dict[str, Any] | None = None,
          **cfg: Any) -> Any:  # fmt: skip
    """The page's ExportView through the app bridge's context (what the buttons build)."""
    from app.components.exports import export_context
    from export.views import build_view

    ctx = export_context(bundle, page, page_state(bundle, page) if state is None else state)
    ctx.update(cfg)
    return build_view(page, spec, bundle.res, bundle.model, ctx)


# ----------------------------------------------------------------------------- reading back
def xlsx_parts(data: bytes) -> dict[str, str]:
    """name -> decoded text of every XML part of an .xlsx."""
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        return {n: z.read(n).decode("utf-8", "replace") for n in z.namelist()
                if n.endswith((".xml", ".rels"))}  # fmt: skip


def xlsx_text(data: bytes) -> str:
    """Every text node and attribute value of every XML part, entities decoded."""
    out: list[str] = []
    for xml in xlsx_parts(data).values():
        out.extend(unescape(t) for t in re.findall(r">([^<>]+)<", xml))
        out.extend(unescape(a) for a in re.findall(r'="([^"]*)"', xml))
    return "\n".join(out)


def xlsx_strings(data: bytes) -> str:
    """The strings a reader sees: shared / inline strings, sheet names, document properties
    and chart text (numbers in cells are not included)."""
    out: list[str] = []
    for name, xml in xlsx_parts(data).items():
        if name.endswith("sharedStrings.xml") or "/worksheets/" in name or "/charts/" in name:
            out.extend(unescape(t) for t in re.findall(r"<(?:\w+:)?t(?:\s[^>]*)?>([^<]*)<", xml))
        if name.endswith("workbook.xml"):
            out.extend(unescape(s) for s in re.findall(r'<sheet [^>]*name="([^"]*)"', xml))
        if name.startswith("docProps/"):
            out.extend(unescape(t) for t in re.findall(r">([^<>]+)<", xml))
    return "\n".join(out)


def load_workbook_quiet(data: bytes) -> tuple[Any, list[str]]:
    """(openpyxl workbook, the warnings raised while loading it)."""
    from openpyxl import load_workbook

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        wb = load_workbook(io.BytesIO(data))
    return wb, [str(w.message) for w in caught]


def sheet_hashes(path: Path) -> dict[str, str]:
    """sha256 of every sheet's cell values, row by row (an .xlsx's zip bytes carry times)."""
    wb, _ = load_workbook_quiet(Path(path).read_bytes())
    out = {}
    for ws in wb.worksheets:
        h = hashlib.sha256()
        for row in ws.iter_rows(values_only=True):
            h.update(repr(row).encode())
        out[ws.title] = h.hexdigest()
    return out


def pdf_reader(data: bytes) -> Any:
    from pypdf import PdfReader

    return PdfReader(io.BytesIO(data), strict=True)


def pdf_pages(data: bytes) -> list[str]:
    """The extracted text of every page."""
    return [p.extract_text() or "" for p in pdf_reader(data).pages]


# ----------------------------------------------------------------------------- privacy
def identifiers(env: Any, bundle: Any) -> set[str]:
    """Values no export may contain: the fixture's fake credentials, folios (ledger and
    summary), URNs and fund keys. (The fixture's MF Codes are its funds' public AMFI codes,
    which are exported; MF Codes that are not AMFI codes are masked, see test_l9_regressions.)"""
    out: set[str] = {str(s) for s in env.fixture["secrets"]}
    out |= {str(f) for f in bundle.model.holdings["folio"].dropna()}
    fm = bundle.validation.funds_meta
    if fm is not None:
        out |= {str(u) for u in fm["urn"].dropna()}
        out |= {str(f) for f in fm["folio"].dropna()}
    out |= {str(k) for k in bundle.model.holdings["fund_key"]}
    return {i.strip() for i in out if len(i.strip()) >= 4 and any(c.isalnum() for c in i)}


def found(text: str, idents: Iterable[str]) -> list[str]:
    """The identifiers that occur in ``text`` as whole tokens."""
    hits = []
    for i in idents:
        if re.search(r"(?<![\w.])" + re.escape(i) + r"(?![\w]|\.\d)", text):
            hits.append(i)
    return sorted(hits)


def frame_text(df: pd.DataFrame) -> str:
    parts = [str(c) for c in df.columns]
    for c in df.columns:
        parts.extend(str(v) for v in df[c] if v is not None)
    return "\n".join(parts)


def files_in(folder: Path) -> list[Path]:
    return sorted(p for p in Path(folder).rglob("*") if p.is_file())
