"""L6 monthly summary: the template (always), a verified LLM rewrite, a rejected one."""

from __future__ import annotations

import re

from ai.common import ADVICE_WORDS, DISCLAIMER
from ai.facts import build_facts
from ai.provider import DisabledProvider
from ai.summary import SECTIONS, TITLES, monthly_summary
from core.utils import fmt_inr
from tests.l6_helpers import FakeProvider

ADVICE = re.compile(r"\b(" + "|".join(ADVICE_WORDS) + r")\b", re.IGNORECASE)


def test_disabled_summary_has_every_section_and_ends_with_the_disclaimer(l6_fixture) -> None:
    *_, res, _ = l6_fixture
    s = monthly_summary(res, DisabledProvider(), open_issues=4)
    assert s.source == "disabled" and s.verified and set(s.sections) == set(SECTIONS)
    assert s.text.endswith(DISCLAIMER) and s.text.startswith("Monthly summary 2025-03")
    pos = [s.text.index(TITLES[k]) for k in SECTIONS]
    assert pos == sorted(pos)
    assert "No prior snapshot." in s.sections["what_changed"]
    assert "Open data issues: 4." in s.sections["data_quality"]
    flagged = res.flags["fund_key"].dropna().nunique()
    assert f"{flagged} funds carry at least one flag" in s.sections["what_changed"]
    assert fmt_inr(round(res.portfolio["current_value"], 2)) in s.sections["snapshot"]
    assert not ADVICE.search(s.text)
    assert monthly_summary(res, None, month="2025-04").text.startswith("Monthly summary 2025-04")
    assert "not available" in monthly_summary(res).sections["data_quality"]


def test_previous_snapshot_is_compared(l6_fixture) -> None:
    *_, res, _ = l6_fixture
    prev = build_facts(res, "portfolio")
    prev["portfolio"] = {
        **prev["portfolio"],
        "current_value": 700000.0,
        "flagged_funds": 2,
        "as_on": "2025-02-03",
    }
    s = monthly_summary(res, previous=prev)
    assert "Since the previous snapshot (2025-02-03)" in s.sections["what_changed"]
    assert "from 2 to" in s.sections["what_changed"]


def test_fake_summary_with_fact_numbers_is_kept(l6_fixture) -> None:
    *_, res, _ = l6_fixture
    value = round(res.portfolio["current_value"], 2)
    reply = f"Portfolio snapshot\nThe portfolio is worth {fmt_inr(value)}. No advice here."
    fake = FakeProvider([reply])
    s = monthly_summary(res, fake)
    assert s.source == "llm" and s.verified and s.text.endswith(DISCLAIMER)
    assert fmt_inr(value) in s.text
    assert "Sections (JSON)" in fake.calls[0]["messages"][0]["content"]


def test_fake_summary_with_an_invented_number_returns_the_template(l6_fixture) -> None:
    *_, res, _ = l6_fixture
    s = monthly_summary(res, FakeProvider(["The portfolio grew 47.3% this month."]))
    assert s.source == "fallback" and not s.verified and "rejected" in s.note
    assert s.text == monthly_summary(res).text


def test_provider_error_and_privacy_block_return_the_template(l6_fixture, monkeypatch) -> None:
    *_, res, _ = l6_fixture

    class Boom(FakeProvider):
        def complete(self, *a, **k):
            from ai.common import AIProviderError

            raise AIProviderError("down")

    assert monthly_summary(res, Boom([])).note.startswith("provider error")
    from ai import summary

    monkeypatch.setattr(
        summary,
        "template_sections",
        lambda *a, **k: {k_: f"folio {res.holdings['folio'].iloc[0]}" for k_ in SECTIONS},
    )
    s = monthly_summary(res, FakeProvider(["x"]))
    assert s.source == "fallback" and "payload blocked" in s.note


def test_snapshot_figures_reconcile(l6_fixture) -> None:
    """Regression: the snapshot must state withdrawals, else value - invested != total gain."""
    *_, res, _ = l6_fixture
    p = build_facts(res, "portfolio")["portfolio"]
    assert p["withdrawn"] == round(float(res.holdings["withdrawn_gross"].sum()), 2)
    assert p["withdrawn"] > 0  # the fixture has an exited fund
    assert abs(p["current_value"] + p["withdrawn"] - p["invested"] - p["total_gain"]) < 0.05
    snap = monthly_summary(res).sections["snapshot"]
    assert f"{fmt_inr(p['withdrawn'])} withdrawn" in snap
