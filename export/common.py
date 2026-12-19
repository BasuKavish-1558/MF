"""Shared export helpers (L8): settings, the export view, safe paths, masking, privacy scrub.

Pure functions; no streamlit, no network. Files are written only under ``settings["dir"]``
(``data/exports`` by default, git-ignored): :func:`assert_inside_exports` refuses any other
target, and :func:`write_new` never overwrites (``_2``, ``_3``, ... are appended).

Privacy: every table goes through :func:`privacy_scrub` and every text through
:func:`scrub_text` before it is written (folios masked to ``XXXX`` + last 4 digits; URN, login /
credential, fund-key, transaction-id and raw-cell columns dropped; identifiers inside text
masked). The public AMFI scheme code is exported (named in the README); the sheet's MF Code
is not (L9: an "MF Code" column is dropped and the codes are masked like folios).
"""

from __future__ import annotations

import math
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import date, datetime
from functools import lru_cache
from pathlib import Path
from typing import Any

import pandas as pd

from core.utils import PROJECT_ROOT, fmt_inr, get_logger, load_config

_log = get_logger("export")

PAGES: dict[str, str] = {
    "home": "Import & data health",
    "overview": "Overview",
    "explorer": "Fund Explorer",
    "fund_detail": "Fund Detail",
    "allocation": "Allocation",
    "benchmark": "Benchmark & Costs",
    "tax": "Tax & Exit Load",
    "projections": "Projections",
    "sip_calendar": "SIP Calendar",
    "ai_insights": "AI Insights",
}
DISCLAIMER = "Facts from your sheet and cached NAVs. Not investment advice."
PRIVACY_NOTE = ("Folios are masked to the last 4 digits (XXXX1234). URNs, login / credential "
                "columns, fund keys and raw sheet rows are never exported.")  # fmt: skip
AMFI_CODE_COLUMN = "AMFI code"
AMFI_CODE_NOTE = (f"{AMFI_CODE_COLUMN}: the public scheme code the app matched in AMFI's scheme "
                  "list. The MF Code column of your sheet is never exported.")  # fmt: skip
FIELD_COLUMN = "Field"  # the label column of a two-column Field / Detail table (Fund Detail)
DEFAULTS: dict[str, Any] = {"dir": "data/exports", "max_rows_excel": 50000, "pdf_page_size": "A4",
                            "pdf_dpi": 150, "include_charts_excel": True,
                            "include_charts_pdf": True, "mask_folio_last": 4,
                            "keep_last_n": 50}  # fmt: skip
MAX_NAME = 80  # characters in a file name, extension included
KINDS = ("money", "money2", "rate", "date", "units", "nav", "count", "days", "number", "text")

# Column names that must never be exported (whole words, case ignored). The credential part is
# ingest's credential-header list (url, link, website, user id / name, login, e-mail, password,
# pin / mpin / tpin, otp); export may not import ingest, so the pattern is restated here and
# tested against ``ingest.columns.is_credential_header``.
_DROP_RE = re.compile(
    r"(?<![a-z])("
    r"url|links?|web\s*site|"
    r"user\s*[-_.]?\s*id|user\s*[-_.]?\s*name|log\s*-?\s*in|e\s*-?\s*mail|"
    r"pass\s*words?|passwd|pwd|[mt]?pin|otp|"
    r"urn|fund\s*[-_.]?\s*keys?|txn\s*[-_.]?\s*ids?|src\s*[-_.]?\s*(sheet|row)s?|raw|"
    r"mf\s*[-_.]?\s*codes?|"
    r"cells?|credentials?|secrets?|tokens?|api\s*[-_.]?\s*keys?"
    r")(?![a-z])",
    re.IGNORECASE,
)
_FOLIO_RE = re.compile(r"(?<![a-z])folios?(?![a-z])", re.IGNORECASE)
_LINK_RE = re.compile(r"(https?://|www\.)\S+", re.IGNORECASE)
_EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
_RESERVED = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)),
             *(f"LPT{i}" for i in range(1, 10))}  # fmt: skip


class ExportError(ValueError):
    """An export that cannot be written (path outside data/exports, bad page, ...)."""


