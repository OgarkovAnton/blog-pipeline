"""Stage contract: JSON report, context and base class (spec: shared.md §5).

A stage is a deterministic module: it reads the run context (config, inputs,
upstream artifacts), writes artifacts inside ``work/<run-id>/`` and returns one
:class:`StageReport`. Human-readable logs go to stderr and ``logs/<stage>.log``.
"""

from __future__ import annotations

import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from pipeline.editplan import load_plan, save_plan, timeline_duration
from pipeline.errors import ConfigError, StageError
from pipeline.workdir import RunDir

STATUS_OK = "ok"
STATUS_SKIP = "skip"
STATUS_FAILED = "failed"


@dataclass
class Artifact:
    path: str
    role: str
    meta: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {"path": self.path, "role": self.role}
        if self.meta:
            payload["meta"] = self.meta
        return payload


@dataclass
class StageReport:
    status: str = STATUS_OK
    artifacts: list[Artifact] = field(default_factory=list)
    metrics: dict[str, Any] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    timings: dict[str, Any] = field(default_factory=dict)
    engine: dict[str, Any] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return self.status in (STATUS_OK, STATUS_SKIP) and not self.errors

    @classmethod
    def failed(cls, message: str, *, warnings: list[str] | None = None) -> StageReport:
        return cls(status=STATUS_FAILED, errors=[message], warnings=list(warnings or []))

    def artifact_paths(self) -> list[str]:
        return [artifact.path for artifact in self.artifacts]

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "artifacts": [artifact.to_dict() for artifact in self.artifacts],
            "metrics": self.metrics,
            "warnings": self.warnings,
            "errors": self.errors,
            "timings": self.timings,
            "engine": self.engine,
        }


class StageLogger:
    """Writes ``[HH:MM:SS] [stage] message`` to both stderr and the stage log."""

    def __init__(self, path: Path, stage: str, *, echo: bool = True) -> None:
        self.path = path
        self.stage = stage
        self.echo = echo
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._handle = self.path.open("w", encoding="utf-8")

    def log(self, message: str) -> None:
        line = f"[{time.strftime('%H:%M:%S')}] [{self.stage}] {message}"
        self._handle.write(line + "\n")
        self._handle.flush()
        if self.echo:
            print(line, file=sys.stderr, flush=True)

    def warn(self, message: str) -> None:
        self.log(f"ПРЕДУПРЕЖДЕНИЕ: {message}")

    def close(self) -> None:
        try:
            self._handle.close()
        except OSError:
            pass

    def __enter__(self) -> StageLogger:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()


