"""L9 release acceptance on the user's REAL workbook (opt-in: ``MF_REAL_WORKBOOK``; offline).

Skipped unless ``MF_REAL_WORKBOOK`` points to a workbook outside the repo and the NAV cache
(``settings.cache_db_path``) holds history. The whole chain runs in one call
(``scripts.pipeline.run_all``, sheet as-on, offline, AI off) against a COPY of the NAV cache
and an empty temporary overrides file; exports go to ``MF_EXPORT_DIR`` when set (a local folder
outside the repo and OneDrive), else to a temporary folder. The ten pages run in ``AppTest``
with the same copy.

Checks: the chain runs and returns every layer; L4 = L5 = L7 = L8 on value and XIRR; 55
holdings (54 active, 1 exited); the ledger-XIRR and projection anchors; no credential, folio
or URN value in an export or on a page, and no MF Code either (L9: never exported); a re-run
gives the same data; a warm run under 60 s.

Credential values (columns whose header looks like a credential), folios and URNs are read
into memory only. Nothing from the workbook is printed: counts, timings and the figures the
release spec itself quotes.
"""

from __future__ import annotations

import os
import re
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Any

import openpyxl
import pytest
import streamlit as st
from openpyxl.utils import get_column_letter

from app.components.fmt import inr, pct
from core.utils import PROJECT_ROOT, fmt_inr
from ingest.columns import is_credential_header
from refdata import http
from refdata.db import default_db_path
from scripts.pipeline import RunAll, run_all
from tests.l7_helpers import PAGES, rendered_text
from tests.l8_helpers import (
    build,
    found,
    load_workbook_quiet,
    pdf_pages,
    sheet_hashes,
    xlsx_strings,
    xlsx_text,
)

_ENV = os.environ.get("MF_REAL_WORKBOOK", "")
_PATH = Path(_ENV).resolve() if _ENV else None
_OUTSIDE = _PATH is not None and PROJECT_ROOT.resolve() not in _PATH.parents
_EXPORT_ENV = os.environ.get("MF_EXPORT_DIR", "")

pytestmark = pytest.mark.skipif(
    not (_PATH and _PATH.is_file() and _OUTSIDE),
    reason="set MF_REAL_WORKBOOK to a workbook outside the repo to run",
)

NOW = datetime(2026, 12, 18, 12, 0, 0)  # fixed: file names and footers repeat exactly
HOLDINGS, ACTIVE, EXITED = 55, 54, 1
# Ledger XIRR anchors (decimals) by display-name text, from the release spec.
ANCHORS = {"Axis Growth Opp": 0.14066, "Canara Robeco": 0.12167, "DSP Healthcare": 0.06886,
           "Nippon India Nifty 500 Momentum 50": -0.16896}  # fmt: skip
PROJECTION = "₹23,23,391"
CREDENTIAL_LETTERS = ("N", "O", "P", "Q")  # where the original summary sheet keeps logins
ID_HEADER = re.compile(r"^(folio|urn)", re.IGNORECASE)
HEADER_ROWS = 5
WARM_LIMIT_S = 60.0


# ----------------------------------------------------------------------------- reading
def _secrets() -> dict[str, Any]:
    """In memory only: credential values (columns whose header looks like a credential, as
    ingest drops them) and folio / URN values, with the letters of the credential columns.
    A decimal is skipped in a folio / URN column: the summary sheet's URN column also holds
    its own "Total" / "XIRR" calculation blocks, and no folio or URN is a decimal."""
    creds: set[str] = set()
    ids: set[str] = set()
    letters: set[str] = set()
    wb = openpyxl.load_workbook(_PATH, read_only=True, data_only=True)
    try:
        for ws in wb.worksheets:
            rows = list(ws.iter_rows(values_only=True))
            for h in range(min(HEADER_ROWS, len(rows))):
                for c, head in enumerate(rows[h]):
                    if not isinstance(head, str):
                        continue
                    cred = is_credential_header(head)
                    if not (cred or ID_HEADER.search(head.strip())):
                        continue
                    if cred:
                        letters.add(get_column_letter(c + 1))
                    for row in rows[h + 1 :]:
                        v = row[c] if c < len(row) else None
                        if v is None or (not cred and isinstance(v, float)
                                         and not v.is_integer()):  # fmt: skip
                            continue
                        s = str(int(v)) if isinstance(v, float) and v.is_integer() else str(v)
                        s = s.strip()
                        if cred and len(s) >= 4:
                            creds.add(s)
                        elif not cred and len(s) >= 4 and any(ch.isdigit() for ch in s):
                            ids.add(s)
    finally:
        wb.close()
    return {"credentials": creds, "ids": ids, "letters": letters}


