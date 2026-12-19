"""Shared, dependency-light helpers used by every layer (L0).

Pure functions only: no Streamlit, no I/O beyond reading config files.
"""

from __future__ import annotations

import logging
import math
import numbers
import re
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml

PROJECT_ROOT: Path = Path(__file__).resolve().parent.parent
"""Repository root (the folder containing ``config/``, ``core/``, ...)."""

CONFIG_DIR: Path = PROJECT_ROOT / "config"

EXCEL_EPOCH = date(1899, 12, 30)
_MAX_EXCEL_SERIAL = 2_958_465  # 9999-12-31

_LOG_FORMAT = "%(asctime)s | %(levelname)-7s | %(name)s | %(message)s"
_LOG_DATEFMT = "%Y-%m-%d %H:%M:%S"

_BLANKS = {"", "-", "--", "—", "–", "na", "n/a", "nan", "nat", "none", "null", "nil"}


# --------------------------------------------------------------------------- config / logging


@lru_cache(maxsize=32)
def load_config(name: str) -> dict:
    """Load ``config/{name}.yaml`` and return it as a dict (cached).

    The returned dict is shared between callers; treat it as read-only.

    Raises:
        FileNotFoundError: if the config file does not exist.
    """
    if not re.fullmatch(r"[A-Za-z0-9_\-]+", name or ""):
        raise FileNotFoundError(f"Invalid config name {name!r}; expected e.g. 'settings'.")
    path = CONFIG_DIR / f"{name}.yaml"
    if not path.is_file():
        available = sorted(p.stem for p in CONFIG_DIR.glob("*.yaml"))
        raise FileNotFoundError(
            f"Config file not found: {path}. Available configs: {', '.join(available) or 'none'}."
        )
    with path.open(encoding="utf-8") as fh:
        data = yaml.safe_load(fh)
    return data or {}


def get_logger(name: str) -> logging.Logger:
    """Return a logger with the project's standard format.

    Safe to call repeatedly: a handler is attached only once per logger.
    """
    logger = logging.getLogger(name)
    if not any(getattr(h, "_mf_analyzer", False) for h in logger.handlers):
        handler = logging.StreamHandler()
        handler.setFormatter(logging.Formatter(_LOG_FORMAT, datefmt=_LOG_DATEFMT))
        handler._mf_analyzer = True  # type: ignore[attr-defined]
        logger.addHandler(handler)
        logger.setLevel(logging.INFO)
        logger.propagate = False
    return logger


# --------------------------------------------------------------------------- helpers


def _is_missing(value: Any) -> bool:
    """True for None, NaN/NaT and float-like NaN values."""
    if value is None:
        return True
    if isinstance(value, float) and math.isnan(value):
        return True
    # pandas.NaT / numpy.nan / pd.NA without importing pandas
    try:
        return bool(value != value)  # noqa: PLR0124 - NaN check
    except (TypeError, ValueError):
        return False


# --------------------------------------------------------------------------- dates

# Tried in order. Day-first everywhere (Indian convention).
_DATE_FORMATS: tuple[str, ...] = (
    "%d/%m/%Y",
    "%d-%m-%Y",
    "%d.%m.%Y",
    "%d/%m/%y",
    "%d-%m-%y",
    "%d.%m.%y",
    "%d-%b-%Y",
    "%d-%b-%y",
    "%d %b %Y",
    "%d %b %y",
    "%d/%b/%Y",
    "%d/%b/%y",
    "%d-%B-%Y",
    "%d-%B-%y",
    "%d %B %Y",
    "%d %B %y",
    "%d %b, %Y",
    "%d %B, %Y",
    "%b %d, %Y",
    "%B %d, %Y",
    "%b %d %Y",
    "%Y/%m/%d",
    "%Y.%m.%d",
)

_ISO_RE = re.compile(r"^(\d{4})-(\d{1,2})-(\d{1,2})(?:[T ].*)?$")
_TIME_SUFFIX_RE = re.compile(r"\s+\d{1,2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:\s*[AaPp][Mm])?$")
_NUMERIC_RE = re.compile(r"^\d+(?:\.\d+)?$")


def _from_excel_serial(serial: float) -> date | None:
    if not math.isfinite(serial) or serial < 1 or serial > _MAX_EXCEL_SERIAL:
        return None
    return EXCEL_EPOCH + timedelta(days=int(serial))


def to_date(value: Any) -> date | None:
    """Parse almost any date representation into a ``datetime.date``.

    Accepts Excel serial numbers (epoch 1899-12-30), ``datetime``/``date``/``pandas.Timestamp``,
    ISO strings (``2025-04-06``) and day-first strings (``06/04/2025``, ``6-4-2025``,
    ``06-Apr-2025``, ``6 Apr 25``). Blank, missing or unparseable input returns ``None``;
    this function never raises.
    """
    try:
        if _is_missing(value) or isinstance(value, bool):
            return None
        if isinstance(value, datetime):  # includes pandas.Timestamp
            return value.date()
        if isinstance(value, date):
            return value
        if isinstance(value, numbers.Real):
            return _from_excel_serial(float(value))
        if hasattr(value, "item") and not isinstance(value, str):  # numpy datetime64 etc.
            return to_date(value.item())
        if not isinstance(value, str):
            return None

        text = " ".join(value.strip().split())
        if text.lower() in _BLANKS:
            return None
        if _NUMERIC_RE.match(text):
            return _from_excel_serial(float(text))

        iso = _ISO_RE.match(text)
        if iso:
            y, m, d = (int(g) for g in iso.groups())
            return date(y, m, d)

        text = _TIME_SUFFIX_RE.sub("", text)
        for fmt in _DATE_FORMATS:
            try:
                return datetime.strptime(text, fmt).date()
            except ValueError:
                continue
        return None
    except Exception:  # noqa: BLE001 - contract: never raise
        return None


