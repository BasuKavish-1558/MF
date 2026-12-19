"""L6 privacy: identifiers never reach a payload; the payload preview is the exact JSON."""

from __future__ import annotations

import json

import pytest

from ai.common import PrivacyViolation
from ai.facts import build_facts, display_names, facts_index
from ai.privacy import (
    assert_no_identifiers,
    find_identifiers,
    identifier_list,
    preview_payload,
    redact_names,
    to_json,
)
from ai.tools import TOOL_NAMES, ToolContext, run_tool


def _fixture_identifiers(bundle, model) -> set[str]:
    """Every folio, URN and MF Code string written into the fixture workbook."""
    from tests.fixtures.l5_fixture import FUNDS

    out = set()
    for i, f in enumerate(FUNDS):
        out |= {f["folio"], f"URN{i:04d}", str(f["code"])}
    out |= set(model.holdings["fund_key"])
    return out


def test_payload_with_an_identifier_is_blocked(l6_fixture) -> None:
    _, model, res, _ = l6_fixture
    folio = model.holdings["folio"].iloc[0]
    for bad in ({"note": f"folio {folio}"}, {"k": model.holdings["fund_key"].iloc[0]},
                {"code": str(model.transactions["code_raw"].dropna().iloc[0])},
                {"u": "https://fake-login.example.com/alpha"}, {"p": "password: x"},
                {"k": "sk-" + "ant-abc"}):  # fmt: skip
        with pytest.raises(PrivacyViolation) as err:
            assert_no_identifiers(bad, res)
        assert folio not in str(err.value)  # the message gives a count only


def test_urn_is_blocked_when_in_the_identifier_list() -> None:
    with pytest.raises(PrivacyViolation):
        assert_no_identifiers('{"x":"URN0003"}', ["URN0003"])
    assert find_identifiers('{"v":120716.42,"w":91207165}', ["120716", "912071"]) == []
    assert find_identifiers('{"v":"120716"}', ["120716"]) == ["120716"]


def test_real_fixture_facts_hold_no_identifier(l6_fixture) -> None:
    bundle, model, res, _ = l6_fixture
    ids = _fixture_identifiers(bundle, model)
    assert len(ids) >= 27
    payload = to_json(build_facts(res, "full"))
    assert_no_identifiers(payload, res)
    for ident in ids:
        assert find_identifiers(payload, [ident]) == [], ident
    for secret in bundle["secrets"]:
        assert secret not in payload
    assert "2022-01-03" not in payload  # no transaction dates


def test_every_tool_result_is_free_of_identifiers(l6_fixture) -> None:
    bundle, model, res, _ = l6_fixture
    ctx = ToolContext(res)
    ids = _fixture_identifiers(bundle, model)
    args = {"filter_holdings": {}, "aggregate": {"by": "amc", "metric": "current_value"},
            "top_n": {"n": 20, "by": "xirr"}, "fund_detail": {"fund": "Echo"},
            "flags_list": {}, "benchmark_compare": {"fund": "Alpha"},
            "cost_leak_summary": {}, "cluster_summary": {}}  # fmt: skip
    assert set(args) == set(TOOL_NAMES)
    for name, a in args.items():
        out = to_json(run_tool(ctx, name, a))
        assert "error" not in json.loads(out), (name, out)
        for ident in ids:
            assert find_identifiers(out, [ident]) == [], (name, ident)


def test_preview_is_the_exact_payload(l6_fixture) -> None:
    *_, res, _ = l6_fixture
    facts = build_facts(res, "portfolio")
    assert json.loads(preview_payload(facts)) == json.loads(to_json(facts))
    assert "funds" not in facts and "funds" in build_facts(res, "full")
    with pytest.raises(ValueError):
        build_facts(res, "everything")
    assert facts_index({"a": [1, {"b": 2.5}], "c": None, "d": True}) == {1.0, 2.5}


def test_identifier_list_sources(l6_fixture) -> None:
    _, model, res, _ = l6_fixture
    assert identifier_list(model) == identifier_list(res) and identifier_list(None) == frozenset()
    assert identifier_list(["a1234"]) == {"a1234"}


def test_display_names_are_unique_and_redaction_only_shortens(l6_fixture) -> None:
    *_, res, _ = l6_fixture
    names = display_names(res.holdings)
    assert len(set(names.values())) == len(names)
    long = "X" * 80
    assert redact_names([long, "Short"]) == ["X" * 59 + "…", "Short"]
