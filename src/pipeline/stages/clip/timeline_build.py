"""``timeline_build`` stage, kind=clip: shots cut to the beat → ``edit_plan.json``.

The clip lasts exactly as long as ``master.wav`` (unless ``clip.duration_sec``
is a number). Cuts land on downbeats when possible, at least
``clip.min_beats_per_shot`` beats apart; every timeline slot is filled with the
selected shots in order (the sequence repeats when the material runs out), so the
video track always covers the whole clip and ``export_mp4`` has something to
render. The audio track ``a1`` references ``mix/master.wav`` for the full length.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from pipeline.contract import Stage, StageContext, StageReport
from pipeline.editplan import timeline_duration, validate_plan
from pipeline.errors import StageError
from pipeline.registry import register
from pipeline.stages.clip.audio_analyze import VIDEO_EXTENSIONS, probe_media

DEFAULT_FPS = 30.0
DEFAULT_WIDTH = 1920
DEFAULT_HEIGHT = 1080
MIN_SLOT_SEC = 0.2


@register
class TimelineBuildClip(Stage):
    name = "timeline_build"
    kind = "clip"
    version = "1"
    requires = ("master", "beat_map", "shot_select")

    def run(self, ctx: StageContext) -> StageReport:
        behavior = ctx.behavior
        clip_cfg = behavior.get("clip") or {}
        beat_cfg = behavior.get("beat") or {}
        warnings: list[str] = []

        master_path = ctx.upstream_artifact("master", "master")
        master_rel = ctx.rel(master_path)
        master_duration = float(probe_media(master_path).get("duration_sec") or 0.0)
        if master_duration <= 0:
            raise StageError("master.wav пуст — длительность клипа не определить")

        duration = _clip_duration(clip_cfg.get("duration_sec", "auto"), master_duration, warnings)
        beats = _load_beat_map(ctx, warnings)
        shots = _load_shots(ctx, warnings)
        selected = [shot for shot in shots if shot.get("selected")] or shots
        if not selected:
            raise StageError("shot_select не оставил ни одного шота — клип не собрать")

        slots = _slots(duration, beats, clip_cfg, beat_cfg, warnings)
        segments = _fill_video(slots, selected)
        if not segments:
            raise StageError("видеодорожка пуста — нечем заполнить таймлайн")

        source_info = _source_info(ctx, selected[0]["src"], warnings)
        plan = {
            "version": 1,
            "source": {
                "media": [source_info["media"]],
                "fps": source_info["fps"],
                "width": source_info["width"],
                "height": source_info["height"],
            },
            "tracks": [
                {"id": "v1", "kind": "video", "muted": False, "segments": segments},
                {
                    "id": "a1",
                    "kind": "audio",
                    "muted": False,
                    "segments": [
                        {
                            "src": master_rel,
                            "src_in": 0.0,
                            "src_out": round(duration, 6),
                            "timeline_in": 0.0,
                            "speed": 1.0,
                            "volume_db": 0.0,
                        }
                    ],
                },
                {"id": "t1", "kind": "text", "caption_style": "capcut_text_track", "segments": []},
            ],
            "captions": [],
            "audio": {
                "target_lufs": float(
                    (behavior.get("mix") or {}).get("master", {}).get("target_lufs", -14.0)
                ),
                "true_peak_dbtp": float(
                    (behavior.get("mix") or {}).get("master", {}).get("true_peak_dbtp", -1.0)
                ),
            },
            "meta": {
                "created_by": "pipeline",
                "kind": "clip",
                "config_sha256": getattr(ctx.config, "sha256", "") or "",
                "bpm": beats.get("bpm"),
                "beat_engine": beats.get("engine"),
                "cuts": len(segments) - 1,
                "shots_used": sorted({segment["src"] for segment in segments}),
                "clip_duration_sec": round(duration, 3),
            },
        }
        validate_plan(plan)
        ctx.save_plan(plan)
        plan_path = ctx.plan_path()
        metrics = {
            "segments": len(segments),
            "cuts": len(segments) - 1,
            "duration_sec": round(timeline_duration(plan), 3),
            "audio_duration_sec": round(master_duration, 3),
            "shots_selected": len(selected),
            "slots": len(slots),
        }
        ctx.log(
            f"клип: {len(segments)} сегмент(ов) на {duration:.2f} с, "
            f"{len(selected)} шот(ов), {beats.get('bpm') or '—'} BPM"
        )
        return ctx.report(
            artifacts=[ctx.artifact(plan_path, "edit_plan", duration_sec=metrics["duration_sec"])],
            metrics=metrics,
            engine={"name": "python", "version": "1"},
            warnings=warnings,
        )


def _clip_duration(raw: Any, master_duration: float, warnings: list[str]) -> float:
    if isinstance(raw, str):
        if raw.strip().lower() != "auto":
            try:
                value = float(raw)
            except ValueError as exc:
                raise StageError(
                    f"clip.duration_sec: ожидалось «auto» или число, получено {raw!r}"
                ) from exc
            raw = value
        else:
            return round(master_duration, 6)
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        value = float(raw)
        if value <= 0:
            raise StageError("clip.duration_sec: должно быть положительным")
        if value > master_duration + 0.01:
            warnings.append(
                f"clip.duration_sec {value:.2f} с больше микса {master_duration:.2f} с — "
                "аудио будет короче клипа"
            )
        return round(value, 6)
    return round(master_duration, 6)


def _load_beat_map(ctx: StageContext, warnings: list[str]) -> dict[str, Any]:
    try:
        path = ctx.upstream_artifact("beat_map", "beat_map")
    except StageError:
        warnings.append("beat_map недоступен — склейки расставлены равномерно")
        return {}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        warnings.append(f"beat_map не читается ({exc}) — склейки равномерно")
        return {}
    return payload if isinstance(payload, dict) else {}


def _load_shots(ctx: StageContext, warnings: list[str]) -> list[dict[str, Any]]:
    path = ctx.upstream_artifact("shot_select", "shots")
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise StageError(f"shots.json не читается: {exc}") from exc
    shots = [shot for shot in payload.get("shots") or [] if shot.get("selected")]
    if not shots:
        shots = list(payload.get("shots") or [])
        if shots:
            warnings.append("отобранных шотов нет — используются все найденные")
    return shots


def _slots(
    duration: float,
    beats: dict[str, Any],
    clip_cfg: dict[str, Any],
    beat_cfg: dict[str, Any],
    warnings: list[str],
) -> list[tuple[float, float]]:
    min_beats = max(1, int(clip_cfg.get("min_beats_per_shot", 2)))
    bpm = float(beats.get("bpm") or 0.0)
    period = 60.0 / bpm if bpm > 0 else 0.0
    quantization = str(beat_cfg.get("cut_quantization", "downbeat"))
    grid = list(beats.get("downbeats") or []) if quantization == "downbeat" else []
    if len(grid) < 2:
        grid = list(beats.get("beats") or [])
    if not grid:
        step = max(MIN_SLOT_SEC, float(clip_cfg.get("min_shot_sec", 1.0) or 1.0))
        cuts = [0.0]
        position = step
        while position < duration - MIN_SLOT_SEC:
            cuts.append(round(position, 3))
            position += step
        cuts.append(round(duration, 3))
        warnings.append(f"биты неизвестны — склейки каждые {step:g} с")
        return [(cuts[i], cuts[i + 1]) for i in range(len(cuts) - 1)]

    min_gap = max(MIN_SLOT_SEC, min_beats * period) if period > 0 else MIN_SLOT_SEC
    cuts = [0.0]
    for point in sorted(float(value) for value in grid):
        if point <= cuts[-1] + min_gap - 1e-6:
            continue
        if duration - point < min_gap - 1e-6:
            continue
        cuts.append(round(point, 6))
    cuts.append(round(duration, 6))
    return [(cuts[index], cuts[index + 1]) for index in range(len(cuts) - 1)]


def _fill_video(
    slots: list[tuple[float, float]], shots: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    segments: list[dict[str, Any]] = []
    shot_index = 0
    shot_offset = 0.0
    cursor = 0.0
    for slot_start, slot_end in slots:
        remaining = slot_end - slot_start
        cursor = slot_start
        first_in_slot = True
        while remaining > 1e-3:
            shot = shots[shot_index % len(shots)]
            start = float(shot.get("start", 0.0))
            end = float(shot.get("end", start))
            available = end - start - shot_offset
            if available <= 0.01:
                shot_index += 1
                shot_offset = 0.0
                continue
            take = min(available, remaining)
            src_in = round(start + shot_offset, 6)
            src_out = round(src_in + take, 6)
            segments.append(
                {
                    "src": str(shot.get("src")),
                    "src_in": src_in,
                    "src_out": src_out,
                    "timeline_in": round(cursor, 6),
                    "speed": 1.0,
                    "effects": [],
                    "transitions": [],
                    "shot_src_out": round(end, 6),
                    "cut_on_beat": first_in_slot and slot_start > 0,
                }
            )
            first_in_slot = False
            cursor = round(cursor + take, 6)
            remaining -= take
            shot_offset += take
            if end - start - shot_offset <= 0.01:
                shot_index += 1
                shot_offset = 0.0
    return segments


def _source_info(ctx: StageContext, shot_src: str, warnings: list[str]) -> dict[str, Any]:
    info: dict[str, Any] = {
        "media": shot_src,
        "fps": DEFAULT_FPS,
        "width": DEFAULT_WIDTH,
        "height": DEFAULT_HEIGHT,
    }
    media_info = _media_info(ctx)
    for item in media_info:
        if str(item.get("path") or "") == shot_src:
            info["fps"] = float(item.get("fps") or DEFAULT_FPS)
            info["width"] = int(item.get("width") or DEFAULT_WIDTH)
            info["height"] = int(item.get("height") or DEFAULT_HEIGHT)
            if info["fps"] <= 0:
                info["fps"] = DEFAULT_FPS
            return info
    probe = probe_media(ctx.run.resolve(shot_src))
    if probe.get("has_video"):
        info["fps"] = float(probe.get("fps") or DEFAULT_FPS) or DEFAULT_FPS
        info["width"] = int(probe.get("width") or DEFAULT_WIDTH) or DEFAULT_WIDTH
        info["height"] = int(probe.get("height") or DEFAULT_HEIGHT) or DEFAULT_HEIGHT
    else:
        warnings.append(f"{shot_src}: параметры кадра неизвестны — подставлены 1080p30")
    return info


def _media_info(ctx: StageContext) -> list[dict[str, Any]]:
    try:
        path = ctx.upstream_artifact("ingest", "media_info")
    except StageError:
        return []
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    files = [item for item in payload.get("files") or [] if isinstance(item, dict)]
    return [
        item
        for item in files
        if Path(str(item.get("path") or "")).suffix.lower() in VIDEO_EXTENSIONS
    ]
