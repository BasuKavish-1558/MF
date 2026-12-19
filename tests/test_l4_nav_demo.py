"""Demo `nav`: view / set / clear user-entered current NAVs (synthetic workbook only)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from scripts.inspect import main as inspect_main


def _run(capsys: pytest.CaptureFixture[str], *argv: str) -> tuple[int, str]:
    code = inspect_main(list(argv))
    return code, capsys.readouterr().out


def test_nav_demo(messy_path: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str],
                  expected: dict[str, Any]) -> None:  # fmt: skip
    store = str(tmp_path / "navs.json")
    code, out = _run(capsys, "nav", str(messy_path), "--store", store)
    assert code == 0 and "never fetched or checked against AMFI" in out
    assert "workbook" in out and "MISSING: enter with --set" in out  # bluechip has no valuation
    key = expected["funds"]["alpha_bluechip"]["fund_key"]
    code, out = _run(capsys, "nav", str(messy_path), "--store", store, "--set", key, "61.5",
                     "--as-of", "04/04/2025")  # fmt: skip
    assert code == 0 and "Set current NAV" in out and "61.5000" in out and "manual 1" in out
    code, out = _run(capsys, "nav", str(messy_path), "--store", store, "--clear", key)
    assert code == 0 and "Cleared manual NAV" in out and "manual" not in out.split("By source")[1]
    code, out = _run(capsys, "nav", str(messy_path), "--store", store, "--clear-all")
    assert code == 0 and "Cleared all manual NAVs: False" in out
    code, out = _run(capsys, "nav", str(messy_path), "--store", store, "--set", "nope", "1")
    assert code == 2 and "Unknown fund_key" in out
    code, out = _run(capsys, "nav", str(messy_path), "--store", store, "--set", key, "-3")
    assert code == 2 and "Not saved" in out
    code, out = _run(capsys, "nav", str(tmp_path / "missing.xlsx"), "--store", store)
    assert code == 1 and "Ingestion failed" in out
