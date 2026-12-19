"""L2 decision store: round trip, validation, atomic writes, corrupt-file recovery."""

from __future__ import annotations

import json
import logging
import subprocess
import sys
from pathlib import Path

import pytest

from core.utils import PROJECT_ROOT
from quality import overrides as ov

ID = "0123456789ab"


def test_missing_file_is_empty(tmp_path: Path) -> None:
    assert ov.load_overrides(tmp_path / "none.json") == {}


def test_set_and_load_round_trip(tmp_path: Path) -> None:
    path = tmp_path / "sub" / "ov.json"
    ov.set_decision(path, ID, "accept")
    data = ov.load_overrides(path)
    assert data[ID]["decision"] == "accept" and "T" in data[ID]["at"]
    ov.set_decision(path, ID, "reject")
    assert ov.load_overrides(path)[ID]["decision"] == "reject"
    assert [p.name for p in path.parent.iterdir()] == ["ov.json"]  # no temp files left


def test_decisions_survive_a_fresh_process(tmp_path: Path) -> None:
    path = tmp_path / "ov.json"
    ov.set_decision(path, ID, "accept")
    code = (
        "import sys; from quality.overrides import load_overrides; "
        f"print(load_overrides(sys.argv[1])['{ID}']['decision'])"
    )
    out = subprocess.run(
        [sys.executable, "-c", code, str(path)],
        cwd=PROJECT_ROOT,
        capture_output=True,
        check=False,
        text=True,
    )
    assert out.stdout.strip() == "accept"


@pytest.mark.parametrize(
    ("issue_id", "decision"), [(ID, "maybe"), ("nope", "accept"), ("", "accept")]
)
def test_set_decision_validates(tmp_path: Path, issue_id: str, decision: str) -> None:
    with pytest.raises(ValueError):
        ov.set_decision(tmp_path / "ov.json", issue_id, decision)


def test_clear(tmp_path: Path) -> None:
    path = tmp_path / "ov.json"
    ov.set_decision(path, ID, "accept")
    ov.clear(path)
    assert ov.load_overrides(path) == {}
    assert json.loads(path.read_text(encoding="utf-8")) == {}


def _capture(caplog: pytest.LogCaptureFixture) -> logging.Logger:
    logger = logging.getLogger("quality.overrides")
    logger.addHandler(caplog.handler)
    return logger


@pytest.mark.parametrize("content", ["{not json", "[1, 2, 3]", "\xff\xfe"])
def test_corrupt_file_backed_up(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, content: str
) -> None:
    path = tmp_path / "ov.json"
    path.write_bytes(content.encode("latin-1"))
    logger = _capture(caplog)
    try:
        assert ov.load_overrides(path) == {}
    finally:
        logger.removeHandler(caplog.handler)
    backup = tmp_path / "ov.json.bak"
    assert backup.read_bytes() == content.encode("latin-1") and not path.exists()
    assert "started empty" in caplog.text
    ov.set_decision(path, ID, "accept")  # the app keeps working afterwards
    assert ov.load_overrides(path)[ID]["decision"] == "accept"


def test_malformed_entries_ignored(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    path = tmp_path / "ov.json"
    good = {"decision": "accept", "at": "2025-01-01T00:00:00"}
    path.write_text(
        json.dumps(
            {ID: good, "bad-id": good, "aaaaaaaaaaaa": {"decision": "x"}, "bbbbbbbbbbbb": 3}
        ),
        encoding="utf-8",
    )
    logger = _capture(caplog)
    try:
        assert ov.load_overrides(path) == {ID: good}
    finally:
        logger.removeHandler(caplog.handler)
    assert "Ignored 3 malformed" in caplog.text


def test_default_path_from_settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    assert ov.default_overrides_path() == PROJECT_ROOT / "data" / "overrides.json"
    target = tmp_path / "default.json"
    monkeypatch.setattr(ov, "default_overrides_path", lambda: target)
    ov.set_decision(None, ID, "accept")
    assert ov.load_overrides()[ID]["decision"] == "accept"
    ov.clear()
    assert ov.load_overrides() == {}


def test_failed_write_leaves_no_temp_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(*_a: object, **_k: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(ov.os, "replace", boom)
    with pytest.raises(OSError):
        ov.set_decision(tmp_path / "ov.json", ID, "accept")
    assert list(tmp_path.iterdir()) == []