def _summary(path: Path) -> dict[str, Any]:
    wb, warns = load_workbook_quiet(path.read_bytes())
    assert warns == []
    ws = wb["Summary"]
    return {ws.cell(row=r, column=1).value: ws.cell(row=r, column=2).value
            for r in range(5, ws.max_row + 1)}  # fmt: skip


def _money(text: str) -> float:
    return float(text.replace("₹", "").replace(",", ""))


def _hits(text: str, values: set[str]) -> int:
    return len(found(text, values))


# ----------------------------------------------------------------------------- fixtures
@pytest.fixture(scope="module")
def env(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Any]:
    """A copy of the NAV cache, an empty overrides file path and the exports folder."""
    http.set_offline(True)
    src = default_db_path()
    if not src.is_file():
        pytest.skip("no NAV cache: run the app online once (Refresh NAVs) or L3 online")
    base = tmp_path_factory.mktemp("release")
    db = base / "cache.db"
    s, d = sqlite3.connect(f"{src.as_uri()}?mode=ro", uri=True), sqlite3.connect(db)
    try:
        s.backup(d)  # a consistent copy: the run never writes the user's cache
        navs = d.execute("SELECT COUNT(*) FROM nav_history").fetchone()[0]
    finally:
        d.close()
        s.close()
    if navs == 0:
        pytest.skip("NAV cache is empty; run L3 online first")
    out = Path(_EXPORT_ENV).resolve() if _EXPORT_ENV else base / "exports"
    return {"db": db, "ov": base / "ov.json", "cfg": {"dir": str(out)}, "out": out,
            "secrets": _secrets()}  # fmt: skip


def _run(env: dict[str, Any]) -> RunAll:
    return run_all(_PATH, as_on="sheet", offline=True, overrides_path=env["ov"],
                   db_path=env["db"], export_cfg=env["cfg"], now=NOW)  # fmt: skip


@pytest.fixture(scope="module")
def first(env: dict[str, Any]) -> RunAll:
    return _run(env)


@pytest.fixture(scope="module")
def second(env: dict[str, Any], first: RunAll) -> RunAll:
    return _run(env)  # warm: modules, OS file cache and memos already loaded


def _at(env: dict[str, Any], page: Path, **state: Any) -> Any:
    from streamlit.testing.v1 import AppTest

    at = AppTest.from_file(str(page), default_timeout=300)
    at.session_state["wb_path"] = str(_PATH)
    at.session_state["overrides_path"] = str(env["ov"])
    at.session_state["db_path"] = str(env["db"])
    at.session_state["as_on"] = "sheet"
    for k, v in state.items():
        at.session_state[k] = v
    return at


def _page(name: str) -> Path:
    return next(p for p in PAGES if p.name == name)


# ----------------------------------------------------------------------------- checks
def test_1_one_call_runs_the_whole_chain(first: RunAll, env: dict[str, Any]) -> None:
    assert len(first.ingest.transactions) > 0
    assert len(first.validation.clean_transactions) > 0
    assert (first.matches["status"] == "MATCHED").sum() == HOLDINGS
    assert len(first.model.holdings) == HOLDINGS and first.result.as_on == first.model.as_on
    for path in (first.excel, first.pdf):
        assert path.is_file() and path.parent == env["out"]
    steps = ", ".join(f"{k} {v:.1f}s" for k, v in first.seconds.items())
    print(f"\n1: chain ran (cold): {steps}; files: {first.excel.name}, {first.pdf.name}")


