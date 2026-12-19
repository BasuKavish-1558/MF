"""Tests for the ``scripts.inspect`` demo CLI (L0 subcommand)."""

from __future__ import annotations

import subprocess
import sys

import pytest

from core.utils import PROJECT_ROOT
from scripts.inspect import build_parser, main


def test_l0_command_runs(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["l0"]) == 0
    out = capsys.readouterr().out
    assert "L0 OK" in out
    assert "settings" in out and "tax_rules" in out and "benchmarks" in out
    assert "₹49,30,389.51" in out
    assert "2025-04-06" in out


def test_unknown_command_exits() -> None:
    with pytest.raises(SystemExit):
        build_parser().parse_args(["nope"])


def test_runs_as_module() -> None:
    result = subprocess.run(
        [sys.executable, "-m", "scripts.inspect", "l0"],
        cwd=PROJECT_ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert "L0 OK" in result.stdout
