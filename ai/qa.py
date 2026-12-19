"""Natural-language Q&A over the portfolio (L6).

With the provider disabled (the default), eight question templates are answered by rules
from the same safe tools the LLM would use. With a provider, the LLM sees the fact set and the
tool schemas, may call tools for up to ``ai.max_tool_rounds`` rounds, and its final text must
pass the number verifier; otherwise the deterministic answer is returned (source "fallback").
Every payload is checked by :func:`ai.privacy.assert_no_identifiers` before it is sent.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from ai.common import AIError, PrivacyViolation, ai_settings
from ai.facts import build_facts, facts_index
from ai.privacy import assert_no_identifiers, to_json
from ai.provider import LLMProvider
from ai.tools import TOOL_SCHEMAS, ToolContext, run_tool
from ai.verify import numbers_in, unverified_numbers
from core.utils import fmt_inr, fmt_pct

SYSTEM_PROMPT = (
    "You answer questions about one person's mutual-fund portfolio. Use only the facts given "
    "and the results of the tools provided; call a tool when the facts do not hold the answer. "
    "Copy every number exactly as it appears in the facts or tool results (rates are in "
    "percent, money in rupees); do not compute new numbers. If the data does not answer the "
    'question, say "not in the data". State facts only: never give buy, sell or switch '
    "advice or recommendations. Never mention folio numbers, account numbers or other "
    "identifiers. Answer in at most five short sentences."
)
TEMPLATES = (
    "top 5 by XIRR",
    "how much is in Mid Cap",
    "which funds are losing money",
    "total cost leak",
    "biggest holding",
    "tax this year",
    "how many SIPs missed",
    "portfolio XIRR",
)


@dataclass(frozen=True)
class QAAnswer:
    text: str
    tool_trace: list[dict[str, Any]] = field(default_factory=list)
    figures_used: list[float] = field(default_factory=list)
    source: str = "disabled"  # llm | fallback | disabled
    verified: bool = True
    note: str = ""


# ------------------------------------------------------------------- the templates
def _call(ctx: ToolContext, trace: list[dict[str, Any]], name: str, args: dict) -> dict:
    out = run_tool(ctx, name, args)
    trace.append({"tool": name, "args": args, "result": out})
    return out


def _names(rows: list[dict[str, Any]]) -> str:
    return "; ".join(rows) if rows else "none"


def _figure(row: dict[str, Any], key: str, by: str) -> str:
    if by != "xirr":
        return fmt_inr(row[key])
    days = row.get("holding_days")
    short = f", annualised over {days} days" if days is not None and days < 365 else ""
    return f"{fmt_pct(row[key] / 100)}{short}"


def _template(question: str, ctx: ToolContext) -> tuple[str, list[dict]] | None:
    q = question.lower()
    trace: list[dict[str, Any]] = []
    m = re.search(r"\b(top|best|bottom|worst)\s*(\d{1,2})?\b.*\b(xirr|gain|value)", q)
    if m:
        n = min(int(m.group(2) or 5), 20)
        by = {"xirr": "xirr", "gain": "total_gain", "value": "current_value"}[m.group(3)]
        asc = m.group(1) in ("bottom", "worst")
        res = _call(ctx, trace, "top_n", {"n": n, "by": by, "ascending": asc})
        key = {"xirr": "xirr_pct", "total_gain": "gain", "current_value": "value"}[by]
        parts = [f"{r['name']} ({_figure(r, key, by)})" for r in res["rows"] if r[key] is not None]
        word = "Lowest" if asc else "Top"
        return (
            f"{word} {len(parts)} by {m.group(3).upper() if by == 'xirr' else by.replace('_', ' ')}: {_names(parts)}.",
            trace,
        )
    if re.search(r"\b(losing|loss|negative|below cost)\b", q):
        res = _call(
            ctx, trace, "filter_holdings", {"filter": {"profit": "loss", "status": "ACTIVE"}}
        )
        parts = [f"{r['name']} ({fmt_inr(r['gain'])})" for r in res["rows"]]
        return f"{len(parts)} active fund(s) are below cost: {_names(parts)}.", trace
    if re.search(r"cost leak|commission|regular plan", q):
        res = _call(ctx, trace, "cost_leak_summary", {})
        return (f"Estimated cost leak of Regular plans so far: {fmt_inr(res['total_leak'])} across "
                f"{res['regular_plans']} Regular plan(s); estimate for the next 10 years: "
                f"{fmt_inr(res['total_leak_10y_estimate'])}."), trace  # fmt: skip
    if re.search(r"(biggest|largest|top)\s+(holding|fund|investment)", q):
        res = _call(ctx, trace, "top_n", {"n": 1, "by": "current_value"})
        r = res["rows"][0] if res["rows"] else None
        if r is None:
            return "No active holding has a value.", trace
        share = (
            r["value"] / ctx.res.portfolio["current_value"]
            if ctx.res.portfolio.get("current_value")
            else None
        )
        return (
            f"The biggest holding is {r['name']} at {fmt_inr(r['value'])}"
            f"{f' ({fmt_pct(share)} of the portfolio)' if share else ''}."
        ), trace
    if re.search(r"\btax\b", q):
        tr = ctx.res.tax_realised
        fy = next(iter(tr), None)
        trace.append(
            {"tool": "tax_facts", "args": {}, "result": build_facts(ctx.res, "portfolio")["tax"]}
        )
        ut = ctx.res.tax_unrealised or {}
        realised = f"{fmt_inr(tr[fy]['est_tax'])} on sales in FY {fy}" if fy else "no sales data"
        return (
            f"Estimated tax: {realised}; if everything were sold at the sheet date, about "
            f"{fmt_inr(ut.get('est_tax'))} (estimates, rules {ctx.res.rules_version})."
        ), trace
    if re.search(r"\bsip", q) and re.search(r"miss", q):
        sr = ctx.res.sip_report
        missed = int(sr["missed"].sum()) if len(sr) else 0
        funds = int((sr["missed"] > 0).sum()) if len(sr) else 0
        trace.append({"tool": "sip_facts", "args": {}, "result": {"missed": missed, "funds": funds,
                                                                  "sips": len(sr)}})  # fmt: skip
        return (
            f"{missed} expected SIP instalment(s) had no matching purchase, in {funds} of "
            f"{len(sr)} SIP(s)."
        ), trace
    m = re.search(r"how much .*?\bin\b\s+(.+?)\??$", q)
    if m:
        target = m.group(1).strip().rstrip("?").replace("funds", "").replace("fund", "").strip()
        for dim in ("sebi_category", "asset_class", "amc", "user_category", "plan"):
            res = _call(ctx, trace, "aggregate", {"by": dim, "metric": "current_value"})
            norm = target.replace(" ", "")
            hit = [r for r in res["rows"] if norm and norm in r["group"].lower().replace(" ", "")]
            if hit:
                total = sum(r["current_value"] or 0 for r in hit)
                groups = ", ".join(r["group"] for r in hit)
                n = sum(r["funds"] for r in hit)
                return f"{fmt_inr(total)} is in {groups} ({n} fund(s)).", trace
        return f"No group named {target!r} was found.", trace
    if re.search(r"xirr|return", q) and re.search(r"portfolio|overall|my|total", q):
        res = _call(ctx, trace, "benchmark_compare", {"fund": "portfolio"})
        return (f"Portfolio XIRR: {fmt_pct(res['portfolio_xirr_pct'] / 100)}"
                if res["portfolio_xirr_pct"] is not None else "Portfolio XIRR: not computable"
                ) + ".", trace  # fmt: skip
    return None


def _help() -> str:
    return "AI is disabled; try one of these questions: " + "; ".join(TEMPLATES) + "."


def fallback_answer(question: str, ctx: ToolContext, source: str = "disabled",
                    note: str = "") -> QAAnswer:  # fmt: skip
    got = _template(question, ctx)
    if got is None:
        return QAAnswer(_help() if source == "disabled" else
                        "Not in the data. Try one of these questions: " + "; ".join(TEMPLATES) + ".",
                        [], [], source, True, note)  # fmt: skip
    text, trace = got
    return QAAnswer(text, trace, numbers_in(text, ctx.names.values()), source, True, note)


# ------------------------------------------------------------------------ the LLM loop
def _allowed(facts: dict, trace: list[dict], question: str) -> set[float]:
    out = facts_index(facts)
    for t in trace:
        out |= facts_index(t.get("result"))
    out |= set(numbers_in(question))
    return out


def answer_question(question: str, res: Any, provider: LLMProvider | None = None,
                    cfg: Mapping[str, Any] | None = None, ctx: ToolContext | None = None
                    ) -> QAAnswer:  # fmt: skip
    a = ai_settings(cfg)["ai"]
    ctx = ctx or ToolContext(res, cfg=cfg)
    if provider is None or not provider.available():
        return fallback_answer(question, ctx, "disabled")
    facts = build_facts(res, "full")
    messages: list[dict[str, Any]] = [{"role": "user", "content":
        f"Facts (JSON):\n{to_json(facts)}\n\nQuestion: {question}"}]  # fmt: skip
    trace: list[dict[str, Any]] = []
    rounds = int(a["max_tool_rounds"])
    used = 0
    try:
        while True:
            payload = {"system": SYSTEM_PROMPT, "messages": messages, "tools": TOOL_SCHEMAS}
            assert_no_identifiers(to_json(_plain(payload)), res)
            resp = provider.complete(SYSTEM_PROMPT, messages, TOOL_SCHEMAS)
            if not resp.tool_calls:
                return _checked(resp.text, question, ctx, facts, trace, a)
            if used >= rounds:
                break
            used += 1
            results = []
            ids = resp.call_ids or [f"call_{len(trace)}_{i}" for i in range(len(resp.tool_calls))]
            for (name, args), cid in zip(resp.tool_calls, ids, strict=False):
                out = run_tool(ctx, name, args)
                trace.append({"round": used, "tool": name, "args": args, "result": out})
                results.append({"type": "tool_result", "tool_use_id": cid,
                                "content": to_json(out), **({"is_error": True}
                                                            if "error" in out else {})})  # fmt: skip
            messages = [*messages, {"role": "assistant", "content": resp.assistant_content
                                    if resp.assistant_content is not None else resp.text or "(tool call)"},
                        {"role": "user", "content": results}]  # fmt: skip
    except PrivacyViolation as exc:
        return fallback_answer(question, ctx, "fallback", f"payload blocked: {exc}")
    except AIError as exc:
        return fallback_answer(question, ctx, "fallback", f"provider error: {exc}")
    fb = fallback_answer(
        question, ctx, "fallback", f"stopped: more than {rounds} tool rounds requested"
    )
    return QAAnswer(fb.text, trace + fb.tool_trace, fb.figures_used, "fallback", False, fb.note)


def _plain(x: Any) -> Any:
    """SDK content blocks -> plain data, so the privacy scan sees every string."""
    if isinstance(x, dict):
        return {k: _plain(v) for k, v in x.items()}
    if isinstance(x, (list, tuple)):
        return [_plain(v) for v in x]
    if hasattr(x, "model_dump"):
        return _plain(x.model_dump())
    return x


def _checked(text: str, question: str, ctx: ToolContext, facts: dict, trace: list[dict],
             a: Mapping[str, Any]) -> QAAnswer:  # fmt: skip
    allowed = _allowed(facts, trace, question)
    bad = unverified_numbers(text, allowed, float(a["number_tolerance"]), ctx.names.values())
    if bad or not text.strip():
        fb = fallback_answer(
            question, ctx, "fallback", f"LLM answer rejected: {len(bad)} number(s) not in the facts"
        )
        return QAAnswer(fb.text, trace + fb.tool_trace, fb.figures_used, "fallback", False,
                        fb.note)  # fmt: skip
    return QAAnswer(text.strip(), trace, numbers_in(text, ctx.names.values()), "llm", True)


def tool_trace_json(answer: QAAnswer) -> str:
    return json.dumps(answer.tool_trace, default=str, ensure_ascii=False, indent=1)
