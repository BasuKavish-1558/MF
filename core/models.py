"""L4 value objects: lots, realised sales, model warnings and the model error.

All classes are immutable except where noted. Money is a float in rupees; units are floats
rounded to ``model.unit_decimals`` (the arithmetic itself runs in Decimal inside core.lots).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from typing import Any

INFO, WARNING, ERROR = "INFO", "WARNING", "ERROR"
PURCHASE_TYPES = ("BUY", "SWITCH_IN")
REDEMPTION_TYPES = ("REDEEM", "SWITCH_OUT")

# Severity of every warning code the model can emit.
SEVERITY: dict[str, str] = {
    "NAV_REPLACED": WARNING,
    "SHEET_NAV_DEVIATES": WARNING,
    "NAV_FILLED": INFO,
    "NAV_MISSING": ERROR,
    "DUST_CLIPPED": INFO,
    "OVER_REDEMPTION": WARNING,
    "DUST_CLOSED": INFO,
    "UNIT_RECON_GAP": WARNING,
    "STALE_NAV": WARNING,
    "UNMATCHED_VALUED_FROM_SHEET": WARNING,
    "NO_CURRENT_NAV": WARNING,
    "NFO_ALLOTMENT_NAV": INFO,
}


class ModelError(ValueError):
    """The model cannot be built (for example offline with a cold NAV cache)."""


@dataclass(frozen=True)
class Lot:
    """A purchase lot. ``cost`` includes stamp duty; ``remaining_*`` shrink as units are sold."""

    lot_id: str
    fund_key: str
    open_date: date
    units: float
    cost: float
    nav: float
    source: str  # "BUY" | "SWITCH_IN"
    remaining_units: float
    remaining_cost: float


@dataclass(frozen=True)
class Sale:
    """One slice of a redemption taken from one lot (FIFO).

    A redemption with no units held to sell becomes a slice with ``lot_id`` "" (no lot),
    zero cost and the whole amount as proceeds.
    """

    fund_key: str
    lot_id: str
    open_date: date | None
    sale_date: date
    units: float
    cost: float
    proceeds: float
    gain: float
    holding_days: int | None
    kind: str  # "REDEEM" | "SWITCH_OUT"


@dataclass(frozen=True)
class ModelWarning:
    """A model finding. ``fund_key`` is "" for portfolio-level findings."""

    code: str
    severity: str
    fund_key: str
    message: str
    details: dict[str, Any] = field(default_factory=dict, compare=False, hash=False)


def warning(code: str, fund_key: str, message: str, **details: Any) -> ModelWarning:
    """Build a :class:`ModelWarning` with the severity registered for ``code``."""
    return ModelWarning(code, SEVERITY[code], fund_key, message, dict(details))
