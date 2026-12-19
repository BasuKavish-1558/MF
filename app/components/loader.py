"""Workbook sources and the cached pipeline (L7).

The heavy work (ingest, validate, match, model, analyze) runs once per cache key: workbook
hash + as-on + settings version + overrides-file state + cache-db path. Filters never touch
it; they re-filter the cached ``Bundle.view``. Uploaded bytes live only in this process's
memory (``_SOURCES``), never in session state and never on disk unless the user asks.
"""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

import streamlit as st

from app.components import data as D
from ingest.pipeline import IngestError, IngestResult
from quality.overrides import default_overrides_path

# Session-state keys (nothing secret is stored under any of them).
WB_HASH, WB_KIND, WB_NAME, WB_PATH = "wb_hash", "wb_kind", "wb_name", "wb_path"
AS_ON, FILTERS, SELECTED, AI_STATUS = "as_on", "filters", "selected_fund", "ai_status"
OVERRIDES, DB_PATH, LOAD_ERROR = "overrides_path", "db_path", "load_error"
QA_LOG = "ai_qa_log"  # L8: the last 10 Q&A answers (display names and numbers) for the export

_SOURCES: dict[str, Any] = {}  # workbook hash -> bytes | path text | IngestResult (memory only)


def init_state() -> None:
    ss = st.session_state
    ss.setdefault(AS_ON, D.app_settings()["default_as_on"])
    ss.setdefault(FILTERS, {})
    ss.setdefault(SELECTED, None)
    ss.setdefault(OVERRIDES, str(default_overrides_path()))
    ss.setdefault(DB_PATH, None)


def _set_source(h: str, kind: str, name: str, path: str | None = None) -> str:
    ss = st.session_state
    if ss.get(WB_HASH) not in (None, h):  # another workbook: its filters no longer apply
        ss[FILTERS] = {}
        ss[SELECTED] = None
    ss[WB_HASH], ss[WB_KIND], ss[WB_NAME], ss[WB_PATH] = h, kind, name, path
    ss.pop(LOAD_ERROR, None)
    return h


def register_upload(name: str, data: bytes, keep_copy: bool = False) -> str:
    """An uploaded file, held in memory; written under data/uploads only if ``keep_copy``."""
    h = D.file_hash(data)
    _SOURCES[h] = bytes(data)
    if keep_copy:
        target = D.PROJECT_ROOT / "data" / "uploads"
        target.mkdir(parents=True, exist_ok=True)
        safe = "".join(c for c in Path(name).name if c.isalnum() or c in "._- ") or "workbook.xlsx"
        (target / safe).write_bytes(data)
    return _set_source(h, "upload", Path(name).name)


def register_path(path: Path) -> str:
    h = D.file_hash(path.read_bytes())
    _SOURCES[h] = str(path)
    return _set_source(h, "path", path.name, str(path))


def register_gsheet(url: str) -> str:
    """Reads the sheet now (the only network read for a link) and keeps the result."""
    ingested = D.read_source(url)
    h = D.file_hash(f"{url}|{time.time()}".encode())
    _SOURCES[h] = ingested
    return _set_source(h, "gsheet", "Google Sheet")


def _ensure_registered() -> str | None:
    """Re-register a local path after a restart (or when a test sets ``wb_path`` only)."""
    ss = st.session_state
    h = ss.get(WB_HASH)
    if h and h in _SOURCES:
        return h
    if ss.get(WB_PATH):
        p, _err = D.check_local_path(ss[WB_PATH])
        if p is not None:
            return register_path(p)
    return None


@st.cache_resource(show_spinner=False, max_entries=4)
def _ingested(wb_hash: str) -> IngestResult:
    src = _SOURCES[wb_hash]
    return src if isinstance(src, IngestResult) else D.read_source(src)


@st.cache_resource(show_spinner="Analysing the workbook…", max_entries=8)
def _bundle(wb_hash: str, as_on: str, settings_ver: str, overrides_path: str,
            overrides_state: str, db_path: str | None) -> D.Bundle:  # fmt: skip
    key = f"{wb_hash}|{as_on}|{settings_ver}|{overrides_state}"
    return D.run_pipeline(_ingested(wb_hash), key, D.as_on_choice(as_on), overrides_path,
                          db_path, offline=True)  # fmt: skip


def ingested() -> IngestResult | None:
    h = _ensure_registered()
    return _ingested(h) if h else None


def current_bundle() -> D.Bundle | None:
    """The cached bundle for the session's workbook and as-on, or None (error kept in state)."""
    init_state()
    ss = st.session_state
    h = _ensure_registered()
    if not h:
        return None
    try:
        return _bundle(h, str(ss[AS_ON]), D.settings_version(), str(ss[OVERRIDES]),
                       D.path_state(ss[OVERRIDES]), ss.get(DB_PATH))  # fmt: skip
    except IngestError as exc:
        ss[LOAD_ERROR] = f"The workbook could not be read: {exc}"
    except Exception as exc:  # noqa: BLE001 - shown without any cell value
        ss[LOAD_ERROR] = f"Analysis failed ({type(exc).__name__}). See the terminal log."
        _log().exception("analysis failed")
    return None


def _log() -> Any:
    from core.utils import get_logger

    return get_logger("app.loader")


def refresh_navs() -> dict[str, Any]:
    """The only network path of the app: re-download NAV histories of the matched schemes."""
    from refdata import http as refdata_http
    from refdata.db import connect
    from refdata.navs import prefetch

    b = current_bundle()
    if b is None:
        return {"downloaded": [], "cached": [], "failed": {}}
    codes = [c for c, s in zip(b.matches["code"], b.matches["status"], strict=True)
             if s == "MATCHED" and c]  # fmt: skip
    refdata_http.set_offline(False)
    conn = connect(st.session_state.get(DB_PATH))
    try:
        stats = prefetch(codes, conn, refresh=True)
    finally:
        conn.close()
        refdata_http.set_offline(True)
    clear_cache()
    return stats


def clear_cache() -> None:
    _bundle.clear()
