"""L6 end to end on the synthetic fixture: disabled provider, fake provider, and the CLI."""

from __future__ import annotations

import json

import pytest

from ai.clustering import cluster_funds
from ai.common import DISCLAIMER
from ai.facts import build_facts
from ai.privacy import find_identifiers, preview_payload, to_json
from ai.provider import KEY_ENV, DisabledProvider, get_provider
from ai.qa import TEMPLATES, answer_question
from ai.summary import monthly_summary
from ai.tools import ToolContext
from refdata.db import connect
from tests.l6_helpers import FakeProvider, tool_call

FAKE_KEY = "test-key-not-real-e2e-424242"


def test_end_to_end_with_the_disabled_provider(l6_fixture) -> None:
    bundle, _, res, _ = l6_fixture
    provider = get_provider(env={})
    assert isinstance(provider, DisabledProvider)
    ctx = ToolContext(res, cluster_funds(res))
    answers = [answer_question(q, res, provider, ctx=ctx) for q in TEMPLATES]
    assert all(a.source == "disabled" and a.verified for a in answers)
    s = monthly_summary(res, provider, open_issues=0)
    assert s.text.endswith(DISCLAIMER)
    payload = preview_payload(build_facts(res, "full"))
    assert find_identifiers(payload, res) == []
    everything = " ".join([payload, s.text, *(a.text for a in answers)])
    for secret in bundle["secrets"]:
        assert secret not in everything


def test_end_to_end_with_a_fake_provider(l6_fixture) -> None:
    _, model, res, _ = l6_fixture
    fake = FakeProvider([
        tool_call("filter_holdings", {"filter": {"profit": "loss"}}),
        "One fund is losing money.",
    ])  # fmt: skip
    a = answer_question("which funds are losing money?", res, fake)
    assert a.source == "llm" and a.verified
    value = round(res.portfolio["current_value"], 2)
    s = monthly_summary(res, FakeProvider([f"Value {value}."]))
    assert s.source == "llm" and s.verified
    sent = json.dumps([c["messages"] for c in fake.calls], default=str)
    for key in model.holdings["fund_key"]:
        assert key not in sent
    assert to_json({"b": 1, "a": 2}) == '{"a":2,"b":1}'


def test_l6_cli_on_the_fixture(l6_fixture, tmp_path, monkeypatch, capsys) -> None:
    from scripts import inspect as cli

    bundle, model, *_ = l6_fixture
    monkeypatch.setattr(cli, "connect", lambda: connect(bundle["db_path"]))
    monkeypatch.setattr(cli, "match_all", lambda queries, conn: bundle["matches"])
    monkeypatch.setenv(KEY_ENV, FAKE_KEY)
    ov = tmp_path / "ov.json"
    base = ["l6", str(bundle["path"]), "--offline", "--as-on", "sheet", "--overrides", str(ov)]
    assert cli.main(base) == 0
    out = capsys.readouterr().out
    assert "== L6 AI ==" in out and "Provider     : disabled" in out and "Clusters     :" in out
    runs = [
        ["--ask", "which funds are losing money?"],
        ["--ask", "top 5 by XIRR"],
        ["--summary"],
        ["--summary", "2025-02"],
        ["--cluster"],
        ["--cleanup"],
        ["--preview-payload"],
    ]
    for extra in runs:
        assert cli.main(base + extra) == 0, extra
    out = capsys.readouterr().out
    assert "source=disabled" in out and "Monthly summary 2025-02" in out
    assert "Cleanup proposals" in out and "none applied" in out
    assert "Payload preview (" in out and DISCLAIMER in out
    assert not ov.exists() or json.loads(ov.read_text(encoding="utf-8")) is not None
    for secret in [*bundle["secrets"], FAKE_KEY, *map(str, model.holdings["folio"])]:
        assert secret not in out
    assert cli.main([*base, "--csv", str(tmp_path / "csv"), "--summary"]) == 0
    assert (tmp_path / "csv" / "clusters.csv").is_file()
    assert (tmp_path / "csv" / "summary.csv").is_file()
    assert FAKE_KEY not in (tmp_path / "csv" / "summary.csv").read_text(encoding="utf-8")
    assert cli.main([*base, "--csv", str(cli.PROJECT_ROOT / "ai_out")]) == 2
    assert not (cli.PROJECT_ROOT / "ai_out").exists()
    assert cli.main([*base, "--as-on", "nonsense"]) == 2
    capsys.readouterr()


def test_l6_cli_claude_selected_but_no_call_made(l6_fixture, monkeypatch, capsys) -> None:
    """With a key and provider=claude the status says ready; the key never reaches output."""
    import anthropic

    from scripts import inspect as cli

    bundle, *_ = l6_fixture

    class NoNetwork:
        def __init__(self, **kwargs) -> None:
            self.messages = self

        def create(self, **kwargs):
            raise AssertionError("no API call in tests")

    monkeypatch.setattr(anthropic, "Anthropic", NoNetwork)
    monkeypatch.setattr(cli, "connect", lambda: connect(bundle["db_path"]))
    monkeypatch.setattr(cli, "match_all", lambda queries, conn: bundle["matches"])
    monkeypatch.setenv(KEY_ENV, FAKE_KEY)
    args = ["l6", str(bundle["path"]), "--offline", "--provider", "claude"]
    assert cli.main(args) == 0
    out = capsys.readouterr().out
    assert "Provider     : claude (Claude provider ready.)" in out
    assert FAKE_KEY not in out


@pytest.mark.parametrize("scope", ["portfolio", "full"])
def test_fact_scopes_are_identifier_free(l6_fixture, scope) -> None:
    *_, res, _ = l6_fixture
    assert find_identifiers(to_json(build_facts(res, scope)), res) == []
