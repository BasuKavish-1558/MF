"""L7 sidebar filters: same FilterSpec semantics as L5, reset, and no re-analysis on change."""

from __future__ import annotations

from datetime import date

import pytest

from analytics.allocation import FilterSpec, apply_filters
from app.components import data as D
from app.components.filters import DEFAULTS, filter_holdings
from tests.l7_helpers import APP, app_test, no_exceptions

OVERVIEW = APP / "pages" / "1_Overview.py"


def _keys(df) -> set[str]:
    return set(df["fund_key"])


# The L5 cases (tests/test_l5_allocation.py) as sidebar values.
CASES = [
    ({"amc": ["Alpha"]}, FilterSpec(amc="alpha")),
    ({"sebi_category": "Large Cap Fund"}, FilterSpec(sebi_category=["Large Cap Fund"])),
    ({"plan": "Regular"}, FilterSpec(plan="Regular")),
    ({"account": "BM"}, FilterSpec(account="BM")),
    ({"status": "EXITED"}, FilterSpec(status="EXITED")),
    ({"profit": "Gain"}, FilterSpec(profit="gain")),
    ({"profit": "Loss"}, FilterSpec(profit="loss")),
    ({"text": "golf"}, FilterSpec(text="golf")),
    ({"amc": ["Alpha", "Echo"], "plan": "Direct"}, FilterSpec(amc=["alpha", "echo"], plan="Direct")),
]  # fmt: skip


@pytest.mark.parametrize("values, l5_spec", CASES)
def test_sidebar_values_build_the_l5_filter(l7_bundle, values, l5_spec) -> None:
    view = l7_bundle.view
    opts = D.filter_options(view)
    spec = D.spec_from_values({**DEFAULTS, **values}, opts)
    assert _keys(filter_holdings(view, spec)) == _keys(apply_filters(view, l5_spec))


def test_defaults_filter_nothing_and_ranges_map_to_decimals(l7_bundle) -> None:
    view = l7_bundle.view
    opts = D.filter_options(view)
    assert D.spec_from_values(dict(DEFAULTS), opts).is_empty()
    _lo, hi = opts["xirr_pct"]
    spec = D.spec_from_values({**DEFAULTS, "xirr_pct": (10.0, hi)}, opts)
    assert spec.xirr_min == pytest.approx(0.10) and spec.xirr_max is None
    got = filter_holdings(view, spec)
    assert _keys(got) == _keys(apply_filters(view, FilterSpec(xirr_min=0.10)))
    _first, last = opts["dates"]
    spec = D.spec_from_values({**DEFAULTS, "dates": (date(2025, 1, 1), last)}, opts)
    assert spec.date_from == date(2025, 1, 1) and spec.date_to is None
    assert _keys(filter_holdings(view, spec)) == _keys(
        apply_filters(view, FilterSpec(date_from=date(2025, 1, 1))))  # fmt: skip


def test_text_search_never_matches_the_folio(l7_bundle) -> None:
    view = l7_bundle.view
    folio = "".join(ch for ch in str(view["folio"].iloc[0]) if ch.isdigit())
    spec = D.spec_from_values({**DEFAULTS, "text": folio}, D.filter_options(view))
    assert filter_holdings(view, spec).empty


def _caption(at) -> str:
    return next(c.value for c in at.caption if c.value.startswith("Filtered:"))


def test_reset_restores_the_defaults(l7_env, l7_bundle) -> None:
    at = app_test(OVERVIEW, l7_env)
    at.run()
    full = _caption(at)
    assert full.startswith(f"Filtered: {len(l7_bundle.view)} of {len(l7_bundle.view)}")
    at.radio(key="_f_profit").set_value("Loss").run()
    at.selectbox(key="_f_plan").set_value("Direct").run()
    assert _caption(at) != full and not no_exceptions(at)
    assert at.session_state["filters"]["profit"] == "Loss"
    at.button(key="reset_filters").click().run()
    assert _caption(at) == full
    assert at.radio(key="_f_profit").value == "All" and at.selectbox(key="_f_plan").value == "All"


def test_changing_a_filter_does_not_rerun_the_analysis(l7_env, monkeypatch) -> None:
    from app.components import loader

    calls = {"build": 0, "analyze": 0, "ingest": 0}
    real_build, real_analyze, real_read = D.build_portfolio, D.analyze, D.read_source

    def spy(name, fn):
        def wrapped(*a, **k):
            calls[name] += 1
            return fn(*a, **k)

        return wrapped

    monkeypatch.setattr(D, "build_portfolio", spy("build", real_build))
    monkeypatch.setattr(D, "analyze", spy("analyze", real_analyze))
    monkeypatch.setattr(D, "read_source", spy("ingest", real_read))
    loader._bundle.clear()
    loader._ingested.clear()
    at = app_test(OVERVIEW, l7_env)
    at.run()
    assert calls == {"build": 1, "analyze": 1, "ingest": 1}
    for widget, value in (("_f_profit", "Gain"), ("_f_profit", "Loss"), ("_f_status", "ACTIVE")):
        (at.radio if widget == "_f_profit" else at.selectbox)(key=widget).set_value(value).run()
    at.text_input(key="_f_text").set_value("alpha").run()
    at.button(key="reset_filters").click().run()
    assert calls == {"build": 1, "analyze": 1, "ingest": 1}
    assert not no_exceptions(at)
