"""L8 paths: names, the exports folder as the only place written, never overwriting."""

from __future__ import annotations

import re
from datetime import datetime

import pandas as pd
import pytest

from core.utils import PROJECT_ROOT
from export import common as E
from export.excel import build_workbook
from export.pdf import build_pdf

NAME_RE = re.compile(r"^[A-Za-z0-9_-]+\.[a-z0-9]+$")


def _view(**kw) -> E.ExportView:
    base = {"page": "overview", "title": "Overview", "tables": {"T": pd.DataFrame({"a": [1]})},
            "kpis": {"Funds": 1}, "charts": (), "filter_text": "All funds (no filter)",
            "generated": datetime(2026, 12, 16, 10, 0, 0)}  # fmt: skip
    return E.ExportView(**{**base, **kw})


# ----------------------------------------------------------------------------- names
@pytest.mark.parametrize("stem", ["overview", "AMC: Axis; Status: ACTIVE", "a/b\\c..d", "₹ 12,34",
                                  "x" * 300, "", "  --__  ", "con", "LPT1", "a\x00b",
                                  "../../etc/passwd"])  # fmt: skip
def test_safe_filename_charset_and_length(stem) -> None:
    name = E.safe_filename(stem, "xlsx")
    assert NAME_RE.match(name), name
    assert len(name) <= 80
    assert name.endswith(".xlsx")
    assert name.rsplit(".", 1)[0].upper() not in {"CON", "PRN", "AUX", "NUL", "LPT1", "COM1"}


def test_safe_filename_examples() -> None:
    assert E.safe_filename("", "pdf") == "export.pdf"
    assert E.safe_filename("con", "pdf") == "x-con.pdf"
    assert E.safe_filename("a b", ".XLSX") == "a-b.xlsx"
    with pytest.raises(E.ExportError):
        E.safe_filename("a", "")


def test_unique_path_numbers_instead_of_overwriting(tmp_path) -> None:
    first = E.unique_path(tmp_path, "report", "pdf")
    assert first.name == "report.pdf"
    first.write_bytes(b"1")
    second = E.unique_path(tmp_path, "report", "pdf")
    assert second.name == "report_2.pdf"
    second.write_bytes(b"2")
    assert E.unique_path(tmp_path, "report", "pdf").name == "report_3.pdf"


def test_numbered_names_stay_within_80_characters(tmp_path) -> None:
    stem = "y" * 200
    p = E.unique_path(tmp_path, stem, "xlsx")
    p.write_bytes(b"1")
    q = E.unique_path(tmp_path, stem, "xlsx")
    assert len(p.name) == 80 and len(q.name) <= 80 and q.name.endswith("_2.xlsx")


def test_write_new_never_overwrites(tmp_path) -> None:
    cfg = {"dir": str(tmp_path)}
    target = tmp_path / "same.pdf"
    a = E.write_new(target, b"first", cfg)
    b = E.write_new(target, b"second", cfg)
    c = E.write_new(target, b"third", cfg)
    assert [a.name, b.name, c.name] == ["same.pdf", "same_2.pdf", "same_3.pdf"]
    assert a.read_bytes() == b"first" and b.read_bytes() == b"second"


def test_write_new_creates_the_folder(tmp_path) -> None:
    cfg = {"dir": str(tmp_path / "deep" / "exports")}
    p = E.write_new(tmp_path / "deep" / "exports" / "a.xlsx", b"x", cfg)
    assert p.read_bytes() == b"x"


# ----------------------------------------------------------------------------- inside only
@pytest.mark.parametrize("bad", ["../outside.xlsx", "../exports2/a.xlsx", ".", "",
                                 "sub/../../a.pdf"])  # fmt: skip
def test_refuses_paths_outside_the_exports_folder(tmp_path, bad) -> None:
    root = tmp_path / "exports"
    cfg = {"dir": str(root)}
    with pytest.raises(E.ExportError):
        E.assert_inside_exports(root / bad if bad else root, cfg)


def test_refuses_absolute_and_project_paths(tmp_path) -> None:
    cfg = {"dir": str(tmp_path / "exports")}
    for bad in (tmp_path / "a.xlsx", PROJECT_ROOT / "a.xlsx", PROJECT_ROOT / "data" / "a.pdf"):
        with pytest.raises(E.ExportError):
            E.assert_inside_exports(bad, cfg)


def test_relative_paths_are_taken_from_the_project_root() -> None:
    p = E.assert_inside_exports("data/exports/x.pdf")
    assert p == (PROJECT_ROOT / "data" / "exports" / "x.pdf").resolve()
    with pytest.raises(E.ExportError):
        E.assert_inside_exports("data/x.pdf")


