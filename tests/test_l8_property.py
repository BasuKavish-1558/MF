"""L8 property test: 50 random filter specs on the fixture.

For each spec, three pages (rotating, so every page meets 15 specs) are exported to Excel and
PDF in memory. Invariants: nothing raises; the filter line counts the same funds as the app's
filter; fund tables hold exactly the filtered funds, and their Invested / Value / Gain totals
equal the L5 figures of those funds (within ₹0.01); group splits add up to the filtered funds
and the same figures; a filter that selects nothing carries the "No fund matches" note; no
dropped column or identifier in any table; the workbook loads without warnings with one sheet
per table and the row counts written; the PDF reads in strict mode; the same spec gives the
same tables twice.
"""

from __future__ import annotations

import random
from datetime import timedelta

import pandas as pd
import pytest

from analytics.allocation import FilterSpec
from app.components import data as D
from export import common as E
from export.excel import sheet_names, workbook_bytes
from export.pdf import pdf_bytes
from tests.l8_helpers import (
    NO_CHARTS,
    PAGE_IDS,
    build,
    first_fund,
    found,
    frame_text,
    identifiers,
    load_workbook_quiet,
    page_state,
    pdf_pages,
)

N_SPECS = 50
SEED = 20261216


def _values(view: pd.DataFrame, col: str) -> list[str]:
    return sorted({str(v) for v in view[col].dropna() if str(v).strip()})


def random_spec(rng: random.Random, view: pd.DataFrame) -> FilterSpec:
    """A random FilterSpec over the fixture's own values (often empty, sometimes nothing)."""

    def one(col: str, p: float = 0.25):
        vals = _values(view, col)
        return rng.choice(vals) if vals and rng.random() < p else None

    amcs = _values(view, "amc")
    amc = rng.sample(amcs, k=rng.randint(1, min(3, len(amcs)))) if rng.random() < 0.3 else None
    x = pd.to_numeric(view["xirr"], errors="coerce").dropna()
    xmin = xmax = None
    if rng.random() < 0.25 and len(x):
        lo, hi = float(x.min()), float(x.max())
        a, b = sorted(rng.uniform(lo - 0.02, hi + 0.02) for _ in range(2))
        xmin, xmax = (a if rng.random() < 0.7 else None), (b if rng.random() < 0.7 else None)
    d_from = d_to = None
    firsts = [d for d in view["first_date"] if d is not None and not pd.isna(d)]
    if rng.random() < 0.2 and firsts:
        start = min(firsts)
        d_from = start + timedelta(days=rng.randint(0, 900))
        d_to = d_from + timedelta(days=rng.randint(0, 900)) if rng.random() < 0.5 else None
    text = None
    r = rng.random()
    if r < 0.2:
        name = rng.choice(list(view["display_name"]))
        i = rng.randint(0, max(0, len(name) - 4))
        text = name[i : i + rng.randint(3, 8)]
    elif r < 0.25:
        text = rng.choice(["zz-no-such-fund", "₹", "  ", "fund"])
    return FilterSpec(amc=amc, user_category=one("user_category"),
                      sebi_category=one("sebi_category"), plan=one("plan"),
                      account=one("account"), mode=one("mode", 0.15), status=one("status"),
                      profit=rng.choice([None, None, "gain", "loss"]), xirr_min=xmin,
                      xirr_max=xmax, date_from=d_from, date_to=d_to, text=text)  # fmt: skip


def _specs(view: pd.DataFrame) -> list[FilterSpec]:
    rng = random.Random(SEED)
    return [random_spec(rng, view) for _ in range(N_SPECS)]


def _state(bundle, page: str, fv: pd.DataFrame) -> dict:
    state = page_state(bundle, page)
    if page == "fund_detail" and len(fv):
        state["fund_key"] = first_fund(bundle, fv["fund_key"])
    return state


def _close(a: float, b: float) -> bool:
    return abs(a - b) <= 1e-6 * max(1.0, abs(b))


