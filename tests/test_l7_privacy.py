"""L7 privacy: no folio, URN, MF Code or credential token in anything a page renders.

The rendered text covers markdown, captions, alerts, metrics, tables, widget options and the
chart JSON the browser receives. A folio may appear only as its masked last 4 digits.
"""

from __future__ import annotations

import ast
import re

import pytest

from app.components import data as D
from core.utils import PROJECT_ROOT
from tests.l7_helpers import PAGES, app_test, no_exceptions, rendered_text


def _identifiers(env, bundle) -> set[str]:
    out: set[str] = set(env.fixture["secrets"])
    out |= {str(f) for f in bundle.model.holdings["folio"].dropna()}
    out |= {str(c) for c in bundle.model.transactions["code_raw"].dropna()}
    fm = bundle.validation.funds_meta
    if fm is not None:
        out |= {str(u) for u in fm["urn"].dropna()}
        out |= {str(f) for f in fm["folio"].dropna()}
    out |= set(bundle.model.holdings["fund_key"])
    return {i.strip() for i in out if len(i.strip()) >= 4}


def _interact(at) -> None:
    """Open the parts of a page that only render on a click."""
    if at.text_input and any(t.key == "ai_question" for t in at.text_input):
        at.text_input(key="ai_question").set_value("which funds are losing money?")
        at.button(key="ai_ask").click().run()
        at.button(key="ai_preview").click().run()
        at.button(key="ai_summary").click().run()


@pytest.mark.parametrize("page", PAGES, ids=lambda p: p.stem)
def test_no_identifier_on_any_page(l7_env, l7_bundle, page) -> None:
    idents = _identifiers(l7_env, l7_bundle)
    assert len(idents) >= 10
    at = app_test(page, l7_env)
    at.run()
    _interact(at)
    assert no_exceptions(at) == []
    text = "\n".join(rendered_text(at))
    text = re.sub(r"••••\d{0,4}", "••••", text)  # masked folios are allowed
    leaked = [i for i in idents
              if re.search(r"(?<![\w.])" + re.escape(i) + r"(?![\w]|\.\d)", text)]  # fmt: skip
    assert leaked == [], f"{len(leaked)} identifier(s) on {page.name}"


def test_fund_detail_shows_only_the_masked_folio(l7_env, l7_bundle) -> None:
    page = next(p for p in PAGES if p.name == "3_Fund_Detail.py")
    for key in list(l7_bundle.view["fund_key"])[:4]:
        at = app_test(page, l7_env, selected_fund=key)
        at.run()
        folio = "".join(c for c in str(l7_bundle.view.set_index("fund_key").at[key, "folio"])
                        if c.isdigit())  # fmt: skip
        text = "\n".join(rendered_text(at))
        assert f"••••{folio[-4:]}" in text
        assert folio not in text.replace(f"••••{folio[-4:]}", "")


@pytest.mark.parametrize("page", PAGES, ids=lambda p: p.stem)
def test_no_credential_column_reaches_a_table(l7_env, page) -> None:
    at = app_test(page, l7_env)
    at.run()
    for df in at.dataframe:
        assert not [c for c in df.value.columns if D.CREDENTIAL_RE.search(str(c))]
        assert not {"folio", "fund_key", "code_raw", "urn", "src_row"} & {
            str(c).lower() for c in df.value.columns}  # fmt: skip


def test_no_raw_frame_is_written_with_write_json_or_code() -> None:
    """Security guard: st.write is not used at all; st.json / st.code receive only the L6
    tool trace and the identifier-checked payload preview (never a DataFrame or ledger)."""
    allowed = {("9_AI_Insights.py", "json"), ("9_AI_Insights.py", "code")}
    found = []
    for path in (PROJECT_ROOT / "app").rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                    and node.func.attr in ("write", "json", "code")
                    and isinstance(node.func.value, ast.Name)
                    and node.func.value.id in ("st", "sb")):  # fmt: skip
                found.append((path.name, node.func.attr, ast.unparse(node.args[0])))
    assert {(f, a) for f, a, _ in found} <= allowed, found
    args = {a for _, _, a in found}
    assert args <= {"ans.tool_trace or []", "text"}, args
    page = (PROJECT_ROOT / "app" / "pages" / "9_AI_Insights.py").read_text(encoding="utf-8")
    assert "assert_no_identifiers(text, res)" in page.split("st.code(text")[0]


def test_show_table_refuses_a_credential_column() -> None:
    import pandas as pd

    from app.components.layout import assert_safe_columns

    for col in ("Password", "user_id", "Login ID", "URL", "PIN", "otp"):
        with pytest.raises(ValueError):
            assert_safe_columns(pd.DataFrame({col: [1]}))
    assert_safe_columns(pd.DataFrame({"Abs return": [1], "Opinion": [2], "Spinner": [3]}))


def test_scrub_masks_identifiers(l7_bundle) -> None:
    folio = str(l7_bundle.model.holdings["folio"].iloc[0])
    digits = "".join(c for c in folio if c.isdigit())
    out = D.scrub(f"Summary folio {folio} differs", l7_bundle)
    assert f"••••{digits[-4:]}" in out
    assert folio not in out.replace(f"••••{digits[-4:]}", "")
    assert D.scrub(f"x {folio}", l7_bundle) == f"x ••••{digits[-4:]}"