def test_2_the_layers_agree(first: RunAll, env: dict[str, Any]) -> None:
    l4 = first.model.totals["current_value"]
    l5 = first.result.portfolio["current_value"]
    l7 = first.overview["value"]
    kpi = _summary(first.excel)
    at = _at(env, _page("1_Overview.py"))
    at.run()
    assert len(at.exception) == 0
    m = {x.label: x.value for x in at.metric}
    values = {
        "L5": l5,
        "L7 totals": l7,
        "L7 page": _money(m["Current value"]),
        "L8 view": first.view.kpis["Current value"],
        "L8 Excel": kpi["Current value"],
    }
    assert {k: abs(v - l4) <= 1.0 for k, v in values.items()} == {k: True for k in values}
    x5 = first.result.portfolio["xirr"]
    xirrs = {"L7 totals": first.overview["xirr"], "L8 view": first.view.kpis["XIRR"],
             "L8 Excel": kpi["XIRR"]}  # fmt: skip
    assert {k: abs(v - x5) <= 1e-4 for k, v in xirrs.items()} == {k: True for k in xirrs}
    assert m["XIRR"] == pct(x5)  # the page shows 2 dp: within 0.005 pp
    t = first.model.totals
    assert (len(first.model.holdings), t["n_active"], t["n_exited"]) == (HOLDINGS, ACTIVE, EXITED)
    print(
        f"\n2: value {inr(l4)} (L4 = L5 = L7 = L8 within ₹1), XIRR {pct(x5)} "
        f"(within 0.01 pp), {HOLDINGS} holdings = {ACTIVE} active + {EXITED} exited"
    )


def test_3_anchors(first: RunAll, env: dict[str, Any]) -> None:
    fm = first.result.fund_metrics.set_index("fund_key")
    names = first.bundle.names
    for label, want in ANCHORS.items():
        keys = [k for k, n in names.items() if label.lower() in n.lower()]
        assert len(keys) == 1, label
        got = fm.at[keys[0], "ledger_xirr"]
        assert got is not None and abs(float(got) - want) <= 1e-4, label
    view = build(first.bundle, "projections")
    assert fmt_inr(view.kpis["Future value of the SIP"], 0) == PROJECTION
    at = _at(env, _page("7_Projections.py"))
    at.run()
    assert {x.label: x.value for x in at.metric}["Future value of the SIP"] == PROJECTION
    print(f"\n3: 4 ledger-XIRR anchors within 0.01 pp; projection {PROJECTION} (export, page)")


