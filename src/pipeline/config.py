"""Run config: YAML loading, validation and defaults (spec: shared.md §8).

One YAML per run: shared part (``common``, ``llm``, ``export``) plus a block
named after the pipeline kind (``edit`` / ``clip`` / ``avatar``). The block is
either an inline mapping, a path to a behaviour file, or a mapping with a
``behavior_file`` key and inline overrides.
"""

from __future__ import annotations

import glob
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from pipeline import pipelines as pipelines_pkg
from pipeline.errors import ConfigError, InputError
from pipeline.schemas import validate_behavior
from pipeline.util import coerce_threads, expand_path, sha256_file

SCHEMA_VERSION = 1


@dataclass
class RetryConfig:
    max: int = 3
    backoff_sec: float = 2.0


@dataclass
class LLMConfig:
    enabled: bool = True
    model: str = "deepseek-chat"
    max_calls_per_run: int = 20
    timeout_sec: float = 60.0
    temperature: float = 0.0
    seed: int = 0
    api_key_env: str = "DEEPSEEK_API_KEY"

    @property
    def api_key(self) -> str | None:
        key = os.environ.get(self.api_key_env, "").strip()
        return key or None


@dataclass
class Config:
    path: Path
    sha256: str
    raw: dict[str, Any]
    kind: str
    work_dir: Path
    keep_intermediate: bool
    threads: int
    retry: RetryConfig
    llm: LLMConfig
    export: dict[str, Any]
    behavior: dict[str, Any]
    behavior_source: str
    inputs: list[Path]
    warnings: list[str] = field(default_factory=list)

    @property
    def export_target(self) -> str:
        return str(self.export["target"])

    @property
    def config_dir(self) -> Path:
        return self.path.parent

    def stage_payload(self) -> dict[str, Any]:
        """Config projection handed to stages (absolute input paths included)."""
        return {
            "kind": self.kind,
            "config_path": str(self.path),
            "config_sha256": self.sha256,
            "work_dir": str(self.work_dir),
            "inputs": [str(path) for path in self.inputs],
            "export": self.export,
            "llm": {
                "enabled": self.llm.enabled,
                "model": self.llm.model,
                "max_calls_per_run": self.llm.max_calls_per_run,
            },
            "behavior": self.behavior,
        }


def load_config(
    path: str | Path,
    *,
    inputs: list[str] | None = None,
    work_dir: str | Path | None = None,
    export_target: str | None = None,
) -> Config:
    config_path = Path(path)
    if not config_path.is_file():
        raise ConfigError(f"конфиг не найден: {config_path}")
    try:
        raw = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise ConfigError(f"не удалось прочитать YAML конфига: {exc}") from exc
    if not isinstance(raw, dict):
        raise ConfigError("конфиг должен быть YAML-объектом")

    schema_version = raw.get("schema_version")
    if schema_version != SCHEMA_VERSION:
        raise ConfigError(
            f"schema_version: ожидается {SCHEMA_VERSION}, получено {schema_version!r}"
        )

    pipeline_block = raw.get("pipeline") or {}
    if not isinstance(pipeline_block, dict) or not pipeline_block.get("kind"):
        raise ConfigError("pipeline.kind: не задан вид пайплайна (edit | clip | avatar)")
    kind = str(pipeline_block["kind"])
    definition = pipelines_pkg.get_pipeline(kind)

    warnings: list[str] = []
    common = _validate_common(raw.get("common"), warnings)
    llm = _validate_llm(raw.get("llm"), warnings)

    behavior, behavior_source, behavior_warnings = _load_behavior(raw, kind, config_path)
    warnings.extend(behavior_warnings)

    export = dict(behavior.get("export") or {})
    raw_export = raw.get("export") or {}
    if not isinstance(raw_export, dict):
        raise ConfigError("export: ожидался объект")
    export.update({key: value for key, value in raw_export.items() if key != "target"})
    target = export_target or raw_export.get("target") or behavior.get("export", {}).get("target")
    target = str(target or definition.default_export)
    definition.export_stage(target)  # validates the target
    export["target"] = target
    behavior.setdefault("export", {})["target"] = target

    resolved_work_dir = _resolve_work_dir(common, work_dir)
    source_inputs = inputs if inputs is not None else raw.get("inputs")
    config_inputs = _resolve_inputs(source_inputs, config_path.parent, definition, warnings)

    return Config(
        path=config_path.resolve(),
        sha256=sha256_file(config_path),
        raw=raw,
        kind=kind,
        work_dir=resolved_work_dir,
        keep_intermediate=common["keep_intermediate"],
        threads=coerce_threads(common["threads"]),
        retry=RetryConfig(**common["retry"]),
        llm=LLMConfig(**llm),
        export=export,
        behavior=behavior,
        behavior_source=behavior_source,
        inputs=config_inputs,
        warnings=warnings,
    )


def _resolve_work_dir(common: dict[str, Any], override: str | Path | None) -> Path:
    if override is not None:
        return expand_path(override).absolute()
    configured = common.get("work_dir")
    if configured:
        return expand_path(configured).absolute()
    env_work = os.environ.get("PIPELINE_WORK", "").strip()
    if env_work:
        return expand_path(env_work).absolute()
    return (Path.cwd() / "work").absolute()


