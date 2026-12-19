"""L1 credential-leak tests: fake secrets from the summary sheet must appear nowhere."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

import pytest
from openpyxl import Workbook

from ingest import IngestError
from ingest.columns import SUMMARY
from ingest.pipeline import _locate, ingest
from ingest.reader import load_workbook
from scripts.inspect import main as inspect_main
from tests.fixtures.make_messy_workbook import SECRETS

CREDENTIAL_HEADER_WORDS = ("password", "userid")


def _all_strings(res: Any) -> list[str]:
    texts: list[str] = [repr(res.report), *res.warnings]
    for df in (res.transactions, res.funds_meta):
        if df is None:
            continue
        texts.extend(str(c) for c in df.columns)
        texts.extend(str(v) for v in df.astype(str).to_numpy().ravel())
    return texts


def _assert_clean(text: str) -> None:
    for secret in SECRETS:
        assert secret not in text


def test_fixture_contains_secrets(messy_path: Path) -> None:
    """Sanity check: the raw workbook really holds the fake credentials."""
    raw = repr(load_workbook(messy_path)["Summary"])
    assert "FAKE-PASSWORD-123" in raw and "PIN-0000" in raw


def test_no_secret_in_outputs(messy_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    loggers = [logging.getLogger(n) for n in ("ingest.pipeline", "ingest.reader")]
    for lg in loggers:
        lg.addHandler(caplog.handler)
    try:
        with caplog.at_level(logging.DEBUG):
            res = ingest(messy_path)
    finally:
        for lg in loggers:
            lg.removeHandler(caplog.handler)
    assert caplog.records, "expected the pipeline to log a summary line"
    blob = "\n".join(_all_strings(res)) + "\n" + caplog.text
    _assert_clean(blob)
    assert "FAKE-PASSWORD-123" not in blob and "PIN-0000" not in blob


def test_no_credential_header_text_in_report(messy_path: Path) -> None:
    res = ingest(messy_path)
    text = repr(res.report).lower()
    for word in CREDENTIAL_HEADER_WORDS:
        assert word not in text
    assert "url" not in [c.lower() for c in res.funds_meta.columns]


def test_no_secret_in_demo_output(messy_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    inspect_main(["l1", str(messy_path)])
    for needle in ("alpha", "Alpha Blue", "Alpha Manu", "Beta", "Gamma", "Delta", "Epsilon"):
        inspect_main(["l1", str(messy_path), "--fund", needle])
    captured = capsys.readouterr()
    _assert_clean(captured.out + captured.err)


def test_redaction_blanks_discarded_columns(messy_path: Path) -> None:
    grid = load_workbook(messy_path)["Summary"]
    _locate(grid, SUMMARY, "Summary")
    _assert_clean(repr(grid))


def test_error_messages_never_leak(tmp_path: Path) -> None:
    wb = Workbook()
    ws = wb.active
    ws.title = "Creds"
    ws.append(["MF Type", "SIP Amount", "Agent", "password", None])
    ws.append(["Fund", 100, "BM", "FAKE-PASSWORD-123", "PIN-0000"])
    path = tmp_path / "creds.xlsx"
    wb.save(path)
    with pytest.raises(IngestError) as info:
        ingest(path)
    _assert_clean(str(info.value))
