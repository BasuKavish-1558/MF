"""L6 tool safety: validated arguments, whitelisted dimensions, capped rows, no identifiers."""

from __future__ import annotations

import pytest

from ai.tools import (
    AGG_DIMS,
    MAX_ROWS,
    TOOL_NAMES,
    TOOL_SCHEMAS,
    ToolContext,
    run_tool,
    validate_args,
)


@pytest.fixture(scope="module")
def ctx(l6_fixture):
    return ToolContext(l6_fixture[2])


def test_schemas_are_closed() -> None:
    assert len(TOOL_NAMES) == 8
    for t in TOOL_SCHEMAS:
        assert t["input_schema"]["additionalProperties"] is False
        assert set(t) == {"name", "description", "input_schema"}


@pytest.mark.parametrize("tool, args, msg", [
    ("aggregate", {"by": "folio", "metric": "current_value"}, "must be one of"),
    ("aggregate", {"by": "fund_key", "metric": "current_value"}, "must be one of"),
    ("aggregate", {"by": "amc", "metric": "units"}, "must be one of"),
    ("aggregate", {"by": "amc"}, "missing"),
    ("top_n", {"n": 0, "by": "xirr"}, "between"),
    ("top_n", {"n": 21, "by": "xirr"}, "between"),
    ("top_n", {"n": "5", "by": "xirr"}, "integer"),
    ("top_n", {"n": True, "by": "xirr"}, "integer"),
    ("top_n", {"n": 5, "by": "xirr", "ascending": "yes"}, "true or false"),
    ("top_n", {"n": 5, "by": "xirr", "sql": "1"}, "unknown argument"),
    ("filter_holdings", {"filter": {"folio": "1"}}, "unknown argument"),
    ("filter_holdings", {"filter": {"profit": "maybe"}}, "must be one of"),
    ("filter_holdings", {"filter": {"xirr_min": "high"}}, "number"),
    ("filter_holdings", {"filter": {"amc": []}}, "string or a list"),
    ("filter_holdings", {"filter": "everything"}, "object"),
    ("fund_detail", {"fund": ""}, "non-empty"),
    ("fund_detail", {}, "missing"),
    ("flags_list", [], "object"),
])  # fmt: skip
def test_bad_arguments_are_error_results(ctx, tool, args, msg) -> None:
    out = run_tool(ctx, tool, args)
    assert set(out) == {"error"} and msg in out["error"]


def test_unknown_tool_and_validate_args() -> None:
    assert "unknown tool" in run_tool(None, "eval", {"code": "1"})["error"]
    assert validate_args("cost_leak_summary", None) == {}


def test_aggregate_conserves_and_covers_dimensions(ctx) -> None:
    total = float(ctx.res.holdings["current_value"].sum())
    for dim in AGG_DIMS:
        out = run_tool(ctx, "aggregate", {"by": dim, "metric": "current_value"})
        assert "error" not in out, dim
        assert sum(r["current_value"] for r in out["rows"]) == pytest.approx(total, abs=0.1)
    w = run_tool(ctx, "aggregate", {"by": "plan", "metric": "weight"})
    assert sum(r["weight_pct"] for r in w["rows"]) == pytest.approx(100.0, abs=0.05)
    x = run_tool(ctx, "aggregate", {"by": "plan", "metric": "xirr", "filter": {"plan": "Regular"}})
    assert [r["group"] for r in x["rows"]] == ["Regular"]
    assert run_tool(ctx, "aggregate", {"by": "amc", "metric": "invested",
                                       "filter": {"text": "zzz"}})["rows"] == []  # fmt: skip


def test_filters_top_n_detail_and_flags(ctx, l6_fixture) -> None:
    bundle = l6_fixture[0]
    names = ctx.names
    loss = run_tool(ctx, "filter_holdings", {"filter": {"profit": "loss"}})
    assert [r["name"] for r in loss["rows"]] == [names[bundle["keys"]["loss"]]]
    hi = run_tool(ctx, "filter_holdings", {"filter": {"xirr_min": 12.4}})
    assert all(r["xirr_pct"] >= 12.4 for r in hi["rows"])
    top = run_tool(ctx, "top_n", {"n": 3, "by": "current_value"})
    vals = [r["value"] for r in top["rows"]]
    assert vals == sorted(vals, reverse=True) and len(vals) == 3
    low = run_tool(ctx, "top_n", {"n": 1, "by": "total_gain", "ascending": True})
    assert low["rows"][0]["name"] == names[bundle["keys"]["loss"]]
    d = run_tool(ctx, "fund_detail", {"fund": "Charlie"})
    assert d["tax_class"] == "equity" and d["elss"] is True and "ELSS_LOCKED" in d["flags"]
    assert "error" in run_tool(ctx, "fund_detail", {"fund": "Fund"})  # ambiguous
    assert "error" in run_tool(ctx, "benchmark_compare", {"fund": "nothing like this"})
    f = run_tool(ctx, "flags_list", {"code": "regular_plan"})
    assert [r["code"] for r in f["rows"]] == ["REGULAR_PLAN"]
    assert run_tool(ctx, "benchmark_compare", {"fund": "portfolio"})["portfolio_xirr_pct"] > 0
    assert run_tool(ctx, "cost_leak_summary", {})["regular_plans"] == 1
    cs = run_tool(ctx, "cluster_summary", {})
    assert cs["n_clusters"] >= 2 and sum(len(r["funds"]) for r in cs["rows"]) == 8


def test_rows_are_capped(ctx, monkeypatch) -> None:
    from ai import tools

    monkeypatch.setattr(tools, "MAX_ROWS", 2)
    out = run_tool(ctx, "filter_holdings", {})
    assert len(out["rows"]) == 2 and out["truncated"] and out["n_rows"] == 9
    assert MAX_ROWS == 50


def test_no_tool_returns_keys_or_folios(ctx, l6_fixture) -> None:
    _, model, _, _ = l6_fixture
    keys = set(model.holdings["fund_key"])
    folios = {str(f) for f in model.holdings["folio"]}
    from ai.privacy import to_json

    for name in TOOL_NAMES:
        args = {
            "aggregate": {"by": "amc", "metric": "total_gain"},
            "top_n": {"n": 20, "by": "xirr"},
            "fund_detail": {"fund": "Echo"},
            "benchmark_compare": {"fund": "Echo"},
        }.get(name, {})
        text = to_json(run_tool(ctx, name, args))
        assert not any(k in text for k in keys)
        assert not any(f'"{f}"' in text for f in folios)
