"""L4 user-entered current NAVs: manual store, workbook value, never AMFI."""

from __future__ import annotations

import ast
import json
from datetime import date
from pathlib import Path
from typing import Any

import pytest

from core.current_nav import (
    CURRENT_NAV_COLUMNS,
    clear_manual_nav,
    current_navs,
    default_current_navs_path,
    load_manual_navs,
    set_manual_nav,
    workbook_navs,
)
from core.utils import PROJECT_ROOT
from tests.l2_helpers import txn, txns

VALUATION_MODULES = ("core/current_nav.py", "core/valuation.py")


def test_valuation_modules_never_import_refdata() -> None:
    """Valuation is separate from identification: no AMFI NAV can reach it."""
    for rel in VALUATION_MODULES:
        tree = ast.parse((PROJECT_ROOT / rel).read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            names = [a.name for a in node.names] if isinstance(node, ast.Import) else []
            if isinstance(node, ast.ImportFrom):
                names = [node.module or ""]
            assert not any(n.split(".")[0] == "refdata" for n in names), rel


def test_default_path() -> None:
    assert default_current_navs_path() == PROJECT_ROOT / "data" / "current_navs.json"


def _book() -> Any:
    return txns([
        txn(name="Fund A", d=date(2024, 1, 5), nav=10.5),
        txn(name="Fund A", d=date(2025, 1, 3), t="VALUATION", amount=1200.0, nav=12.0),
        txn(name="Fund B", d=date(2024, 2, 5), nav=20.0),
        txn(name="Fund C", d=date(2024, 3, 5), nav=30.0),
        txn(name="Fund C", d=date(2025, 4, 6), t="VALUATION", amount=500.0, nav=0.0),
    ])  # fmt: skip


def test_workbook_nav_is_the_users_value_as_is(tmp_path: Path) -> None:
    df = current_navs(_book(), tmp_path / "navs.json").set_index("fund_key")
    assert list(df.reset_index().columns) == CURRENT_NAV_COLUMNS
    a = df.loc["fund-a__111"]
    assert (a["current_nav"], a["nav_source"], a["nav_as_of"]) == (
        12.0,
        "workbook",
        date(2025, 1, 3),
    )
    for key in ("fund-b__111", "fund-c__111"):  # no valuation / zero NAV: missing, no fallback
        assert df.loc[key, "current_nav"] is None and df.loc[key, "nav_source"] is None
    assert workbook_navs(_book()) == {"fund-a__111": (12.0, date(2025, 1, 3))}


def test_manual_nav_overrides_and_can_be_updated(tmp_path: Path) -> None:
    path = tmp_path / "navs.json"
    set_manual_nav(path, "fund-a__111", 13.25, "2025-04-04")
    set_manual_nav(path, "fund-b__111", "21.5", date(2025, 4, 4))
    df = current_navs(_book(), path).set_index("fund_key")
    assert (df.loc["fund-a__111", "current_nav"], df.loc["fund-a__111", "nav_source"]) == (
        13.25,
        "manual",
    )
    assert df.loc["fund-b__111", "nav_as_of"] == date(2025, 4, 4)
    set_manual_nav(path, "fund-a__111", 14.0)  # update whenever required; as_of = today
    df = current_navs(_book(), path).set_index("fund_key")
    assert df.loc["fund-a__111", "current_nav"] == 14.0
    assert df.loc["fund-a__111", "nav_as_of"] == date.today()
    assert clear_manual_nav(path, "fund-a__111") and not clear_manual_nav(path, "fund-a__111")
    assert (
        current_navs(_book(), path).set_index("fund_key").loc["fund-a__111", "nav_source"]
        == "workbook"
    )
    assert clear_manual_nav(path) and load_manual_navs(path) == {}
    set_manual_nav(path, "not-a-holding", 5.0)
    assert len(current_navs(_book(), path)) == 3  # unknown keys ignored


@pytest.mark.parametrize("nav", [0, -1, "abc", None, float("nan"), float("inf")])
def test_manual_nav_rejects_bad_values(tmp_path: Path, nav: Any) -> None:
    with pytest.raises(ValueError, match="current NAV"):
        set_manual_nav(tmp_path / "n.json", "k", nav)


def test_manual_nav_rejects_bad_key_and_date(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="fund_key"):
        set_manual_nav(tmp_path / "n.json", "", 10)
    with pytest.raises(ValueError, match="not a date"):
        set_manual_nav(tmp_path / "n.json", "k", 10, "someday")


def test_corrupt_and_malformed_store(tmp_path: Path) -> None:
    path = tmp_path / "navs.json"
    path.write_text("{not json", encoding="utf-8")
    assert load_manual_navs(path) == {} and (tmp_path / "navs.json.bak").is_file()
    path.write_text(json.dumps([1, 2]), encoding="utf-8")
    assert load_manual_navs(path) == {}
    good = {"nav": 10.0, "as_of": "2025-04-04", "at": "x"}
    path.write_text(json.dumps({"a": good, "b": {"nav": -1, "as_of": "2025-04-04"},
                                "c": {"nav": 5, "as_of": "bad"}, "d": "x"}), encoding="utf-8")  # fmt: skip
    assert load_manual_navs(path) == {"a": good}
    assert load_manual_navs(tmp_path / "missing.json") == {}


def test_failed_write_leaves_store_and_no_temp(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    import core.current_nav as cn

    path = tmp_path / "navs.json"
    set_manual_nav(path, "k", 10.0, "2025-04-04")

    def boom(*_a: Any) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(cn.os, "replace", boom)
    with pytest.raises(OSError):
        set_manual_nav(path, "k", 11.0, "2025-04-04")
    monkeypatch.undo()
    assert load_manual_navs(path)["k"]["nav"] == 10.0
    assert [p.name for p in tmp_path.iterdir()] == ["navs.json"]
