"""L6 Q&A: the eight fallback templates on the fixture, and the LLM loop with FakeProvider."""

from __future__ import annotations

import re

import pytest

from ai.common import ADVICE_WORDS
from ai.provider import DisabledProvider, LLMResponse
from ai.qa import SYSTEM_PROMPT, TEMPLATES, answer_question, tool_trace_json
from ai.verify import numbers_in
from core.utils import fmt_inr, fmt_pct
from tests.l6_helpers import FakeProvider, tool_call

ADVICE = re.compile(r"\b(" + "|".join(ADVICE_WORDS) + r")\b", re.IGNORECASE)


def _ask(res, q, provider=None):
    return answer_question(q, res, provider or DisabledProvider())


def test_templates_answer_from_l5_figures(l6_fixture) -> None:
    bundle, _, res, _ = l6_fixture
    k = bundle["keys"]
    fm = res.fund_metrics.set_index("fund_key")
    hold = res.holdings.set_index("fund_key")
    p = res.portfolio
    answers = {q: _ask(res, q) for q in TEMPLATES}
    for a in answers.values():
        assert a.source == "disabled" and a.verified and not ADVICE.search(a.text)
    top = answers["top 5 by XIRR"].text
    best = fm[fm["status"] == "ACTIVE"]["xirr"].astype(float).nlargest(5)
    assert fmt_pct(best.iloc[0]) in top and top.count("(") == 5
    mid = hold[hold["sebi_category"] == "Mid Cap Fund"]["current_value"].sum()
    assert fmt_inr(round(mid, 2)) in answers["how much is in Mid Cap"].text
    loss = answers["which funds are losing money"].text
    assert hold.at[k["loss"], "name"] in loss and loss.startswith("1 active")
    assert fmt_inr(round(p["cost_leak_total"], 2)) in answers["total cost leak"].text
    big = hold.loc[hold["current_value"].idxmax()]
    assert big["name"] in answers["biggest holding"].text
    tax = res.tax_realised["2024-25"]["est_tax"]
    assert fmt_inr(round(tax, 2)) in answers["tax this year"].text
    assert answers["how many SIPs missed"].text.startswith("1 expected SIP")
    assert fmt_pct(p["xirr"]) in answers["portfolio XIRR"].text


def test_unknown_question_lists_the_templates(l6_fixture) -> None:
    *_, res, _ = l6_fixture
    a = _ask(res, "what is the meaning of life?")
    assert a.source == "disabled" and a.text.startswith("AI is disabled; try one of these")
    assert all(t in a.text for t in TEMPLATES)


def test_more_template_wordings(l6_fixture) -> None:
    *_, res, _ = l6_fixture
    assert _ask(res, "worst 2 by gain").text.startswith("Lowest 2 by total gain")
    assert "No group named" in _ask(res, "how much is in gold funds?").text
    assert "Debt" in _ask(res, "how much in Debt?").text


def test_fake_top_n_call_is_verified(l6_fixture) -> None:
    *_, res, _ = l6_fixture
    first = FakeProvider([tool_call("top_n", {"n": 3, "by": "xirr"})])
    probe = answer_question("top 3 by xirr", res, first)
    row = probe.tool_trace[0]["result"]["rows"][0]
    fake = FakeProvider(
        [
            tool_call("top_n", {"n": 3, "by": "xirr"}),
            f"The highest XIRR is {row['name']} at {row['xirr_pct']}%.",
        ]
    )
    a = answer_question("Which funds have the best XIRR?", res, fake)
    assert a.source == "llm" and a.verified and a.tool_trace[0]["tool"] == "top_n"
    assert row["xirr_pct"] in a.figures_used
    traced = set(numbers_in(tool_trace_json(a)))
    assert all(any(abs(f - t) < 1e-9 for t in traced) for f in a.figures_used)
    assert fake.calls[0]["system"] == SYSTEM_PROMPT and fake.calls[0]["tools"]
    tool_msg = fake.calls[1]["messages"][-1]["content"][0]
    assert tool_msg["type"] == "tool_result" and tool_msg["tool_use_id"] == "c1"


