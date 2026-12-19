"""L8 security guard: no folio, URN or credential literal in the export / viz code, no
identifier in the fixture's export files, palette discipline, no network and no writes
outside the exports folder while exporting."""

from __future__ import annotations

import ast
import builtins
import re
import socket
from pathlib import Path

import pytest

from core.utils import PROJECT_ROOT
from export.excel import workbook_bytes
from export.pdf import pdf_bytes
from tests.fixtures.make_messy_workbook import SECRETS
from tests.l8_helpers import (
    NO_CHARTS,
    PAGE_IDS,
    build,
    found,
    identifiers,
    pdf_pages,
    xlsx_strings,
    xlsx_text,
)

CODE = sorted([*(PROJECT_ROOT / "export").glob("*.py"), *(PROJECT_ROOT / "viz").glob("*.py"),
               PROJECT_ROOT / "app" / "components" / "exports.py"])  # fmt: skip
HEX = re.compile(r"#[0-9a-fA-F]{6}\b|#[0-9a-fA-F]{3}\b")
# Digit runs that are not identifiers: the crore threshold of the rupee number format and the
# digit set viz.fmt uses to spot a zero amount.
NOT_IDENTIFIERS = {"10000000", "123456789"}


def _strings(path: Path) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    return [n.value for n in ast.walk(tree) if isinstance(n, ast.Constant)
            and isinstance(n.value, str)]  # fmt: skip


def test_the_guarded_files_exist() -> None:
    names = {p.name for p in CODE}
    assert {"common.py", "excel.py", "pdf.py", "views.py", "charts_static.py", "charts.py",
            "palette.py", "fmt.py", "exports.py"} <= names  # fmt: skip


@pytest.mark.parametrize("path", CODE, ids=lambda p: f"{p.parent.name}/{p.name}")
def test_no_identifier_or_credential_literal(path) -> None:
    for s in _strings(path):
        assert not [x for x in SECRETS if x in s], path.name
        runs = set(re.findall(r"(?<!\d)\d{8,}(?!\d)", s)) - NOT_IDENTIFIERS
        assert not runs, (path.name, s[:40])  # a folio / URN
        assert not re.search(r"https?://", s), (path.name, s[:40])
        assert not re.search(r"[\w.+-]+@[\w-]+\.[a-z]{2,}", s), (path.name, s[:40])
        assert not re.search(r"(?i)\b(password|passwd|otp|mpin)\s*[:=]\s*\S", s), path.name


@pytest.mark.parametrize("path", CODE, ids=lambda p: f"{p.parent.name}/{p.name}")
def test_no_hex_colour_outside_the_palette(path) -> None:
    if path.name == "palette.py":
        return
    for i, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.lstrip().startswith("#"):
            assert not HEX.search(line), f"{path.name}:{i}"


@pytest.mark.parametrize("path", CODE, ids=lambda p: f"{p.parent.name}/{p.name}")
def test_no_print_no_traceback_logging_no_key(path) -> None:
    text = path.read_text(encoding="utf-8")
    assert "print(" not in text and "exc_info" not in text and ".exception(" not in text
    assert "ANTHROPIC" not in text and "os.environ[" not in text


def test_only_write_new_opens_files_for_writing() -> None:
    for path in (PROJECT_ROOT / "export").glob("*.py"):
        text = path.read_text(encoding="utf-8")
        for m in re.finditer(r"\bopen\(([^)]*)\)", text):
            assert path.name == "common.py" and '"xb"' in m.group(1), (path.name, m.group(0))
        for call in (".write_bytes(", ".write_text(", "to_excel(", "to_csv(", "write_image("):
            assert call not in text, (path.name, call)


def test_fixture_exports_hold_no_identifier(l7_env, l7_bundle, l8_files) -> None:
    idents = identifiers(l7_env, l7_bundle) | set(SECRETS)
    longer = {i for i in idents if len(i) > 4}
    for page in PAGE_IDS:
        f = l8_files[page]
        assert found(xlsx_strings(f["xlsx"]), idents) == [], page
        assert found(xlsx_text(f["xlsx"]), longer) == [], page
        assert found("\n".join(pdf_pages(f["pdf"])), idents) == [], page


def test_exporting_uses_no_network_and_writes_only_the_exports_folder(l7_bundle, tmp_path,
                                                                      monkeypatch) -> None:  # fmt: skip
    from export.common import export_path
    from export.excel import build_workbook
    from export.pdf import build_pdf

    def no_net(*a, **k):
        raise AssertionError("network used while exporting")

    monkeypatch.setattr(socket.socket, "connect", no_net)
    monkeypatch.setattr(socket, "create_connection", no_net)
    writes: list[Path] = []
    real_open = builtins.open

    def spy_open(file, mode="r", *a, **k):
        if any(c in str(mode) for c in "wxa+"):
            writes.append(Path(file).resolve())
        return real_open(file, mode, *a, **k)

    monkeypatch.setattr(builtins, "open", spy_open)
    root = tmp_path / "exports"
    cfg = {"dir": str(root), **NO_CHARTS}
    for page in PAGE_IDS:
        view = build(l7_bundle, page)
        assert workbook_bytes(view, cfg)[:2] == b"PK" and pdf_bytes(view, cfg)[:5] == b"%PDF-"
        build_workbook(view, export_path(view, "xlsx", cfg), cfg)
        build_pdf(view, export_path(view, "pdf", cfg), cfg)
    assert len(writes) == 2 * len(PAGE_IDS)
    assert all(root.resolve() in w.parents for w in writes)
