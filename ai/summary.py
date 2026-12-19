"""Monthly summary (L6): plain English from computed facts only.

Six sections, always produced from facts: snapshot, what changed (against a previous fact
set if one is given, else "no prior snapshot"), biggest movers, cost leak, tax notes and
data-quality notes. With a provider, the LLM may rewrite them; its text is kept only if
every number in it is a fact (else the template is returned). Every summary ends with
:data:`ai.common.DISCLAIMER`.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from ai.common import DISCLAIMER, AIError, PrivacyViolation, ai_settings
from ai.facts import build_facts, display_names, facts_index
from ai.privacy import assert_no_identifiers, to_json
from ai.provider import LLMProvider
from ai.verify import numbers_in, unverified_numbers
from core.utils import fmt_inr, fmt_pct

SECTIONS = ("snapshot", "what_changed", "biggest_movers", "cost_leak", "tax_notes",
            "data_quality")  # fmt: skip
TITLES = {"snapshot": "Portfolio snapshot", "what_changed": "What changed",
          "biggest_movers": "Biggest movers", "cost_leak": "Cost leak", "tax_notes": "Tax notes",
          "data_quality": "Data-quality notes"}  # fmt: skip
SUMMARY_PROMPT = (
    "Rewrite these portfolio summary sections as short plain-English paragraphs, keeping the "
    "same six headings in the same order. Use only the numbers given, copied exactly. State "
    "facts only: no advice, no recommendations, no predictions. Do not add a disclaimer."
)


@dataclass(frozen=True)
class SummaryResult:
    text: str
    sections: dict[str, str] = field(default_factory=dict)
    source: str = "disabled"  # llm | fallback | disabled
    verified: bool = True
    note: str = ""


def _p(x: float | None) -> str:
    return "not computable" if x is None else fmt_pct(x / 100)


def template_sections(res: Any, open_issues: int | None = None,
                      previous: Mapping[str, Any] | None = None) -> dict[str, str]:  # fmt: skip
    f = build_facts(res, "full")
    p = f["portfolio"]
    s = {}
    s["snapshot"] = (
        f"As on {p['as_on']}, the portfolio is worth {fmt_inr(p['current_value'])} against "
        f"{fmt_inr(p['invested'])} invested and {fmt_inr(p['withdrawn'] or 0)} withdrawn "
        f"(switches included), a total gain of {fmt_inr(p['total_gain'])}. "
        f"Portfolio XIRR is {_p(p['xirr_pct'])}; {p['active_funds']} funds are active and "
        f"{p['exited_funds']} exited."
    )
    if previous:
        pp = previous.get("portfolio", {})
        diff = (p["current_value"] or 0) - (pp.get("current_value") or 0)
        s["what_changed"] = (
            f"Since the previous snapshot ({pp.get('as_on')}), value moved by {fmt_inr(diff)} "
            f"and the number of flagged funds went from {pp.get('flagged_funds', 0)} to "
            f"{p['flagged_funds']}."
        )
    else:
        s["what_changed"] = (f"No prior snapshot. {p['flagged_funds']} funds carry at least one "
                             f"flag.")  # fmt: skip
    funds = [r for r in f["funds"] if r["status"] == "ACTIVE" and r["gain"] is not None]
    funds.sort(key=lambda r: (-r["gain"], r["name"]))
    up = ", ".join(f"{r['name']} ({fmt_inr(r['gain'])})" for r in funds[:3]) or "none"
    down = ", ".join(f"{r['name']} ({fmt_inr(r['gain'])})" for r in funds[::-1][:3]) or "none"
    s["biggest_movers"] = f"Largest gains: {up}. Smallest gains: {down}."
    s["cost_leak"] = (
        f"Regular plans have cost an estimated {fmt_inr(p['cost_leak_total'])} so far compared "
        f"with their Direct plans; the 10-year estimate is {fmt_inr(p['cost_leak_10y_estimate'])}."
    )
    t = f["tax"]
    realised = [k for k in t if k.startswith("realised_")]
    first = t[realised[0]] if realised else None
    s["tax_notes"] = (
        (
            f"Estimated tax on sales in FY {realised[0][9:]}: {fmt_inr(first['est_tax'])}. "
            if first
            else ""
        )
        + f"If everything were sold at the sheet date, estimated tax is "
        f"{fmt_inr(t['unrealised']['est_tax'])}. Rules {t['rules_version']}; estimates only."
    )
    issues = "not available" if open_issues is None else str(int(open_issues))
    s["data_quality"] = (
        f"Open data issues: {issues}. Analytics warnings: {len(res.warnings)}. "
        f"Missed SIP instalments: {p['sip_instalments_missed']}."
    )
    return s


def _render(sections: Mapping[str, str]) -> str:
    body = "\n\n".join(f"{TITLES[k]}\n{sections[k]}" for k in SECTIONS)
    return f"{body}\n\n{DISCLAIMER}"


def monthly_summary(res: Any, provider: LLMProvider | None = None,
                    cfg: Mapping[str, Any] | None = None, month: str | None = None, *,
                    open_issues: int | None = None,
                    previous: Mapping[str, Any] | None = None) -> SummaryResult:  # fmt: skip
    """The summary for ``month`` ("YYYY-MM"; the analytics as-on month when None)."""
    sections = template_sections(res, open_issues, previous)
    header = f"Monthly summary {month or str(res.as_on)[:7]}"
    template = f"{header}\n\n{_render(sections)}"
    if provider is None or not provider.available():
        return SummaryResult(template, sections, "disabled", True)
    a = ai_settings(cfg)["ai"]
    names = display_names(res.holdings).values()
    message = {"role": "user", "content": "Sections (JSON):\n" + to_json(sections)}
    try:
        assert_no_identifiers(to_json({"system": SUMMARY_PROMPT, "messages": [message]}), res)
        resp = provider.complete(SUMMARY_PROMPT, [message], None)
    except PrivacyViolation as exc:
        return SummaryResult(template, sections, "fallback", False, f"payload blocked: {exc}")
    except AIError as exc:
        return SummaryResult(template, sections, "fallback", False, f"provider error: {exc}")
    allowed = facts_index(build_facts(res, "full")) | set(numbers_in(to_json(sections), names))
    bad = unverified_numbers(resp.text, allowed, float(a["number_tolerance"]), names)
    if bad or not resp.text.strip():
        return SummaryResult(
            template,
            sections,
            "fallback",
            False,
            f"LLM summary rejected: {len(bad)} number(s) not in the facts",
        )
    text = resp.text.strip().replace(DISCLAIMER, "").strip()
    return SummaryResult(f"{header}\n\n{text}\n\n{DISCLAIMER}", sections, "llm", True)
