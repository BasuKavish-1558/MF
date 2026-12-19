"""Shared HTTP access for L3: one session, generic User-Agent, retries with backoff.

Only public URLs with scheme codes or search text are ever requested; no personal data.
"""

from __future__ import annotations

import threading
import time
from typing import Any

import requests

from core.utils import get_logger, load_config
from refdata import NetworkError, RefDataError

USER_AGENT = "mf-analyzer/0.1"
_log = get_logger(__name__)
_session: Any = None
_lock = threading.Lock()
_offline = False
_sleep = time.sleep  # patched in tests


def http_settings() -> dict[str, Any]:
    """``settings.http`` with defaults."""
    cfg = dict(load_config("settings").get("http") or {})
    return {
        "timeout": cfg.get("timeout", 30),
        "retries": max(1, int(cfg.get("retries", 3))),
        "max_workers": max(1, int(cfg.get("max_workers", 4))),
        "backoff_seconds": float(cfg.get("backoff_seconds", 1.0)),
    }


def get_session() -> Any:
    """The process-wide ``requests.Session`` (created on first use)."""
    global _session
    with _lock:
        if _session is None:
            session = requests.Session()
            session.headers.update({"User-Agent": USER_AGENT})
            _session = session
        return _session


def set_offline(flag: bool) -> None:
    """Offline mode: every fetch fails fast with :class:`NetworkError`; callers use the cache."""
    global _offline
    _offline = bool(flag)


def is_offline() -> bool:
    """True when offline mode is on."""
    return _offline


def fetch(url: str, params: dict[str, str] | None = None) -> Any:
    """GET ``url`` with retries and exponential backoff; returns the response.

    Raises:
        NetworkError: offline mode, or no successful response after all retries.
        RefDataError: a non-retryable HTTP error (4xx other than 429).
    """
    if _offline:
        raise NetworkError("Offline mode: not downloading.")
    cfg = http_settings()
    last: Exception | None = None
    for attempt in range(cfg["retries"]):
        try:
            resp = get_session().get(url, params=params, timeout=cfg["timeout"])
            status = int(resp.status_code)
            if status == 429 or status >= 500:
                last = NetworkError(f"HTTP {status}")
            elif status >= 400:
                raise RefDataError(f"HTTP {status} from {url}")
            else:
                return resp
        except requests.RequestException as exc:
            last = exc
        if attempt < cfg["retries"] - 1:
            _sleep(cfg["backoff_seconds"] * (2**attempt))
    _log.warning("Download failed after %d attempts: %s", cfg["retries"], url)
    raise NetworkError(
        f"Could not download {url} after {cfg['retries']} attempts ({type(last).__name__})."
    ) from last