def test_a_link_out_of_the_folder_is_refused(tmp_path) -> None:
    root = tmp_path / "exports"
    root.mkdir()
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    link = root / "link"
    try:
        link.symlink_to(outside, target_is_directory=True)
    except OSError:  # no symlink privilege on this machine: a junction-free check instead
        link = root / ".." / "elsewhere"
    with pytest.raises(E.ExportError):
        E.assert_inside_exports(link / "a.xlsx", {"dir": str(root)})


def test_writers_refuse_outside_and_write_nothing(tmp_path) -> None:
    cfg = {"dir": str(tmp_path / "exports"), "include_charts_excel": False,
           "include_charts_pdf": False}  # fmt: skip
    view = _view()
    with pytest.raises(E.ExportError):
        build_workbook(view, tmp_path / "a.xlsx", cfg)
    with pytest.raises(E.ExportError):
        build_pdf(view, tmp_path / "a.pdf", cfg)
    assert not (tmp_path / "a.xlsx").exists() and not (tmp_path / "a.pdf").exists()


# ----------------------------------------------------------------------------- the file name
def test_export_path_layout_and_numbering(tmp_path) -> None:
    cfg = {"dir": str(tmp_path), "include_charts_excel": False, "include_charts_pdf": False}
    view = _view(filter_text="AMC: Axis; Status: ACTIVE · 2 of 9 funds · ₹1 value")
    p = E.export_path(view, "xlsx", cfg)
    assert p.parent == tmp_path.resolve()
    assert p.name == "20261216-100000_overview_amc-axis-status-active.xlsx"
    w1 = build_workbook(view, p, cfg)
    w2 = build_workbook(view, E.export_path(view, "xlsx", cfg), cfg)
    assert w1.name == p.name and w2.name == "20261216-100000_overview_amc-axis-status-active_2.xlsx"
    assert re.match(r"^\d{8}-\d{6}_[a-z_]+_[a-z0-9-]+(_\d+)?\.(xlsx|pdf)$", w2.name)


def test_export_path_with_a_slug(tmp_path) -> None:
    cfg = {"dir": str(tmp_path)}
    p = E.export_path(_view(page="fund_detail"), "pdf", cfg, slug="DSP Healthcare Fund")
    assert p.name == "20261216-100000_fund_detail_dsp-healthcare-fund.pdf"


def test_default_folder_is_git_ignored() -> None:
    lines = (PROJECT_ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
    assert "data/*" in lines or "data/" in lines
    assert E.settings()["dir"].startswith("data/")


# ----------------------------------------------------------------------------- repeated exports
def test_five_exports_of_the_same_view_give_five_files(tmp_path) -> None:
    """The same view exported five times (same second, same name) gives five files of each
    kind: the name, then ``_2`` ... ``_5``; nothing is overwritten."""
    cfg = {"dir": str(tmp_path / "exports"), "include_charts_excel": False,
           "include_charts_pdf": False}  # fmt: skip
    view = _view(filter_text="AMC: Axis; Status: ACTIVE · 2 of 9 funds · ₹1 value")
    stem = "20261216-100000_overview_amc-axis-status-active"
    for ext, build, magic in (("xlsx", build_workbook, b"PK"), ("pdf", build_pdf, b"%PDF")):
        written = [build(view, E.export_path(view, ext, cfg), cfg) for _ in range(5)]
        want = [f"{stem}.{ext}"] + [f"{stem}_{n}.{ext}" for n in range(2, 6)]
        assert [p.name for p in written] == want
        assert all(p.read_bytes().startswith(magic) for p in written)
    files = sorted(p.name for p in (tmp_path / "exports").iterdir())
    assert len(files) == 10 and all(NAME_RE.match(f) for f in files)


def test_five_presses_of_a_button_give_five_files(l7_bundle, tmp_path, monkeypatch) -> None:
    """Five presses of a page's Excel button: five files under the exports folder, each with
    the bytes that press downloaded."""
    from app.components import exports as X

    folder = tmp_path / "exports"
    monkeypatch.setattr(X, "EXPORT_CFG", {"dir": str(folder), "include_charts_excel": False,
                                          "include_charts_pdf": False})  # fmt: skip
    press = X.export_callable(l7_bundle, "overview", None, {}, "xlsx")
    downloads = [press() for _ in range(5)]
    files = sorted(folder.iterdir(), key=lambda p: p.stat().st_mtime_ns)
    assert len(files) == 5 and all(NAME_RE.match(p.name) for p in files)
    assert sorted(p.read_bytes() for p in files) == sorted(downloads)
    assert not [p for p in tmp_path.rglob("*") if p.is_file() and p.parent != folder]
