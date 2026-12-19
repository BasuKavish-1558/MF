"""Scheme-name normalisation for matching (L3)."""

from __future__ import annotations

import re
from functools import lru_cache
from typing import Any

_TOKEN_MAP = {"gr": "growth", "dir": "direct", "reg": "regular", "div": "dividend"}
_NOISE = frozenset({"plan", "option", "fund", "scheme", "the"})
_PLAN_OPTION = frozenset(
    {
        "direct",
        "regular",
        "growth",
        "idcw",
        "dividend",
        "payout",
        "reinvestment",
        "reinvest",
        "bonus",
    }
)
AMC_ALIASES = {
    "franklin": "franklin templeton",
    "aditya": "aditya birla sun life",
    "absl": "aditya birla sun life",
    "kotak": "kotak mahindra",
    "parag": "ppfas",
    "idfc": "bandhan",
}
_NOTE_RE = re.compile(r"\bswitch", re.IGNORECASE)
_PAREN_RE = re.compile(r"\([^)]*\)")
_OPEN_ENDED_RE = re.compile(r"\ban\s+open[\s-]*ended\b")
_SPLIT_RE = re.compile(r"(?<=[a-z])(?=\d)|(?<=\d)(?=[a-z])")


def normalize_name(s: Any) -> str:
    """Lowercase, cut any trailing switch note, drop parentheses and punctuation, split
    letter/digit runs (``nifty200`` -> ``nifty 200``), expand gr/dir/reg, drop noise words."""
    return _normalize(str(s or ""))


@lru_cache(maxsize=65536)
def _normalize(raw: str) -> str:
    # Pure function of the text; memoised because the scheme master (~15k names) is
    # normalised on every load_schemes call.
    text = _NOTE_RE.split(raw)[0].lower()
    text = _OPEN_ENDED_RE.sub(" ", _PAREN_RE.sub(" ", text))
    text = _SPLIT_RE.sub(" ", re.sub(r"[^a-z0-9]+", " ", text))
    tokens = (_TOKEN_MAP.get(t, t) for t in text.split())
    return " ".join(t for t in tokens if t not in _NOISE)


def base_name(s: Any) -> str:
    """:func:`normalize_name` without plan and option words (direct, regular, growth, idcw...)."""
    return _base(str(s or ""))


@lru_cache(maxsize=65536)
def _base(raw: str) -> str:
    return " ".join(t for t in _normalize(raw).split() if t not in _PLAN_OPTION)


def amc_key(s: Any) -> str:
    """Fund-house key: first word of the normalised name, with aliases
    (``franklin`` -> ``franklin templeton``, ``aditya`` -> ``aditya birla sun life``, ...)."""
    words = normalize_name(s).split()
    if not words:
        return ""
    return AMC_ALIASES.get(words[0], words[0])


def plan_from_name(s: Any) -> str | None:
    """``"Direct"`` / ``"Regular"`` if the name says so, else None."""
    words = set(normalize_name(s).split())
    if "direct" in words:
        return "Direct"
    if "regular" in words:
        return "Regular"
    return None
