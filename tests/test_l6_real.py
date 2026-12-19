"""Opt-in L6 acceptance on the user's REAL workbook (cache-backed, offline, provider disabled).

Skipped unless ``MF_REAL_WORKBOOK`` points to a workbook outside the repo and the NAV cache
holds history. Nothing from the workbook is printed: identifier columns (folio, URN, MF Code,
credential columns) are read into memory only to prove that no LLM payload carries them.

Checks: (1) the provider is disabled and says why; (2) template answers come from L5 figures;
(3) the summary has every section and its flagged-fund and open-issue counts match L5 / L2;
(4) clustering covers >= 40 funds with a silhouette and non-empty labels; (5) name-match
proposals are printed and the overrides files are untouched; (6) the full payload carries no
identifier from the workbook; (7) cluster + summary take < 10 s; (8, 9) real LLM Q&A and
summary only with an API key and ``MF_ONLINE=1``.
"""

from __future__ import annotations

import hashlib
import os
import re
import time
from pathlib import Path
from typing import Any

import openpyxl
import pandas as pd
import pytest

from ai.cleanup import propose_name_matches
from ai.clustering import cluster_funds
from ai.common import DISCLAIMER
from ai.facts import build_facts, display_names
from ai.privacy import find_identifiers, preview_payload
from ai.provider import KEY_ENV, DisabledProvider, get_provider
from ai.qa import answer_question
from ai.summary import SECTIONS, TITLES, monthly_summary
from ai.tools import ToolContext
from analytics.run import analyze
from core.model import build_portfolio
from core.utils import PROJECT_ROOT, fmt_inr, fmt_pct, load_config
from ingest.pipeline import ingest
from quality.run import validate
from refdata import http
from refdata.db import connect
from refdata.matcher import match_all
from refdata.queries import queries_from_frames

_ENV = os.environ.get("MF_REAL_WORKBOOK", "")
_PATH = Path(_ENV).resolve() if _ENV else None
_OUTSIDE = _PATH is not None and PROJECT_ROOT.resolve() not in _PATH.parents
CREDENTIAL_HEADER = re.compile(r"url|user\s*id|login|password|pin|otp", re.IGNORECASE)
IDENT_HEADER = re.compile(r"^(folio|urn|mf code)", re.IGNORECASE)
_ONLINE = os.environ.get("MF_ONLINE") == "1" and bool(os.environ.get(KEY_ENV))

pytestmark = pytest.mark.skipif(
    not (_PATH and _PATH.is_file() and _OUTSIDE),
    reason="set MF_REAL_WORKBOOK to a workbook outside the repo to run",
)


def _sha(path: Path) -> str | None:
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None


@pytest.fixture(scope="module")
def real(tmp_path_factory: pytest.TempPathFactory) -> Any:
    assert _PATH is not None
    http.set_offline(True)
    conn = connect()
    ov = tmp_path_factory.mktemp("ov") / "ov.json"
    try:
        if conn.execute("SELECT COUNT(*) FROM nav_history").fetchone()[0] == 0:
            pytest.skip("NAV cache is empty; run L3 online first")
        val = validate(ingest(_PATH), ov)
        queries = queries_from_frames(val.clean_transactions, val.funds_meta, val.links)
        matches = match_all(queries, conn)
        model = build_portfolio(val, matches, db=conn, as_on="latest", offline=True)
        res = analyze(model, db=conn, offline=True)
        yield {"val": val, "matches": matches, "model": model, "res": res, "conn": conn,
               "ov": ov}  # fmt: skip
    finally:
        http.set_offline(False)
        conn.close()


def _workbook_identifiers() -> set[str]:
    """Folio / URN / MF Code / credential cell values, in memory only (never printed)."""
    out: set[str] = set()
    wb = openpyxl.load_workbook(_PATH, read_only=True, data_only=True)
    try:
        for ws in wb.worksheets:
            rows = list(ws.iter_rows(values_only=True))
            for h in range(min(3, len(rows))):
                for c, head in enumerate(rows[h]):
                    if not isinstance(head, str):
                        continue
                    if not (IDENT_HEADER.search(head.strip()) or CREDENTIAL_HEADER.search(head)):
                        continue
                    for row in rows[h + 1 :]:
                        v = row[c] if c < len(row) else None
                        if v is None:
                            continue
                        s = str(int(v)) if isinstance(v, float) and v.is_integer() else str(v)
                        s = s.strip()
                        if len(s) >= 4:
                            out.add(s)
    finally:
        wb.close()
    return out


def test_1_provider_disabled_with_a_reason() -> None:
    assert load_config("settings")["ai"]["provider"] == "disabled"
    p = get_provider()
    assert isinstance(p, DisabledProvider) and "disabled" in p.reason


