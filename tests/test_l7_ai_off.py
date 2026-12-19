"""L7 AI Insights with no API key: status says off; clustering, summary and Q&A still work."""

from __future__ import annotations

import pytest

from ai.common import DISCLAIMER
from ai.provider import KEY_ENV
from tests.l7_helpers import APP, app_test, no_exceptions

PAGE = APP / "pages" / "9_AI_Insights.py"


@pytest.fixture
def no_key(monkeypatch, tmp_path):
    monkeypatch.delenv(KEY_ENV, raising=False)
    import ai.provider as prov

    monkeypatch.setattr(prov, "PROJECT_ROOT", tmp_path)  # no .env is read
    return tmp_path


def test_status_clustering_summary_and_qa_with_ai_off(l7_env, no_key) -> None:
    at = app_test(PAGE, l7_env)
    at.run()
    assert no_exceptions(at) == []
    assert any(str(i.value) == f"AI off: add {KEY_ENV} to enable" for i in at.info)
    assert at.session_state["ai_status"].startswith("AI off")
    assert len(at.get("plotly_chart")) >= 3  # scatter, correlation, dendrogram
    assert any("groups over" in c.value for c in at.caption)

    at.text_input(key="ai_question").set_value("which funds are losing money?")
    at.button(key="ai_ask").click().run()
    assert any("below cost" in m.value for m in at.markdown)
    assert any("Source: disabled" in c.value for c in at.caption)

    at.text_input(key="ai_question").set_value("what is the meaning of life?")
    at.button(key="ai_ask").click().run()
    assert any(m.value.startswith("AI is disabled; try one of these") for m in at.markdown)

    at.button(key="ai_summary").click().run()
    assert any(c.value == DISCLAIMER for c in at.caption)
    assert any(m.value == "**Portfolio snapshot**" for m in at.markdown)

    at.button(key="ai_preview").click().run()
    assert at.code and at.code[0].value.startswith("{")
    assert no_exceptions(at) == []


def test_apply_needs_the_confirm_box(l7_env, no_key, monkeypatch) -> None:
    """Proposals: the Apply button is disabled until confirmed and then calls apply_proposal."""
    from ai import cleanup
    from ai.cleanup import Proposal

    prop = Proposal("name_match", min(l7_env.keys), "100001", "Alpha Fund Direct Growth",
                    0.001, "NAV-verified", "deterministic")  # fmt: skip
    applied = []
    monkeypatch.setattr(cleanup, "propose_name_matches", lambda *a, **k: [prop])
    monkeypatch.setattr(cleanup, "apply_proposal", lambda p, path=None: applied.append(p) or {})
    at = app_test(PAGE, l7_env)
    at.run()
    btn = at.button(key=f"apply_{prop.proposal_id}")
    assert btn.disabled and not applied
    at.checkbox(key=f"confirm_{prop.proposal_id}").check().run()
    at.button(key=f"apply_{prop.proposal_id}").click().run()
    assert applied == [prop] and no_exceptions(at) == []
