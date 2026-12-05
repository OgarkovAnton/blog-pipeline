"""Exporter interface and registry."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from pipeline.contract import Artifact, StageContext
from pipeline.errors import ConfigError


@dataclass
class ExportResult:
    artifacts: list[Artifact] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    metrics: dict[str, Any] = field(default_factory=dict)
    engine: dict[str, Any] = field(default_factory=dict)


class Exporter:
    """Renders a validated ``edit_plan`` into a concrete project/file."""

    name: str = ""
    version: str = "1"

    def render(
        self, plan: dict[str, Any], ctx: StageContext, *, options: dict[str, Any]
    ) -> ExportResult:
        raise NotImplementedError

    def __repr__(self) -> str:  # pragma: no cover - debugging helper
        return f"<Exporter {self.name} v{self.version}>"


_REGISTRY: dict[str, type[Exporter]] = {}


def register_exporter(cls: type[Exporter]) -> type[Exporter]:
    if not getattr(cls, "name", ""):
        raise ConfigError(f"{cls.__name__}: у экспортёра не задано имя")
    _REGISTRY[cls.name] = cls
    return cls


def get_exporter(name: str) -> Exporter:
    cls = _REGISTRY.get(name)
    if cls is None:
        raise ConfigError(
            f"неизвестный целевой формат «{name}» "
            f"(доступно: {', '.join(sorted(_REGISTRY)) or 'нет'})"
        )
    return cls()


def exporter_names() -> list[str]:
    return sorted(_REGISTRY)
