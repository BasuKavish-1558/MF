"""Cache-only NAV access for the L4 model.

Every NAV comes from the L3 cache through :mod:`refdata.navs`. In offline mode a scheme that
is not cached raises :class:`~core.models.ModelError` *before* any download is attempted.
Each scheme's history is read once per :class:`NavBook` and kept in memory.
"""

from __future__ import annotations

import sqlite3
from datetime import date
from typing import Any

import pandas as pd

from core.models import ModelError
from core.utils import to_date
from refdata.navs import get_nav_history, nav_on, read_history


class NavBook:
    """NAV lookups for one database connection. ``offline`` forbids any download."""

    def __init__(self, db: sqlite3.Connection | None, offline: bool = False) -> None:
        self.db = db
        self.offline = bool(offline)
        self._ready: set[str] = set()
        self._series: dict[str, tuple[list[date], list[float]]] = {}
        self._frames: dict[str, pd.DataFrame] = {}

    def ensure(self, code: str) -> None:
        """Make sure ``code`` has cached NAV history (downloads it only when online)."""
        if code in self._ready:
            return
        if self.db is None:
            raise ModelError("A NAV cache is required (no database connection given).")
        cached = self.db.execute("SELECT 1 FROM nav_meta WHERE code = ?", (code,)).fetchone()
        if cached is None:
            if self.offline:
                raise ModelError(
                    f"Scheme {code} has no cached NAV history and offline mode is on. "
                    "Run once online (without --offline) to fill the cache."
                )
            get_nav_history(code, self.db)
        self._ready.add(code)

    def nav(self, code: str, day: Any, policy: str) -> tuple[date, float] | None:
        """(date, NAV) of ``code`` on ``day`` under ``policy``; None if there is none."""
        self.ensure(code)
        return nav_on(code, to_date(day), self.db, policy=policy)

    def history(self, code: str) -> pd.DataFrame:
        """Cached NAV history of ``code`` as DataFrame[date, nav] (oldest first)."""
        self.ensure(code)
        if code not in self._frames:
            self._frames[code] = read_history(self.db, code)
        return self._frames[code]

    def series(self, code: str) -> tuple[list[date], list[float]]:
        """The history as two plain lists (dates ascending, NAVs), for fast bisection."""
        if code not in self._series:
            hist = self.history(code)
            self._series[code] = (list(hist["date"]), [float(x) for x in hist["nav"]])
        return self._series[code]

    def latest_date(self, codes: list[str]) -> date | None:
        """Newest cached NAV date across ``codes`` (no download)."""
        if self.db is None or not codes:
            return None
        marks = ",".join("?" * len(codes))
        row = self.db.execute(
            f"SELECT MAX(date) FROM nav_history WHERE nav IS NOT NULL AND code IN ({marks})",
            [str(c) for c in codes],
        ).fetchone()
        return None if row is None or row[0] is None else date.fromisoformat(row[0])
