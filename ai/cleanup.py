"""AI-assisted cleanup (L6): proposals only. AI proposes, the user applies.

- :func:`propose_name_matches`: for holdings L3 left NEEDS_CONFIRMATION / UNMATCHED, the
  deterministic pick first: L3's candidates that its NAV verifier accepted (MAPE below
  ``matching.nav_mape_accept``), best MAPE, then name score. When several accepted candidates
  lie within ``matching.ambiguity_margin`` an LLM (if available) may only choose among them.
  Every candidate must exist in the scheme master, else the proposal is dropped.
- :func:`propose_exit_load_parses`: an LLM may propose a rule in the exact ExitLoadRule schema
  plus example sentences; the rule is kept only if L5's parser reads every example back to the
  same rule (round trip). Without a provider there are no proposals.
- :func:`apply_proposal` records one proposal in the AI overrides JSON file, only when called.
  ``propose_*`` never write anything.
"""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

import pandas as pd

from ai.common import AIError, PrivacyViolation, ai_settings
from ai.privacy import assert_no_identifiers, to_json
from ai.provider import LLMProvider
from analytics.exitload import ExitLoadRule, parse_exit_load
from core.utils import PROJECT_ROOT


@dataclass(frozen=True)
class Proposal:
    kind: str  # name_match | exit_load
    fund_key: str
    candidate_code: str | None
    candidate_name: str | None
    score: float | None
    reason: str
    source: str  # deterministic | llm
    rule: dict[str, Any] | None = None  # exit_load: tiers, free_fraction, free_basis

    @property
    def proposal_id(self) -> str:
        raw = f"{self.kind}|{self.fund_key}|{self.candidate_code}|{json.dumps(self.rule, sort_keys=True)}"
        return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:12]


# ------------------------------------------------------------------- name matches
def _candidates(row: Mapping[str, Any]) -> list[dict[str, Any]]:
    c = row.get("candidates")
    if isinstance(c, str):
        try:
            c = json.loads(c)
        except json.JSONDecodeError:
            return []
    return [dict(x) for x in c] if isinstance(c, (list, tuple)) else []


def propose_name_matches(rows: pd.DataFrame, schemes: pd.DataFrame,
                         provider: LLMProvider | None = None,
                         cfg: Mapping[str, Any] | None = None,
                         names: Mapping[str, str] | None = None,
                         identifiers: Any = None) -> list[Proposal]:  # fmt: skip
    """``rows``: L3 match rows (fund_key, status, candidates); ``schemes``: the scheme master
    (code, name). ``names``: fund_key -> display name for the LLM tie-break."""
    m = ai_settings(cfg)["matching"]
    accept, margin = float(m["nav_mape_accept"]), float(m["ambiguity_margin"])
    master = dict(zip(schemes["code"].astype(str), schemes["name"], strict=True))
    out: list[Proposal] = []
    todo = rows[rows["status"].isin(["NEEDS_CONFIRMATION", "UNMATCHED"])] if len(rows) else rows
    for r in todo.to_dict("records"):
        cands = [c for c in _candidates(r) if str(c.get("code")) in master]
        if not cands:
            continue
        verified = [c for c in cands if c.get("mape") is not None and float(c["mape"]) < accept]
        pool = verified or cands
        pool.sort(key=lambda c: (float(c["mape"]) if c.get("mape") is not None else 9.0,
                                 -float(c.get("name_score") or 0), str(c["code"])))  # fmt: skip
        best = pool[0]
        tied = [c for c in verified if c.get("mape") is not None
                and float(c["mape"]) - float(verified[0]["mape"]) <= margin] if verified else []  # fmt: skip
        source, reason = (
            "deterministic",
            (
                f"NAV-verified (MAPE {float(best['mape']):.4f}), name score {best.get('name_score')}"
                if verified
                else f"best name score {best.get('name_score')}, not NAV-verified"
            ),
        )
        if len(tied) > 1 and provider is not None and provider.available():
            pick = _llm_tiebreak(provider, names.get(r["fund_key"]) if names else None, tied,
                                 identifiers)  # fmt: skip
            if pick is not None:
                best, source = tied[pick], "llm"
                reason = f"LLM chose among {len(tied)} NAV-verified candidates"
        elif len(tied) > 1:
            reason += f"; {len(tied)} candidates within the ambiguity margin"
        code = str(best["code"])
        if code not in master:  # pragma: no cover - filtered above
            continue
        out.append(Proposal("name_match", r["fund_key"], code, str(master[code]),
                            float(best["mape"]) if best.get("mape") is not None else None,
                            reason, source))  # fmt: skip
    return out


