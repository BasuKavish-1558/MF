"""Export buttons (L8): the one bridge from the app to ``export/``.

Every page ends with :func:`export_section`: an Excel and a PDF ``st.download_button`` whose
``data`` is a callable, so a file is built only when its button is pressed (the button shows a
spinner meanwhile) and never on a rerun. The callable builds the page's
:class:`export.common.ExportView` for the current filters and page state, writes the file under
``data/exports/`` (never outside it, never over an existing file) and returns the bytes written,
which the browser downloads. A "Recent exports" expander lists the newest files; nothing is
deleted automatically.

The callables run outside the script thread, so everything they need from the session (the
filter spec, the selected fund, FY, group, the Q&A log) is captured when the page renders.
Failures are logged by exception type and line only (never a value) and reach the browser as a
plain "Export failed" message.
"""

from __future__ import annotations

import traceback
from collections.abc import Callable, Mapping
from datetime import date
from pathlib import Path
from typing import Any

import pandas as pd
import streamlit as st

from analytics.allocation import FilterSpec
from app.components import data as D
from app.components import loader as L
from app.components.filters import current_spec
from core.utils import get_logger
from export.common import (
    PAGES,
    count_exports,
    export_path,
    recent_exports,
    safe_filename,
    scrub_text,
    settings,
    slugify,
)
from export.excel import build_workbook
from export.pdf import build_pdf
from export.views import build_view, describe_filter, identifiers_for

_log = get_logger("app.exports")

XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
PDF_MIME = "application/pdf"
KINDS: dict[str, tuple[str, str]] = {"xlsx": ("Excel", XLSX_MIME), "pdf": ("PDF", PDF_MIME)}
EXPORT_NOTE = ("Exports what this page shows for the current filters. Files are saved under "
               "{dir} on this computer (nothing is uploaded) and downloaded.")  # fmt: skip
NO_WORKBOOK = "Open a workbook to export."
RECENT_N = 10
QA_KEEP = 10
# Settings overrides for the export writers (tests point "dir" at a temporary folder).
EXPORT_CFG: dict[str, Any] = {}


# ----------------------------------------------------------------------------- context
def export_context(bundle: D.Bundle, page: str,
                   state: Mapping[str, Any] | None = None) -> dict[str, Any]:  # fmt: skip
    """The ``cfg`` of :func:`export.views.build_view` for ``page``: display names, the extra
    identifiers to mask, the page state and the app's cached series, so the export holds the
    same data as the page."""
    state = dict(state or {})
    cfg: dict[str, Any] = {"names": dict(bundle.names),
                           "identifiers": sorted(D.identifiers(bundle))}  # fmt: skip
    for k in ("fund_key", "group_by", "fy", "sort", "projection"):
        if state.get(k) is not None:
            cfg[k] = state[k]
    if page in ("overview", "benchmark") and len(bundle.view):
        D.portfolio_area(bundle, bundle.view)  # the L4 portfolio series, computed once (cached)
        cfg["portfolio_series"] = bundle.extras.get("portfolio_series")
    if page == "benchmark":
        cfg["portfolio_bench"] = D.portfolio_bench_series(bundle)
    if page == "fund_detail" and state.get("fund_key"):
        cfg["bench_series"] = D.fund_bench_series(bundle, state["fund_key"])
    if page == "sip_calendar":
        cfg["duplicate_txns"] = D.l2_duplicate_rows(bundle)
    if page == "ai_insights":
        cfg["clusters"] = D.clusters(bundle)
        cfg["include_ai_answers"] = bool(state.get("include_ai_answers"))
        if cfg["include_ai_answers"]:
            cfg["qa"] = [dict(x) for x in state.get("qa") or ()]
    if page == "home":
        cfg["health"] = D.health_counts(bundle)
        cfg["issues"] = D.issues_frame(bundle, masked=False)  # masked by the export (XXXX1234)
        cfg["matches"] = D.match_review(bundle)
        cfg["ingest_notes"] = list(bundle.ingest_warnings)
    return cfg


def export_slug(bundle: D.Bundle, page: str, spec: FilterSpec | None,
                state: Mapping[str, Any]) -> str:  # fmt: skip
    """A short description for the file name, masked with the export rule (``XXXX`` + the
    last 4 digits only when a folio has more; never a fund key)."""
    if page == "fund_detail" and state.get("fund_key"):
        raw = bundle.names.get(state["fund_key"], "fund")
    else:
        base = describe_filter(spec)
        raw = "all-funds" if base.startswith("All funds") else base
        if page == "tax" and state.get("fy"):
            raw = f"fy-{state['fy']}-{raw}"
        elif page == "allocation" and state.get("group_by"):
            raw = f"by-{state['group_by']}-{raw}"
    idents = identifiers_for(bundle.res, bundle.model, D.identifiers(bundle))
    return slugify(scrub_text(raw, idents))


def download_name(page: str, slug: str, kind: str, today: date | None = None) -> str:
    """The name the browser saves the download as (the file on disk has the full timestamp)."""
    return safe_filename(f"{today or date.today():%Y%m%d}_{page}_{slug}", kind)


