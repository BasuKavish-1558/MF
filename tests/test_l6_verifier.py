"""L6 number verifier: only fact-derived numbers pass (property-tested)."""

from __future__ import annotations

import random

import pytest

from ai.verify import matches_fact, numbers_in, unverified_numbers, verify_text

FACTS = {134160.86, 14.07, 5.0, 12.19, -583.53, 8279.65}


@pytest.mark.parametrize("text", [
    "The fund is worth ₹1,34,160.86.", "XIRR is 14.07%.", "XIRR is 0.1407.",
    "About 14.1% a year.", "It is worth Rs 1.34 lakh.", "A loss of ₹583.53.",
    "Top 5 funds by XIRR.", "As on 2025-03-03 in FY 2024-25 (since 2019).",
    "1. Alpha fund\n2. Beta fund", "Cost leak ₹8,280 so far.",
])  # fmt: skip
def test_fact_numbers_pass(text) -> None:
    assert verify_text(text, FACTS, 0.005), unverified_numbers(text, FACTS)


@pytest.mark.parametrize("text", [
    "XIRR is 15.2%.", "The fund is worth ₹1,50,000.", "It is worth Rs 2.1 lakh.",
    "7 funds are losing money.", "Cost leak ₹9,000.", "XIRR is 0.152.",
])  # fmt: skip
def test_invented_numbers_fail(text) -> None:
    assert not verify_text(text, FACTS, 0.005)


def test_tolerance_edges_and_names() -> None:
    assert matches_fact(14.07 * 1.0049, [14.07], 0.005)
    assert not matches_fact(14.07 * 1.006, [14.07], 0.005)
    assert numbers_in("Nifty 50 Index Fund gained 12.19%", ["Nifty 50 Index Fund"]) == [12.19]
    assert numbers_in("₹1.5 crore and 2k") == [1.5e7, 2000.0]


def test_property_random_facts_never_accept_an_outside_number() -> None:
    tol = 0.005
    for seed in range(200):
        rng = random.Random(seed)
        facts = {round(rng.uniform(-1e7, 1e7) * rng.choice([1, 1e-3, 1e-5]), 2)
                 for _ in range(rng.randint(1, 30))}  # fmt: skip
        facts = {f for f in facts if f != 0}
        for _ in range(20):
            x = round(rng.uniform(-2e7, 2e7) * rng.choice([1, 1e-3, 1e-5]), 2)
            if abs(x) < 0.01:
                continue
            variants = [g for f in facts for g in (f, f * 100, f / 100)]
            near = any(abs(abs(x) - abs(v)) <= max(2 * tol * abs(v), 0.01) for v in variants)
            if near:
                continue  # inside the tolerance band
            assert not matches_fact(x, facts, tol), (seed, x)
            assert not verify_text(f"value {x}", facts, tol), (seed, x)
