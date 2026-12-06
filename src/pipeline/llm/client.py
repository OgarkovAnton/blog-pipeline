"""DeepSeek JSON client (spec: shared.md §9).

Guarantees:
- responses are cached by ``sha256(model + system + prompt + params)``, so a
  rerun produces the same decisions offline;
- the run-wide call budget (``llm.max_calls_per_run``, default 20) and a
  per-purpose budget (``duplicate_pick`` ≤ 10) are enforced;
- any failure (disabled, no key, HTTP error, budget) degrades to ``None`` and a
  warning — the pipeline keeps going on deterministic rules.
"""

from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from pipeline.config import LLMConfig
from pipeline.util import atomic_write_json, read_json, sha256_json, utc_now_iso

API_URL = "https://api.deepseek.com/chat/completions"
RETRY_STATUS = {429, 500, 502, 503, 504}
Transport = Callable[[dict[str, Any], str, float], dict[str, Any]]


@dataclass
class LLMResult:
    status: str  # "ok" | "cached" | "degraded"
    data: dict[str, Any] | None = None
    reason: str | None = None
    model: str | None = None
    calls_used: int = 0


@dataclass
class LLMStats:
    calls: int = 0
    cached: int = 0
    degraded: int = 0
    by_purpose: dict[str, int] = field(default_factory=dict)


class DeepSeekClient:
    def __init__(
        self,
        config: LLMConfig,
        cache_dir: Path,
        *,
        log: Callable[[str], None] | None = None,
        warn: Callable[[str], None] | None = None,
        transport: Transport | None = None,
        api_key: str | None = None,
        retry_max: int = 3,
        retry_backoff: float = 2.0,
    ) -> None:
        self.config = config
        self.cache_dir = Path(cache_dir)
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self._log = log or (lambda message: None)
        self._warn = warn or (lambda message: None)
        self._transport = transport or _http_transport
        self._api_key = api_key if api_key is not None else config.api_key
        self._retry_max = max(1, retry_max)
        self._retry_backoff = max(0.0, retry_backoff)
        self.stats = LLMStats()
        self._warned_offline = False

    # -- construction --------------------------------------------------

    @classmethod
    def from_context(cls, ctx: Any) -> DeepSeekClient:
        config: LLMConfig = ctx.config.llm
        return cls(
            config,
            ctx.path(".cache", "llm"),
            log=ctx.log,
            warn=ctx.warn,
            retry_max=int(getattr(ctx.config.retry, "max", 3)),
            retry_backoff=float(getattr(ctx.config.retry, "backoff_sec", 2.0)),
        )

    @property
    def available(self) -> bool:
        return bool(self.config.enabled and self._api_key)

    # -- main API ------------------------------------------------------

    def complete_json(
        self,
        prompt: str,
        *,
        system: str | None = None,
        purpose: str = "generic",
        model: str | None = None,
        max_calls: int | None = None,
        temperature: float | None = None,
        seed: int | None = None,
    ) -> LLMResult:
        if not self.config.enabled:
            return self._degrade("LLM выключен конфигом (llm.enabled: false)")
        if not self._api_key:
            return self._degrade(
                f"нет ключа {self.config.api_key_env} — работаем на детерминированных правилах"
            )

        model = model or self.config.model
        temperature = self.config.temperature if temperature is None else temperature
        seed = self.config.seed if seed is None else seed
        key = sha256_json(
            {
                "model": model,
                "system": system or "",
                "prompt": prompt,
                "temperature": temperature,
                "seed": seed,
                "format": "json_object",
            }
        )
        cache_path = self.cache_dir / f"{key}.json"
        if cache_path.is_file():
            try:
                cached = read_json(cache_path)
                self.stats.cached += 1
                self._log(f"LLM: ответ из кэша ({purpose})")
                return LLMResult(status="cached", data=cached.get("response"), model=model)
            except (OSError, ValueError):
                pass

        budget_error = self._check_budget(purpose, max_calls)
        if budget_error:
            return self._degrade(budget_error)

        request = {
            "model": model,
            "messages": [
                *([{"role": "system", "content": system}] if system else []),
                {"role": "user", "content": prompt},
            ],
            "temperature": temperature,
            "seed": seed,
            "response_format": {"type": "json_object"},
        }
        started = time.monotonic()
        payload = self._request_with_retry(request)
        elapsed = round(time.monotonic() - started, 3)
        if payload is None:
            return self._degrade(f"DeepSeek недоступен ({purpose})")
        try:
            content = payload["choices"][0]["message"]["content"]
            data = json.loads(content)
        except (KeyError, IndexError, TypeError, json.JSONDecodeError) as exc:
            return self._degrade(f"ответ LLM не в формате JSON ({purpose}): {exc}")
        if not isinstance(data, dict):
            return self._degrade(f"ответ LLM не объект ({purpose})")

        self.stats.calls += 1
        self.stats.by_purpose[purpose] = self.stats.by_purpose.get(purpose, 0) + 1
        atomic_write_json(
            cache_path,
            {
                "prompt_sha256": key,
                "model": model,
                "purpose": purpose,
                "created_at": utc_now_iso(),
                "elapsed_sec": elapsed,
                "response": data,
            },
        )
        self._log(f"LLM: вызов {purpose} ({elapsed} с, модель {model})")
        return LLMResult(status="ok", data=data, model=model, calls_used=1)

    # -- budget --------------------------------------------------------

    def _check_budget(self, purpose: str, max_calls: int | None) -> str | None:
        total = self.config.max_calls_per_run
        if self.stats.calls >= total:
            return f"исчерпан бюджет LLM ({total} вызовов) — дальше детерминированные правила"
        if max_calls is not None:
            used = self.stats.by_purpose.get(purpose, 0)
            if used >= max_calls:
                return f"исчерпан бюджет LLM для «{purpose}» ({max_calls} вызовов)"
        return None

    # -- transport -----------------------------------------------------

    def _request_with_retry(self, request: dict[str, Any]) -> dict[str, Any] | None:
        last_error = ""
        for attempt in range(1, self._retry_max + 1):
            try:
                response = self._transport(request, self._api_key or "", self.config.timeout_sec)
                return response
            except urllib.error.HTTPError as exc:
                last_error = f"HTTP {exc.code}"
                if exc.code not in RETRY_STATUS or attempt == self._retry_max:
                    break
            except (urllib.error.URLError, TimeoutError, OSError) as exc:
                last_error = str(exc)
            self._log(f"LLM: повтор {attempt}/{self._retry_max} после ошибки: {last_error}")
            time.sleep(self._retry_backoff * (2 ** (attempt - 1)))
        self._log(f"LLM: запрос не удался: {last_error}")
        return None

    # -- degradation ---------------------------------------------------

    def _degrade(self, reason: str) -> LLMResult:
        self.stats.degraded += 1
        if not self._warned_offline:
            self._warned_offline = True
            self._warn(f"LLM деградация: {reason}")
        return LLMResult(status="degraded", reason=reason)


def _http_transport(request: dict[str, Any], api_key: str, timeout: float) -> dict[str, Any]:
    body = json.dumps(request, ensure_ascii=False).encode("utf-8")
    http_request = urllib.request.Request(
        API_URL,
        data=body,
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {api_key}",
            "Accept": "application/json",
        },
        method="POST",
    )
    with urllib.request.urlopen(http_request, timeout=timeout) as response:  # noqa: S310 - fixed https URL
        return json.loads(response.read().decode("utf-8"))


def demo_key_present() -> bool:
    return bool(os.environ.get("DEEPSEEK_API_KEY", "").strip())
