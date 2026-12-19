"""AMFI scheme master (NAVAll.txt) and the mfapi.in scheme search (L3).

Only the public NAVAll file and search text derived from a scheme name are requested.
"""

from __future__ import annotations

import re
import sqlite3
from datetime import date, datetime
from typing import Any

import pandas as pd

from core.utils import get_logger, load_config
from refdata import NetworkError, RefDataError
from refdata import http as _http
from refdata.db import age_hours, get_meta, now_iso, set_meta, upsert_schemes
from refdata.normalize import amc_key, base_name, normalize_name, plan_from_name

_log = get_logger(__name__)

NAVALL_COLUMNS = [
    "code", "amc", "name", "plan", "option", "asset_class", "sebi_category", "isin_growth",
    "isin_reinvest", "latest_nav", "latest_date",
]  # fmt: skip
_SECTION_RE = re.compile(
    r"^\s*(?:open|close|closed|interval)[\s-]*(?:ended|fund)?\s*schemes?\s*\((.*)\)\s*$",
    re.IGNORECASE,
)
_NA = frozenset({"", "n.a.", "na", "n.a", "-", "nil"})
_IDCW_RE = re.compile(r"\b(idcw|dividend|payout|reinvest\w*|income distribution)\b", re.IGNORECASE)
MASTER_META_KEY = "master_fetched_at"
SEARCH_META_PREFIX = "search:"


def detect_plan(name: Any) -> str:
    """``"Direct"`` if the name contains the word direct (or ``dir``), else ``"Regular"``."""
    return "Direct" if "direct" in normalize_name(name).split() else "Regular"


def detect_option(name: Any) -> str:
    """IDCW (idcw/dividend/payout/reinvest), Bonus, Growth (growth/cumulative), else Other.

    IDCW words are checked first, so "Growth - IDCW" is IDCW; the fund-name phrase
    "dividend yield" is not an option word.
    """
    text = normalize_name(name).replace("dividend yield", "yield")
    if _IDCW_RE.search(text):
        return "IDCW"
    words = text.split()
    if "bonus" in words:
        return "Bonus"
    if "growth" in words or "cumulative" in words:  # "Cumulative" = growth (older ICICI names)
        return "Growth"
    return "Other"


def _section(inner: str) -> tuple[str | None, str | None]:
    head, sep, tail = inner.partition(" - ")
    asset = re.sub(r"\s*schemes?$", "", head.strip(), flags=re.IGNORECASE) or None
    return asset, (tail.strip() or None) if sep else None


def _nav(text: str) -> float | None:
    t = text.strip().replace(",", "")
    if t.lower() in _NA:
        return None
    try:
        value = float(t)
    except ValueError:
        return None
    return value if value > 0 else None


def _isin(text: str) -> str | None:
    t = text.strip()
    return None if t.lower() in _NA else t


# Header names -> field; the 2026 file adds Plan and Option columns after the scheme name.
_HEADER_FIELDS = {
    "scheme code": "code", "scheme name": "name", "plan": "plan", "option": "option",
    "net asset value": "nav", "date": "date",
}  # fmt: skip
_LEGACY_LAYOUT = {"code": 0, "isin_growth": 1, "isin_reinvest": 2, "name": 3, "nav": 4, "date": 5}


def _layout(header: str) -> dict[str, int]:
    cols = [c.strip().lower() for c in header.split(";")]
    found = {_HEADER_FIELDS[c]: i for i, c in enumerate(cols) if c in _HEADER_FIELDS}
    if not {"code", "name", "nav", "date"} <= set(found):
        return {**_LEGACY_LAYOUT, "width": 6}
    return {**found, "isin_growth": 1, "isin_reinvest": 2, "width": len(cols)}


def _plan_option(
    name: str, plan_col: str, option_col: str, reinvest_isin: str | None
) -> tuple[str, str | None, str]:
    """(display name, plan, option). Plan/Option columns win; blank ones fall back to the
    name. Plan is None when neither says (AMFI leaves ~40% of rows without it). A row with a
    reinvestment ISIN is an IDCW option. The display name gets the column text appended."""
    plan = ("Direct" if "direct" in plan_col.lower() else "Regular") if plan_col else None
    option = detect_option(option_col) if option_col else None
    if option == "Other":
        option = None
    extra = [t for t in (plan_col, option_col) if t]
    display = " - ".join([name, *extra]) if extra else name
    option = option or detect_option(name)
    if option == "Other" and reinvest_isin:
        option = "IDCW"
    return display, plan or plan_from_name(name), option


