"""Export buttons (L8 successor of the L7 placeholder test).

L7 showed a disabled "Export" button with "Export arrives in L8" on every page and no app code
exported anything. L8 replaces that contract: every page, with or without a workbook, shows one
Excel and one PDF download button and no placeholder text, and the only app module that may
import ``export`` is the bridge ``app/components/exports.py``.
"""

from __future__ import annotations

import ast

import pytest

from core.utils import PROJECT_ROOT
from tests.l7_helpers import PAGES, app_test, rendered_text

PLACEHOLDER = "Export arrives in L8"
BRIDGE = PROJECT_ROOT / "app" / "components" / "exports.py"


def _buttons(at) -> list:
    return list(at.get("download_button"))


@pytest.mark.parametrize("page", PAGES, ids=lambda p: p.stem)
def test_every_page_has_the_export_buttons(l7_env, page) -> None:
    at = app_test(page, l7_env)
    at.run()
    assert not at.exception
    labels = sorted(b.proto.label for b in _buttons(at))
    assert labels == ["Export Excel", "Export PDF"]
    assert not any(b.proto.disabled for b in _buttons(at))
    assert not [t for t in rendered_text(at) if PLACEHOLDER in t]
    assert not [b for b in at.button if b.key == "export_placeholder"]


def test_buttons_show_disabled_without_a_workbook() -> None:
    from streamlit.testing.v1 import AppTest

    for page in PAGES:
        at = AppTest.from_file(str(page), default_timeout=60)
        at.run()
        assert not at.exception, page.name
        buttons = _buttons(at)
        assert sorted(b.proto.label for b in buttons) == ["Export Excel", "Export PDF"], page.name
        assert all(b.proto.disabled for b in buttons), page.name
        assert any(c.value == "Open a workbook to export." for c in at.caption), page.name
        assert not any(PLACEHOLDER in str(c.value) for c in at.caption), page.name


def _imports_export(text: str) -> bool:
    """True if the module imports the top-level ``export`` package (or a module in it)."""
    for node in ast.walk(ast.parse(text)):
        if isinstance(node, ast.Import):
            names = [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom) and not node.level and node.module:
            names = [node.module]
        else:
            continue
        if any(n.split(".")[0] == "export" for n in names):
            return True
    return False


def test_only_the_bridge_exports() -> None:
    assert _imports_export(BRIDGE.read_text(encoding="utf-8"))
    for path in (PROJECT_ROOT / "app").rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        if path != BRIDGE:
            assert not _imports_export(text), path.name
        for call in ("to_excel(", "write_image(", "to_pdf(", "ExcelWriter(", "savefig("):
            assert call not in text, f"{path.name} calls {call}"
        assert PLACEHOLDER not in text, path.name
