"""``shot_select`` stage (P1): scene boundaries and technical quality (§7).

Boundaries come from scenedetect (if installed), otherwise from ffmpeg's scene
score (``select='gt(scene,0.3)',showinfo``). When neither produces cuts — or the
source is a single continuous take — the stage degrades to a uniform grid of
``clip.min_shot_sec`` (at least 2 s) slices with a warning, so a clip can always
be built. Sharpness is estimated with ffmpeg ``blurdetect``; a shot is selected
when it is long enough and not completely soft.
"""

from __future__ import annotations

import importlib.util
import json
import re
from pathlib import Path
from typing import Any

from pipeline.contract import Stage, StageContext, StageReport
from pipeline.errors import StageError
from pipeline.media.process import engine_info, require_binary, run_cmd
from pipeline.registry import register
from pipeline.stages.clip.audio_analyze import (
    VIDEO_EXTENSIONS,
    _media_files,
    probe_media,
)

SCENE_THRESHOLD = 0.3
UNIFORM_STEP_SEC = 2.0
MIN_QUALITY = 0.15
BLUR_MAX = 30.0  # blurdetect: higher = softer; ~30 is unusable
PTS_PATTERN = re.compile(r"pts_time:\s*([0-9.]+)")
BLUR_PATTERN = re.compile(r"lavfi\.blur=\s*([0-9.]+)")


@register
class ShotSelect(Stage):
    name = "shot_select"
    kind = "clip"
    version = "1"
    requires = ("ingest",)

    def run(self, ctx: StageContext) -> StageReport:
        require_binary("ffmpeg", hint="brew install ffmpeg")
        warnings: list[str] = []
        min_shot = float((ctx.behavior.get("clip") or {}).get("min_shot_sec", 1.0))

        videos = [
            item
            for item in _media_files(ctx, warnings)
            if Path(item["rel"]).suffix.lower() in VIDEO_EXTENSIONS
        ]
        if not videos:
            raise StageError("в прогоне нет видеофайлов — отбирать шоты нечего")

        cut_map: dict[str, list[float]] = {}
        engines: set[str] = set()
        for item in videos:
            engine, cuts = _detect_scenes(Path(item["abs"]))
            engines.add(engine)
            cut_map[item["rel"]] = cuts
        engine = (
            "scenedetect"
            if "scenedetect" in engines
            else ("ffmpeg" if "ffmpeg" in engines else "uniform")
        )
        if "uniform" in engines:
            warnings.append(
                "scenedetect и сценный детектор ffmpeg не дали границ — равномерная нарезка"
            )

        shots: list[dict[str, Any]] = []
        for item in videos:
            rel_path = item["rel"]
            info = probe_media(item["abs"])
            duration = float(info.get("duration_sec") or 0.0)
            if duration <= 0.01:
                warnings.append(f"{rel_path}: не удалось определить длительность — файл пропущен")
                continue
            boundaries = _boundaries_for(cut_map.get(rel_path, []), duration, min_shot)
            for start, end in boundaries:
                quality = _shot_quality(Path(item["abs"]), start, end)
                shots.append(
                    {
                        "src": rel_path,
                        "start": round(start, 3),
                        "end": round(end, 3),
                        "duration_sec": round(end - start, 3),
                        "quality": quality,
                    }
                )

        if not shots:
            raise StageError("не удалось нарезать ни одного шота — проверьте видеофайлы")

        shots.sort(key=lambda shot: (shot["src"], shot["start"]))
        for shot in shots:
            shot["selected"] = shot["duration_sec"] >= min_shot and shot["quality"] >= MIN_QUALITY
        if not any(shot["selected"] for shot in shots):
            best = max(shots, key=lambda shot: (shot["quality"], shot["duration_sec"]))
            best["selected"] = True
            warnings.append("все шоты отбракованы — оставлен лучший по резкости и длительности")
        dropped = sum(1 for shot in shots if not shot["selected"])
        if dropped:
            warnings.append(f"отбраковано шотов: {dropped} (короче {min_shot:g} с или размытые)")

        payload = {
            "shots": shots,
            "engine": engine,
            "min_shot_sec": min_shot,
            "selected": sum(1 for shot in shots if shot["selected"]),
            "warnings": warnings,
        }
        output = ctx.ensure_dir("edit") / "shots.json"
        output.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        ctx.log(
            f"шоты: {len(shots)} найдено, {payload['selected']} отобрано "
            f"(движок {engine}, минимум {min_shot:g} с)"
        )
        return ctx.report(
            artifacts=[ctx.artifact(output, "shots", engine=engine)],
            metrics={
                "shots": len(shots),
                "selected": payload["selected"],
                "engine": engine,
                "min_shot_sec": min_shot,
            },
            engine=engine_info("ffmpeg", ["ffmpeg", "-version"]),
            warnings=warnings,
        )


