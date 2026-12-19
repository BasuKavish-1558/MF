"""L3 demo command (network mocked; synthetic fixture only)."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

import pytest

from refdata import http
from scripts.inspect import main as inspect_main
from tests.fixtures.make_messy_workbook import SECRETS
from tests.l3_helpers import FakeSession


def _run(capsys: pytest.CaptureFixture[str], *argv: str) -> tuple[int, str]:
    code = inspect_main(list(argv))
    return code, capsys.readouterr().out


def test_demo_full_then_cached_then_offline(fake_net: FakeSession, messy_path: Path, tmp_path: Path,
                                            capsys: pytest.CaptureFixture[str],
                                            refdata_expected: dict[str, Any]) -> None:  # fmt: skip
    db, ov = str(tmp_path / "c.db"), str(tmp_path / "ov.json")
    code, out = _run(capsys, "l3", str(messy_path), "--db", db, "--overrides", ov)
    assert code == 0
    for text in ("== L3 Reference data ==", "downloaded", "2 malformed lines skipped",
                 "Holdings (6 of 6)", "nav_verified_rename", "By status : MATCHED 5",
                 "NEEDS_CONFIRMATION 1", "Benchmarks:", "Worst NAV fit", "candidate 400001",
                 "candidate 400002", "Elapsed"):  # fmt: skip
        assert text in out, text
    for secret in SECRETS:
        assert secret not in out
    calls = fake_net.count()
    code, out = _run(capsys, "l3", str(messy_path), "--db", db, "--overrides", ov)
    assert code == 0 and fake_net.count() == calls and "from cache" in out
    assert "NAV downloads: 0" in out
    c = sqlite3.connect(db)  # make the cache look old so a download is attempted
    with c:
        c.execute("UPDATE cache_meta SET value='2000-01-01T00:00:00'")
        c.execute("UPDATE nav_meta SET fetched_at='2000-01-01T00:00:00'")
    c.close()
    code, out = _run(capsys, "l3", str(messy_path), "--db", db, "--overrides", ov, "--offline")
    assert code == 0 and "STALE" in out and "(offline mode)" in out
    assert "By status : MATCHED 5" in out and fake_net.count() == calls
    assert not http.is_offline()  # reset after the command


def test_demo_set_clear_match_and_fund(fake_net: FakeSession, messy_path: Path, tmp_path: Path,
                                       capsys: pytest.CaptureFixture[str],
                                       refdata_expected: dict[str, Any]) -> None:  # fmt: skip
    db, ov = str(tmp_path / "c.db"), str(tmp_path / "ov.json")
    delta = refdata_expected["labels"]["delta"]
    code, out = _run(capsys, "l3", str(messy_path), "--db", db, "--overrides", ov,
                     "--set-match", delta, "400002", "--fund", "delta")  # fmt: skip
    assert code == 0 and "Set match" in out and "Holdings (1 of 6)" in out and " user " in out
    code, out = _run(capsys, "l3", str(messy_path), "--db", db, "--overrides", ov,
                     "--clear-match", delta)  # fmt: skip
    assert code == 0 and "Cleared match" in out and "NEEDS_CONFIRMATION 1" in out
    code, out = _run(capsys, "l3", str(messy_path), "--db", db, "--overrides", ov,
                     "--set-match", "nope", "1")  # fmt: skip
    assert code == 2 and "Unknown fund_key" in out
    code, out = _run(capsys, "l3", str(messy_path), "--db", db, "--overrides", ov,
                     "--set-match", delta, "999")  # fmt: skip
    assert code == 2 and "not in the scheme master" in out


def test_demo_scheme_search_and_errors(fake_net: FakeSession, tmp_path: Path,
                                       capsys: pytest.CaptureFixture[str]) -> None:  # fmt: skip
    db = str(tmp_path / "c.db")
    code, out = _run(capsys, "l3", "--scheme", "beta small cap", "--db", db)
    assert code == 0 and "Top 10 master matches" in out and "200001" in out
    code, out = _run(capsys, "l3", "--db", db)
    assert code == 2 and "workbook path" in out
    code, out = _run(capsys, "l3", str(tmp_path / "missing.xlsx"), "--db", db)
    assert code == 1 and "Ingestion failed" in out
    fake_net.offline = True
    code, out = _run(capsys, "l3", "--scheme", "x", "--db", str(tmp_path / "cold.db"))
    assert code == 1 and "Reference data unavailable" in out
    code, out = _run(capsys, "l3", "--scheme", "x", "--db", str(tmp_path))  # a directory
    assert code == 1 and "Cannot open the cache database" in out
