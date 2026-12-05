"""CLI ``pipeline`` — run / regen / convert / doctor / stages (shared.md §3)."""

from __future__ import annotations

import argparse
import json
import sys
from typing import Any

from pipeline import __version__
from pipeline.errors import EXIT_OK, PipelineError


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="pipeline",
        description="Локальный конвейер обработки видео/аудио (P0 edit, P1 clip, P2 avatar).",
    )
    parser.add_argument("--version", action="version", version=f"pipeline {__version__}")
    subparsers = parser.add_subparsers(dest="command", required=True)

    run = subparsers.add_parser("run", help="прогон пайплайна из конфига")
    run.add_argument("config", help="путь к config.yaml")
    run.add_argument(
        "--from", dest="from_stage", metavar="STAGE", help="начать с этапа (кэш предыдущих)"
    )
    run.add_argument(
        "--until", dest="until_stage", metavar="STAGE", help="остановиться после этапа"
    )
    run.add_argument(
        "--input", dest="inputs", action="append", metavar="PATH", help="исходник (можно несколько)"
    )
    run.add_argument("--work-dir", dest="work_dir", help="рабочая директория (по умолчанию ./work)")
    run.add_argument("--target", dest="target", help="формат экспорта: capcut | fcpxml | edl | mp4")
    run.add_argument(
        "--version-profile", dest="version_profile", help="профиль версии редактора (например 9.5)"
    )
    run.add_argument(
        "--fresh", action="store_true", help="создать новый каталог прогона (без кэша)"
    )
    run.add_argument("--force", action="store_true", help="игнорировать кэш этапов")
    run.add_argument("--json", action="store_true", help="JSON-отчёт в stdout")

    regen = subparsers.add_parser("regen", help="повторный рендер из edit_plan.json")
    regen.add_argument(
        "--from", dest="from_plan", required=True, metavar="PLAN", help="путь к edit_plan.json"
    )
    regen.add_argument("--target", required=True, help="формат: capcut | fcpxml | edl | mp4")
    regen.add_argument("--version", dest="version_profile", help="профиль версии редактора")
    regen.add_argument("--json", action="store_true", help="JSON-отчёт в stdout")

    convert = subparsers.add_parser("convert", help="FCPXML → edit_plan → формат")
    convert.add_argument(
        "--from", dest="source", required=True, metavar="FILE", help=".fcpxml / .xml / .edl"
    )
    convert.add_argument(
        "--to", dest="target", required=True, help="формат: capcut | fcpxml | edl | mp4"
    )
    convert.add_argument("--profile", dest="profile", help="профиль версии редактора")
    convert.add_argument(
        "--work-dir", dest="work_dir", help="куда писать результат (по умолчанию ./work)"
    )
    convert.add_argument("--json", action="store_true", help="JSON-отчёт в stdout")

    doctor = subparsers.add_parser("doctor", help="проверка окружения")
    doctor.add_argument("--json", action="store_true", help="JSON-отчёт в stdout")

    stages = subparsers.add_parser("stages", help="список этапов и версий")
    stages.add_argument("--kind", help="фильтр по пайплайну: edit | clip | avatar")
    stages.add_argument("--json", action="store_true", help="JSON-отчёт в stdout")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return _dispatch(args)
    except PipelineError as exc:
        print(f"ошибка: {exc}", file=sys.stderr)
        return exc.exit_code
    except KeyboardInterrupt:  # pragma: no cover - interactive abort
        print("прервано пользователем", file=sys.stderr)
        return 130


def _dispatch(args: argparse.Namespace) -> int:
    if args.command == "run":
        return _cmd_run(args)
    if args.command == "regen":
        return _cmd_regen(args)
    if args.command == "convert":
        return _cmd_convert(args)
    if args.command == "doctor":
        from pipeline.doctor import run_doctor

        return run_doctor(as_json=args.json)
    if args.command == "stages":
        return _cmd_stages(args)
    raise AssertionError(f"неизвестная команда {args.command}")


def _echo_for(json_output: bool):
    if json_output:
        return lambda message: print(message, file=sys.stderr)
    return print


