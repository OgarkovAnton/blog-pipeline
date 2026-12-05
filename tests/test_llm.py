"""Tests for the DeepSeek client: cache, budget, degradation."""

from __future__ import annotations

import json

from pipeline.config import LLMConfig
from pipeline.llm import DeepSeekClient


def _transport(reply: dict, counter: list[int]):
    def transport(request, api_key, timeout):  # noqa: ANN001
        counter[0] += 1
        return {"choices": [{"message": {"content": json.dumps(reply)}}]}

    return transport


def _client(tmp_path, **overrides) -> DeepSeekClient:
    config = LLMConfig(**{**{"enabled": True}, **overrides})
    return DeepSeekClient(config, tmp_path / "llm", api_key="test-key")


def test_disabled_degrades(tmp_path) -> None:
    warnings: list[str] = []
    client = DeepSeekClient(
        LLMConfig(enabled=False), tmp_path / "llm", api_key="k", warn=warnings.append
    )
    result = client.complete_json("prompt")
    assert result.status == "degraded"
    assert result.data is None
    assert warnings and "выключен" in warnings[0]


def test_missing_key_degrades(tmp_path) -> None:
    warnings: list[str] = []
    client = DeepSeekClient(
        LLMConfig(enabled=True), tmp_path / "llm", api_key="", warn=warnings.append
    )
    result = client.complete_json("prompt")
    assert result.status == "degraded"
    assert any("ключ" in warning for warning in warnings)


def test_cached_response_is_reused(tmp_path) -> None:
    calls = [0]
    client = _client(tmp_path)
    client._transport = _transport({"answer": 1}, calls)  # noqa: SLF001
    first = client.complete_json("prompt")
    second = client.complete_json("prompt")
    assert first.status == "ok"
    assert second.status == "cached"
    assert calls[0] == 1
    assert second.data == {"answer": 1}


def test_budget_is_enforced(tmp_path) -> None:
    calls = [0]
    client = _client(tmp_path, max_calls_per_run=1)
    client._transport = _transport({"answer": 1}, calls)  # noqa: SLF001
    assert client.complete_json("one").status == "ok"
    degraded = client.complete_json("two")
    assert degraded.status == "degraded"
    assert "бюджет" in (degraded.reason or "")


def test_per_purpose_budget(tmp_path) -> None:
    calls = [0]
    client = _client(tmp_path)
    client._transport = _transport({"answer": 1}, calls)  # noqa: SLF001
    assert client.complete_json("one", purpose="duplicate_pick", max_calls=1).status == "ok"
    assert client.complete_json("two", purpose="duplicate_pick", max_calls=1).status == "degraded"
    assert client.complete_json("three", purpose="other").status == "ok"


def test_invalid_json_degrades(tmp_path) -> None:
    client = _client(tmp_path)
    client._transport = lambda request, key, timeout: {
        "choices": [{"message": {"content": "не json"}}]
    }  # noqa: SLF001, E731
    result = client.complete_json("prompt")
    assert result.status == "degraded"
    assert "JSON" in (result.reason or "")