def _boundaries_for(
    cuts_in: list[float], duration: float, min_shot: float
) -> list[tuple[float, float]]:
    cuts = [cut for cut in cuts_in if 0.0 < cut < duration]
    if not cuts:
        step = max(min_shot, UNIFORM_STEP_SEC)
        cuts = []
        position = step
        while position < duration - 0.05:
            cuts.append(position)
            position += step
    points = [0.0, *sorted({round(cut, 3) for cut in cuts}), round(duration, 3)]
    spans: list[list[float]] = [
        [points[index], points[index + 1]] for index in range(len(points) - 1)
    ]
    spans = _merge_short(spans, min_shot)
    return [(start, end) for start, end in spans if end - start > 0.01]


def _merge_short(spans: list[list[float]], min_shot: float) -> list[list[float]]:
    merged: list[list[float]] = []
    for start, end in spans:
        if merged and end - start < min_shot:
            merged[-1][1] = end
        else:
            merged.append([start, end])
    return merged


def _detect_scenes(path: Path) -> tuple[str, list[float]]:
    """Scene cut times of one file plus the detector that produced them."""
    if importlib.util.find_spec("scenedetect") is not None:
        try:
            return "scenedetect", _scenes_scenedetect(path)
        except Exception:  # noqa: BLE001 - optional engine: fall through to ffmpeg
            pass
    try:
        cuts = _scenes_ffmpeg(path)
    except StageError:
        cuts = []
    if not cuts:
        return "uniform", []
    return "ffmpeg", cuts


def _scenes_scenedetect(path: Path) -> list[float]:
    from scenedetect import ContentDetector, detect

    scenes = detect(str(path), ContentDetector())
    return [
        float(start.seconds if hasattr(start, "seconds") else start.get_seconds())
        for start, _ in scenes[1:]
    ]


def _scenes_ffmpeg(path: Path) -> list[float]:
    result = run_cmd(
        [
            "ffmpeg",
            "-hide_banner",
            "-nostats",
            "-i",
            str(path),
            "-filter:v",
            f"select='gt(scene,{SCENE_THRESHOLD})',showinfo",
            "-an",
            "-f",
            "null",
            "-",
        ],
        check=False,
        quiet=True,
    )
    return [float(match) for match in PTS_PATTERN.findall(result.stderr or "")]


def _shot_quality(path: Path, start: float, end: float) -> float:
    middle = max(start, (start + end) / 2.0)
    result = run_cmd(
        [
            "ffmpeg",
            "-hide_banner",
            "-nostats",
            "-ss",
            f"{middle:.3f}",
            "-i",
            str(path),
            "-frames:v",
            "1",
            "-vf",
            "blurdetect,metadata=mode=print:file=-",
            "-an",
            "-f",
            "null",
            "-",
        ],
        check=False,
        quiet=True,
    )
    values = [float(match) for match in BLUR_PATTERN.findall(result.stdout or "")]
    if not values:
        values = [float(match) for match in BLUR_PATTERN.findall(result.stderr or "")]
    if not values:
        return 0.6
    blur = sum(values) / len(values)
    return round(max(0.0, min(1.0, 1.0 - blur / BLUR_MAX)), 3)