# ----------------------------------------------------------------------------- building
def make_export(bundle: D.Bundle, page: str, spec: FilterSpec | None,
                state: Mapping[str, Any] | None, kind: str,
                export_cfg: Mapping[str, Any] | None = None) -> tuple[Path, bytes]:  # fmt: skip
    """Build ``page``'s export for ``spec`` as ``kind`` ("xlsx" or "pdf"), write it under the
    exports folder and return (the path written, its bytes)."""
    if kind not in KINDS:
        raise ValueError(f"unknown export kind {kind!r}")
    ecfg = dict(EXPORT_CFG if export_cfg is None else export_cfg)
    state = dict(state or {})
    view = build_view(page, spec, bundle.res, bundle.model, export_context(bundle, page, state))
    slug = state.get("slug") or export_slug(bundle, page, spec, state)
    path = export_path(view, kind, ecfg, slug=slug)
    written = (build_workbook if kind == "xlsx" else build_pdf)(view, path, ecfg)
    return written, written.read_bytes()


def _where(exc: BaseException) -> str:
    frames = traceback.extract_tb(exc.__traceback__)
    return f"{Path(frames[-1].filename).name}:{frames[-1].lineno}" if frames else "?"


def export_callable(bundle: D.Bundle, page: str, spec: FilterSpec | None,
                    state: Mapping[str, Any], kind: str) -> Callable[[], bytes]:  # fmt: skip
    """The ``data`` callable of a download button: builds the file when pressed."""
    frozen = dict(state)

    def run() -> bytes:
        try:
            _path, data = make_export(bundle, page, spec, frozen, kind)
        except Exception as exc:  # noqa: BLE001 - reported without values
            _log.warning("export failed: %s at %s", type(exc).__name__, _where(exc))
            raise RuntimeError(f"Export failed ({type(exc).__name__}).") from None
        return data

    return run


# ----------------------------------------------------------------------------- UI
def _size(n: int) -> str:
    return f"{n / 1024:,.0f} KB" if n >= 1024 else f"{n} B"


def recent_section() -> None:
    """The "Recent exports" expander: the newest files (name, size, time); never deletes."""
    files = recent_exports(EXPORT_CFG, RECENT_N)
    s = settings(EXPORT_CFG)
    with st.expander("Recent exports"):
        if not files:
            st.caption(f"No exports yet in {s['dir']}.")
            return
        st.dataframe(pd.DataFrame({"File": [f["name"] for f in files],
                                   "Size": [_size(int(f["size"])) for f in files],
                                   "Saved": [f"{f['modified']:%d-%b-%Y %H:%M}" for f in files]}),
                     hide_index=True, width="stretch")  # fmt: skip
        n, keep = count_exports(EXPORT_CFG), int(s["keep_last_n"])
        tail = (f" There are more than {keep}; old exports are kept until you delete them."
                if n > keep else " Files are never deleted automatically.")  # fmt: skip
        st.caption(f"{n} export file(s) in {s['dir']}; the newest {len(files)} are listed.{tail}")


def export_section(bundle: D.Bundle | None, page: str, **state: Any) -> None:
    """The Export block of a page: one Excel and one PDF download button (disabled with no
    workbook), the page's export options and the Recent exports list.

    ``state`` is the page's selection: ``fund_key`` (Fund Detail), ``group_by`` (Allocation),
    ``sort`` (Explorer), ``projection`` (Projections inputs) and ``fy_choices`` (Tax: the FYs
    the export may pick from)."""
    if page not in PAGES:
        raise ValueError(f"unknown export page {page!r}")
    st.divider()
    st.subheader("Export")
    if bundle is not None and page == "tax":
        years = list(state.pop("fy_choices", None) or [])
        if years:
            state["fy"] = st.selectbox("Financial year to export", years, key="export_fy",
                                       format_func=lambda fy: f"FY {fy}")  # fmt: skip
    state.pop("fy_choices", None)
    if bundle is not None and page == "ai_insights":
        state["include_ai_answers"] = st.checkbox(
            "Include AI answers (the questions asked in this session)", value=False,
            key="export_include_ai")  # fmt: skip
        if state["include_ai_answers"]:
            state["qa"] = [dict(x) for x in st.session_state.get(L.QA_LOG) or ()][-QA_KEEP:]
    spec = None if bundle is None or page == "home" else current_spec(bundle.view)
    slug = export_slug(bundle, page, spec, state) if bundle is not None else page
    state["slug"] = slug
    cols = st.columns(2)
    for col, kind in zip(cols, KINDS, strict=True):
        label, mime = KINDS[kind]
        with col:
            if bundle is None:
                st.download_button(f"Export {label}", data=b"", file_name=f"{page}.{kind}",
                                   mime=mime, key=f"export_{kind}", disabled=True,
                                   on_click="ignore", help=NO_WORKBOOK)  # fmt: skip
            else:
                st.download_button(f"Export {label}",
                                   data=export_callable(bundle, page, spec, state, kind),
                                   file_name=download_name(page, slug, kind), mime=mime,
                                   key=f"export_{kind}", on_click="ignore",
                                   help=f"Build the {label} file of this page now.")  # fmt: skip
    st.caption(EXPORT_NOTE.format(dir=settings(EXPORT_CFG)["dir"]) if bundle is not None
               else NO_WORKBOOK)  # fmt: skip
    recent_section()


def log_answer(question: str, answer: Any) -> None:
    """Keep the last :data:`QA_KEEP` Q&A answers in the session for the AI Insights export."""
    log = list(st.session_state.get(L.QA_LOG) or [])
    log.append({"question": str(question).strip(), "answer": str(getattr(answer, "text", "")),
                "source": str(getattr(answer, "source", "")),
                "verified": bool(getattr(answer, "verified", False))})  # fmt: skip
    st.session_state[L.QA_LOG] = log[-QA_KEEP:]
