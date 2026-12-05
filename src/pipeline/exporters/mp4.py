"""``edit_plan`` → single mp4 (ffmpeg).

The neutral plan is rendered with one ffmpeg filter graph: every video segment
is trimmed/scaled and concatenated, every audio segment is trimmed, delayed to
its timeline position and mixed. Speed from the plan is applied on both video
(``setpts``) and audio (``atempo``).

Transitions and burned captions are out of scope for this adapter (they are
reported as warnings); CapCut/FCPXML keep them editable.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from pipeline.contract import Artifact, StageContext
from pipeline.editplan import media_sources, timeline_duration, tracks_of_kind
from pipeline.errors import StageError
from pipeline.exporters.base import Exporter, ExportResult, register_exporter
from pipeline.media.process import engine_info, require_binary, run_cmd


@register_exporter
class Mp4Exporter(Exporter):
    name = "mp4"
    version = "1"

    def render(
        self, plan: dict[str, Any], ctx: StageContext, *, options: dict[str, Any]
    ) -> ExportResult:
        require_binary("ffmpeg", hint="brew install ffmpeg")
        warnings: list[str] = []
        video_segments: list[tuple[str, dict[str, Any], int]] = []
        audio_segments: list[tuple[str, dict[str, Any], int]] = []

        for track in tracks_of_kind(plan, "video"):
            if track.get("muted"):
                continue
            for segment in track.get("segments") or []:
                video_segments.append((track["id"], segment, 0))
        for track in tracks_of_kind(plan, "audio"):
            if track.get("muted"):
                continue
            for segment in track.get("segments") or []:
                audio_segments.append((track["id"], segment, 0))

        video_segments.sort(key=lambda item: item[1]["timeline_in"])
        if not video_segments:
            raise StageError("edit_plan не содержит видеосегментов — mp4-адаптер неприменим")

        sources: list[str] = []
        for segment in [item[1] for item in video_segments] + [item[1] for item in audio_segments]:
            if segment["src"] not in sources:
                sources.append(segment["src"])
        source_index = {src: index for index, src in enumerate(sources)}
        input_paths = [ctx.run.resolve(src) for src in sources]
        for path in input_paths:
            if not path.is_file():
                raise StageError(f"исходник из edit_plan не найден: {path}")

        width = int(plan["source"]["width"])
        height = int(plan["source"]["height"])
        fps = float(plan["source"]["fps"])

        filters: list[str] = []
        video_labels: list[str] = []
        for position, (_, segment, _) in enumerate(video_segments):
            label = f"v{position}"
            speed = float(segment.get("speed", 1.0))
            chain = (
                f"[{source_index[segment['src']]}:v]"
                f"trim=start={segment['src_in']:.6f}:end={segment['src_out']:.6f},"
                f"setpts=(PTS-STARTPTS)/{speed:.6f},"
                f"scale={width}:{height}:force_original_aspect_ratio=decrease,"
                f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2,setsar=1,fps={fps:g}"
            )
            filters.append(f"{chain}[{label}]")
            video_labels.append(f"[{label}]")

        if len(video_labels) == 1:
            filters.append(f"{video_labels[0]}null[vout]")
        else:
            filters.append("".join(video_labels) + f"concat=n={len(video_labels)}:v=1:a=0[vout]")

        audio_labels: list[str] = []
        for position, (_, segment, _) in enumerate(audio_segments):
            source = segment["src"]
            speed = float(segment.get("speed", 1.0))
            delay_ms = int(round(float(segment["timeline_in"]) * 1000))
            volume = float(segment.get("volume_db", 0.0))
            chain = (
                f"[{source_index[source]}:a]"
                f"atrim=start={segment['src_in']:.6f}:end={segment['src_out']:.6f},"
                "asetpts=PTS-STARTPTS,"
                f"{_atempo_chain(speed)},"
                f"volume={volume:.2f}dB,"
                f"adelay={delay_ms}:all=1,"
                "aresample=48000"
            )
            label = f"a{position}"
            filters.append(f"{chain}[{label}]")
            audio_labels.append(f"[{label}]")

        if audio_labels:
            if len(audio_labels) == 1:
                filters.append(f"{audio_labels[0]}anull[aout]")
            else:
                filters.append(
                    "".join(audio_labels)
                    + f"amix=inputs={len(audio_labels)}:normalize=0,alimiter=limit=0.95[aout]"
                )

        output_name = str(options.get("name") or _default_name(ctx.kind))
        output_path = ctx.ensure_dir("export") / output_name

        command = ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error"]
        for path in input_paths:
            command.extend(["-i", str(path)])
        command.extend(["-filter_complex", ";".join(filters), "-map", "[vout]"])
        if audio_labels:
            command.extend(["-map", "[aout]", "-c:a", "aac", "-b:a", "192k", "-ar", "48000"])
        else:
            command.append("-an")
        command.extend(
            [
                "-c:v",
                "libx264",
                "-preset",
                "medium",
                "-crf",
                "20",
                "-pix_fmt",
                "yuv420p",
                "-movflags",
                "+faststart",
                str(output_path),
            ]
        )

        try:
            run_cmd(command, log=ctx.log, timeout=None)
        except StageError:
            if not audio_labels:
                raise
            ctx.warn("mp4: не удалось свести аудио, рендерю видео без звука")
            command = _without_audio(command)
            run_cmd(command, log=ctx.log)
            audio_labels = []

        metrics = {
            "duration_sec": timeline_duration(plan),
            "segments": len(video_segments),
            "audio_segments": len(audio_labels),
            "size_bytes": output_path.stat().st_size,
            "width": width,
            "height": height,
            "fps": fps,
        }
        if any(segment.get("transitions") for _, segment, _ in video_segments):
            warnings.append(
                "переходы не встроены в mp4 — они сохраняются в CapCut/FCPXML-адаптерах"
            )
        if plan.get("captions"):
            warnings.append("субтитры не выжжены в mp4 (стиль burned — задача адаптера captions)")

        artifact = Artifact(path=ctx.rel(output_path), role="video", meta={"format": "mp4"})
        return ExportResult(
            artifacts=[artifact],
            warnings=warnings,
            metrics=metrics,
            engine=engine_info("ffmpeg", ["ffmpeg", "-version"]),
        )


def _default_name(kind: str) -> str:
    return {"clip": "clip.mp4", "avatar": "avatar.mp4"}.get(kind, "video.mp4")


def _atempo_chain(speed: float) -> str:
    """ffmpeg atempo only accepts 0.5–2.0 per instance; chain for extremes."""
    remaining = max(speed, 0.01)
    parts: list[str] = []
    while remaining > 2.0:
        parts.append("atempo=2.0")
        remaining /= 2.0
    while remaining < 0.5:
        parts.append("atempo=0.5")
        remaining /= 0.5
    parts.append(f"atempo={remaining:.6f}")
    return ",".join(parts)


def _without_audio(command: list[str]) -> list[str]:
    """Rebuild the arg list dropping audio mappings and codecs."""
    result: list[str] = []
    skip_next = False
    for token in command:
        if skip_next:
            skip_next = False
            continue
        if token in {"-map", "-c:a", "-b:a", "-ar"}:
            skip_next = True
            continue
        if token == "[aout]":
            continue
        result.append(token)
    # ensure -an sits right before the output path (last argument)
    output = result.pop()
    result.extend(["-an", output])
    return result


def dump_plan(plan: dict[str, Any]) -> str:  # pragma: no cover - debugging helper
    return json.dumps(plan, ensure_ascii=False, indent=2)


def resolve_media(plan: dict[str, Any], run_dir: Path) -> list[Path]:
    return [run_dir / src for src in media_sources(plan)]