# --------------------------------------------------------------------------- money

_MULTIPLIERS: dict[str, int] = {
    "k": 1_000,
    "thousand": 1_000,
    "l": 100_000,
    "lac": 100_000,
    "lacs": 100_000,
    "lakh": 100_000,
    "lakhs": 100_000,
    "cr": 10_000_000,
    "crs": 10_000_000,
    "crore": 10_000_000,
    "crores": 10_000_000,
}
_CURRENCY_RE = re.compile(r"₹|\brs\.?|\binr")
_MONEY_RE = re.compile(r"^([+-]?)(\d+(?:\.\d*)?|\.\d+)\s*([a-z]+)?$")


def parse_money(value: Any) -> float | None:
    """Parse a rupee amount into a float.

    Handles ``"₹1,00,000"``, ``"Rs. 5,000"``, ``"INR 5000"``, suffixes ``k``/``L``/``lakh``/
    ``cr``/``crore``, negatives (``"-5000"``) and accounting style (``"(5,000)"``).
    Blank, ``"-"``, missing or unparseable input returns ``None``; never raises.
    """
    try:
        if _is_missing(value) or isinstance(value, bool):
            return None
        if isinstance(value, numbers.Real):
            result = float(value)
            return result if math.isfinite(result) else None
        if not isinstance(value, str):
            return None

        text = value.strip().lower().replace("−", "-")  # unicode minus
        if text in _BLANKS:
            return None

        negative = False
        if text.startswith("(") and text.endswith(")"):
            negative = True
            text = text[1:-1]

        text = _CURRENCY_RE.sub("", text)
        text = text.replace(",", "").replace(" ", "")
        # allow sign on either side of a removed currency symbol, e.g. "-₹500"
        if text.endswith("-") and not text.startswith("-"):
            text = "-" + text[:-1]

        match = _MONEY_RE.match(text)
        if not match:
            return None
        sign, number, suffix = match.groups()
        multiplier = 1
        if suffix:
            if suffix not in _MULTIPLIERS:
                return None
            multiplier = _MULTIPLIERS[suffix]

        amount = Decimal(number) * multiplier
        if sign == "-":
            negative = not negative
        return float(-amount if negative else amount)
    except (InvalidOperation, ValueError, TypeError, AttributeError):
        return None


# --------------------------------------------------------------------------- formatting


def _group_indian(int_digits: str) -> str:
    """Group a string of digits the Indian way: 4930389 -> 49,30,389."""
    if len(int_digits) <= 3:
        return int_digits
    head, tail = int_digits[:-3], int_digits[-3:]
    pairs = []
    while len(head) > 2:
        pairs.insert(0, head[-2:])
        head = head[:-2]
    if head:
        pairs.insert(0, head)
    return ",".join(pairs + [tail])


def _plain_inr(amount: float, decimals: int) -> str:
    """Format a non-negative amount with Indian grouping (no sign, no symbol)."""
    text = f"{amount:.{decimals}f}"
    int_part, _, frac_part = text.partition(".")
    grouped = _group_indian(int_part)
    return f"{grouped}.{frac_part}" if frac_part else grouped


def fmt_inr(amount: float | None, decimals: int = 2, compact: bool = False) -> str:
    """Format a rupee amount with Indian digit grouping.

    ``fmt_inr(4930389.51)`` -> ``"₹49,30,389.51"``; ``fmt_inr(-1794.91)`` -> ``"-₹1,794.91"``.
    With ``compact=True``: >= 1 crore -> ``"₹1.23 Cr"``, >= 1 lakh -> ``"₹49.30 L"``,
    otherwise grouped with 0 decimals. ``None``/NaN -> ``"—"``.
    """
    if _is_missing(amount):
        return "—"
    value = float(amount)  # type: ignore[arg-type]
    if not math.isfinite(value):
        return "—"
    decimals = max(0, int(decimals))
    magnitude = abs(value)

    if compact:
        lakhs = round(magnitude / 1e5, decimals)
        if lakhs >= 100:  # >= 1 crore (after rounding, so 99.999 L shows as 1.00 Cr)
            body = f"{magnitude / 1e7:.{decimals}f} Cr"
        elif lakhs >= 1:
            body = f"{lakhs:.{decimals}f} L"
        else:
            body = _plain_inr(magnitude, 0)
    else:
        body = _plain_inr(magnitude, decimals)

    is_zero = not any(ch in "123456789" for ch in body)
    sign = "-" if value < 0 and not is_zero else ""
    return f"{sign}₹{body}"


def fmt_pct(value: float | None, decimals: int = 2) -> str:
    """Format a fraction as a percentage: ``0.1407`` -> ``"14.07%"``; ``None`` -> ``"—"``."""
    if _is_missing(value):
        return "—"
    pct = float(value) * 100  # type: ignore[arg-type]
    if not math.isfinite(pct):
        return "—"
    text = f"{pct:.{max(0, int(decimals))}f}"
    if text.startswith("-") and not any(ch in "123456789" for ch in text):
        text = text[1:]  # avoid "-0.00%"
    return f"{text}%"