class StageContext:
    """Everything a stage may touch; assembled by the runner."""

    def __init__(
        self,
        *,
        run: RunDir,
        config: Any,
        options: dict[str, Any] | None = None,
        previous: dict[str, StageReport] | None = None,
        logger: StageLogger | None = None,
        stage_name: str = "",
        kind: str | None = None,
    ) -> None:
        self.run = run
        self.config = config
        self.options = dict(options or {})
        self.previous = dict(previous or {})
        self.logger = logger
        self.stage_name = stage_name
        self.kind = kind or config.kind
        self._warnings: list[str] = []
        self._llm_client: Any = None

    # -- logging -------------------------------------------------------

    def log(self, message: str) -> None:
        if self.logger is not None:
            self.logger.log(message)

    def warn(self, message: str) -> None:
        if message not in self._warnings:
            self._warnings.append(message)
        if self.logger is not None:
            self.logger.warn(message)

    @property
    def warnings(self) -> list[str]:
        return list(self._warnings)

    # -- paths ---------------------------------------------------------

    @property
    def behavior(self) -> dict[str, Any]:
        return self.config.behavior

    @property
    def threads(self) -> int:
        return int(getattr(self.config, "threads", 1))

    def path(self, *parts: str) -> Path:
        return self.run.path(*parts)

    def rel(self, path: Path | str) -> str:
        return self.run.rel(path)

    def artifact(self, path: Path | str, role: str, **meta: Any) -> Artifact:
        return Artifact(path=self.rel(path), role=role, meta=dict(meta))

    def ensure_dir(self, *parts: str) -> Path:
        directory = self.run.path(*parts)
        directory.mkdir(parents=True, exist_ok=True)
        return directory

    # -- inputs --------------------------------------------------------

    def input_files(self) -> list[Path]:
        return [Path(item["src"]) for item in self.run.inputs]

    def input_media(self) -> list[dict[str, Any]]:
        return self.run.inputs

    # -- upstream ------------------------------------------------------

    def upstream(self, name: str) -> StageReport | None:
        return self.previous.get(name)

    def upstream_artifact(self, stage: str, role: str | None = None) -> Path:
        report = self.previous.get(stage)
        if report is None:
            raise StageError(f"нет отчёта предыдущего этапа «{stage}»")
        candidates = report.artifacts
        if role is not None:
            candidates = [artifact for artifact in candidates if artifact.role == role]
        if not candidates:
            expected = f" с ролью «{role}»" if role else ""
            raise StageError(f"этап «{stage}» не оставил артефакт{expected}")
        return self.run.resolve(candidates[0].path)

    def upstream_artifacts(self, stage: str) -> list[Path]:
        report = self.previous.get(stage)
        if report is None:
            raise StageError(f"нет отчёта предыдущего этапа «{stage}»")
        return [self.run.resolve(artifact.path) for artifact in report.artifacts]

    # -- edit_plan -----------------------------------------------------

    def plan_path(self) -> Path:
        return self.run.path("edit", "edit_plan.json")

    def load_plan(self) -> dict[str, Any]:
        path = self.plan_path()
        if not path.is_file():
            raise StageError("edit_plan.json ещё не построен")
        return load_plan(path)

    def save_plan(self, plan: dict[str, Any]) -> dict[str, Any]:
        path = save_plan(self.plan_path(), plan)
        self.log(
            f"edit_plan сохранён: {self.rel(path)} (длительность {timeline_duration(plan):.2f} с)"
        )
        return plan

    # -- services ------------------------------------------------------

    def llm(self) -> Any:
        """DeepSeek client with cache, budget and offline degradation.

        The runner creates one client per run, so ``llm.max_calls_per_run`` is a
        run-wide budget rather than a per-stage one.
        """
        if self._llm_client is None:
            shared = getattr(self.run, "llm_client", None)
            if shared is not None:
                self._llm_client = shared
            else:
                from pipeline.llm import DeepSeekClient

                self._llm_client = DeepSeekClient.from_context(self)
            if not self._llm_client.available:
                self.warn(
                    "LLM недоступен — этап работает на детерминированных правилах "
                    f"(llm.enabled={getattr(self.config.llm, 'enabled', True)})"
                )
        return self._llm_client

    def env(self, name: str, default: str | None = None) -> str | None:
        import os

        value = os.environ.get(name)
        return value if value not in (None, "") else default

    # -- reporting -----------------------------------------------------

    def report(
        self,
        *,
        artifacts: list[Artifact] | None = None,
        metrics: dict[str, Any] | None = None,
        engine: dict[str, Any] | None = None,
        status: str = STATUS_OK,
        warnings: list[str] | None = None,
    ) -> StageReport:
        merged = list(self._warnings)
        for item in warnings or []:
            if item not in merged:
                merged.append(item)
        return StageReport(
            status=status,
            artifacts=list(artifacts or []),
            metrics=dict(metrics or {}),
            warnings=merged,
            engine=dict(engine or {}),
        )


class Stage:
    """Base class for runtime stages; subclasses register via ``@register``."""

    name: str = ""
    kind: str | None = None
    version: str = "1"
    requires: tuple[str, ...] = ()

    def __init_subclass__(cls, **kwargs: Any) -> None:
        super().__init_subclass__(**kwargs)
        if not getattr(cls, "name", ""):
            raise TypeError(f"{cls.__name__}: не задано имя этапа")

    def run(self, ctx: StageContext) -> StageReport:  # pragma: no cover - interface
        raise NotImplementedError

    def cache_material(self, ctx: StageContext) -> dict[str, Any]:
        """Extra material folded into the cache key.

        ``export`` is excluded here: switching ``export.target`` must only rerun
        the export stage, not transcription or edit decisions (shared.md §4).
        Export stages add the target and the adapter version themselves.
        """
        behavior = dict(ctx.behavior)
        behavior.pop("export", None)
        material: dict[str, Any] = {
            "behavior": behavior,
            "options": ctx.options,
            "llm_enabled": bool(getattr(ctx.config.llm, "enabled", False)),
        }
        if self.name.startswith("export_"):
            material["export"] = dict(getattr(ctx.config, "export", {}) or {})
            material["adapter_version"] = _adapter_version(self.name)
        return material


def _adapter_version(stage_name: str) -> str:
    target = stage_name[len("export_") :]
    try:
        from pipeline.exporters import get_exporter

        return str(get_exporter(target).version)
    except Exception:  # noqa: BLE001 - adapter may be unavailable; version is best effort
        return "unknown"


def ensure_stage_class(value: Any) -> type[Stage]:
    if not isinstance(value, type) or not issubclass(value, Stage):
        raise ConfigError(f"этап должен наследоваться от Stage, получено {value!r}")
    return value
