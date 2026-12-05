"""``captions`` stage: transcript → ``export/captions.srt`` + plan text track.

Uses the existing ``transcript/transcript.json``; when it is empty and the plan
already has audio (clip/avatar), whisper is invoked once via the ``transcribe``
helper. Disabled in behaviour (clip/avatar) → ``status: skip``.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from pipeline.contract import STATUS_SKIP, Stage, StageContext, StageReport
from pipeline.errors import PlanError, StageError
from pipeline.media.ffmpeg import probe
from pipeline.media.process import engine_info
from pipeline.registry import register
from pipeline.stages.common.ingest import media_entries
from pipeline.stages.common.transcribe import (
    TRANSCRIPT_DIR,
    TRANSCRIPT_NAME,
    segments_to_srt,
    transcribe_source,
)
from pipeline.util import atomic_write_text, read_json

OUTPUT_NAME = "captions.srt"
TEXT_TRACK_ID = "t1"


@register
class Captions(Stage):
    name = "captions"
    kind = None
    version = "1"
    requires = ("timeline_build", "compose")
    requires = ("transcribe",)

    def run(self, ctx: StageContext) -> StageReport:
        enabled, style = _settings(ctx)
        if not enabled:
            ctx.log("субтитры отключены в конфиге — этап пропущен")
            return ctx.report(status=STATUS_SKIP, metrics={"enabled": False})

        transcript = _load_transcript(ctx)
        segments = list(transcript.get("segments") or [])
        warnings: list[str] = []
        engine = transcript.get("engine") or {}
        if not segments:
            source = _audio_source(ctx)
            if source is not None:
                ctx.log("транскрипта нет — распознаю аудио плана/микса через whisper.cpp")
                payload, warnings = transcribe_source(
                    ctx,
                    source,
                    _media_duration(ctx, source),
                    audio_name="ingest/audio16k-captions.wav",
                )
                segments = list(payload.get("segments") or [])
                engine = payload.get("engine") or engine
            if not segments:
                for message in warnings:
                    ctx.warn(message)
                ctx.warn("субтитры не созданы: нет транскрипта и аудио для распознавания")
                return ctx.report(
                    status=STATUS_SKIP,
                    metrics={"enabled": True, "segments": 0},
                    engine=engine,
                )
        for message in warnings:
            ctx.warn(message)

        output = ctx.ensure_dir("export") / OUTPUT_NAME
        atomic_write_text(output, segments_to_srt(segments))
        artifacts = [ctx.artifact(output, "srt", style=style)]

        plan_path = ctx.plan_path()
        if plan_path.is_file():
            try:
                plan = ctx.load_plan()
            except PlanError as exc:
                ctx.warn(f"edit_plan.json не обновлён субтитрами: {exc}")
            else:
                _update_plan(plan, segments, style)
                ctx.save_plan(plan)
                artifacts.append(ctx.artifact(plan_path, "edit_plan"))

        metrics = {
            "captions": len(segments),
            "style": style,
            "lang": transcript.get("lang"),
            "chars": sum(len(str(segment.get("text") or "")) for segment in segments),
        }
        ctx.log(f"субтитры: {len(segments)} реплик, стиль {style} → {ctx.rel(output)}")
        return ctx.report(
            artifacts=artifacts,
            metrics=metrics,
            engine=engine or engine_info("whisper.cpp"),
        )


def _settings(ctx: StageContext) -> tuple[bool, str]:
    behavior = ctx.behavior
    if ctx.kind == "clip":
        block = (behavior.get("clip") or {}).get("captions") or {}
        return bool(block.get("enabled", True)), str(block.get("style", "srt"))
    if ctx.kind == "avatar":
        block = behavior.get("captions") or {}
        return bool(block.get("enabled", False)), str(block.get("style", "srt"))
    block = behavior.get("captions") or {}
    return True, str(block.get("style", "capcut_text_track"))


def _load_transcript(ctx: StageContext) -> dict[str, Any]:
    path = ctx.path(TRANSCRIPT_DIR, TRANSCRIPT_NAME)
    if not path.is_file():
        try:
            path = ctx.upstream_artifact("transcribe", "transcript")
        except StageError:
            return {}
    try:
        payload = read_json(path)
    except (OSError, ValueError):
        return {}
    return payload if isinstance(payload, dict) else {}


def _audio_source(ctx: StageContext) -> Path | None:
    candidates: list[Path] = []
    plan_path = ctx.plan_path()
    if plan_path.is_file():
        try:
            plan = ctx.load_plan()
        except PlanError:
            plan = {}
        for track in plan.get("tracks") or []:
            if track.get("kind") != "audio" or track.get("muted"):
                continue
            for segment in track.get("segments") or []:
                candidates.append(ctx.run.resolve(str(segment.get("src"))))
    for rel in (
        "mix/master.wav",
        "mix/mix.wav",
        "tts/voice.wav",
        "render/avatar_scene.mp4",
    ):
        candidates.append(ctx.path(rel))
    try:
        candidates.extend(Path(entry["_abs"]) for entry in media_entries(ctx))
    except StageError:
        pass
    candidates.extend(ctx.input_files())
    for candidate in candidates:
        if not candidate.is_file():
            continue
        try:
            if probe(candidate).get("has_audio"):
                return candidate
        except StageError:
            continue
    return None


def _media_duration(ctx: StageContext, source: Path) -> float:
    try:
        return float(probe(source).get("duration_sec") or 0.0)
    except StageError:
        return 0.0


def _update_plan(plan: dict[str, Any], segments: list[dict[str, Any]], style: str) -> None:
    plan["captions"] = [
        {
            "start": float(segment["start"]),
            "end": float(segment["end"]),
            "text": str(segment.get("text") or ""),
        }
        for segment in segments
        if float(segment.get("end", 0)) > float(segment.get("start", 0))
    ]
    tracks = plan.setdefault("tracks", [])
    for track in tracks:
        if track.get("id") == TEXT_TRACK_ID:
            track["kind"] = "text"
            track["caption_style"] = style
            break
    else:
        tracks.append(
            {
                "id": TEXT_TRACK_ID,
                "kind": "text",
                "muted": False,
                "caption_style": style,
                "segments": [],
            }
        )