def test_2_template_answers_match_l5(real) -> None:
    res = real["res"]
    p = res.portfolio
    ask = lambda q: answer_question(q, res, DisabledProvider())
    xirr = ask("portfolio XIRR")
    assert xirr.source == "disabled" and fmt_pct(p["xirr"]) in xirr.text
    leak = ask("total cost leak")
    assert leak.source == "disabled" and fmt_inr(round(p["cost_leak_total"], 2)) in leak.text
    loss = ask("which funds are losing money?")
    n_loss = int((res.flags["code"] == "LOSS_MAKING").sum())
    assert loss.source == "disabled" and loss.text.startswith(f"{n_loss} active")
    top = ask("top 5 by XIRR")
    assert top.source == "disabled" and top.text.count("(") == 5


def test_3_summary_sections_and_counts(real) -> None:
    res, val = real["res"], real["val"]
    s = monthly_summary(res, DisabledProvider(), open_issues=len(val.pending))
    assert set(s.sections) == set(SECTIONS) and s.text.endswith(DISCLAIMER)
    assert all(TITLES[k] in s.text for k in SECTIONS)
    flagged = res.flags["fund_key"].dropna().nunique()
    assert f"{flagged} funds carry at least one flag" in s.sections["what_changed"]
    assert f"Open data issues: {len(val.pending)}." in s.sections["data_quality"]


def test_4_clustering_covers_the_portfolio(real) -> None:
    cr = cluster_funds(real["res"])
    assert len(cr.labels) >= 40, (len(cr.labels), len(cr.excluded))
    assert cr.silhouette is not None and all(v.strip() for v in cr.labels.values())
    print(f"\nclusters={cr.n_clusters} silhouette={cr.silhouette:.3f} "
          f"clustered={len(cr.labels)} excluded={len(cr.excluded)}")  # fmt: skip


def test_5_name_match_proposals_never_write(real) -> None:
    ai_ov = PROJECT_ROOT / "data" / "ai_overrides.json"
    l2_ov = PROJECT_ROOT / "data" / "overrides.json"
    before = (_sha(real["ov"]), _sha(ai_ov), _sha(l2_ov))
    rows = real["matches"][real["matches"]["status"] == "NEEDS_CONFIRMATION"]
    schemes = pd.read_sql_query("SELECT code, name FROM schemes", real["conn"])
    names = display_names(real["res"].holdings)
    props = propose_name_matches(rows, schemes, None, None, names, real["res"])
    print(f"\nNEEDS_CONFIRMATION={len(rows)} proposals={len(props)}")
    for p in props:
        print(f"  {names.get(p.fund_key, '?')[:50]} -> {p.candidate_name} ({p.reason})")
    assert all(p.candidate_code in set(schemes["code"]) for p in props)
    assert (_sha(real["ov"]), _sha(ai_ov), _sha(l2_ov)) == before


def test_6_payload_has_no_workbook_identifiers(real) -> None:
    res = real["res"]
    payload = preview_payload(build_facts(res, "full"))
    assert find_identifiers(payload, res) == []
    idents = _workbook_identifiers()
    assert idents, "expected identifier columns in the workbook"
    leaked = [
        i for i in idents if re.search(r"(?<![\w.])" + re.escape(i) + r"(?![\w]|\.\d)", payload)
    ]
    assert leaked == [], f"{len(leaked)} identifier value(s) in the payload"
    print(f"\npayload bytes={len(payload.encode('utf-8'))} identifiers scanned={len(idents)}")


def test_7_cluster_and_summary_are_fast(real) -> None:
    started = time.perf_counter()
    cluster_funds(real["res"])
    monthly_summary(real["res"], DisabledProvider(), open_issues=len(real["val"].pending))
    elapsed = time.perf_counter() - started
    print(f"\ncluster+summary {elapsed:.2f}s")
    assert elapsed < 10


@pytest.mark.skipif(not _ONLINE, reason="needs an API key and MF_ONLINE=1")
def test_8_real_llm_qa(real) -> None:
    provider = get_provider({"ai": {"provider": "claude"}})
    res = real["res"]
    a = answer_question("Which 3 funds have the highest XIRR?", res, provider,
                        ctx=ToolContext(res))  # fmt: skip
    assert a.source in ("llm", "fallback") and a.text
    if a.source == "llm":
        assert a.verified


@pytest.mark.skipif(not _ONLINE, reason="needs an API key and MF_ONLINE=1")
def test_9_real_llm_summary(real) -> None:
    provider = get_provider({"ai": {"provider": "claude"}})
    s = monthly_summary(real["res"], provider, open_issues=len(real["val"].pending))
    assert s.text.endswith(DISCLAIMER) and s.source in ("llm", "fallback")
