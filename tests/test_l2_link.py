"""L2 linking of summary rows to ledger holdings."""

from __future__ import annotations

from typing import Any

import pandas as pd

from ingest.pipeline import IngestResult
from quality.link import (
    LINK_COLUMNS,
    core_name,
    folio_digits,
    link_summary,
    name_score,
    plan_variant,
)
from tests.l2_helpers import meta, txn, txns


def _links(holdings: list[tuple[str, str]], summary: list[tuple[str, str]]) -> dict[int, str]:
    """{summary src_row: fund_key} for holdings [(name, folio)] and summary [(name, folio)]."""
    t = txns([txn(name=n, folio=f) for n, f in holdings])
    m = meta([{"name_raw": n, "folio": f, "src_row": 10 + i} for i, (n, f) in enumerate(summary)])
    df = link_summary(t, m)
    return dict(zip(df["summary_src_row"], df["fund_key"], strict=True))


def test_core_name_strips_notes_parentheses_and_noise() -> None:
    long = (
        "Axis India Manufacturing Fund Regular Growth Growth switched from Axis Bluechip Fund on "
        "28-Feb-24 after 38 SIPs - amount Rs 288455.01 (switch initiated n 25-Feb-24)"
    )
    assert core_name(long) == "axis india manufacturing"
    assert (
        core_name("quant Small Cap Fund (a Small Cap Fund)-Direct Growth Plan") == "quant small cap"
    )
    assert core_name(None) == ""


def test_plan_variant_and_folio_digits() -> None:
    assert plan_variant("X Fund - Direct Plan") == "direct"
    assert plan_variant("X Fund Regular Growth") == "regular"
    assert plan_variant("X Fund") is None
    assert folio_digits("9651543/82") == "965154382"
    assert folio_digits(None) == "" and folio_digits(float("nan")) == ""


def test_name_score() -> None:
    assert name_score("Axis Small Cap Fund", "AXIS SMALL CAP FUND - REGULAR GROWTH") == 100
    assert name_score("Fund", "Growth Plan") == 0  # nothing left after noise words


def test_fixture_links(result: IngestResult, expected: dict[str, Any]) -> None:
    df = link_summary(result.transactions, result.funds_meta)
    assert list(df.columns) == LINK_COLUMNS
    keys = {expected["funds"][label]["fund_key"] for label in expected["linked_holdings"]}
    assert set(df["fund_key"]) == keys
    by_key = dict(zip(df["fund_key"], df["summary_src_row"], strict=True))
    meta_rows = result.funds_meta.set_index("src_row")["name_raw"]
    # the summary sentence "... switched from Alpha Bluechip ..." links to Manufacturing
    mfg = by_key[expected["funds"]["alpha_manufacturing"]["fund_key"]]
    assert meta_rows[mfg].startswith("Alpha Manufacturing")
    blue = by_key[expected["funds"]["alpha_bluechip"]["fund_key"]]
    assert meta_rows[blue] == "Alpha Bluechip Fund"
    assert df["fund_house_match"].all()


def test_long_sentence_does_not_steal_the_fund_it_mentions() -> None:
    sentence = "Axis India Manufacturing Fund switched from Axis Bluechip Fund amount Rs 100"
    links = _links(
        [("Axis Bluechip Fund", "1"), ("Axis India Manufacturing Fund", "1")],
        [(sentence, "1"), ("Axis Bluechip Fund", "1")],
    )
    assert links == {10: "axis-india-manufacturing-fund__1", 11: "axis-bluechip-fund__1"}


def test_same_name_split_by_folio() -> None:
    links = _links(
        [
            ("Axis India Manufacturing", "701168584048"),
            ("Axis India Manufacturing", "373177957598"),
        ],
        [
            ("Axis India Manufacturing", "373177957598"),
            ("Axis India Manufacturing", "701168584048"),
        ],
    )
    assert links == {
        10: "axis-india-manufacturing__373177957598",
        11: "axis-india-manufacturing__701168584048",
    }


def test_name_wins_over_swapped_folios() -> None:
    links = _links(
        [
            ("DSP Healthcare Fund", "6407484"),
            ("DSP Nifty Top 10 Equal Weight Index Fund", "3949422"),
        ],
        [
            ("DSP Healthcare Fund", "3949422"),
            ("DSP Nifty Top 10 Equal Weight Index Fund", "6407484"),
        ],
    )
    assert links == {
        10: "dsp-healthcare-fund__6407484",
        11: "dsp-nifty-top-10-equal-weight-index-fund__3949422",
    }


def test_never_links_across_fund_houses_or_below_threshold() -> None:
    assert _links([("Nippon India Small Cap Fund", "5")], [("Quant Small Cap Fund", "5")]) == {}
    assert _links([("Axis Midcap Fund", "5")], [("Axis Bluechip Fund", "5")]) == {}


def test_subset_names_resolved_by_folio_and_plan() -> None:
    links = _links(
        [
            ("Motilal Oswal Large and Midcap Fund Regular", "1"),
            ("Motilal Oswal Midcap Fund Direct", "2"),
        ],
        [
            ("Motilal Oswal Midcap Fund Direct", "2"),
            ("Motilal Oswal Large and Midcap Fund Regular", "1"),
        ],
    )
    assert links == {
        10: "motilal-oswal-midcap-fund-direct__2",
        11: "motilal-oswal-large-and-midcap-fund-regular__1",
    }
    variant = _links(
        [("Franklin Multi Cap Fund Regular", "7"), ("Franklin Multi Cap Fund Direct", "8")],
        [("Franklin Multi Cap Fund Direct", ""), ("Franklin Multi Cap Fund Regular", "")],
    )
    assert variant == {
        10: "franklin-multi-cap-fund-direct__8",
        11: "franklin-multi-cap-fund-regular__7",
    }


def test_one_to_one() -> None:
    links = _links(
        [("Axis Small Cap Fund", "1")], [("Axis Small Cap", "1"), ("Axis Small Cap Fund", "9")]
    )
    assert links == {10: "axis-small-cap-fund__1"}


def test_empty_inputs() -> None:
    t = txns([txn()])
    assert link_summary(t, None).empty
    assert link_summary(t, meta([])).empty
    assert list(link_summary(t, None).columns) == LINK_COLUMNS
    assert link_summary(t, meta([{"name_raw": "Zeta Fund", "src_row": 3}])).empty
    assert isinstance(
        link_summary(t.iloc[0:0], meta([{"name_raw": "x", "src_row": 3}])), pd.DataFrame
    )
