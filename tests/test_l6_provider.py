"""L6 provider selection: disabled by default, Claude only with a key; no network, no key leak."""

from __future__ import annotations

import logging
from types import SimpleNamespace
from typing import ClassVar

import pytest

from ai import provider as prov
from ai.common import AIDisabledError, AIProviderError
from ai.provider import KEY_ENV, ClaudeProvider, DisabledProvider, LLMResponse, get_provider

FAKE_KEY = "test-key-not-real-0123456789"


class _FakeMessages:
    def __init__(self, reply=None, error=None) -> None:
        self.reply, self.error, self.kwargs = reply, error, None

    def create(self, **kwargs):
        self.kwargs = kwargs
        if self.error is not None:
            raise self.error
        return self.reply


class _FakeClient:
    instances: ClassVar[list] = []

    def __init__(self, api_key=None, timeout=None, max_retries=None) -> None:
        self.timeout = timeout
        self.messages = _FakeMessages()
        _FakeClient.instances.append(self)


@pytest.fixture
def fake_sdk(monkeypatch):
    import anthropic

    _FakeClient.instances = []
    monkeypatch.setattr(anthropic, "Anthropic", _FakeClient)
    return _FakeClient


def test_no_key_gives_disabled() -> None:
    p = get_provider({"ai": {"provider": "claude"}}, env={})
    assert isinstance(p, DisabledProvider) and not p.available()
    assert KEY_ENV in p.reason and "not set" in p.reason


def test_key_but_provider_disabled_gives_disabled(fake_sdk) -> None:
    p = get_provider({"ai": {"provider": "disabled"}}, env={KEY_ENV: FAKE_KEY})
    assert isinstance(p, DisabledProvider) and "disabled" in p.reason
    assert fake_sdk.instances == []  # no client created
    assert get_provider(env={KEY_ENV: FAKE_KEY}).name == "disabled"  # default


def test_key_and_claude_creates_the_provider_without_network(fake_sdk, caplog) -> None:
    caplog.set_level(logging.DEBUG)
    p = get_provider({"ai": {"provider": "claude"}}, env={KEY_ENV: FAKE_KEY})
    assert isinstance(p, ClaudeProvider) and p.available()
    assert p.model == "claude-sonnet-5-5" and p.max_tokens == 1200
    assert len(fake_sdk.instances) == 1 and fake_sdk.instances[0].messages.kwargs is None
    assert fake_sdk.instances[0].timeout == 30
    for text in (repr(p), str(p), p.reason, caplog.text, repr(vars(p).get("model"))):
        assert FAKE_KEY not in text


def test_disabled_provider_raises() -> None:
    with pytest.raises(AIDisabledError):
        DisabledProvider().complete("s", [], None)
    assert "DisabledProvider" in repr(DisabledProvider())
    with pytest.raises(AIDisabledError):
        ClaudeProvider("m", env={}).complete("s", [], None)


def _reply():
    blocks = [
        SimpleNamespace(type="text", text="Hello"),
        SimpleNamespace(type="tool_use", name="top_n", input={"n": 3, "by": "xirr"}, id="t1"),
    ]
    return SimpleNamespace(
        content=blocks,
        stop_reason="tool_use",
        usage=SimpleNamespace(input_tokens=11, output_tokens=7),
    )


def test_complete_maps_the_sdk_response(fake_sdk) -> None:
    p = ClaudeProvider("claude-sonnet-5-5", env={KEY_ENV: FAKE_KEY})
    fake_sdk.instances[0].messages.reply = _reply()
    out = p.complete("sys", [{"role": "user", "content": "q"}], [{"name": "top_n"}])
    assert isinstance(out, LLMResponse) and out.text == "Hello"
    assert out.tool_calls == [("top_n", {"n": 3, "by": "xirr"})] and out.call_ids == ["t1"]
    assert out.usage == {"input_tokens": 11, "output_tokens": 7} and out.stop_reason == "tool_use"
    sent = fake_sdk.instances[0].messages.kwargs
    assert sent["model"] == "claude-sonnet-5-5" and sent["system"] == "sys" and "tools" in sent
    assert "temperature" not in sent  # current models reject sampling parameters


def test_sdk_errors_never_carry_the_key(fake_sdk) -> None:
    import anthropic
    import httpx2

    p = ClaudeProvider("m", env={KEY_ENV: FAKE_KEY})
    req = httpx2.Request("POST", "https://api.anthropic.com/v1/messages")
    fake_sdk.instances[0].messages.error = anthropic.APIConnectionError(request=req)
    with pytest.raises(AIProviderError) as err:
        p.complete("s", [], None)
    assert FAKE_KEY not in str(err.value) and err.value.__cause__ is None
    resp = httpx2.Response(401, request=req)
    fake_sdk.instances[0].messages.error = anthropic.AuthenticationError(
        f"bad key {FAKE_KEY}", response=resp, body=None
    )
    with pytest.raises(AIProviderError) as err:
        p.complete("s", [], None)
    assert "401" in str(err.value) and FAKE_KEY not in str(err.value)


def test_dotenv_is_read_only_for_the_real_environment(tmp_path, monkeypatch) -> None:
    (tmp_path / ".env").write_text(f"{KEY_ENV}={FAKE_KEY}\n", encoding="utf-8")
    monkeypatch.setattr(prov, "PROJECT_ROOT", tmp_path)
    monkeypatch.delenv(KEY_ENV, raising=False)
    import os

    assert prov._read_key(os.environ) == FAKE_KEY
    assert prov._read_key({}) is None


def test_missing_sdk_gives_disabled_not_a_crash(monkeypatch) -> None:
    """Regression (L9): with ai.provider "claude" and a key set but the optional anthropic
    package not installed, get_provider raised ModuleNotFoundError (the AI page would crash).
    It now returns a DisabledProvider that says why; the key is not in the reason."""
    import sys

    monkeypatch.setitem(sys.modules, "anthropic", None)  # "import anthropic" -> ImportError
    p = get_provider({"ai": {"provider": "claude"}}, env={KEY_ENV: FAKE_KEY})
    assert isinstance(p, DisabledProvider) and not p.available()
    assert "anthropic package is not installed" in p.reason and FAKE_KEY not in p.reason
    with pytest.raises(AIDisabledError):
        p.complete("s", [], None)
