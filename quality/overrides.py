"""User decisions on issues (L2): a small JSON store ``{issue_id: {"decision", "at"}}``."""

from __future__ import annotations

import json
import os
import re
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Any

from core.utils import PROJECT_ROOT, get_logger, load_config

DECISIONS = ("accept", "reject")
_ID_RE = re.compile(r"^[0-9a-f]{12}$")
_log = get_logger(__name__)


def default_overrides_path() -> Path:
    """``settings.overrides_path`` resolved against the project root."""
    return PROJECT_ROOT / load_config("settings")["overrides_path"]


def _resolve(path: str | Path | None) -> Path:
    return default_overrides_path() if path is None else Path(path)


def _backup(path: Path, reason: str) -> None:
    backup = path.with_name(path.name + ".bak")
    os.replace(path, backup)
    _log.warning("Overrides file %s is %s; moved it to %s and started empty", path, reason, backup)


def _valid_entry(issue_id: Any, entry: Any) -> bool:
    return (
        isinstance(issue_id, str)
        and bool(_ID_RE.match(issue_id))
        and isinstance(entry, dict)
        and entry.get("decision") in DECISIONS
    )


def load_overrides(path: str | Path | None = None) -> dict[str, dict[str, str]]:
    """Read decisions. Missing file -> ``{}``. Corrupt or unknown format -> back it up as
    ``<name>.bak``, log a warning and return ``{}`` (never raises for bad content)."""
    target = _resolve(path)
    if not target.is_file():
        return {}
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError):
        _backup(target, "not valid JSON")
        return {}
    if not isinstance(data, dict):
        _backup(target, "in an unknown format")
        return {}
    clean = {k: v for k, v in data.items() if _valid_entry(k, v)}
    if len(clean) != len(data):
        _log.warning("Ignored %d malformed entries in %s", len(data) - len(clean), target)
    return clean


def _write(path: Path, data: dict[str, Any]) -> None:
    """Atomic write: temp file in the same folder, then replace."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=path.name, suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=2, sort_keys=True)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def set_decision(path: str | Path | None, issue_id: str, decision: str) -> dict[str, dict]:
    """Record ``decision`` ("accept" or "reject") for ``issue_id``; returns the new store.

    Raises:
        ValueError: for an unknown decision or a malformed issue id.
    """
    if decision not in DECISIONS:
        raise ValueError(f"decision must be 'accept' or 'reject', not {decision!r}")
    if not _ID_RE.match(issue_id or ""):
        raise ValueError(f"not an issue id: {issue_id!r} (expected 12 hex characters)")
    target = _resolve(path)
    data = load_overrides(target)
    data[issue_id] = {"decision": decision, "at": datetime.now().isoformat(timespec="seconds")}
    _write(target, data)
    return data


def clear(path: str | Path | None = None) -> None:
    """Forget every decision (writes an empty store)."""
    _write(_resolve(path), {})