MONEY = {"Invested": "invested_gross", "Value": "current_value", "Gain": "total_gain"}


def _rupees(s) -> float:
    return float(pd.to_numeric(pd.Series(s), errors="coerce").fillna(0).sum())


def _check_view(bundle, page: str, spec: FilterSpec, fv: pd.DataFrame, view, idents) -> None:
    n, total = len(fv), len(bundle.view)
    assert f"{n} of {total} funds" in view.filter_text
    for name, df in view.tables.items():
        assert not [c for c in df.columns if E.is_dropped_column(c)], (page, name)
        assert found(frame_text(df), idents) == [], (page, name)
    # the analytics figures of the filtered funds (L5 result), in rupees
    h = bundle.res.holdings[bundle.res.holdings["fund_key"].isin(set(fv["fund_key"]))]
    want = {col: _rupees(h[src]) for col, src in MONEY.items()}
    if page in ("overview", "explorer"):
        funds = view.tables["Funds"]
        assert len(funds) == n
        for col in MONEY:
            assert abs(_rupees(funds[col]) - want[col]) <= 0.01, (page, col)
        if page == "overview" and n:
            assert abs(view.kpis["Invested"] - want["Invested"]) <= 0.01
            assert abs(view.kpis["Current value"] - want["Value"]) <= 0.01
    if page == "allocation" and n:
        split = next(df for k, df in view.tables.items() if k.startswith("Split by"))
        assert int(split["Funds"].sum()) == n
        for col in MONEY:
            assert abs(_rupees(split[col]) - want[col]) <= 0.01, (page, col)
        if want["Value"] > 0:
            assert _close(float(split["Weight"].sum()), 1.0)
    if n == 0 and page != "home":
        assert "No fund matches this filter." in view.notes
    if page == "fund_detail" and n:
        assert bundle.names[_state(bundle, page, fv)["fund_key"]] in view.title


def _check_files(view) -> None:
    data = workbook_bytes(view, NO_CHARTS)
    wb, warns = load_workbook_quiet(data)
    assert warns == []
    names = sheet_names(view.tables)
    assert wb.sheetnames == ["README", "Summary", *names.values()]
    for table, df in view.tables.items():
        ws = wb[names[table]]
        rows = ws.max_row - 1 - (1 if view.totals.get(table) and len(df) else 0)
        assert rows == len(df), table
    pdf = pdf_bytes(view, NO_CHARTS)
    pages = pdf_pages(pdf)
    assert pdf[:5] == b"%PDF-" and "Filter:" in pages[0] and E.DISCLAIMER in pages[-1]


@pytest.mark.parametrize("i", range(N_SPECS))
def test_random_spec(l7_env, l7_bundle, i) -> None:
    spec = _specs(l7_bundle.view)[i]
    fv = D.filtered(l7_bundle.view, spec)
    idents = identifiers(l7_env, l7_bundle)
    pages = [PAGE_IDS[(3 * i + k) % len(PAGE_IDS)] for k in range(3)]
    for page in pages:
        state = _state(l7_bundle, page, fv)
        view = build(l7_bundle, page, spec, state)
        _check_view(l7_bundle, page, spec, fv, view, idents)
        _check_files(view)
        again = build(l7_bundle, page, spec, state)
        assert list(again.tables) == list(view.tables)
        for name in view.tables:
            pd.testing.assert_frame_equal(again.tables[name], view.tables[name])


def test_the_specs_cover_empty_and_full_results(l7_bundle) -> None:
    sizes = [len(D.filtered(l7_bundle.view, s)) for s in _specs(l7_bundle.view)]
    assert 0 in sizes and max(sizes) >= 5 and len(set(sizes)) >= 4
    pages = {PAGE_IDS[(3 * i + k) % len(PAGE_IDS)] for i in range(N_SPECS) for k in range(3)}
    assert pages == set(PAGE_IDS)
