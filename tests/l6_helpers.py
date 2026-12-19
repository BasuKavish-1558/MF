"""Helpers for the L6 tests: a scripted FakeProvider and the analysed L5 fixture."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from ai.provider import LLMProvider, LLMResponse
from analytics.run import analyze
from tests.fixtures.l5_fixture import TODAY, l5_model


class FakeProvider(LLMProvider):
    """Returns scripted responses in order and records every prompt it receives."""

    name = "fake"
    reason = "scripted test provider"

    def __init__(self, script: list[LLMResponse | str]) -> None:
        self.script = list(script)
        self.calls: list[dict[str, Any]] = []

    def available(self) -> bool:
        return True

    def complete(self, system: str, messages: list[dict[str, Any]],
                 tools: list[dict[str, Any]] | None = None) -> LLMResponse:  # fmt: skip
        self.calls.append({"system": system, "messages": messages, "tools": tools})
        if not self.script:
            return LLMResponse(text="")
        nxt = self.script.pop(0)
        return LLMResponse(text=nxt) if isinstance(nxt, str) else nxt


def tool_call(name: str, args: dict[str, Any], cid: str = "c1") -> LLMResponse:
    return LLMResponse(text="", tool_calls=[(name, args)], stop_reason="tool_use", call_ids=[cid])


def analysed(base: Path):
    """(bundle, model, result, conn) for the synthetic L5 fixture."""
    bundle, model, conn = l5_model(base)
    res = analyze(model, db=conn, cfg={"today": TODAY}, offline=True)
    return bundle, model, res, conn
