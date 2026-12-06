"""``speed_ramp`` stage, kind=clip: beat-aware speed changes on the video track.

When ``clip.speed_ramp.enabled`` is false the stage reports ``skip`` with
``metrics.enabled: false`` and leaves the plan alone. When enabled, each video
segment keeps its timeline slot (cuts stay on beats, audio stays in sync) but
plays 0.8–1.25× faster: segments starting on a downbeat are pushed forward, the
rest are gently slowed, both by at most 10 % scaled by how exactly the cut hits
the beat grid. Source consumption is re-balanced inside the shot, so no segment
reads past the material it was cut from.
"""

from __future__ import annotations

import json
from typing import Any

from pipeline.contract import STATUS_SKIP, Stage, StageContext, StageReport
from pipeline.editplan import timeline_duration, tracks_of_kind
from pipeline.errors import StageError
from pipeline.registry import register

MIN_SPEED = 0.8
MAX_SPEED = 1.25
MAX_RAMP = 0.10


@register
class SpeedRamp(Stage):
    name = "speed_ramp"
    kind = "clip"
    version = "1"
    requires = ("timeline_build", "beat_map")

    def run(self, ctx: StageContext) -> StageReport:
        enabled = bool(((ctx.behavior.get("clip") or {}).get("speed_ramp") or {}).get("enabled"))
        if not enabled:
            ctx.log("рампы скорости выключены — этап пропущен")
            return ctx.report(
                status=STATUS_SKIP,
                metrics={"enabled": False, "ramped": 0},
            )
        if not ctx.plan_path().is_file():
            raise StageError("edit_plan.json не найден — рампы скорости некуда расставить")
        plan = ctx.load_plan()
        video_tracks = tracks_of_kind(plan, "video")
        if not video_tracks:
            raise StageError("edit_plan не содержит видеодорожек — рампы неприменимы")

        beats = _load_beats(ctx)
        period = 60.0 / float(beats.get("bpm") or 0.0) if beats.get("bpm") else 0.0
        grid = _grid(beats)
        downbeats = set(round(float(value), 3) for value in beats.get("downbeats") or [])

        ramped = 0
        speeds: list[float] = []
        for track in video_tracks:
            for segment in track.get("segments") or []:
                speed = _target_speed(segment, grid, downbeats, period)
                slot = (float(segment["src_out"]) - float(segment["src_in"])) / float(
                    segment.get("speed", 1.0) or 1.0
                )
                if slot <= 0:
                    continue
                longest = segment.get("shot_src_out")
                if longest is not None:
                    available = float(longest) - float(segment["src_in"])
                    if available > 0:
                        speed = min(speed, available / slot)
                speed = max(MIN_SPEED, min(MAX_SPEED, round(speed, 4)))
                if abs(speed - float(segment.get("speed", 1.0))) < 1e-4:
                    continue
                segment["speed"] = speed
                segment["src_out"] = round(float(segment["src_in"]) + slot * speed, 6)
                ramped += 1
                speeds.append(speed)

        if ramped:
            ctx.save_plan(plan)
        else:
            ctx.log("рампы скорости не изменили план (материала/сетки недостаточно)")
        metrics = {
            "enabled": True,
            "ramped": ramped,
            "speed_min": round(min(speeds), 3) if speeds else 1.0,
            "speed_max": round(max(speeds), 3) if speeds else 1.0,
            "speed_mean": round(sum(speeds) / len(speeds), 3) if speeds else 1.0,
            "duration_sec": timeline_duration(plan),
        }
        ctx.log(f"рампы скорости: изменено сегментов {ramped} из {len(grid) or '—'}")
        artifacts = [ctx.artifact(ctx.plan_path(), "edit_plan")] if ramped else []
        return ctx.report(artifacts=artifacts, metrics=metrics)


def _load_beats(ctx: StageContext) -> dict[str, Any]:
    try:
        path = ctx.upstream_artifact("beat_map", "beat_map")
    except StageError:
        return {}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return payload if isinstance(payload, dict) else {}


def _grid(beats: dict[str, Any]) -> list[float]:
    values = [float(value) for value in beats.get("beats") or []]
    downbeats = [float(value) for value in beats.get("downbeats") or []]
    if len(downbeats) >= 2:
        merged = sorted({*values, *downbeats})
        return merged
    return sorted(values)


def _target_speed(
    segment: dict[str, Any],
    grid: list[float],
    downbeats: set[float],
    period: float,
) -> float:
    if period <= 0 or not grid:
        return 1.0
    start = round(float(segment.get("timeline_in", 0.0)), 3)
    nearest = min(grid, key=lambda point: abs(point - start)) if grid else start
    distance = abs(nearest - start)
    alignment = max(0.0, 1.0 - distance / (0.25 * period))
    direction = 1.0 if round(nearest, 3) in downbeats else -1.0
    return 1.0 + direction * MAX_RAMP * alignment