def test_invented_number_falls_back(l6_fixture) -> None:
    *_, res, _ = l6_fixture
    fake = FakeProvider(["Your portfolio XIRR is 31.7% and worth ₹99,99,999."])
    a = answer_question("portfolio XIRR", res, fake)
    assert a.source == "fallback" and not a.verified and "rejected" in a.note
    assert a.text.startswith("Portfolio XIRR:")


def test_bad_args_and_unknown_tool_are_error_results(l6_fixture) -> None:
    *_, res, _ = l6_fixture
    fake = FakeProvider([
        tool_call("top_n", {"n": 99, "by": "xirr"}),
        tool_call("drop_table", {"sql": "DROP TABLE x"}, "c2"),
        "Not in the data.",
    ])  # fmt: skip
    a = answer_question("anything?", res, fake)
    assert [t["tool"] for t in a.tool_trace] == ["top_n", "drop_table"]
    assert (
        "error" in a.tool_trace[0]["result"]
        and "unknown tool" in a.tool_trace[1]["result"]["error"]
    )
    assert a.source == "llm" and a.verified and a.text == "Not in the data."
    sent = fake.calls[1]["messages"][-1]["content"][0]
    assert sent.get("is_error") is True


def test_tool_round_limit_stops_with_a_message(l6_fixture) -> None:
    *_, res, _ = l6_fixture
    fake = FakeProvider([tool_call("flags_list", {}, f"c{i}") for i in range(10)])
    a = answer_question("portfolio XIRR", res, fake, cfg={"ai": {"max_tool_rounds": 2}})
    assert a.source == "fallback" and not a.verified and "more than 2 tool rounds" in a.note
    assert len(fake.calls) == 3 and sum(1 for t in a.tool_trace if "round" in t) == 2


def test_privacy_block_and_provider_error_fall_back(l6_fixture, monkeypatch) -> None:
    _, model, res, _ = l6_fixture
    folio = str(model.holdings["folio"].iloc[0])
    fake = FakeProvider([tool_call("fund_detail", {"fund": folio}), "x"])
    a = answer_question("portfolio XIRR", res, fake)
    assert a.source == "fallback" and "payload blocked" in a.note and len(fake.calls) == 1

    class Boom(FakeProvider):
        def complete(self, *args, **kwargs):
            from ai.common import AIProviderError

            raise AIProviderError("Claude API error (HTTP 500).")

    b = answer_question("portfolio XIRR", res, Boom([]))
    assert b.source == "fallback" and "provider error" in b.note


@pytest.mark.parametrize("q", list(TEMPLATES))
def test_fallback_text_has_no_advice(l6_fixture, q) -> None:
    *_, res, _ = l6_fixture
    assert not ADVICE.search(_ask(res, q).text)


def test_assistant_turn_uses_text_when_no_raw_content(l6_fixture) -> None:
    *_, res, _ = l6_fixture
    fake = FakeProvider([LLMResponse(text="", tool_calls=[("flags_list", {})]), "Not in the data."])
    a = answer_question("flags?", res, fake)
    assert a.verified and fake.calls[1]["messages"][1]["content"] == "(tool call)"


def test_short_holding_xirr_is_labelled_annualised(l6_fixture) -> None:
    """Regression: an XIRR over < 365 days is annualised; the ranking must say so."""
    *_, res, _ = l6_fixture
    from ai.tools import ToolContext

    ctx = ToolContext(res)
    rows = [ctx.row(k) for k in ctx.names if ctx.row(k)["xirr_pct"] is not None]
    text = _ask(res, "top 20 by XIRR").text
    for r in rows:
        days = r["holding_days"]
        if days is not None and days < 365 and r["status"] == "ACTIVE":
            assert (
                f"{r['name']} ({fmt_pct(r['xirr_pct'] / 100)}, annualised over {days} days)" in text
            )
    assert any(r["holding_days"] is not None and r["holding_days"] < 365 for r in rows)