# ----------------------------------------------------------------------------- view
@dataclass(frozen=True)
class ChartSpec:
    """One chart of a page: the viz figure plus how to draw it natively in Excel.

    ``native``: ``"bar"`` (vertical), ``"barh"`` (horizontal) or ``"line"`` drawn by openpyxl
    from ``table`` (``x`` = category column, ``y`` = value columns); None = a PNG image.
    ``table``: the table printed after the chart in the PDF (None = none)."""

    key: str
    title: str
    figure: Any = None
    table: str | None = None
    native: str | None = None
    x: str | None = None
    y: tuple[str, ...] = ()
    caption: str = ""
    sign_colours: bool = False  # native bars coloured by sign (diverging blue / red)


@dataclass(frozen=True)
class ExportView:
    """Everything one page export holds. ``tables`` are display frames (display names, no
    keys); ``kinds`` maps a column or KPI label to its format kind (see ``KINDS``); ``totals``
    maps a table to ``{column: "sum"}`` (a live ``=SUM`` in Excel) or ``{column: ("analytics",
    value)}`` (taken from L5, labelled "from analytics"); ``excel_only`` tables are too long for
    the PDF (listed in its manifest); ``identifiers`` are masked wherever they appear."""

    page: str
    title: str
    tables: Mapping[str, pd.DataFrame]
    kpis: Mapping[str, Any]
    charts: tuple[ChartSpec, ...]
    filter_text: str
    as_on: date | None = None
    rules_version: str = ""
    kinds: Mapping[str, str] = field(default_factory=dict)
    totals: Mapping[str, Mapping[str, Any]] = field(default_factory=dict)
    notes: tuple[str, ...] = ()
    excel_only: frozenset[str] = frozenset()
    footer: str = ""
    generated: datetime | None = None
    identifiers: frozenset[str] = field(default=frozenset(), repr=False)


