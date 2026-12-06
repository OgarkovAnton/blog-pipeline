"""LLM layer: DeepSeek client with cache, budget and offline degradation (shared.md §9).

Only text ever leaves the machine; audio/video never does.
"""

from __future__ import annotations

from pipeline.llm.client import DeepSeekClient, LLMResult

__all__ = ["DeepSeekClient", "LLMResult"]