def _validate_common(block: Any, warnings: list[str]) -> dict[str, Any]:
    if block is None:
        block = {}
    if not isinstance(block, dict):
        raise ConfigError("common: ожидался объект")
    from pipeline.schema import Field as F
    from pipeline.schema import Schema

    schema = Schema(
        "common",
        fields={
            "work_dir": F("str", default=""),
            "keep_intermediate": F("bool", default=True),
            "threads": F("any", default="auto"),
            "retry": F(
                "dict",
                default={},
                fields=Schema(
                    "common.retry",
                    fields={
                        "max": F("int", default=3, minimum=1, maximum=20),
                        "backoff_sec": F("number", default=2.0, minimum=0.0, maximum=60.0),
                    },
                ),
            ),
        },
    )
    value, extra = schema.validate(block, "common")
    warnings.extend(extra)
    return value


def _validate_llm(block: Any, warnings: list[str]) -> dict[str, Any]:
    if block is None:
        block = {}
    if not isinstance(block, dict):
        raise ConfigError("llm: ожидался объект")
    from pipeline.schema import Field as F
    from pipeline.schema import Schema

    schema = Schema(
        "llm",
        fields={
            "enabled": F("bool", default=True),
            "model": F(
                "str", default="deepseek-chat", choices=("deepseek-chat", "deepseek-reasoner")
            ),
            "max_calls_per_run": F("int", default=20, minimum=1, maximum=1000),
            "timeout_sec": F("number", default=60.0, minimum=1.0, maximum=600.0),
            "temperature": F("number", default=0.0, minimum=0.0, maximum=1.0),
            "seed": F("int", default=0),
            "api_key_env": F("str", default="DEEPSEEK_API_KEY"),
        },
    )
    value, extra = schema.validate(block, "llm")
    warnings.extend(extra)
    return value


def _load_behavior(
    raw: dict[str, Any], kind: str, config_path: Path
) -> tuple[dict[str, Any], str, list[str]]:
    block = raw.get(kind)
    if block is None:
        data: dict[str, Any] = {}
        source = "defaults"
    elif isinstance(block, str):
        data = _read_yaml_file(config_path.parent / block, config_path)
        source = block
    elif isinstance(block, dict):
        behavior_file = block.get("behavior_file")
        if behavior_file:
            data = _read_yaml_file(config_path.parent / str(behavior_file), config_path)
            source = str(behavior_file)
            inline = {key: value for key, value in block.items() if key != "behavior_file"}
            data = _deep_merge(data, inline)
        else:
            data = block
            source = "inline"
    else:
        raise ConfigError(f"{kind}: ожидался объект поведения или путь к YAML")
    try:
        validated, warnings = validate_behavior(kind, data)
    except ConfigError as exc:
        raise ConfigError(f"{kind}: {exc}") from exc
    return validated, source, warnings


def _read_yaml_file(path: Path, config_path: Path) -> dict[str, Any]:
    if not path.is_file():
        raise ConfigError(f"файл поведения не найден: {path} (указан в {config_path.name})")
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise ConfigError(f"{path.name}: некорректный YAML: {exc}") from exc
    if data is None:
        return {}
    if not isinstance(data, dict):
        raise ConfigError(f"{path.name}: ожидался YAML-объект")
    return data


def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    result = dict(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = _deep_merge(result[key], value)
        else:
            result[key] = value
    return result


def _resolve_inputs(
    raw_inputs: Any,
    config_dir: Path,
    definition: pipelines_pkg.PipelineDef,
    warnings: list[str],
) -> list[Path]:
    if raw_inputs is None:
        raise InputError("inputs: не заданы исходники (список файлов или каталогов)")
    if isinstance(raw_inputs, (str, Path)):
        raw_inputs = [raw_inputs]
    if not isinstance(raw_inputs, list) or not raw_inputs:
        raise InputError("inputs: ожидался непустой список путей")

    extensions = {ext.lower() for ext in definition.input_extensions}
    found: list[Path] = []
    for item in raw_inputs:
        pattern = str(item)
        candidate = expand_path(pattern)
        if not candidate.is_absolute():
            candidate = config_dir / candidate
        matches = (
            sorted(glob.glob(str(candidate), recursive=True))
            if _has_glob(pattern)
            else [str(candidate)]
        )
        if not matches:
            raise InputError(f"inputs: по пути «{item}» ничего не найдено")
        for match in matches:
            match_path = Path(match)
            if match_path.is_dir():
                children = sorted(
                    child
                    for child in match_path.rglob("*")
                    if child.is_file() and child.suffix.lower() in extensions
                )
                if not children:
                    warnings.append(f"inputs: в каталоге «{match_path}» нет поддерживаемых файлов")
                found.extend(children)
            elif match_path.is_file():
                if match_path.suffix.lower() not in extensions:
                    warnings.append(
                        f"inputs: «{match_path.name}» не из поддерживаемых форматов "
                        f"({', '.join(sorted(extensions))})"
                    )
                found.append(match_path)
            else:
                raise InputError(f"inputs: путь не найден: {match_path}")

    deduped: list[Path] = []
    for path in found:
        resolved = path.resolve()
        if resolved not in deduped:
            deduped.append(resolved)
    if not deduped:
        raise InputError(
            f"inputs: не найдено ни одного поддерживаемого файла ({', '.join(sorted(extensions))})"
        )
    return deduped


def _has_glob(pattern: str) -> bool:
    return any(char in pattern for char in "*?[")
