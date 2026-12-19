"""L6 cleanup: proposals only; invented codes and non-round-tripping rules are dropped."""

from __future__ import annotations

import json

import pandas as pd

from ai.cleanup import (
    Proposal,
    apply_proposal,
    propose_exit_load_parses,
    propose_name_matches,
    validate_rule,
)
from tests.l6_helpers import FakeProvider

SCHEMES = pd.DataFrame({"code": ["100001", "100002", "100003"],
                        "name": ["Alpha Fund - Direct - Growth", "Alpha Fund - Regular - Growth",
                                 "Alpha Fund Direct IDCW"]})  # fmt: skip


def _row(key, status, cands):
    return {"fund_key": key, "status": status, "candidates": cands}


def _cand(code, mape, score=95, name=None):
    return {
        "code": code,
        "scheme_name": name or f"Scheme {code}",
        "plan": "Direct",
        "option": "Growth",
        "name_score": score,
        "mape": mape,
        "n_points": 5,
    }


def test_deterministic_pick_and_invented_code_dropped(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    rows = pd.DataFrame([
        _row("a__1", "NEEDS_CONFIRMATION", [_cand("100001", 0.001), _cand("100002", 0.02)]),
        _row("b__2", "UNMATCHED", [_cand("999999", 0.0001)]),  # not in the master
        _row("c__3", "MATCHED", [_cand("100001", 0.001)]),
        _row("d__4", "NEEDS_CONFIRMATION", [_cand("100003", None, 92), _cand("100002", None, 80)]),
        _row("e__5", "UNMATCHED", json.dumps([_cand("100002", 0.003)])),
        _row("f__6", "UNMATCHED", "not json"),
    ])  # fmt: skip
    props = propose_name_matches(rows, SCHEMES)
    got = {p.fund_key: (p.candidate_code, p.source) for p in props}
    assert got == {
        "a__1": ("100001", "deterministic"),
        "d__4": ("100003", "deterministic"),
        "e__5": ("100002", "deterministic"),
    }
    assert "NAV-verified" in props[0].reason and "not NAV-verified" in props[1].reason
    assert list(tmp_path.iterdir()) == []  # nothing written


def test_llm_only_breaks_ties_among_verified_candidates() -> None:
    rows = pd.DataFrame(
        [
            _row(
                "a__1",
                "NEEDS_CONFIRMATION",
                [
                    _cand("100001", 0.0010, name="Alpha Fund Direct Growth"),
                    _cand("100003", 0.0015, name="Alpha Fund Direct IDCW"),
                ],
            )
        ]
    )
    fake = FakeProvider(["1"])
    p = propose_name_matches(rows, SCHEMES, fake, names={"a__1": "Alpha Fund"})[0]
    assert p.candidate_code == "100003" and p.source == "llm"
    assert "100001" not in json.dumps(fake.calls[0]["messages"])  # options by index only
    assert propose_name_matches(rows, SCHEMES, FakeProvider(["7"]))[0].source == "deterministic"
    p2 = propose_name_matches(rows, SCHEMES)[0]
    assert "within the ambiguity margin" in p2.reason


def test_exit_load_rule_must_round_trip(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    good = {
        "tiers": [[365, 0.01]],
        "free_fraction": 0.0,
        "free_basis": None,
        "examples": ["1% if redeemed within 365 days", "1% if redeemed within 1 year"],
    }
    bad = {
        "tiers": [[365, 0.01]],
        "free_fraction": 0.0,
        "free_basis": None,
        "examples": ["2% if redeemed within 365 days"],
    }  # does not say the same rule
    fake = FakeProvider(
        [
            json.dumps(good),
            json.dumps(bad),
            "not json",
            "{}",
            "```json\n" + json.dumps(good) + "\n```",
        ]
    )
    texts = [("a__1", "t1"), ("b__2", "t2"), ("c__3", "t3"), ("d__4", "t4"), ("e__5", "t5")]
    props = propose_exit_load_parses(texts, fake)
    assert [p.fund_key for p in props] == ["a__1", "e__5"]
    assert props[0].rule == {"tiers": [[365, 0.01]], "free_fraction": 0.0, "free_basis": None}
    assert propose_exit_load_parses(texts, None) == []
    assert list(tmp_path.iterdir()) == []
    assert validate_rule({"tiers": [[365, 0.5]], "examples": ["50% within 1 year"]}) is None
    assert validate_rule({"tiers": "x"}) is None


def test_apply_writes_one_entry_and_is_idempotent(tmp_path) -> None:
    path = tmp_path / "ai_ov.json"
    p = Proposal("name_match", "a__1", "100001", "Alpha", 0.001, "r", "deterministic")
    first = apply_proposal(p, path)
    stamp = first[p.proposal_id]["at"]
    second = apply_proposal(p, path)
    data = json.loads(path.read_text(encoding="utf-8"))
    assert list(data) == [p.proposal_id] and second[p.proposal_id]["at"] == stamp
    assert data[p.proposal_id]["decision"] == "accept"
    path.write_text("{corrupt", encoding="utf-8")
    apply_proposal(p, path)
    assert (tmp_path / "ai_ov.json.bak").exists() and len(json.loads(path.read_text())) == 1
