"""Helpers for the L7 tests: the fixture bundle, an AppTest runner and rendered-text capture."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pandas as pd
from streamlit.testing.v1 import AppTest

from core.utils import PROJECT_ROOT

APP = PROJECT_ROOT / "app"
PAGES = [APP / "Home.py", *sorted((APP / "pages").glob("[0-9]_*.py"))]


class L7Env:
    """The synthetic L5 workbook, its cache db, the overrides file and the fixture matches."""

    def __init__(self, fixture: dict[str, Any], overrides: Path) -> None:
        self.fixture = fixture
        self.path = Path(fixture["path"])
        self.db_path = str(fixture["db_path"])
        self.overrides = overrides
        self.matches = fixture["matches"]
        self.keys = set(self.matches["fund_key"])

    def match_all(self, real: Any) -> Any:
        """A ``match_all`` stand-in: the fixture's matches for fixture queries, else ``real``."""

        def fake(queries: Any, conn: Any, *a: Any, **k: Any) -> pd.DataFrame:
            asked = {q.fund_key for q in queries}
            if asked and asked <= self.keys:
                return self.matches[self.matches["fund_key"].isin(asked)].reset_index(drop=True)
            return real(queries, conn, *a, **k)

        return fake


def app_test(page: Path, env: L7Env, timeout: float = 180, **state: Any) -> AppTest:
    """An AppTest of ``page`` with the fixture workbook selected in session state."""
    at = AppTest.from_file(str(page), default_timeout=timeout)
    at.session_state["wb_path"] = str(env.path)
    at.session_state["db_path"] = env.db_path
    at.session_state["overrides_path"] = str(env.overrides)
    for k, v in state.items():
        at.session_state[k] = v
    return at


def _walk(obj: Any) -> Iterator[str]:
    if isinstance(obj, pd.DataFrame):
        yield from (str(c) for c in obj.columns)
        for col in obj.columns:
            yield from (str(v) for v in obj[col] if v is not None)
        yield from (str(i) for i in obj.index)
    elif isinstance(obj, (list, tuple)):
        for x in obj:
            yield from _walk(x)
    elif obj is not None:
        yield str(obj)


def rendered_text(at: AppTest) -> list[str]:
    """Every text a user sees: markdown, titles, captions, alerts, metrics, tables, widgets'
    labels and options, and the chart JSON sent to the browser."""
    out: list[str] = []
    for kind in ("markdown", "title", "header", "subheader", "caption", "info", "error",
                 "warning", "success", "text", "code", "json", "latex"):  # fmt: skip
        for el in getattr(at, kind, []):
            out.extend(_walk(getattr(el, "value", None)))
    for m in at.metric:
        out.extend([str(m.label), str(m.value)])
    for df in at.dataframe:
        out.extend(_walk(df.value))
    for t in at.table:
        out.extend(_walk(t.value))
    for kind in ("selectbox", "multiselect", "radio"):
        for w in getattr(at, kind, []):
            out.append(str(w.label))
            out.extend(_walk(list(w.options)))
    for el in at.get("plotly_chart"):
        out.append(str(el.proto.spec))
    return out


def no_exceptions(at: AppTest) -> list[str]:
    return [str(e.value) for e in at.exception]