def infer_pair_plans(df: pd.DataFrame) -> int:
    """Fill unknown plans where a scheme appears exactly twice with the same fund house, name
    and option and no plan: the higher NAV is Direct (lower expenses), the other Regular.
    Returns the number of rows filled. Modifies ``df`` in place."""
    unknown = df[df["plan"].isna() & df["latest_nav"].notna()]
    filled = 0
    if unknown.empty:
        return 0
    key = (unknown["amc"].fillna("") + "|" + unknown["name"].map(base_name) + "|"
           + unknown["option"])  # fmt: skip
    for _, grp in unknown.groupby(key, sort=False):
        if len(grp) != 2 or grp["latest_nav"].nunique() != 2:
            continue
        hi = grp["latest_nav"].idxmax()
        df.loc[grp.index, "plan"] = "Regular"
        df.loc[hi, "plan"] = "Direct"
        filled += 2
    return filled


def parse_navall(text: str) -> pd.DataFrame:
    """Parse AMFI ``NAVAll.txt`` into one row per scheme (columns :data:`NAVALL_COLUMNS`).

    The header line decides the layout: the current file has ``Scheme Code; ISIN; ISIN; Scheme
    Name; Plan; Option; Net Asset Value; Date`` (Plan/Option may be blank, then the name carries
    them); the older file had no Plan/Option columns. Section lines set asset_class /
    sebi_category, other non-data lines set the AMC, blank lines are ignored. Data lines with
    the wrong field count, a non-numeric code, an empty name or a bad date are skipped and
    counted in ``df.attrs["malformed"]``; an ``N.A.`` NAV is kept as null
    (``df.attrs["na_navs"]``).
    """
    rows: list[dict[str, Any]] = []
    amc: str | None = None
    asset: str | None = None
    category: str | None = None
    malformed = na_navs = 0
    lay = {**_LEGACY_LAYOUT, "width": 6}
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        if line.lower().startswith("scheme code;"):
            lay = _layout(line)
            continue
        if ";" not in line:
            section = _SECTION_RE.match(line)
            if section:
                asset, category = _section(section.group(1))
            else:
                amc = line
            continue
        parts = [p.strip() for p in line.split(";")]
        if len(parts) != lay["width"] or not parts[lay["code"]].isdigit() or not parts[lay["name"]]:
            malformed += 1
            continue
        try:
            nav_date = datetime.strptime(parts[lay["date"]], "%d-%b-%Y").date()
        except ValueError:
            malformed += 1
            continue
        nav = _nav(parts[lay["nav"]])
        na_navs += nav is None
        name, plan, option = _plan_option(
            parts[lay["name"]],
            parts[lay["plan"]] if "plan" in lay else "",
            parts[lay["option"]] if "option" in lay else "",
            _isin(parts[lay["isin_reinvest"]]),
        )
        rows.append(
            {"code": parts[lay["code"]], "amc": amc, "name": name, "plan": plan,
             "option": option, "asset_class": asset, "sebi_category": category,
             "isin_growth": _isin(parts[lay["isin_growth"]]),
             "isin_reinvest": _isin(parts[lay["isin_reinvest"]]),
             "latest_nav": nav, "latest_date": nav_date}
        )  # fmt: skip
    df = pd.DataFrame(rows, columns=NAVALL_COLUMNS)
    df = df.drop_duplicates("code", keep="last").reset_index(drop=True)
    inferred = infer_pair_plans(df)
    df.attrs.update({"malformed": malformed, "na_navs": na_navs, "plan_inferred": inferred,
                     "plan_unknown": int(df["plan"].isna().sum())})  # fmt: skip
    return df


def response_text(resp: Any) -> str:
    """Body as text, decoded as UTF-8 (AMFI sends text/plain without a charset)."""
    content = getattr(resp, "content", None)
    if isinstance(content, bytes):
        return content.decode("utf-8", errors="replace")
    return str(resp.text)


def _refresh_hours() -> float:
    return float(load_config("settings").get("nav_refresh_hours", 20))


def master_stats(conn: sqlite3.Connection) -> dict[str, Any]:
    """Counts and freshness of the cached scheme master."""
    row = conn.execute(
        "SELECT COUNT(*), COUNT(DISTINCT amc), MAX(latest_date) FROM schemes WHERE active = 1"
    ).fetchone()
    fetched = get_meta(conn, MASTER_META_KEY)
    return {
        "schemes": int(row[0]),
        "amcs": int(row[1]),
        "latest_nav_date": date.fromisoformat(row[2]) if row[2] else None,
        "fetched_at": fetched,
        "age_hours": age_hours(fetched),
        "inactive": int(
            conn.execute("SELECT COUNT(*) FROM schemes WHERE active = 0").fetchone()[0]
        ),
    }


