"""Pipeline definitions: stage graph, export targets, accepted inputs.

The graphs are fixed by the specs (``docs/specs/pipelines/*.md`` §4); the
``"export"`` placeholder is resolved to ``export_<target>`` from the config.
"""

from __future__ import annotations

import importlib
from dataclasses import dataclass

from pipeline.errors import ConfigError

_MODULES = {
    "edit": "pipeline.pipelines.edit",
    "clip": "pipeline.pipelines.clip",
    "avatar": "pipeline.pipelines.avatar",
}
EXPORT_PLACEHOLDER = "export"


@dataclass(frozen=True)
class PipelineDef:
    kind: str
    title: str
    stages: tuple[str, ...]
    export_targets: tuple[str, ...]
    default_export: str
    input_extensions: tuple[str, ...]

    @property
    def stage_names(self) -> tuple[str, ...]:
        return tuple(name for name in self.stages if name != EXPORT_PLACEHOLDER)

    def export_stage(self, target: str) -> str:
        if target not in self.export_targets:
            raise ConfigError(
                f"{self.kind}: целевой формат «{target}» не поддерживается "
                f"(допустимо: {', '.join(self.export_targets)})"
            )
        return f"{EXPORT_PLACEHOLDER}_{target}"


def list_kinds() -> tuple[str, ...]:
    return tuple(_MODULES)


def get_pipeline(kind: str) -> PipelineDef:
    module_id = _MODULES.get(kind)
    if module_id is None:
        raise ConfigError(f"pipeline.kind «{kind}» неизвестен (допустимо: {', '.join(_MODULES)})")
    module = importlib.import_module(module_id)
    return module.PIPELINE


def resolve_stages(kind: str, target: str) -> list[str]:
    definition = get_pipeline(kind)
    resolved: list[str] = []
    for name in definition.stages:
        if name == EXPORT_PLACEHOLDER:
            resolved.append(definition.export_stage(target))
        else:
            resolved.append(name)
    return resolved
