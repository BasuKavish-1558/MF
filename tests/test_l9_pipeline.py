"""L9: ``scripts.pipeline.run_all`` runs L1 -> L8 in one call (synthetic fixture, offline).

Every layer's result comes back; the layers agree on value and XIRR; the export equals what
the app's Overview buttons build; a re-run gives the same data; nothing goes over the network;
no identifier reaches a file or a text; files are written only in the given folder.
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any

import pandas as pd
import pytest

from analytics.run import AnalyticsResult
from core.model import PortfolioModel
from quality.run import ValidationResult
from scripts.pipeline import RunAll, overview_context, run_all
from tests.l8_helpers import (
    NO_CHARTS,
    build,
    files_in,
    found,
    identifiers,
    load_workbook_quiet,
    pdf_pages,
    sheet_hashes,
    xlsx_text,
)

NOW = datetime(2026, 12, 18, 9, 30, 0)
STEPS = {"ingest", "validate_match_model_analyze", "summary", "overview", "excel", "pdf",
         "total"}  # fmt: skip


def _run(env: Any, folder: Path, **kw: Any) -> RunAll:
    return run_all(env.path, overrides_path=env.overrides, db_path=env.db_path,
                   export_cfg={"dir": str(folder), **NO_CHARTS}, now=NOW, **kw)  # fmt: skip


@pytest.fixture(scope="module")
def run_dir(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return tmp_path_factory.mktemp("l9_run") / "exports"


@pytest.fixture(scope="module")
def ran(l7_env: Any, run_dir: Path) -> RunAll:
    return _run(l7_env, run_dir)


def _summary(path: Path) -> dict[str, Any]:
    wb, warns = load_workbook_quiet(path.read_bytes())
    assert warns == []
    ws = wb["Summary"]
    return {ws.cell(row=r, column=1).value: ws.cell(row=r, column=2).value
            for r in range(5, ws.max_row + 1)}  # fmt: skip


def test_one_call_returns_every_layer(ran: RunAll, run_dir: Path) -> None:
    assert len(ran.ingest.transactions) > 0
    assert isinstance(ran.validation, ValidationResult)
    assert isinstance(ran.matches, pd.DataFrame) and (ran.matches["status"] == "MATCHED").any()
    assert isinstance(ran.model, PortfolioModel)
    assert isinstance(ran.result, AnalyticsResult)
    assert len(ran.model.holdings) == len(ran.result.fund_metrics) == ran.overview["n_all"] > 0
    assert ran.view.page == "overview" and ran.view.tables["Funds"].shape[0] == ran.overview["n"]
    assert ran.excel.name.startswith("20261218-093000_overview_all-funds")
    assert ran.pdf.name.startswith("20261218-093000_overview_all-funds")
    assert ran.excel.read_bytes()[:2] == b"PK" and ran.pdf.read_bytes()[:5] == b"%PDF-"
    assert files_in(run_dir) == sorted([ran.excel, ran.pdf])  # nothing else written
    assert ran.summary.source == "disabled"
    assert ran.summary.text.rstrip().endswith("Not investment advice.")
    assert set(ran.seconds) == STEPS and all(v >= 0 for v in ran.seconds.values())


def test_the_layers_agree_on_value_and_xirr(ran: RunAll) -> None:
    l4 = ran.model.totals["current_value"]
    l5 = ran.result.portfolio["current_value"]
    l7 = ran.overview["value"]
    kpi = _summary(ran.excel)
    l8_view, l8_file = ran.view.kpis["Current value"], kpi["Current value"]
    for v in (l5, l7, l8_view, l8_file):
        assert abs(v - l4) <= 1.0
    x5, x7, x8 = ran.result.portfolio["xirr"], ran.overview["xirr"], kpi["XIRR"]
    assert x5 is not None and abs(x7 - x5) <= 1e-4 and abs(x8 - x5) <= 1e-4
    t = ran.model.totals
    assert t["n_active"] + t["n_exited"] == len(ran.model.holdings)


def test_the_export_is_what_the_overview_buttons_build(ran: RunAll) -> None:
    from app.components.exports import export_context

    bridge = export_context(ran.bundle, "overview", {})
    mine = overview_context(ran.bundle)
    assert mine.keys() == bridge.keys()
    assert mine["names"] == bridge["names"] and mine["identifiers"] == bridge["identifiers"]
    assert mine["portfolio_series"] is bridge["portfolio_series"]
    app_view = build(ran.bundle, "overview")
    assert app_view.tables.keys() == ran.view.tables.keys()
    for name, df in app_view.tables.items():
        pd.testing.assert_frame_equal(df, ran.view.tables[name])
    assert app_view.kpis == ran.view.kpis
    assert [c.key for c in app_view.charts] == [c.key for c in ran.view.charts]


def test_a_rerun_gives_identical_files(ran: RunAll, l7_env: Any, tmp_path: Path) -> None:
    again = _run(l7_env, tmp_path / "exports")
    assert again.excel.name == ran.excel.name and again.pdf.name == ran.pdf.name
    first, second = sheet_hashes(ran.excel), sheet_hashes(again.excel)
    assert list(first) == list(second) and first == second
    assert pdf_pages(again.pdf.read_bytes()) == pdf_pages(ran.pdf.read_bytes())
    assert again.summary.text == ran.summary.text


def test_offline_run_makes_no_network_call(l7_env: Any, tmp_path: Path,
                                           monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    from refdata import http

    def no_network(*_a: Any, **_k: Any) -> Any:
        raise AssertionError("run_all(offline=True) opened a network session")

    monkeypatch.setattr(http, "_session", None)
    monkeypatch.setattr(http.requests, "Session", no_network)
    r = _run(l7_env, tmp_path / "exports", offline=True)
    assert r.excel.exists() and r.pdf.exists()


def test_no_identifier_in_the_files_or_texts(ran: RunAll, l7_env: Any) -> None:
    idents = identifiers(l7_env, ran.bundle)
    assert idents  # the fixture has folios, URNs, fund keys and fake credentials
    texts = {"excel": xlsx_text(ran.excel.read_bytes()),
             "pdf": "\n".join(pdf_pages(ran.pdf.read_bytes())),
             "summary": ran.summary.text, "filter": ran.view.filter_text,
             "notes": "\n".join(ran.view.notes)}  # fmt: skip
    assert {k: found(t, idents) for k, t in texts.items()} == {k: [] for k in texts}


def test_the_as_on_choice_reaches_the_model(l7_env: Any, tmp_path: Path) -> None:
    sheet = _run(l7_env, tmp_path / "a", as_on="sheet")
    dated = _run(l7_env, tmp_path / "b", as_on="2024-12-31")
    assert sheet.model.as_on_mode == "sheet" and dated.model.as_on_mode == "date"
    assert str(dated.model.as_on) == "2024-12-31"