def refresh_master(conn: sqlite3.Connection, force: bool = False) -> dict[str, Any]:
    """Download NAVAll.txt into ``schemes`` if the cache is older than ``nav_refresh_hours``
    (or ``force``). On a failed download the cache is used and ``stale`` is True.

    Returns:
        ``master_stats`` plus ``downloaded``, ``stale``, ``malformed``, ``na_navs``.

    Raises:
        RefDataError: the download failed and nothing is cached.
    """
    age = age_hours(get_meta(conn, MASTER_META_KEY))
    extra: dict[str, Any] = {"downloaded": False, "stale": False, "malformed": 0, "na_navs": 0}
    if not force and age is not None and age < _refresh_hours():
        return master_stats(conn) | extra
    url = load_config("settings")["nav_sources"]["amfi"]
    try:
        resp = _http.fetch(url)
        df = parse_navall(response_text(resp))
        if df.empty:
            raise RefDataError("The AMFI scheme master was empty or unreadable.")
    except RefDataError as exc:
        stats = master_stats(conn)
        if stats["schemes"] == 0:
            raise RefDataError(
                "Could not download the AMFI scheme master and no cached copy exists. "
                f"Connect to the internet and retry. ({exc})"
            ) from exc
        _log.warning("Using the cached scheme master (download failed: %s)", exc)
        return stats | extra | {"stale": True}
    fetched = now_iso()
    records = df.to_dict("records")
    for r in records:
        r.update(active=1, source="amfi", fetched_at=fetched)
    upsert_schemes(conn, records)
    with conn:
        conn.execute("CREATE TEMP TABLE IF NOT EXISTS _live (code TEXT PRIMARY KEY)")
        conn.execute("DELETE FROM _live")
        conn.executemany("INSERT INTO _live VALUES (?)", [(r["code"],) for r in records])
        conn.execute(
            "UPDATE schemes SET active = 0 WHERE source = 'amfi' AND code NOT IN "
            "(SELECT code FROM _live)"
        )
    set_meta(conn, MASTER_META_KEY, fetched)
    _log.info("Scheme master refreshed: %d schemes", len(records))
    extra.update(downloaded=True, malformed=df.attrs["malformed"], na_navs=df.attrs["na_navs"],
                 plan_unknown=df.attrs["plan_unknown"])  # fmt: skip
    return master_stats(conn) | extra


def search_inactive(text: str, conn: sqlite3.Connection, refresh: bool = False) -> pd.DataFrame:
    """Search mfapi.in for ``text`` and add unknown results to ``schemes`` with active=0.

    Only ``text`` (a scheme-name search phrase) is sent. Results already in the master are
    never overwritten. A search is repeated at most once per ``nav_refresh_hours``.
    Returns the search results (code, name, plan, option, amc_key); empty on failure.
    """
    cols = ["code", "name", "plan", "option", "amc_key"]
    query = " ".join(str(text).split())
    if not query:
        return pd.DataFrame(columns=cols)
    meta_key = SEARCH_META_PREFIX + query.lower()
    age = age_hours(get_meta(conn, meta_key))
    if not refresh and age is not None and age < _refresh_hours():
        return pd.DataFrame(columns=cols)  # searched recently; results already stored
    url = load_config("settings")["nav_sources"]["mfapi"].rstrip("/") + "/search"
    try:
        payload = _http.fetch(url, params={"q": query}).json()
    except (NetworkError, RefDataError, ValueError) as exc:
        _log.warning("Scheme search failed: %s", exc)
        return pd.DataFrame(columns=cols)
    found: list[dict[str, Any]] = []
    for item in payload if isinstance(payload, list) else []:
        if not isinstance(item, dict):
            continue
        code, name = (
            str(item.get("schemeCode", "")).strip(),
            str(item.get("schemeName", "")).strip(),
        )
        if code.isdigit() and name:
            found.append({"code": code, "name": name})
    fetched = now_iso()
    upsert_schemes(
        conn,
        [{**f, "plan": plan_from_name(f["name"]), "option": detect_option(f["name"]), "active": 0,
          "source": "mfapi_search", "fetched_at": fetched} for f in found],
        keep_existing=True,
    )  # fmt: skip
    set_meta(conn, meta_key, fetched)
    df = pd.DataFrame(found, columns=["code", "name"])
    df["plan"] = [plan_from_name(n) for n in df["name"]]
    df["option"] = [detect_option(n) for n in df["name"]]
    df["amc_key"] = [amc_key(n) for n in df["name"]]
    return df[cols]
