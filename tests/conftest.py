"""Shared pytest fixtures: the synthetic messy workbook (generated, never committed)."""

from __future__ import annotations

import hashlib
import sys
from pathlib import Path
from typing import Any

import pytest

from ingest.pipeline import IngestResult, ingest
from tests.fixtures.make_messy_workbook import build


@pytest.fixture(scope="session")
def messy_workbook(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, dict[str, Any]]:
    """(path, expected) for a freshly generated messy workbook."""
    path = tmp_path_factory.mktemp("fixture") / "messy.xlsx"
    expected = build(path)
    return path, expected


@pytest.fixture(scope="session")
def messy_path(messy_workbook: tuple[Path, dict[str, Any]]) -> Path:
    return messy_workbook[0]


@pytest.fixture(scope="session")
def expected(messy_workbook: tuple[Path, dict[str, Any]]) -> dict[str, Any]:
    return messy_workbook[1]


@pytest.fixture(scope="session")
def result(messy_path: Path) -> IngestResult:
    """The messy workbook ingested once per session (treat as read-only)."""
    return ingest(messy_path)


def holding(result: IngestResult, name_part: str):
    """Rows of the single holding whose raw name contains ``name_part`` (case-insensitive)."""
    df = result.transactions
    rows = df[df["fund_name_raw"].str.lower().str.contains(name_part.lower(), regex=False)]
    assert rows["fund_key"].nunique() == 1, f"expected one holding matching {name_part!r}"
    return rows


# --------------------------------------------------------------------------------- isolation
@pytest.fixture(scope="session")
def _exports_sandbox(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return tmp_path_factory.mktemp("app_exports")


@pytest.fixture(autouse=True)
def _isolated_app_exports(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch,
                          _exports_sandbox: Path) -> None:  # fmt: skip
    """Page tests never list or write the user's exports folder (``data/exports/``): while
    Streamlit's test harness is loaded, the app's export settings point at a fresh, empty
    folder per test (not created until written). A test may still set its own ``EXPORT_CFG``.

    Regression (L9): real exports in ``data/exports/`` added a "Recent exports" table to every
    page and broke ``test_benchmark_crosstab_matches_l5``, which reads the page's last table."""
    if "streamlit.testing.v1" not in sys.modules:
        return  # no page can run in this session: nothing lists the exports folder
    from app.components import exports

    name = hashlib.sha1(request.node.nodeid.encode()).hexdigest()[:12]
    monkeypatch.setattr(exports, "EXPORT_CFG", {"dir": str(_exports_sandbox / name)})


# ---------------------------------------------------------------------------------------- L3
@pytest.fixture(scope="session")
def refdata_expected(
    tmp_path_factory: pytest.TempPathFactory, expected: dict[str, Any]
) -> dict[str, Any]:
    """Synthetic AMFI / mfapi files (written once) and what L3 must conclude from them."""
    from tests.fixtures.refdata_fixture import build_refdata

    return build_refdata(tmp_path_factory.mktemp("refdata"), expected)


@pytest.fixture(scope="session")
def l3_queries(result: IngestResult, tmp_path_factory: pytest.TempPathFactory) -> list:
    """Matcher queries built from the validated fixture (L1 -> L2 -> queries)."""
    from quality.run import validate
    from refdata.queries import queries_from_frames

    ov = tmp_path_factory.mktemp("l3ov") / "ov.json"
    val = validate(result, overrides_path=ov)
    return queries_from_frames(val.clean_transactions, val.funds_meta, val.links)


@pytest.fixture
def fake_net(monkeypatch: pytest.MonkeyPatch, refdata_expected: dict[str, Any]):
    """Replace the network: refdata.http builds its session from a FakeSession (call log)."""
    from refdata import http
    from tests.l3_helpers import FakeSession

    fake = FakeSession(refdata_expected["dir"])
    monkeypatch.setattr(http, "_session", None)
    monkeypatch.setattr(http.requests, "Session", lambda: fake)
    monkeypatch.setattr(http, "_sleep", lambda _s: None)
    monkeypatch.setattr(http, "_offline", False)
    return fake


@pytest.fixture
def db_path(tmp_path: Path) -> Path:
    return tmp_path / "cache.db"


@pytest.fixture
def conn(db_path: Path):
    from refdata.db import connect

    c = connect(db_path)
    yield c
    c.close()


@pytest.fixture(scope="session")
def l6_fixture(tmp_path_factory: pytest.TempPathFactory) -> Any:
    """(bundle, model, analytics result, conn) of the synthetic L5 fixture, shared by L6."""
    from tests.l6_helpers import analysed

    bundle, model, res, conn = analysed(tmp_path_factory.mktemp("l6"))
    yield bundle, model, res, conn
    conn.close()


@pytest.fixture(scope="session")
def l7_env(tmp_path_factory: pytest.TempPathFactory) -> Any:
    """The synthetic L5 workbook wired into the app (fixture matches; real matcher otherwise)."""
    import app.components.data as app_data
    from tests.fixtures.l5_fixture import build_l5
    from tests.l7_helpers import L7Env

    base = tmp_path_factory.mktemp("l7")
    fixture = build_l5(base / "wb", base / "cache.db")
    env = L7Env(fixture, base / "ov.json")
    real = app_data.match_all
    app_data.match_all = env.match_all(real)
    yield env
    app_data.match_all = real


@pytest.fixture(scope="session")
def l7_bundle(l7_env: Any) -> Any:
    """The app's cached-pipeline result for the fixture (built without streamlit)."""
    from app.components import data as app_data

    ingested = app_data.read_source(l7_env.path)
    return app_data.run_pipeline(ingested, "test", "sheet", l7_env.overrides, l7_env.db_path)


@pytest.fixture(scope="session")
def l8_exports(tmp_path_factory: pytest.TempPathFactory) -> Any:
    """A temporary exports folder (L8 tests never write under data/exports)."""
    return tmp_path_factory.mktemp("l8") / "exports"


@pytest.fixture(scope="session")
def l8_files(l7_env: Any, l7_bundle: Any, l8_exports: Any) -> Any:
    """Every page's ExportView with its Excel and PDF files on the fixture (charts rendered
    when kaleido works): {page: {"view", "xlsx", "pdf", "xlsx_path", "pdf_path"}}."""
    from export.common import export_path
    from export.excel import build_workbook
    from export.pdf import build_pdf
    from tests.l8_helpers import PAGE_IDS, build

    cfg = {"dir": str(l8_exports)}
    out = {}
    for page in PAGE_IDS:
        view = build(l7_bundle, page)
        x = build_workbook(view, export_path(view, "xlsx", cfg), cfg)
        p = build_pdf(view, export_path(view, "pdf", cfg), cfg)
        out[page] = {"view": view, "xlsx": x.read_bytes(), "pdf": p.read_bytes(),
                     "xlsx_path": x, "pdf_path": p}  # fmt: skip
    return out
