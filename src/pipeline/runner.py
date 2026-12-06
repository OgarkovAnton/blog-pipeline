"""Pipeline runner: stage graph execution, cache, run.json (shared.md §3–§5)."""

from __future__ import annotations

import time
import traceback
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from pipeline import pipelines as pipelines_pkg
from pipeline.contract import (
    STATUS_FAILED,
    STATUS_OK,
    STATUS_SKIP,
    Artifact,
    Stage,
    StageContext,
    StageLogger,
    StageReport,
)
from pipeline.errors import EXIT_OK, EXIT_PARTIAL, ConfigError, PipelineError
from pipeline.registry import get_stage
from pipeline.stages import import_errors, load_stages
from pipeline.util import human_sec, sha256_file, utc_now_iso
from pipeline.workdir import RunDir, digest_files, stage_cache_key

Echo = Callable[[str], None]


@dataclass
class RunOutcome:
    run: RunDir
    exit_code: int
    status: str
    elapsed_sec: float
    stages: list[dict[str, Any]] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    stopped_at: str | None = None


def run_pipeline(
    config: Any,
    *,
    from_stage: str | None = None,
    until_stage: str | None = None,
    options: dict[str, Any] | None = None,
    force: bool = False,
    fresh: bool = False,
    echo: Echo = print,
) -> RunOutcome:
    started = time.monotonic()
    options = dict(options or {})
    definition = pipelines_pkg.get_pipeline(config.kind)
    stage_names = pipelines_pkg.resolve_stages(config.kind, config.export_target)
    _validate_stage_window(stage_names, from_stage, until_stage)

    load_stages()
    stage_classes = _resolve_stage_classes(stage_names, config.kind)

    run = _prepare_run(config, fresh=fresh, echo=echo)
    if not hasattr(run, "llm_client"):
        from pipeline.llm import DeepSeekClient

        run.llm_client = DeepSeekClient(
            config.llm,
            run.path(".cache", "llm"),
            log=echo,
            warn=run.add_warning,
        )
    for warning in getattr(config, "warnings", []) or []:
        run.add_warning(f"config: {warning}")
    if run.inputs == []:
        run.link_inputs(config.inputs)
    else:
        _echo_inputs(run, echo)

    echo(
        f"Прогон {run.run_id}: {definition.title}, формат: {config.export_target}, "
        f"этапов: {len(stage_names)}"
    )

    previous = _reports_from_manifest(run)
    digest_cache: dict[tuple[str, int, int], str] = {}
    input_digests = digest_files(config.inputs, digest_cache)

    start_index = stage_names.index(from_stage) if from_stage else 0
    until_index = stage_names.index(until_stage) if until_stage else len(stage_names) - 1

    stopped_at: str | None = None
    for index, name in enumerate(stage_names):
        if index < start_index or index > until_index:
            continue
        stage_cls = stage_classes[name]
        stage = stage_cls()
        ctx = StageContext(
            run=run,
            config=config,
            options=options,
            previous=previous,
            stage_name=name,
            kind=config.kind,
        )
        cache_key = stage_cache_key(
            name=name,
            version=stage.version,
            kind=config.kind,
            behavior=stage.cache_material(ctx),
            options=options,
            input_digests=input_digests,
            upstream_digests=_upstream_digests(previous, stage, run, digest_cache),
        )
        cached = None if force else run.cached_stage(name, cache_key)
        if cached is not None:
            entry = dict(cached)
            entry["status"] = STATUS_SKIP
            entry["finished_at"] = utc_now_iso()
            run.record_stage(entry)
            previous[name] = _report_from_entry(entry)
            echo(f"[{index + 1}/{len(stage_names)}] {name}: кэш")
            continue

        entry = _execute_stage(stage, ctx, run, name, cache_key, index, len(stage_names), echo)
        run.record_stage(entry)
        report = _report_from_entry(entry)
        previous[name] = report
        for warning in report.warnings:
            run.add_warning(f"{name}: {warning}")
        if entry["status"] == STATUS_FAILED:
            stopped_at = name
            break

    elapsed = time.monotonic() - started
    status = _final_status(run, stopped_at)
    if not config.keep_intermediate and status != "failed":
        removed = run.cleanup_intermediate()
        if removed:
            echo(f"Промежуточные каталоги удалены: {', '.join(removed)}")
    run.finish(status)

    exit_code = EXIT_PARTIAL if status in ("partial", "failed") else EXIT_OK
    summary = f"Итог: {status}, {human_sec(elapsed)}"
    if stopped_at:
        summary += f", остановлено на этапе «{stopped_at}»"
    echo(summary)
    echo(f"Манифест: {run.manifest_path}")
    return RunOutcome(
        run=run,
        exit_code=exit_code,
        status=status,
        elapsed_sec=elapsed,
        stages=[dict(item) for item in run.stages],
        warnings=list(run.warnings),
        stopped_at=stopped_at,
    )


def _validate_stage_window(
    stage_names: list[str], from_stage: str | None, until_stage: str | None
) -> None:
    for flag, value in (("--from", from_stage), ("--until", until_stage)):
        if value is not None and value not in stage_names:
            raise ConfigError(
                f"{flag}: неизвестный этап «{value}» (этапы прогона: {', '.join(stage_names)})"
            )
    if (
        from_stage
        and until_stage
        and stage_names.index(from_stage) > stage_names.index(until_stage)
    ):
        raise ConfigError(f"--from «{from_stage}» идёт после --until «{until_stage}»")


