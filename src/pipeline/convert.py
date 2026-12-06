"""``pipeline convert``: FCPXML/FCP/DaVinci/Premiere project → edit_plan → target.

Independent of the main runs (spec: capcut-editing.md §6.3): it never touches a
run's transcript or decisions, and it reports which editor-specific effects
could not be carried over.
"""

from __future__ import annotations

import os
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pipeline.config import Config, LLMConfig, RetryConfig
from pipeline.contract import StageContext, StageLogger
from pipeline.editplan import media_sources, save_plan, timeline_duration, validate_plan
from pipeline.errors import EXIT_OK, EXIT_PARTIAL, ConfigError, InputError
from pipeline.exporters import get_exporter
from pipeline.stages import load_stages
from pipeline.util import ensure_dir, random_id, utc_stamp
from pipeline.workdir import LAYOUT, RunDir

Echo = Callable[[str], None]


@dataclass
class ConvertOutcome:
    exit_code: int
    plan_path: Path
    artifacts: list[str]
    warnings: list[str]
    output_dir: Path


def run_convert(
    *,
    source: str | Path,
    target: str,
    profile: str | None = None,
    work_dir: str | Path | None = None,
    options: dict[str, Any] | None = None,
    echo: Echo = print,
) -> ConvertOutcome:
    load_stages()
    source_path = Path(source).resolve()
    if not source_path.is_file():
        raise InputError(f"файл проекта не найден: {source_path}")
    if source_path.suffix.lower() not in (".fcpxml", ".xml", ".edl"):
        raise ConfigError(
            f"конвертация поддерживает .fcpxml/.xml/.edl, получено {source_path.suffix}"
        )

    from pipeline.exporters.fcpxml_import import parse_project

    echo(f"Читаю проект: {source_path.name}")
    raw_plan, import_warnings, import_metrics = parse_project(source_path)

    base = Path(work_dir).absolute() if work_dir else Path.cwd() / "work"
    out_dir = ensure_dir(base / f"convert-{utc_stamp()}-{random_id(8)}")
    for name in LAYOUT:
        ensure_dir(out_dir / name)

    plan = _relocate_media(raw_plan, out_dir, project_dir=source_path.parent)
    validate_plan(plan)
    plan_path = save_plan(out_dir / "edit" / "edit_plan.json", plan)
    echo(f"edit_plan: {len(plan['tracks'])} дорожек, {timeline_duration(plan):.3f} с → {plan_path}")

    run = RunDir.open(out_dir) if (out_dir / "run.json").is_file() else _bootstrap_run(out_dir)
    config = _default_config(run, target)
    options = dict(options or {})
    if profile:
        options.setdefault("capcut_version", profile)
    logger = StageLogger(out_dir / "logs" / f"convert_{target}.log", f"convert_{target}")
    ctx = StageContext(
        run=run, config=config, options=options, logger=logger, stage_name=f"convert_{target}"
    )
    result = get_exporter(target).render(plan, ctx, options=options)
    logger.close()

    warnings = list(import_warnings) + list(result.warnings) + ctx.warnings
    for warning in warnings:
        echo(f"ПРЕДУПРЕЖДЕНИЕ: {warning}")
    echo(f"Готово: {', '.join(artifact.path for artifact in result.artifacts)}")
    echo(
        f"Импорт: {import_metrics.get('segments', 0)} сегментов, "
        f"экспорт: {result.metrics.get('segments', 0)} сегментов"
    )
    return ConvertOutcome(
        exit_code=EXIT_PARTIAL if warnings else EXIT_OK,
        plan_path=plan_path,
        artifacts=[artifact.path for artifact in result.artifacts],
        warnings=warnings,
        output_dir=out_dir,
    )


def _bootstrap_run(root: Path) -> RunDir:
    from pipeline.util import utc_now_iso

    run = RunDir(
        root,
        {
            "schema": "run/v1",
            "run_id": root.name,
            "kind": "edit",
            "created_at": utc_now_iso(),
            "config": {"path": None, "sha256": None},
            "inputs": [],
            "stages": [],
            "warnings": [],
            "status": "running",
        },
    )
    run.save()
    return run


def _default_config(run: RunDir, target: str) -> Config:
    return Config(
        path=run.manifest_path,
        sha256="",
        raw={},
        kind="edit",
        work_dir=run.root.parent,
        keep_intermediate=True,
        threads=os.cpu_count() or 1,
        retry=RetryConfig(),
        llm=LLMConfig(enabled=False),
        export={"target": target},
        behavior={"version": 1, "export": {"target": target}},
        behavior_source="defaults",
        inputs=[],
    )


def _relocate_media(
    plan: dict[str, Any], out_dir: Path, *, project_dir: Path | None = None
) -> dict[str, Any]:
    """Copy/link external media under ``inputs/`` and rewrite plan paths.

    Relative media paths in editor projects resolve from the project file
    first, then from the current directory (review minor).
    """
    inputs_dir = ensure_dir(out_dir / "inputs")
    mapping: dict[str, str] = {}
    for source in media_sources(plan):
        origin = Path(source)
        if not origin.is_absolute():
            candidates = [project_dir / origin] if project_dir is not None else []
            candidates.append(Path.cwd() / origin)
            origin = next((item for item in candidates if item.is_file()), candidates[0])
            if not origin.is_absolute():
                origin = (project_dir / origin) if project_dir else origin
        if not origin.is_file():
            raise InputError(f"медиа из проекта не найдено: {origin}")
        target = inputs_dir / origin.name
        counter = 2
        while target.exists() and target.resolve() != origin.resolve():
            target = inputs_dir / f"{origin.stem}-{counter}{origin.suffix}"
            counter += 1
        if not target.exists():
            try:
                os.symlink(origin.resolve(), target)
            except OSError:
                import shutil

                shutil.copy2(origin, target)
        mapping[source] = f"inputs/{target.name}"
    plan["source"]["media"] = [mapping.get(src, src) for src in plan["source"]["media"]]
    for track in plan.get("tracks", []):
        for segment in track.get("segments", []):
            segment["src"] = mapping.get(segment["src"], segment["src"])
    return plan