# ----------------------------------------------------------------------------- settings
def settings(cfg: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """The ``export:`` block of config/settings.yaml over the defaults; ``cfg`` may override
    any key (top level or under ``"export"``)."""
    out = {**DEFAULTS, **(load_config("settings").get("export") or {})}
    if cfg:
        out.update(cfg.get("export") or {})
        out.update({k: cfg[k] for k in DEFAULTS if k in cfg})
    return out


def exports_dir(cfg: Mapping[str, Any] | None = None) -> Path:
    """The exports folder (absolute; a relative setting is under the project root)."""
    d = Path(str(settings(cfg)["dir"])).expanduser()
    return (d if d.is_absolute() else PROJECT_ROOT / d).resolve()


def assert_inside_exports(path: str | Path, cfg: Mapping[str, Any] | None = None) -> Path:
    """The resolved ``path`` if it lies inside the exports folder, else :class:`ExportError`.
    A relative path is taken from the project root; links are resolved first."""
    root = exports_dir(cfg)
    p = Path(path).expanduser()
    p = (p if p.is_absolute() else PROJECT_ROOT / p).resolve()
    if root not in p.parents:
        raise ExportError(f"refusing to write {p.name!r} outside {settings(cfg)['dir']}")
    return p


def safe_filename(stem: Any, ext: str) -> str:
    """``stem.ext`` with letters, digits, ``-`` and ``_`` only in the stem, at most 80
    characters in all; an empty stem becomes ``export``."""
    e = re.sub(r"[^A-Za-z0-9]", "", str(ext or "")).lower()
    if not e:
        raise ExportError("an export file needs an extension")
    s = re.sub(r"[^A-Za-z0-9_-]+", "-", str(stem or ""))
    s = re.sub(r"-{2,}", "-", s).strip("-_")
    s = s[: MAX_NAME - len(e) - 1].rstrip("-_") or "export"
    if s.upper() in _RESERVED:
        s = f"x-{s}"[: MAX_NAME - len(e) - 1]
    return f"{s}.{e}"


def _numbered(name: str, n: int) -> str:
    stem, ext = name.rsplit(".", 1)
    suffix = f"_{n}"
    return f"{stem[: MAX_NAME - len(ext) - 1 - len(suffix)]}{suffix}.{ext}"


def unique_path(directory: str | Path, stem: Any, ext: str) -> Path:
    """``directory / safe_filename(stem, ext)``, or the first free ``_2``, ``_3``, ... name."""
    d = Path(directory)
    name = safe_filename(stem, ext)
    candidate, n = d / name, 2
    while candidate.exists():
        candidate, n = d / _numbered(name, n), n + 1
    return candidate


def write_new(path: str | Path, data: bytes, cfg: Mapping[str, Any] | None = None) -> Path:
    """Write ``data`` to ``path`` inside the exports folder without overwriting anything: an
    existing name gets the next free ``_2``, ``_3``, ... (exclusive create, so a race cannot
    overwrite either). Returns the path written."""
    target = assert_inside_exports(path, cfg)
    target.parent.mkdir(parents=True, exist_ok=True)
    name = safe_filename(target.stem, target.suffix)
    candidate, n = target.parent / name, 2
    while True:
        try:
            with open(candidate, "xb") as fh:
                fh.write(data)
            return candidate
        except FileExistsError:
            candidate, n = target.parent / _numbered(name, n), n + 1


def slugify(text: Any, limit: int = 40) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", str(text or "").lower()).strip("-")
    return s[:limit].rstrip("-") or "all"


def export_stem(page: str, slug: str, now: datetime | None = None) -> str:
    """``<YYYYMMDD-HHMMSS>_<page>_<slug>`` (the file name before the extension)."""
    now = now or datetime.now()
    return f"{now:%Y%m%d-%H%M%S}_{page}_{slugify(slug)}"


def export_path(view: ExportView, ext: str, cfg: Mapping[str, Any] | None = None,
                slug: str | None = None) -> Path:  # fmt: skip
    """The next free path for ``view`` in the exports folder (not created)."""
    stem = export_stem(view.page, slug if slug is not None else view_slug(view), view.generated)
    return unique_path(exports_dir(cfg), stem, ext)


def view_slug(view: ExportView) -> str:
    """A short description for the file name: the filter (or "all-funds"); never a key."""
    text = view.filter_text.split(" · ")[0] if view.filter_text else ""
    return "all-funds" if not text or text.startswith("All funds") else text


def recent_exports(cfg: Mapping[str, Any] | None = None, n: int = 10) -> list[dict[str, Any]]:
    """The newest ``n`` files in the exports folder (name, size in bytes, modified time).
    Nothing is ever deleted automatically."""
    d = exports_dir(cfg)
    if not d.is_dir():
        return []
    files = [p for p in d.iterdir() if p.is_file() and p.suffix.lower() in (".xlsx", ".pdf")]
    files.sort(key=lambda p: (p.stat().st_mtime, p.name), reverse=True)
    return [{"name": p.name, "size": p.stat().st_size,
             "modified": datetime.fromtimestamp(p.stat().st_mtime)} for p in files[:n]]  # fmt: skip


def count_exports(cfg: Mapping[str, Any] | None = None) -> int:
    d = exports_dir(cfg)
    if not d.is_dir():
        return 0
    return sum(1 for p in d.iterdir() if p.is_file() and p.suffix.lower() in (".xlsx", ".pdf"))


# ----------------------------------------------------------------------------- masking
def _missing(x: Any) -> bool:
    if x is None:
        return True
    try:
        return bool(pd.isna(x))
    except (TypeError, ValueError):
        return False


def mask_folio(folio: Any, keep: int | None = None) -> str:
    """``XXXX`` + the last ``keep`` digits (4 by default, ``mask_folio_last``); a folio with
    no more digits than that shows none; None / NaN -> ``""``."""
    if _missing(folio):
        return ""
    n = int(settings()["mask_folio_last"] if keep is None else keep)
    if isinstance(folio, float) and folio.is_integer():
        folio = int(folio)  # a folio read as a number: no ".0" digit
    digits = "".join(ch for ch in str(folio) if ch.isdigit())
    return "XXXX" + (digits[-n:] if n > 0 and len(digits) > n else "")


@lru_cache(maxsize=32)
def _ident_regex(identifiers: frozenset[str]) -> re.Pattern[str] | None:
    idents = sorted({i for i in identifiers if len(i) >= 4}, key=len, reverse=True)
    if not idents:
        return None
    return re.compile(r"(?<![\w.])(" + "|".join(map(re.escape, idents)) + r")(?![\w]|\.\d)")


def scrub_text(text: Any, identifiers: Iterable[str] = ()) -> str:
    """``text`` with every identifier masked (``XXXX`` + last 4 digits) and links / e-mail
    addresses removed. None / NaN -> ``""``."""
    if _missing(text):
        return ""
    s = str(text)
    rx = _ident_regex(frozenset(str(i) for i in identifiers))
    if rx is not None:
        s = rx.sub(lambda m: mask_folio(m.group(0)), s)
    s = _LINK_RE.sub("[link removed]", s)
    return _EMAIL_RE.sub("[e-mail removed]", s)


def is_dropped_column(name: Any) -> bool:
    """True for a column that is never exported (URN, credentials, keys, raw cells)."""
    return bool(_DROP_RE.search(str(name)))


def privacy_scrub(df: pd.DataFrame, identifiers: Iterable[str] = ()) -> pd.DataFrame:
    """A copy of ``df`` safe to export: URN / credential / key / raw-cell columns dropped,
    folio columns masked (``XXXX1234``), identifiers inside text cells masked, links and
    e-mail addresses removed. Every table of every export passes through here."""
    idents = frozenset(str(i) for i in identifiers)
    keep = [c for c in df.columns if not is_dropped_column(c)]
    out = df.loc[:, keep].copy()
    for c in out.columns:
        if _FOLIO_RE.search(str(c)):
            out[c] = out[c].map(mask_folio)
        elif out[c].dtype == object or pd.api.types.is_string_dtype(out[c]):
            out[c] = out[c].map(lambda v: scrub_text(v, idents) if isinstance(v, str) else v)
    out.columns = [scrub_text(c, idents) for c in out.columns]
    return out


# ----------------------------------------------------------------------------- text
def day_text(d: Any) -> str:
    if _missing(d):
        return "—"
    if isinstance(d, datetime):
        d = d.date()
    if isinstance(d, pd.Timestamp):
        d = d.date()
    return d.strftime("%d-%b-%Y") if isinstance(d, date) else str(d)


def footer_text(result: Any, page: str, now: datetime | None = None) -> str:
    """ "Generated {timestamp} · as-on {as_on} · rules {tax_version} · Facts from your sheet and
    cached NAVs. Not investment advice." (``page`` must be an export page)."""
    if page not in PAGES:
        raise ExportError(f"unknown export page {page!r}")
    now = now or datetime.now()
    return (f"Generated {now:%d-%b-%Y %H:%M} · as-on {day_text(result.as_on)} · rules "
            f"{result.rules_version} · {DISCLAIMER}")  # fmt: skip


def manifest(frames: Mapping[str, pd.DataFrame]) -> list[tuple[str, list[str]]]:
    """(sheet / table name, its columns) for every frame, in order."""
    return [(str(name), [str(c) for c in df.columns]) for name, df in frames.items()]


def has_amfi_code(frames: Mapping[str, pd.DataFrame]) -> bool:
    """True if a table exports the AMFI scheme code: as a column (Explorer) or as a row of a
    Field / Detail table (Fund Detail's "Fund" table). The README and the PDF name it then."""
    for df in frames.values():
        if AMFI_CODE_COLUMN in df.columns:
            return True
        if FIELD_COLUMN in df.columns and (df[FIELD_COLUMN].astype(str) == AMFI_CODE_COLUMN).any():
            return True
    return False


def money_text(x: Any, decimals: int = 0) -> str:
    """Indian-format rupees for the PDF (``₹12,34,567``); missing -> "—"."""
    if _missing(x):
        return "—"
    v = float(x)
    return "—" if not math.isfinite(v) else fmt_inr(v, decimals=decimals)


def format_value(value: Any, kind: str) -> str:
    """A cell or KPI as text (PDF): money in Indian format, rates in %, DD-MMM-YYYY dates."""
    if isinstance(value, str):
        return value
    if _missing(value):
        return "—"
    if kind in ("money", "money2"):
        return money_text(value, 2 if kind == "money2" else 0)
    if kind == "rate":
        v = float(value) * 100
        if not math.isfinite(v):
            return "—"
        t = f"{v:.2f}"
        return (t[1:] if t in ("-0.00",) else t) + "%"
    if kind == "date":
        return day_text(value)
    if kind == "units":
        return f"{float(value):,.3f}"
    if kind == "nav":
        return f"{float(value):,.4f}"
    if kind in ("count", "days"):
        return f"{round(float(value)):,}"
    if kind == "number":
        return f"{float(value):,.2f}"
    if isinstance(value, (date, datetime, pd.Timestamp)):
        return day_text(value)
    if isinstance(value, float):
        return f"{value:,.2f}"
    return str(value)