def _resolve_stage_classes(stage_names: list[str], kind: str) -> dict[str, type[Stage]]:
    classes: dict[str, type[Stage]] = {}
    missing: list[str] = []
    for name in stage_names:
        stage_cls = get_stage(name, kind) or get_stage(name, None)
        if stage_cls is None:
            missing.append(name)
        else:
            classes[name] = stage_cls
    if missing:
        details = ""
        errors = import_errors()
        if errors:
            details = "; ошибки импорта: " + "; ".join(
                f"{module} ({message})" for module, message in errors.items()
            )
        raise ConfigError(
            f"этапы не найден{'ы' if len(missing) > 1 else ''}: {', '.join(missing)}{details}"
        )
    return classes


def _prepare_run(config: Any, *, fresh: bool, echo: Echo) -> RunDir:
    if not fresh:
        existing = RunDir.find_latest(config.work_dir, config.sha256, config.kind)
        if existing is not None and _inputs_match(existing, config.inputs):
            return existing
        if existing is not None:
            echo(
                "набор входов изменился — создаю новый каталог прогона "
                f"(предыдущий: {existing.run_id})"
            )
    return RunDir.create(
        config.work_dir,
        config.kind,
        config_path=config.path,
        config_sha256=config.sha256,
    )


def _inputs_match(run: RunDir, inputs: list[Any]) -> bool:
    recorded = {str(Path(str(entry.get("src"))).resolve()) for entry in run.inputs}
    requested = {str(Path(str(path)).resolve()) for path in inputs}
    return recorded == requested


def _echo_inputs(run: RunDir, echo: Echo) -> None:
    names = ", ".join(Path(item["path"]).name for item in run.inputs[:5])
    more = "" if len(run.inputs) <= 5 else f" и ещё {len(run.inputs) - 5}"
    echo(f"Продолжаю прогон {run.run_id}: входы {names}{more}")


def _execute_stage(
    stage: Stage,
    ctx: StageContext,
    run: RunDir,
    name: str,
    cache_key: str,
    index: int,
    total: int,
    echo: Echo,
) -> dict[str, Any]:
    echo(f"[{index + 1}/{total}] {name} …")
    started_at = utc_now_iso()
    started = time.monotonic()
    logger = StageLogger(run.log_path(name), name)
    ctx.logger = logger
    report: StageReport | None = None
    try:
        report = stage.run(ctx)
        if not isinstance(report, StageReport):
            raise PipelineError(f"этап «{name}» вернул {type(report).__name__} вместо StageReport")
        if report.errors:
            report.status = STATUS_FAILED
    except PipelineError as exc:
        logger.log(f"ОШИБКА: {exc}")
        for warning in ctx.warnings:
            logger.warn(warning)
        report = StageReport.failed(str(exc), warnings=ctx.warnings)
    except Exception as exc:  # noqa: BLE001 - stage isolation: report, don't crash the run
        logger.log(traceback.format_exc().strip())
        logger.log(f"НЕОЖИДАННАЯ ОШИБКА: {type(exc).__name__}: {exc}")
        report = StageReport.failed(f"{type(exc).__name__}: {exc}", warnings=ctx.warnings)
    finally:
        wall = round(time.monotonic() - started, 3)
        if report is None:  # only on BaseException paths; keep the manifest consistent
            report = StageReport.failed("этап прерван", warnings=ctx.warnings)
        report.timings.setdefault("wall_sec", wall)
        logger.close()

    status = report.status if report.errors == [] else STATUS_FAILED
    if status == STATUS_OK:
        echo(
            f"[{index + 1}/{total}] {name}: {status} ({human_sec(report.timings.get('wall_sec'))})"
        )
    else:
        echo(f"[{index + 1}/{total}] {name}: {status}: {'; '.join(report.errors)}")

    return {
        "name": name,
        "status": status,
        "started_at": started_at,
        "finished_at": utc_now_iso(),
        "cache_key": cache_key,
        "artifacts": [artifact.to_dict() for artifact in report.artifacts],
        "metrics": report.metrics,
        "warnings": report.warnings,
        "errors": report.errors,
        "timings": report.timings,
        "engine": report.engine,
    }


def _upstream_digests(
    previous: dict[str, StageReport],
    stage: Stage,
    run: RunDir,
    digest_cache: dict[tuple[str, int, int], str],
) -> dict[str, str]:
    digests: dict[str, str] = {}
    for name in stage.requires:
        report = previous.get(name)
        if report is None:
            continue
        for artifact in report.artifacts:
            path = run.resolve(artifact.path)
            try:
                digests[artifact.path] = sha256_file(path, cache=digest_cache)
            except OSError:
                digests[artifact.path] = "missing"
    return digests


def _reports_from_manifest(run: RunDir) -> dict[str, StageReport]:
    reports: dict[str, StageReport] = {}
    for entry in run.stages:
        if entry.get("status") in (STATUS_OK, STATUS_SKIP):
            reports[str(entry.get("name"))] = _report_from_entry(entry)
    return reports


def _report_from_entry(entry: dict[str, Any]) -> StageReport:
    artifacts = [
        Artifact(
            path=str(item.get("path")),
            role=str(item.get("role", "")),
            meta=dict(item.get("meta") or {}),
        )
        for item in entry.get("artifacts") or []
    ]
    return StageReport(
        status=str(entry.get("status", STATUS_OK)),
        artifacts=artifacts,
        metrics=dict(entry.get("metrics") or {}),
        warnings=list(entry.get("warnings") or []),
        errors=list(entry.get("errors") or []),
        timings=dict(entry.get("timings") or {}),
        engine=dict(entry.get("engine") or {}),
    )


def _final_status(run: RunDir, stopped_at: str | None) -> str:
    if stopped_at is not None:
        return "failed"
    return "partial" if run.warnings else "ok"