def test_4_no_secret_in_any_export_or_page(first: RunAll, second: RunAll, env: dict[str, Any],
                                           monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    """Credentials, folios and URNs (in memory) never reach: the run's Excel / PDF, the L6
    summary, the flags, the rendered text of all 10 pages (AI page: question, summary and
    payload preview), and both buttons' files on Home, Overview, Fund Explorer and Fund Detail.
    The sheet's MF Codes reach none of them either (L9: an export never carries one)."""
    import ai.provider as prov
    import app.components.exports as X

    monkeypatch.delenv(prov.KEY_ENV, raising=False)  # AI stays off: no key, no .env
    monkeypatch.setattr(prov, "PROJECT_ROOT", env["out"].parent)
    sec = env["secrets"]
    creds, ids = sec["credentials"], sec["ids"]
    ids_all = ids | {str(f).strip() for f in first.model.holdings["folio"].dropna()}
    ids_all |= {str(k) for k in first.model.holdings["fund_key"]}
    secrets = creds | ids_all
    longer = {s for s in secrets if len(s) > 4}  # cell numbers: whole 4-digit values collide
    assert ids  # the workbook has folio / URN columns
    hits: dict[str, int] = {}
    codes = {str(c).strip() for c in first.ingest.transactions["code_raw"].dropna()}
    codes = {c for c in codes if len(c) >= 4}
    assert len(codes) > 0  # the sheet has an MF Code column
    mf_hits: dict[str, int] = {}

    def scan(where: str, text: str, values: set[str] = secrets) -> None:
        hits[where] = hits.get(where, 0) + _hits(text, values)
        mf_hits[where] = mf_hits.get(where, 0) + _hits(text, codes)

    for r in (first, second):
        scan("run Excel strings", xlsx_strings(r.excel.read_bytes()))
        scan("run Excel cells", xlsx_text(r.excel.read_bytes()), longer)
        scan("run PDF", "\n".join(pdf_pages(r.pdf.read_bytes())))
    scan("L6 summary", first.summary.text)
    flags = first.result.flags
    scan("flags", "\n".join(flags["title"].astype(str) + " " + flags["detail"].astype(str)))

    calls: list[dict[str, Any]] = []
    real_btn = st.download_button
    monkeypatch.setattr(st, "download_button",
                        lambda label, data, *a, **k: (calls.append({"label": label, "data": data}),
                                                      real_btn(label, data, *a, **k))[1])  # fmt: skip
    monkeypatch.setattr(X, "EXPORT_CFG", env["cfg"])
    files = 0
    for page in PAGES:
        calls.clear()
        at = _at(env, page)
        at.run()
        assert len(at.exception) == 0, page.name
        if page.name == "9_AI_Insights.py":
            at.text_input(key="ai_question").set_value("top 5 by XIRR")
            at.button(key="ai_ask").click().run()
            at.button(key="ai_summary").click().run()
            at.button(key="ai_preview").click().run()
            assert len(at.exception) == 0, page.name
        text = re.sub(r"••••\d{0,4}", "••••", "\n".join(rendered_text(at)))
        scan("pages", text)
        if page.name in ("Home.py", "1_Overview.py", "2_Fund_Explorer.py", "3_Fund_Detail.py"):
            got = {c["label"]: c["data"]() for c in calls if callable(c["data"])}
            assert set(got) == {"Export Excel", "Export PDF"}, page.name
            xls, pdf = got["Export Excel"], "\n".join(pdf_pages(got["Export PDF"]))
            wb, warns = load_workbook_quiet(xls)
            assert len(warns) == 0 and len(wb.worksheets) > 1, page.name
            scan("button Excel strings", xlsx_strings(xls))
            scan("button Excel cells", xlsx_text(xls), longer)
            scan("button PDF", pdf)
            files += 2
    in_nq = sorted(set(sec["letters"]) & set(CREDENTIAL_LETTERS))
    print(
        f"\n4: scanned {len(creds)} credential values (credential columns: "
        f"{len(sec['letters'])}, in N-Q: {len(in_nq)}), {len(ids_all)} folio / URN / key "
        f"values; 10 pages, {files} button files, 4 run files, summary, flags; "
        f"hits {sum(hits.values())}; {len(codes)} MF Codes: hits {sum(mf_hits.values())}"
    )
    # Counts only in the assertions (a failure message must not show a value).
    assert hits == {k: 0 for k in hits}
    assert mf_hits == {k: 0 for k in mf_hits}


def test_5_a_rerun_gives_identical_outputs(first: RunAll, second: RunAll) -> None:
    a, b = sheet_hashes(first.excel), sheet_hashes(second.excel)
    assert list(a) == list(b) and a == b
    assert pdf_pages(first.pdf.read_bytes()) == pdf_pages(second.pdf.read_bytes())
    assert first.summary.text == second.summary.text
    assert first.overview == second.overview
    print(f"\n5: re-run identical ({len(a)} Excel sheets hashed, PDF text, summary, KPIs)")


def test_6_warm_run_is_under_a_minute(second: RunAll) -> None:
    steps = ", ".join(f"{k} {v:.1f}s" for k, v in second.seconds.items())
    print(f"\n6: warm run {steps}")
    assert second.seconds["total"] < WARM_LIMIT_S


def test_7_files_stay_in_the_exports_folder(first: RunAll, second: RunAll,
                                            env: dict[str, Any]) -> None:  # fmt: skip
    for r in (first, second):
        for p in (r.excel, r.pdf):
            assert p.resolve().parent == env["out"]
    assert PROJECT_ROOT.resolve() not in env["db"].resolve().parents  # the cache copy
    print(f"\n7: 4 run files in the exports folder ({'MF_EXPORT_DIR' if _EXPORT_ENV else 'temp'})")
