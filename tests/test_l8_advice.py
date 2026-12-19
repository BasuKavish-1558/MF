"""L8 advice-word guard (hard rule 7): no export text tells the reader to buy, sell or switch.

Checked on the fixture, for every page and three filters (none, ACTIVE + gain, one that selects
nothing): each view's prose (title, notes, filter line, footer, KPI labels and text values, table
names, column headers, chart titles and captions) and every text cell; the README and Summary
sheets and the PDF text of every page's files; and every string constant (docstrings included)
in ``export/``, ``viz/`` and the app's export bridge.

Allowed: whole-string data codes, which are values from the sheet, not advice: the L1
transaction types (a ledger row's Type is ``BUY``) and the internal trade-marker sides ``buy`` /
``sell`` (shown as "Purchase" / "Redemption"). The user's own Q&A questions are theirs and are
not exported unless ticked; they are not checked here.
"""

from __future__ import annotations

import ast
import re

import pytest

from ai.common import ADVICE_WORDS
from analytics.allocation import FilterSpec
from core.utils import PROJECT_ROOT
from tests.l8_helpers import PAGE_IDS, build, load_workbook_quiet, pdf_pages

ADVICE = re.compile(r"\b(" + "|".join(map(re.escape, ADVICE_WORDS)) + r")\b", re.IGNORECASE)
TYPE_CODES = frozenset({"BUY", "REDEEM", "SWITCH_IN", "SWITCH_OUT", "VALUATION"})
DATA_CODES = TYPE_CODES | {"buy", "sell"}
TYPE_TOKEN = re.compile(r"\b(" + "|".join(sorted(TYPE_CODES)) + r")\b")  # case-sensitive
SPECS = {"none": None, "active_gain": FilterSpec(status="ACTIVE", profit="gain"),
         "nothing": FilterSpec(text="zz-no-such-fund-zz")}  # fmt: skip
SOURCES = [*sorted((PROJECT_ROOT / "export").glob("*.py")),
           *sorted((PROJECT_ROOT / "viz").glob("*.py")),
           PROJECT_ROOT / "app" / "components" / "exports.py"]  # fmt: skip


def _hits(texts) -> list[str]:
    return [t for t in texts if isinstance(t, str) and t not in DATA_CODES and ADVICE.search(t)]


def view_texts(view) -> list[str]:
    """Every string a reader of ``view`` sees."""
    out = [view.title, *view.notes, view.filter_text, view.footer]
    for k, v in view.kpis.items():
        out.append(str(k))
        if isinstance(v, str):
            out.append(v)
    for name, df in view.tables.items():
        out.append(str(name))
        out.extend(str(c) for c in df.columns)
        for col in df.columns:
            out.extend(v for v in df[col] if isinstance(v, str))
    for ch in view.charts:
        out.extend(t for t in (ch.title, ch.caption) if t)
    return out


def test_the_guard_catches_advice() -> None:
    assert _hits(["You should sell this fund.", "Switch to Direct", "We recommend it",
                  "buy more"]) == ["You should sell this fund.", "Switch to Direct",
                                   "We recommend it", "buy more"]  # fmt: skip
    assert _hits(["BUY", "sell", "Purchase", "Redemption", "Switched in", "Buyback"]) == []


@pytest.mark.parametrize("spec_name", list(SPECS))
@pytest.mark.parametrize("page", PAGE_IDS)
def test_view_text_has_no_advice_words(l7_bundle, page, spec_name) -> None:
    view = build(l7_bundle, page, SPECS[spec_name])
    texts = view_texts(view)
    assert texts and _hits(texts) == []


@pytest.mark.parametrize("page", PAGE_IDS)
def test_files_have_no_advice_words(l8_files, page) -> None:
    wb, warns = load_workbook_quiet(l8_files[page]["xlsx"])
    assert warns == []
    cells = [c for name in ("README", "Summary") for row in wb[name].iter_rows(values_only=True)
             for c in row if isinstance(c, str)]  # fmt: skip
    assert cells and _hits(cells) == []
    pdf = [TYPE_TOKEN.sub(" ", p) for p in pdf_pages(l8_files[page]["pdf"])]
    assert _hits(pdf) == []


@pytest.mark.parametrize("path", SOURCES, ids=lambda p: f"{p.parent.name}/{p.name}")
def test_module_strings_have_no_advice_words(path) -> None:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    strings = [n.value for n in ast.walk(tree)
               if isinstance(n, ast.Constant) and isinstance(n.value, str)]  # fmt: skip
    assert _hits(strings) == [], path.name