def _llm_tiebreak(provider: LLMProvider, fund_name: str | None, tied: list[dict[str, Any]],
                  identifiers: Any) -> int | None:  # fmt: skip
    options = [{"option": i, "scheme_name": c.get("scheme_name"), "plan": c.get("plan"),
                "option_type": c.get("option"), "nav_error_pct": round(float(c["mape"]) * 100, 3)}
               for i, c in enumerate(tied)]  # fmt: skip
    msg = {"role": "user", "content": "Fund as written by the user: " + str(fund_name or "?")
           + "\nCandidate schemes (JSON): " + to_json(options)
           + "\nReply with only the option number of the same scheme."}  # fmt: skip
    system = "Pick the candidate scheme that is the same fund. Reply with one integer only."
    try:
        assert_no_identifiers(to_json({"system": system, "messages": [msg]}), identifiers or ())
        resp = provider.complete(system, [msg], None)
    except (AIError, PrivacyViolation):
        return None
    text = resp.text.strip()
    return int(text) if text.isdigit() and int(text) < len(tied) else None


# ------------------------------------------------------------------- exit loads
EXIT_LOAD_PROMPT = (
    'Read the mutual-fund exit-load text. Reply with JSON only: {"tiers": [[days, rate], ...], '
    '"free_fraction": number, "free_basis": "units" | "investment" | null, '
    '"examples": ["short sentences that state the same rule in simple words, e.g. '
    "'1% if redeemed within 365 days'\"]}. Rates are decimals (1% = 0.01), periods in days. "
    "If the text cannot be expressed this way, reply {}."
)


def _rule_dict(rule: ExitLoadRule) -> dict[str, Any]:
    return {"tiers": [list(t) for t in rule.tiers], "free_fraction": rule.free_fraction,
            "free_basis": rule.free_basis}  # fmt: skip


def validate_rule(proposed: Mapping[str, Any]) -> ExitLoadRule | None:
    """The proposed rule if it round-trips through L5's parser, else None."""
    try:
        tiers = tuple(sorted((int(d), float(r)) for d, r in proposed["tiers"]))
        free = float(proposed.get("free_fraction") or 0.0)
        basis = proposed.get("free_basis")
        examples = [e for e in proposed.get("examples", []) if isinstance(e, str) and e.strip()]
    except (KeyError, TypeError, ValueError):
        return None
    if not tiers or not examples or any(d <= 0 or not 0 < r < 0.1 for d, r in tiers):
        return None
    want = {"tiers": [list(t) for t in tiers], "free_fraction": free, "free_basis": basis}
    for e in examples:
        got = parse_exit_load(e)
        if got is None or _rule_dict(got) != want:
            return None
    return ExitLoadRule(tiers, free, basis, examples[0])


def propose_exit_load_parses(unparsed: list[tuple[str, str]], provider: LLMProvider | None = None,
                             identifiers: Any = None) -> list[Proposal]:  # fmt: skip
    """``unparsed``: (fund_key, text) pairs L5 could not read."""
    if provider is None or not provider.available():
        return []
    out = []
    for fund_key, text in unparsed:
        msg = {"role": "user", "content": f"Exit-load text: {text}"}
        try:
            assert_no_identifiers(to_json({"system": EXIT_LOAD_PROMPT, "messages": [msg]}),
                                  identifiers or ())  # fmt: skip
            resp = provider.complete(EXIT_LOAD_PROMPT, [msg], None)
            proposed = json.loads(resp.text.strip().strip("`").removeprefix("json").strip() or "{}")
        except (AIError, PrivacyViolation, json.JSONDecodeError):
            continue
        rule = validate_rule(proposed) if isinstance(proposed, dict) and proposed else None
        if rule is None:
            continue
        out.append(Proposal("exit_load", fund_key, None, None, None,
                            f"round-trips through the L5 parser on {len(proposed['examples'])} "
                            f"example(s)", "llm", _rule_dict(rule)))  # fmt: skip
    return out


# --------------------------------------------------------------------- applying
def default_ai_overrides_path() -> Path:
    return PROJECT_ROOT / ai_settings()["ai"]["overrides_path"]


def apply_proposal(proposal: Proposal, overrides_path: str | Path | None = None) -> dict[str, Any]:
    """Record ``proposal`` as accepted (one entry keyed by its id; idempotent). Atomic write."""
    path = Path(overrides_path) if overrides_path else default_ai_overrides_path()
    data: dict[str, Any] = {}
    if path.is_file():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, UnicodeDecodeError):
            path.replace(path.with_suffix(path.suffix + ".bak"))
            data = {}
    entry = {**asdict(proposal), "decision": "accept"}
    pid = proposal.proposal_id
    if pid in data and {k: v for k, v in data[pid].items() if k != "at"} == entry:
        return data
    data[pid] = {**entry, "at": datetime.now().isoformat(timespec="seconds")}
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2, sort_keys=True)
    os.replace(tmp, path)
    return data
