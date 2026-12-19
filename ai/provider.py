"""LLM providers (L6). The app works fully with :class:`DisabledProvider` (the default).

The API key is read only from the environment variable named by ``KEY_ENV`` or a ``.env``
file in the project root. It is never logged, printed, stored or put in a repr or an error.
This is the only module that imports ``anthropic`` (guarded in tests/test_architecture.py).
"""

from __future__ import annotations

import os
from abc import ABC, abstractmethod
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from ai.common import AIDisabledError, AIProviderError, ai_settings
from core.utils import PROJECT_ROOT

KEY_ENV = "ANTHROPIC_API_KEY"


@dataclass(frozen=True)
class LLMResponse:
    text: str
    tool_calls: list[tuple[str, dict[str, Any]]] = field(default_factory=list)
    stop_reason: str = "end_turn"
    usage: dict[str, int] = field(default_factory=dict)  # input_tokens, output_tokens
    call_ids: list[str] = field(default_factory=list)  # one id per tool call
    assistant_content: Any = None  # what to send back as the assistant turn (provider format)


class LLMProvider(ABC):
    name = "abstract"
    reason = ""

    @abstractmethod
    def available(self) -> bool: ...

    @abstractmethod
    def complete(self, system: str, messages: list[dict[str, Any]],
                 tools: list[dict[str, Any]] | None = None) -> LLMResponse: ...  # fmt: skip


class DisabledProvider(LLMProvider):
    name = "disabled"

    def __init__(self, reason: str = "AI provider is disabled in settings (ai.provider).") -> None:
        self.reason = reason

    def available(self) -> bool:
        return False

    def complete(self, system: str, messages: list[dict[str, Any]],
                 tools: list[dict[str, Any]] | None = None) -> LLMResponse:  # fmt: skip
        raise AIDisabledError(self.reason)

    def __repr__(self) -> str:
        return f"DisabledProvider(reason={self.reason!r})"


def _read_key(env: Mapping[str, str]) -> str | None:
    key = (env.get(KEY_ENV) or "").strip()
    if key:
        return key
    dotenv = PROJECT_ROOT / ".env"
    if env is os.environ and dotenv.is_file():
        from dotenv import dotenv_values

        key = (dotenv_values(dotenv).get(KEY_ENV) or "").strip()
    return key or None


class ClaudeProvider(LLMProvider):
    """Claude through the official ``anthropic`` SDK (Messages API, manual tool loop).

    ``temperature`` is accepted for the record but not sent: current Claude models reject
    non-default sampling parameters. No client exists without a key.
    """

    name = "claude"

    def __init__(self, model: str, max_tokens: int = 1200, temperature: float = 0.0,
                 timeout_s: float = 30, env: Mapping[str, str] | None = None) -> None:  # fmt: skip
        self.model = model
        self.max_tokens = int(max_tokens)
        self.temperature = float(temperature)
        self.timeout_s = float(timeout_s)
        key = _read_key(os.environ if env is None else env)
        self._client = None
        self.reason = f"{KEY_ENV} is not set." if key is None else "Claude provider ready."
        if key is not None:
            import anthropic

            self._client = anthropic.Anthropic(api_key=key, timeout=self.timeout_s, max_retries=2)
        del key

    def available(self) -> bool:
        return self._client is not None

    def __repr__(self) -> str:
        return f"ClaudeProvider(model={self.model!r}, available={self.available()})"

    def complete(self, system: str, messages: list[dict[str, Any]],
                 tools: list[dict[str, Any]] | None = None) -> LLMResponse:  # fmt: skip
        if self._client is None:
            raise AIDisabledError(self.reason)
        import anthropic

        kwargs: dict[str, Any] = {"model": self.model, "max_tokens": self.max_tokens,
                                  "system": system, "messages": messages}  # fmt: skip
        if tools:
            kwargs["tools"] = tools
        try:
            resp = self._client.messages.create(**kwargs)
        except anthropic.APIStatusError as exc:
            raise AIProviderError(f"Claude API error (HTTP {exc.status_code}).") from None
        except anthropic.APIConnectionError:
            raise AIProviderError("Claude API unreachable (network or timeout).") from None
        texts, calls, ids = [], [], []
        for block in resp.content:
            if block.type == "text":
                texts.append(block.text)
            elif block.type == "tool_use":
                calls.append((block.name, dict(block.input or {})))
                ids.append(block.id)
        usage = {"input_tokens": int(resp.usage.input_tokens),
                 "output_tokens": int(resp.usage.output_tokens)}  # fmt: skip
        return LLMResponse(text="\n".join(texts).strip(), tool_calls=calls,
                           stop_reason=str(resp.stop_reason), usage=usage, call_ids=ids,
                           assistant_content=resp.content)  # fmt: skip


def get_provider(cfg: Mapping[str, Any] | None = None,
                 env: Mapping[str, str] | None = None) -> LLMProvider:  # fmt: skip
    """ClaudeProvider only when ``ai.provider == "claude"`` and a key exists; otherwise a
    DisabledProvider whose ``reason`` says why."""
    a = ai_settings(cfg)["ai"]
    env = os.environ if env is None else env
    wanted = str(a.get("provider") or "disabled").lower()
    if wanted != "claude":
        return DisabledProvider(f"AI provider is '{wanted}' in settings (ai.provider).")
    if _read_key(env) is None:
        return DisabledProvider(f"ai.provider is 'claude' but {KEY_ENV} is not set.")
    try:
        return ClaudeProvider(a["claude_model"], a["max_tokens"], a["temperature"],
                              a["timeout_s"], env=env)  # fmt: skip
    except ImportError:  # the optional SDK is not installed: AI stays off, the app runs
        return DisabledProvider("ai.provider is 'claude' but the anthropic package is not "
                                "installed (pip install -r requirements.txt).")  # fmt: skip
