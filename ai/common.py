"""Shared L6 helpers: settings, errors, the fixed disclaimer and the advice-word list."""

from __future__ import annotations

import copy
from collections.abc import Mapping
from typing import Any

from core.utils import load_config

DISCLAIMER = "Facts from your sheet and cached NAVs. Not investment advice."
ADVICE_WORDS = ("sell", "buy", "switch to", "you should", "recommend")


class AIError(Exception):
    """Base class for L6 errors."""


class AIDisabledError(AIError):
    """The LLM provider is disabled (no key, or provider: disabled)."""


class AIProviderError(AIError):
    """The provider call failed. The message never carries the API key."""


class PrivacyViolation(AIError):
    """A payload bound for an LLM holds an identifier that must never leave the machine."""


def _merge(base: dict[str, Any], extra: Mapping[str, Any]) -> dict[str, Any]:
    out = copy.deepcopy(base)
    for key, value in extra.items():
        if isinstance(value, Mapping) and isinstance(out.get(key), dict):
            out[key] = _merge(out[key], value)
        else:
            out[key] = copy.deepcopy(value)
    return out


def ai_settings(cfg: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """``{"ai", "cluster", "matching"}`` blocks of settings.yaml, overridden by ``cfg``."""
    raw = load_config("settings")
    base = {"ai": dict(raw["ai"]), "cluster": dict(raw["cluster"]),
            "matching": dict(raw["matching"])}  # fmt: skip
    return _merge(base, cfg or {})
