"""Resolve benchmark index funds (config/benchmarks.yaml) to AMFI scheme codes (L3)."""

from __future__ import annotations

import sqlite3

from rapidfuzz import fuzz

from core.utils import get_logger, load_config
from refdata.amfi import detect_option, detect_plan
from refdata.db import now_iso
from refdata.matcher import load_schemes
from refdata.normalize import amc_key, base_name

_log = get_logger(__name__)
MIN_SCORE = 85


def _numbers(base: str) -> set[str]:
    """Numeric tokens of a name: index funds differ by them (Midcap 150 vs LargeMidcap 250)."""
    return {t for t in base.split() if t.isdigit()}


def resolve_benchmarks(conn: sqlite3.Connection) -> dict[str, str | None]:
    """``{category: code}`` for every category in benchmarks.yaml (None = unresolved).

    A pinned ``scheme_code`` wins; otherwise the configured fund name is matched by name only
    (same fund house, plan and option; the same numbers in the name, so "Midcap 150" never
    stands in for "LargeMidcap 250"; token_sort_ratio on the base name >= 85) against active
    schemes. Results are stored in the ``benchmarks`` table.
    """
    config = load_config("benchmarks")["benchmarks"]
    schemes = load_schemes(conn)
    active = schemes[schemes["active"] == 1]
    out: dict[str, str | None] = {}
    rows = []
    for category, spec in config.items():
        target = str(spec.get("name") or "")
        code, name = (str(spec["scheme_code"]), None) if spec.get("scheme_code") else (None, None)
        if code is None and target:
            option = detect_option(target)
            pool = active[
                (active["amc_key"] == amc_key(target))
                & ((active["plan"] == detect_plan(target)) | active["plan"].isna())
                & (active["option"].isin({option, "Other"} if option == "Growth" else {option}))
            ]
            tbase = base_name(target)
            scored = sorted(
                ((fuzz.token_sort_ratio(tbase, b), c, n)
                 for b, c, n in zip(pool["base"], pool["code"], pool["name"], strict=True)
                 if _numbers(b) == _numbers(tbase)),
                key=lambda t: -t[0],
            )  # fmt: skip
            if scored and scored[0][0] >= MIN_SCORE:
                code, name = scored[0][1], scored[0][2]
        out[category] = code
        rows.append((category, code, name, now_iso()))
    with conn:
        conn.executemany(
            "INSERT INTO benchmarks (category, code, scheme_name, resolved_at) VALUES (?,?,?,?) "
            "ON CONFLICT(category) DO UPDATE SET code=excluded.code, "
            "scheme_name=excluded.scheme_name, resolved_at=excluded.resolved_at",
            rows,
        )
    missing = unresolved(out)
    if missing:
        _log.warning("Unresolved benchmark categories: %s", ", ".join(missing))
    return out


def unresolved(resolved: dict[str, str | None]) -> list[str]:
    """Categories without a code."""
    return sorted(k for k, v in resolved.items() if not v)