def _cmd_run(args: argparse.Namespace) -> int:
    from pipeline.config import load_config
    from pipeline.runner import run_pipeline

    echo = _echo_for(args.json)
    config = load_config(
        args.config,
        inputs=args.inputs,
        work_dir=args.work_dir,
        export_target=args.target,
    )
    for warning in config.warnings:
        echo(f"ПРЕДУПРЕЖДЕНИЕ: {warning}")
    options: dict[str, Any] = {}
    if args.version_profile:
        options["capcut_version"] = args.version_profile
    outcome = run_pipeline(
        config,
        from_stage=args.from_stage,
        until_stage=args.until_stage,
        options=options,
        force=args.force,
        fresh=args.fresh,
        echo=echo,
    )
    if args.json:
        payload = {
            "run_id": outcome.run.run_id,
            "run_dir": str(outcome.run.root),
            "manifest": str(outcome.run.manifest_path),
            "status": outcome.status,
            "exit_code": outcome.exit_code,
            "elapsed_sec": round(outcome.elapsed_sec, 3),
            "stopped_at": outcome.stopped_at,
            "warnings": outcome.warnings,
            "stages": [
                {
                    "name": entry.get("name"),
                    "status": entry.get("status"),
                    "metrics": entry.get("metrics"),
                    "timings": entry.get("timings"),
                    "engine": entry.get("engine"),
                    "artifacts": entry.get("artifacts"),
                    "warnings": entry.get("warnings"),
                    "errors": entry.get("errors"),
                }
                for entry in outcome.stages
            ],
        }
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    return outcome.exit_code


def _cmd_regen(args: argparse.Namespace) -> int:
    from pipeline.regen import run_regen

    echo = _echo_for(args.json)
    outcome = run_regen(
        from_plan=args.from_plan,
        target=args.target,
        version=args.version_profile,
        echo=echo,
    )
    if args.json:
        print(
            json.dumps(
                {
                    "ok": outcome.exit_code == EXIT_OK,
                    "exit_code": outcome.exit_code,
                    "run_dir": str(outcome.run.root),
                    "artifacts": outcome.artifacts,
                    "warnings": outcome.warnings,
                    "output_dir": str(outcome.output_dir),
                },
                ensure_ascii=False,
                indent=2,
            )
        )
    return outcome.exit_code


def _cmd_convert(args: argparse.Namespace) -> int:
    from pipeline.convert import run_convert

    echo = _echo_for(args.json)
    outcome = run_convert(
        source=args.source,
        target=args.target,
        profile=args.profile,
        work_dir=args.work_dir,
        echo=echo,
    )
    if args.json:
        print(
            json.dumps(
                {
                    "ok": outcome.exit_code == EXIT_OK,
                    "exit_code": outcome.exit_code,
                    "plan": str(outcome.plan_path),
                    "artifacts": outcome.artifacts,
                    "warnings": outcome.warnings,
                    "output_dir": str(outcome.output_dir),
                },
                ensure_ascii=False,
                indent=2,
            )
        )
    return outcome.exit_code


def _cmd_stages(args: argparse.Namespace) -> int:
    from pipeline.pipelines import get_pipeline, list_kinds, resolve_stages
    from pipeline.registry import stage_listing
    from pipeline.stages import import_errors, load_stages

    load_stages()
    kinds = [args.kind] if args.kind else list(list_kinds())
    for kind in kinds:
        get_pipeline(kind)  # validates the kind
    pipelines_payload = []
    for kind in kinds:
        definition = get_pipeline(kind)
        pipelines_payload.append(
            {
                "kind": definition.kind,
                "title": definition.title,
                "default_export": definition.default_export,
                "export_targets": list(definition.export_targets),
                "stages": resolve_stages(kind, definition.default_export),
            }
        )
    payload = {
        "stages": [
            row
            for row in stage_listing()
            if args.kind in (None, row["kind"]) or row["kind"] is None
        ],
        "pipelines": pipelines_payload,
        "import_errors": import_errors(),
    }
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return EXIT_OK

    for pipeline in pipelines_payload:
        targets = ", ".join(pipeline["export_targets"])
        print(f"\n{pipeline['title']} (kind={pipeline['kind']}, форматы: {targets})")
        for position, name in enumerate(pipeline["stages"], start=1):
            rows = [row for row in payload["stages"] if row["name"] == name]
            scope = "общий" if any(row["kind"] is None for row in rows) else pipeline["kind"]
            version = rows[0]["version"] if rows else "—"
            print(f"  {position:2d}. {name:<16} v{version:<4} ({scope})")
    if payload["import_errors"]:
        print("\nОшибки импорта этапов:")
        for module, message in payload["import_errors"].items():
            print(f"  {module}: {message}")
    return EXIT_OK


if __name__ == "__main__":  # pragma: no cover - module entry
    raise SystemExit(main())
