"""L3 test helpers: a fake HTTP session serving the synthetic reference files (no network)."""

from __future__ import annotations

import json
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import requests

AMFI_HOST = "www.amfiindia.com"
MFAPI_HOST = "api.mfapi.in"


class FakeResponse:
    def __init__(self, status: int, body: Any) -> None:
        self.status_code = status
        self._body = body
        self.text = body if isinstance(body, str) else json.dumps(body)
        self.content = self.text.encode("utf-8")

    def json(self) -> Any:
        if isinstance(self._body, str):
            return json.loads(self._body)
        return self._body


@dataclass
class Call:
    url: str
    params: dict[str, str] | None
    headers: dict[str, str]


@dataclass
class FakeSession:
    """Stands in for ``requests.Session``: serves files from ``root``, records every call.

    ``offline=True`` raises ConnectionError; ``overrides`` maps a URL suffix to a response
    (status, body) to inject failures or bad payloads.
    """

    root: Path
    offline: bool = False
    overrides: dict[str, tuple[int, Any]] = field(default_factory=dict)
    headers: dict[str, str] = field(default_factory=dict)
    calls: list[Call] = field(default_factory=list)
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def get(self, url: str, params: dict[str, str] | None = None, timeout: Any = None) -> Any:
        with self._lock:
            self.calls.append(Call(url, dict(params) if params else None, dict(self.headers)))
        if timeout is None:
            raise AssertionError("every request must carry a timeout")
        if self.offline:
            raise requests.ConnectionError("network is down (test)")
        for suffix, (status, body) in self.overrides.items():
            if url.endswith(suffix):
                return FakeResponse(status, body)
        parsed = urlparse(url)
        if parsed.netloc == AMFI_HOST:
            return FakeResponse(200, (self.root / "navall_sample.txt").read_text("utf-8"))
        if parsed.netloc == MFAPI_HOST:
            tail = parsed.path.rstrip("/").rsplit("/", 1)[-1]
            if tail == "search":
                words = str((params or {}).get("q", "")).lower().split()
                items = json.loads((self.root / "mfapi" / "search.json").read_text("utf-8"))
                hits = [i for i in items if all(w in i["schemeName"].lower() for w in words)]
                return FakeResponse(200, hits)
            path = self.root / "mfapi" / f"{tail}.json"
            if path.is_file():
                return FakeResponse(200, path.read_text("utf-8"))
            return FakeResponse(404, "not found")
        return FakeResponse(404, "unknown host")

    # helpers -------------------------------------------------------------------------------
    def count(self, kind: str | None = None) -> int:
        """Number of calls (``kind``: 'amfi', 'search' or 'nav')."""
        return sum(1 for c in self.calls if kind is None or _kind(c.url) == kind)

    def reset(self) -> None:
        self.calls.clear()


def _kind(url: str) -> str:
    parsed = urlparse(url)
    if parsed.netloc == AMFI_HOST:
        return "amfi"
    return "search" if parsed.path.rstrip("/").endswith("/search") else "nav"
