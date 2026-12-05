"""``pipeline regen``: re-render ``edit_plan.json`` into another target/version.

No transcription and no re-computation of edit decisions happen here — the plan
is the source of truth (spec: shared.md §3, capcut-editing.md §6.2).
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pipeline.config import Config
from pipeline.contract import StageContext, StageLogger
from pipeline.editplan import load_plan, plan_sha256, save_plan
from pipeline.errors import EXIT_OK, EXIT_PARTIAL, ConfigError
from pipeline.exporters import get_exporter
from pipeline.stages import load_stages
from pipeline.workdir import RunDir

Echo = Callable[[str], None]


@dataclass
class RegenOutcome:
    exit_code: int
    artifacts: list[str]
    warnings: list[str]
    run: RunDir
    output_dir: Path


def run_regen(
    *,
    from_plan: str | Path,
    target: str,
    version: str | None = None,
    options: dict[str, Any] | None = None,
    echo: Echo = print,
) -> RegenOutcome:
    load_stages()
    plan_path = Path(from_plan).resolve()
    if not plan_path.is_file():
        raise ConfigError(f"edit_plan не найден: {plan_path}")
    run = _find_run(plan_path)
    plan = load_plan(plan_path)
    echo(f"Перегенерация {plan_path.name} ({plan_sha256(plan)[:12]}) → {target}")

    exporter = get_exporter(target)
    options = dict(options or {})
    if version:
        options.setdefault("capcut_version", version)

    ctx, logger = _regen_context(run, target, options)
    result = exporter.render(plan, ctx, options=options)
    logger.close()

    warnings = result.warnings + ctx.warnings
    echo(f"Готово: {', '.join(artifact.path for artifact in result.artifacts)}")
    for warning in warnings:
        echo(f"ПРЕДУПРЕЖДЕНИЕ: {warning}")
    return RegenOutcome(
        exit_code=EXIT_PARTIAL if warnings else EXIT_OK,
        artifacts=[artifact.path for artifact in result.artifacts],
        warnings=warnings,
        run=run,
        output_dir=run.path("export"),
    )


def _find_run(plan_path: Path) -> RunDir:
    """The plan normally lives in ``<run>/edit/edit_plan.json``."""
    for candidate in (plan_path.parent.parent, plan_path.parent):
        if (candidate / "run.json").is_file():
            return RunDir.open(candidate)
    run = RunDir.create(plan_path.parent, "edit")
    save_plan(run.path("edit", "edit_plan.json"), load_plan(plan_path))
    return run


def _regen_context(
    run: RunDir, target: str, options: dict[str, Any]
) -> tuple[StageContext, StageLogger]:
    config, config_warning = _load_or_default_config(run)
    config.export["target"] = target
    logger = StageLogger(run.path("logs", f"regen_{target}.log"), f"regen_{target}")
    ctx = StageContext(
        run=run,
        config=config,
        options=options,
        logger=logger,
        stage_name=f"regen_{target}",
        kind=run.kind,
    )
    if config_warning:
        ctx.warn(config_warning)
    return ctx, logger


def _load_or_default_config(run: RunDir) -> tuple[Config, str | None]:
    stored = (run.manifest_data.get("config") or {}).get("path")
    warning: str | None = None
    if stored:
        stored_path = Path(stored)
        if stored_path.is_file():
            from pipeline.config import load_config

            try:
                return load_config(stored_path), None
            except Exception as exc:  # noqa: BLE001 - regen must work from the plan alone
                warning = f"конфиг не перечитан ({exc}) — regen на дефолтном поведении"
    from pipeline.config import LLMConfig, RetryConfig
    from pipeline.pipelines import get_pipeline

    definition = get_pipeline(run.kind)
    config = Config(
        path=run.manifest_path,
        sha256=str(run.manifest_data.get("config", {}).get("sha256") or ""),
        raw={},
        kind=run.kind,
        work_dir=run.root.parent,
        keep_intermediate=True,
        threads=1,
        retry=RetryConfig(),
        llm=LLMConfig(enabled=False),
        export={"target": definition.default_export},
        behavior={"version": 1},
        behavior_source="defaults",
        inputs=[],
    )
    return config, warning
