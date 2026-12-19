"""L3 Reference data: AMFI scheme master, NAV history cache (SQLite), scheme matcher.

Imports only ``core.utils`` from the project. Network access goes through
:mod:`refdata.http` (one session, generic User-Agent, only scheme codes and search text sent).
"""

from __future__ import annotations


class RefDataError(Exception):
    """Reference data is unavailable or malformed (plain-English message)."""


class NetworkError(RefDataError):
    """A download failed after all retries, or the app is in offline mode."""


__all__ = ["NetworkError", "RefDataError"]
