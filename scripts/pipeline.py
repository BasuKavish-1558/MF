"""The whole chain in one call, without streamlit (L9 release check): workbook -> exports.

:func:`run_all` runs the same facades as the app, in the same order:

* L1 ``app.components.data.read_source`` (ingest);
* L2-L5 ``app.components.data.run_pipeline`` (validate, match, build_portfolio, analyze);
* L6 ``ai.summary.monthly_summary`` (the template, AI off);
* L7 the Overview headline figures (``app.components.data.totals`` over all funds);
* L8 the Overview export (``export.views.build_view`` + ``build_workbook`` / ``build_pdf``),
  with the context the app's export bridge passes for Overview.

Nothing is printed. With ``offline=True`` (the default) nothing goes over the network: the
NAV cache must already hold the histories. Files are written only under the exports folder
(``export.dir`` in config/settings.yaml, or ``export_cfg["dir"]``).
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

import pandas as pd

from ai.summary import SummaryResult, monthly_summary
from analytics.run import AnalyticsResult
from app.components import data as D
from core.model import PortfolioModel
from export.common import ExportView, export_path
from export.excel import build_workbook
from export.pdf import build_pdf
from export.views import build_view
from ingest.pipeline import IngestResult
from quality.run import ValidationResult


@dataclass(frozen=True)
class RunAll:
    """What one :func:`run_all` call produced (read-only)."""

    ingest: IngestResult
    validation: ValidationResult
    matches: pd.DataFrame
    model: PortfolioModel
    result: AnalyticsResult
    bundle: D.Bundle  # the app's bundle: display view and names
    overview: dict[str, Any]  # L7 Overview headline figures (all funds)
    summary: SummaryResult  # L6 monthly summary (template)
    view: ExportView  # L8 Overview export view
    excel: Path
    pdf: Path
    seconds: dict[str, float] = field(default_factory=dict)


def overview_context(bundle: D.Bundle, now: datetime | None = None) -> dict[str, Any]:
    """The ``cfg`` of :func:`export.views.build_view` for Overview, as the app's export bridge
    builds it (``app.components.exports.export_context``): display names, the identifiers to
    mask and the L4 portfolio series."""
    cfg: dict[str, Any] = {"names": dict(bundle.names),
                           "identifiers": sorted(D.identifiers(bundle))}  # fmt: skip
    if len(bundle.view):
        D.portfolio_area(bundle, bundle.view)  # computes and caches the series once
        cfg["portfolio_series"] = bundle.extras.get("portfolio_series")
    if now is not None:
        cfg["now"] = now
    return cfg


def run_all(workbook: str | Path | bytes, as_on: Any = "sheet", offline: bool = True, *,
            overrides_path: str | Path | None = None, db_path: str | Path | None = None,
            export_cfg: dict[str, Any] | None = None,
            now: datetime | None = None) -> RunAll:  # fmt: skip
    """Run L1 -> L8 on ``workbook`` and write one Excel and one PDF export of Overview.

    ``as_on``: ``sheet`` | ``latest`` | a date. ``overrides_path``: the L2 decisions file
    (settings.overrides_path when None; only read). ``db_path``: the L3 cache
    (settings.cache_db_path when None). ``export_cfg`` overrides the ``export:`` settings
    (``dir`` = the folder to write to). ``now`` fixes the export time stamp (file names and
    footer), for repeatable output."""
    seconds: dict[str, float] = {}
    start = tick = time.perf_counter()

    def lap(name: str) -> None:
        nonlocal tick
        t = time.perf_counter()
        seconds[name] = round(t - tick, 3)
        tick = t

    ingested = D.read_source(workbook)
    lap("ingest")
    bundle = D.run_pipeline(ingested, "run_all", D.as_on_choice(as_on),
                            str(overrides_path) if overrides_path else None,
                            str(db_path) if db_path else None, offline)  # fmt: skip
    lap("validate_match_model_analyze")
    summary = monthly_summary(bundle.res)
    lap("summary")
    overview = D.totals(bundle.view, bundle)
    view = build_view("overview", None, bundle.res, bundle.model, overview_context(bundle, now))
    lap("overview")
    ecfg = dict(export_cfg or {})
    excel = build_workbook(view, export_path(view, "xlsx", ecfg), ecfg)
    lap("excel")
    pdf = build_pdf(view, export_path(view, "pdf", ecfg), ecfg)
    lap("pdf")
    seconds["total"] = round(time.perf_counter() - start, 3)
    return RunAll(ingest=ingested, validation=bundle.validation, matches=bundle.matches,
                  model=bundle.model, result=bundle.res, bundle=bundle, overview=overview,
                  summary=summary, view=view, excel=excel, pdf=pdf, seconds=seconds)  # fmt: skip
