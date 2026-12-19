"""The number verifier (L6): no number in LLM text is trusted unless it is a fact.

Every number in the text must equal a number in the allowed set within ``number_tolerance``
(relative; absolute 0.005 near zero). A percent may be written for a decimal fact or the other
way round (14.07 vs 0.1407). Indian amounts are read with their commas and "lakh" / "crore"
(L / Cr) suffixes. Not checked: years (1990-2100), dates, financial years ("2024-25"),
list markers ("1." at a line start) and digits inside the allowed names (fund names).
"""

from __future__ import annotations

import re
from collections.abc import Iterable

_DATE = re.compile(r"\b\d{4}-\d{2}-\d{2}\b|\b\d{1,2}[-/ ](?:\d{1,2}|[A-Za-z]{3,9})[-/ ]\d{2,4}\b"
                   r"|\b(?:19|20)\d{2}-\d{2}\b|\bFY\s*\d{2,4}(?:-\d{2,4})?\b")  # fmt: skip
_LIST = re.compile(r"(?m)^\s*\d{1,2}[.)]\s")
_NUM = re.compile(r"(?<![\w.])(-?\d[\d,]*(?:\.\d+)?)\s*(%|lakh|lac|l\b|crore|cr\b|k\b)?",
                  re.IGNORECASE)  # fmt: skip
_SCALE = {"lakh": 1e5, "lac": 1e5, "l": 1e5, "crore": 1e7, "cr": 1e7, "k": 1e3}


def numbers_in(text: str, names: Iterable[str] = ()) -> list[float]:
    """The numbers a reader would take from ``text`` (see the module docstring)."""
    t = text
    for name in sorted({n for n in names if n}, key=len, reverse=True):
        t = t.replace(name, " ")
    t = _DATE.sub(" ", t)
    t = _LIST.sub(" ", t)
    out = []
    for m in _NUM.finditer(t):
        raw = m.group(1).replace(",", "")
        if raw in ("-", ""):
            continue
        value = float(raw)
        unit = (m.group(2) or "").lower()
        if unit in _SCALE:
            value *= _SCALE[unit]
        if not unit and "." not in raw and 1990 <= value <= 2100:
            continue  # a year
        out.append(value)
    return out


def _close(x: float, fact: float, tol: float) -> bool:
    if abs(x - fact) <= 0.005:
        return True
    return fact != 0 and abs(x - fact) <= tol * abs(fact)


def matches_fact(x: float, facts: Iterable[float], tol: float) -> bool:
    for f in facts:
        for cand in (f, f * 100.0, f / 100.0, -f, abs(f)):
            if _close(x, cand, tol) or _close(abs(x), abs(cand), tol):
                return True
            if abs(cand) >= 1e5 and _rounded(x, cand, tol):
                return True
    return False


def _rounded(x: float, fact: float, tol: float) -> bool:
    """ "Rs 1.34 lakh" for 1,34,160.86: the stated figure is the fact rounded to its shown
    precision (two significant decimals of the lakh / crore unit)."""
    for unit in (1e5, 1e7):
        if abs(fact) >= unit and abs(abs(x) - round(abs(fact) / unit, 2) * unit) <= 1e-6 * unit:
            return True
    return False


def unverified_numbers(text: str, allowed: Iterable[float], tol: float = 0.005,
                       names: Iterable[str] = ()) -> list[float]:  # fmt: skip
    """Numbers in ``text`` that match no allowed number; [] means verified."""
    facts = list(allowed)
    return [x for x in numbers_in(text, names) if not matches_fact(x, facts, tol)]


def verify_text(text: str, allowed: Iterable[float], tol: float = 0.005,
                names: Iterable[str] = ()) -> bool:  # fmt: skip
    return not unverified_numbers(text, allowed, tol, names)
