"""What may leave the machine (L6).

Allowed in an LLM payload: fund display names, SEBI category, user category, AMC, plan,
computed numbers (rupees, rates, days, counts) and flag codes. Never: folio numbers, URNs,
the sheet's MF Code column, fund keys (they embed the folio), dates of individual
transactions, raw sheet rows, credential columns or the API key.

:func:`assert_no_identifiers` runs on every payload before a call; :func:`preview_payload`
returns the exact JSON that would be sent.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable
from typing import Any

from ai.common import PrivacyViolation

# Credential-like tokens that must never appear, whatever the identifier list says.
_CREDENTIAL = re.compile(r"https?://|\bsk-a[n]t-|\bpassword\b|\buser\s*id\b|\botp\b|\bpin\s*[:=]",
                         re.IGNORECASE)  # fmt: skip


def to_json(payload: Any) -> str:
    """Canonical JSON (sorted keys, no NaN) of a payload."""
    return json.dumps(payload, sort_keys=True, ensure_ascii=False, default=str,
                      allow_nan=False, separators=(",", ":"))  # fmt: skip


def preview_payload(facts: Any) -> str:
    """The exact JSON that would be sent for ``facts`` (pretty-printed for display)."""
    return json.dumps(json.loads(to_json(facts)), indent=2, ensure_ascii=False, sort_keys=True)


def identifier_list(source: Any) -> frozenset[str]:
    """Identifiers from an AnalyticsResult / PortfolioModel (``.identifiers`` or built from the
    model) or any iterable of strings."""
    if source is None:
        return frozenset()
    ids = getattr(source, "identifiers", None)
    if ids is not None:
        return frozenset(ids)
    if hasattr(source, "transactions") and hasattr(source, "holdings"):
        from analytics.run import identifiers_of

        return identifiers_of(source)
    return frozenset(str(s) for s in source)


def _pattern(ident: str) -> re.Pattern[str]:
    # Whole token: not glued to other digits/letters ("120716" is not inside "1207165" or
    # "120716.42", a rupee amount).
    return re.compile(r"(?<![\w.])" + re.escape(ident) + r"(?![\w]|\.\d)", re.IGNORECASE)


def find_identifiers(payload: str | Any, source: Any) -> list[str]:
    """Identifiers (and credential-like tokens) found in ``payload``; [] when clean."""
    text = payload if isinstance(payload, str) else to_json(payload)
    found = [i for i in sorted(identifier_list(source)) if _pattern(i).search(text)]
    found += [m.group(0) for m in _CREDENTIAL.finditer(text)]
    return found


def assert_no_identifiers(payload: str | Any, source: Any) -> None:
    """Raise :class:`PrivacyViolation` when ``payload`` holds an identifier. The message
    gives the count only, never the identifier itself."""
    hits = find_identifiers(payload, source)
    if hits:
        raise PrivacyViolation(f"payload blocked: {len(hits)} identifier(s) found")


def redact_names(names: Iterable[str], max_len: int = 60) -> list[str]:
    """Shorten long fund names (never removes them)."""
    return [n if len(n) <= max_len else n[: max_len - 1] + "…" for n in names]
