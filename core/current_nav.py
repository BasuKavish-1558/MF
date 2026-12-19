"""User-entered current NAVs (L4): the only source of the NAV used for valuation.

The app never fetches or validates the current NAV. A holding's current NAV is, in order:

1. ``manual``: entered by the user (``set_manual_nav``), stored as JSON at
   ``settings.current_navs_path`` ``{fund_key: {"nav", "as_of", "at"}}``;
2. ``workbook``: the NAV the user typed on the holding's latest VALUATION row;
3. missing (``source`` None). An AMFI NAV is never substituted.

This module deliberately does not import ``refdata`` (AMFI data is for scheme identification
only); ``tests/test_l4_current_nav.py`` guards that.
"""

from __future__ import annotations

import json
import math
import os
import tempfile
from datetime import date, datetime
from pathlib import Path
from typing import Any

import pandas as pd

from core.utils import PROJECT_ROOT, get_logger, load_config, to_date

CURRENT_NAV_COLUMNS = ["fund_key", "current_nav", "nav_as_of", "nav_source", "entered_at"]
MANUAL, WORKBOOK = "manual", "workbook"
_log = get_logger(__name__)


def default_current_navs_path() -> Path:
    """``settings.current_navs_path`` resolved against the project root."""
    return PROJECT_ROOT / load_config("settings")["current_navs_path"]


def _resolve(path: str | Path | None) -> Path:
    return default_current_navs_path() if path is None else Path(path)


def _positive(nav: Any) -> float:
    try:
        value = float(nav)
    except (TypeError, ValueError):
        raise ValueError(f"current NAV must be a number, not {nav!r}") from None
    if not math.isfinite(value) or value <= 0:
        raise ValueError(f"current NAV must be greater than 0, not {nav!r}")
    return value


def _valid(key: Any, entry: Any) -> bool:
    if not (isinstance(key, str) and key and isinstance(entry, dict)):
        return False
    try:
        _positive(entry.get("nav"))
    except ValueError:
        return False
    return to_date(entry.get("as_of")) is not None


def load_manual_navs(path: str | Path | None = None) -> dict[str, dict[str, Any]]:
    """Read the manual NAV store. Missing file -> ``{}``; a corrupt file is moved to
    ``<name>.bak`` (warning logged) and ``{}`` returned; malformed entries are ignored."""
    target = _resolve(path)
    if not target.is_file():
        return {}
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError):
        data = None
    if not isinstance(data, dict):
        backup = target.with_name(target.name + ".bak")
        os.replace(target, backup)
        _log.warning("Current-NAV file %s was unreadable; moved it to %s", target, backup)
        return {}
    clean = {k: v for k, v in data.items() if _valid(k, v)}
    if len(clean) != len(data):
        _log.warning("Ignored %d malformed current-NAV entries", len(data) - len(clean))
    return clean


def _write(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=path.name, suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=2, sort_keys=True)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def set_manual_nav(
    path: str | Path | None, fund_key: str, nav: Any, as_of: Any = None
) -> dict[str, dict[str, Any]]:
    """Record the user's current NAV for ``fund_key`` (``as_of`` defaults to today);
    replaces any earlier entry. Returns the new store.

    Raises:
        ValueError: empty fund_key, a NAV that is not a positive number, or a bad date.
    """
    if not fund_key or not isinstance(fund_key, str):
        raise ValueError("fund_key is required")
    value = _positive(nav)
    day = date.today() if as_of is None else to_date(as_of)
    if day is None:
        raise ValueError(f"not a date: {as_of!r}")
    target = _resolve(path)
    data = load_manual_navs(target)
    data[fund_key] = {"nav": value, "as_of": day.isoformat(),
                      "at": datetime.now().isoformat(timespec="seconds")}  # fmt: skip
    _write(target, data)
    return data


def clear_manual_nav(path: str | Path | None = None, fund_key: str | None = None) -> bool:
    """Forget the manual NAV of ``fund_key`` (or every one if None). True if anything changed."""
    target = _resolve(path)
    data = load_manual_navs(target)
    if fund_key is None:
        changed = bool(data)
        data = {}
    else:
        changed = data.pop(fund_key, None) is not None
    _write(target, data)
    return changed


def workbook_navs(transactions: pd.DataFrame) -> dict[str, tuple[float, date | None]]:
    """``{fund_key: (nav, date)}`` from each holding's latest VALUATION row with a NAV > 0:
    the current NAV the user typed into the workbook (it may be old; it is used as is)."""
    out: dict[str, tuple[float, date | None]] = {}
    vals = transactions[(transactions["type"] == "VALUATION") & transactions["nav"].notna()]
    vals = vals[vals["nav"].astype(float) > 0]
    for key, grp in vals.groupby("fund_key", sort=False):
        last = grp.sort_values("src_row").iloc[-1]
        day = last["date"] if isinstance(last["date"], date) else None
        out[str(key)] = (float(last["nav"]), day)
    return out


def current_navs(transactions: pd.DataFrame, path: str | Path | None = None) -> pd.DataFrame:
    """One row per holding (ledger order): ``CURRENT_NAV_COLUMNS``. Manual entries win over
    the workbook value; a holding with neither has ``current_nav`` None and ``nav_source``
    None. Manual entries for fund_keys not in ``transactions`` are ignored."""
    manual = load_manual_navs(path)
    book = workbook_navs(transactions)
    rows = []
    for key in dict.fromkeys(transactions["fund_key"].astype(str)):
        if key in manual:
            m = manual[key]
            rows.append([key, float(m["nav"]), to_date(m["as_of"]), MANUAL, m.get("at")])
        elif key in book:
            nav, day = book[key]
            rows.append([key, nav, day, WORKBOOK, None])
        else:
            rows.append([key, None, None, None, None])
    return object_frame(rows, CURRENT_NAV_COLUMNS)


def object_frame(rows: list[list[Any]], columns: list[str]) -> pd.DataFrame:
    """DataFrame whose columns keep None as None (pandas 3 would turn it into NaN)."""
    return pd.DataFrame(
        {c: pd.Series([r[i] for r in rows], dtype=object) for i, c in enumerate(columns)},
        columns=columns,
    )
