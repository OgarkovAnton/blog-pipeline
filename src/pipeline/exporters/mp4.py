"""``edit_plan`` → single mp4 (ffmpeg).

The neutral plan is rendered with one ffmpeg filter graph:

- every video segment is trimmed/scaled and concatenated;
- audio comes from the plan's audio tracks (music, voice, mixes);
- for ``edit`` plans the source audio embedded in video segments is included as
  well (that is where the speech lives in P0), unless the track opts out with
  ``source_audio: false``;
- speed from the plan is applied on both video (``setpts``) and audio
  (``atempo``); ``volume_db`` is honoured on audio and video segments, which is
  how ``normalize`` carries its gain into the render;
- the mixed program audio passes through ``loudnorm`` to the plan's
  ``audio.target_lufs`` / ``true_peak_dbtp`` thresholds, so the rendered file hits
  both the loudness and the peak target (a static gain alone cannot when peaks
  are close).

Transitions and burned captions are out of scope for this adapter (reported as
warnings); CapCut/FCPXML keep them editable.
"""

from __future__ import annotations

from typing import Any

from pipeline.contract import Artifact, StageContext
from pipeline.editplan import media_sources, timeline_duration, tracks_of_kind
from pipeline.errors import StageError
from pipeline.exporters.base import Exporter, ExportResult, register_exporter
from pipeline.media.ffmpeg import loudness, probe
from pipeline.media.process import engine_info, require_binary, run_cmd


@register_exporter
class Mp4Exporter(Exporter):
    name = "mp4"
    version = "2"

    def render(
        self, plan: dict[str, Any], ctx: StageContext, *, options: dict[str, Any]
    ) -> ExportResult:
        require_binary("ffmpeg", hint="brew install ffmpeg")
        warnings: list[str] = []

        video_segments = _segments(plan, "video")
        if not video_segments:
            raise StageError("edit_plan не содержит видеосегментов — mp4-адаптер неприменим")
        include_source_audio = _include_source_audio(plan)
        audio_segments = _segments(plan, "audio")

        sources: list[str] = []
        for segment in [item[0] for item in video_segments] + [item[0] for item in audio_segments]:
            if segment["src"] not in sources:
                sources.append(segment["src"])
        source_index = {src: index for index, src in enumerate(sources)}
        input_paths = [ctx.run.resolve(src) for src in sources]
        for path in input_paths:
            if not path.is_file():
                raise StageError(f"исходник из edit_plan не найден: {path}")
        has_audio = {
            src: _has_audio(input_paths[source_index[src]], warnings, ctx) for src in sources
        }

        width = int(plan["source"]["width"])
        height = int(plan["source"]["height"])
        fps = float(plan["source"]["fps"])

        video_filters: list[str] = []
        video_labels: list[str] = []
        for position, (segment, _track) in enumerate(video_segments):
            label = f"v{position}"
            speed = float(segment.get("speed", 1.0))
            chain = (
                f"[{source_index[segment['src']]}:v]"
                f"trim=start={segment['src_in']:.6f}:end={segment['src_out']:.6f},"
                f"setpts=(PTS-STARTPTS)/{speed:.6f},"
                f"scale={width}:{height}:force_original_aspect_ratio=decrease,"
                f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2,setsar=1,fps={fps:g}"
            )
            video_filters.append(f"{chain}[{label}]")
            video_labels.append(f"[{label}]")
        if len(video_labels) == 1:
            video_filters.append(f"{video_labels[0]}null[vout]")
        else:
            video_filters.append(
                "".join(video_labels) + f"concat=n={len(video_labels)}:v=1:a=0[vout]"
            )

        audio_filters: list[str] = []
        audio_labels: list[str] = []
        for position, (segment, _track) in enumerate(audio_segments):
            if not has_audio.get(segment["src"]):
                warnings.append(f"на источнике {segment['src']} нет аудиодорожки — пропущен")
                continue
            label = f"a{position}"
            audio_filters.append(_audio_chain(segment, source_index, label))
            audio_labels.append(f"[{label}]")
        video_audio_count = 0
        if include_source_audio:
            for position, (segment, _track) in enumerate(video_segments):
                if not has_audio.get(segment["src"]):
                    continue
                label = f"va{position}"
                audio_filters.append(_audio_chain(segment, source_index, label))
                audio_labels.append(f"[{label}]")
                video_audio_count += 1

        if audio_labels:
            if len(audio_labels) == 1:
                audio_filters.append(f"{audio_labels[0]}anull[aout]")
            else:
                audio_filters.append(
                    "".join(audio_labels)
                    + f"amix=inputs={len(audio_labels)}:normalize=0,alimiter=limit=0.95[aout]"
                )

        audio_targets = plan.get("audio") or {}
        if audio_labels:
            target_lufs = float(audio_targets.get("target_lufs", -14.0))
            # 0.5 dB safety margin: loudnorm's measured TP lands a hair above the
            # requested ceiling, and the spec requires TP <= target.
            target_peak = float(audio_targets.get("true_peak_dbtp", -1.0)) - 0.5
            # Trim the loudnorm tail padding so audio length matches the timeline.
            timeline_end = timeline_duration(plan)
            measured = _measure_mix(ctx, input_paths, audio_filters)
            pre_limiter = ""
            if measured:
                needed_gain = target_lufs - float(measured["lufs"])
                peak_room = target_peak - float(measured["true_peak"])
                if needed_gain > peak_room + 0.5:
                    # Peaks block the loudness target: tame them deterministically
                    # (alimiter is deterministic; sidechaincompress was not).
                    ceiling_db = target_peak - needed_gain - 1.0
                    ceiling = max(0.05, min(0.9, 10 ** (ceiling_db / 20.0)))
                    pre_limiter = f"alimiter=limit={ceiling:.3f}:level=false,"
            params = (
                f"I={target_lufs:g}:TP={target_peak:g}:LRA=11:"
                f"measured_I={measured['lufs']:g}:measured_TP={measured['true_peak']:g}:"
                f"measured_LRA={measured['lra']:g}:"
                f"measured_thresh={measured.get('threshold', -70.0):g}:offset=0:linear=false"
                if measured
                else f"I={target_lufs:g}:TP={target_peak:g}:LRA=11"
            )
            audio_filters.append(
                f"[aout]{pre_limiter}loudnorm={params},"
                f"atrim=end={timeline_end:.6f},asetpts=PTS-STARTPTS[aout_norm]"
            )
            audio_output = "[aout_norm]"
        else:
            audio_output = "[aout]"

        output_name = str(options.get("name") or _default_name(ctx.kind))
        output_path = ctx.ensure_dir("export") / output_name

        command = _build_command(
            input_paths,
            video_filters + audio_filters,
            output_path,
            with_audio=bool(audio_labels),
            audio_output=audio_output,
        )
        try:
            run_cmd(command, log=ctx.log)
        except StageError:
            if not audio_labels:
                raise
            ctx.warn("mp4: не удалось свести аудио, рендерю видео без звука")
            command = _build_command(
                input_paths, video_filters, output_path, with_audio=False, audio_output="[aout]"
            )
            run_cmd(command, log=ctx.log)
            audio_labels = []

        metrics = {
            "duration_sec": timeline_duration(plan),
            "segments": len(video_segments),
            "audio_segments": len(audio_labels),
            "source_audio_segments": video_audio_count,
            "size_bytes": output_path.stat().st_size,
            "width": width,
            "height": height,
            "fps": fps,
        }
        if any(segment.get("transitions") for segment, _track in video_segments):
            warnings.append(
                "переходы не встроены в mp4 — они сохраняются в CapCut/FCPXML-адаптерах"
            )
        text_styles = {
            str(track.get("caption_style"))
            for track in plan.get("tracks") or []
            if track.get("kind") == "text"
        }
        if plan.get("captions") and "burned" in text_styles:
            warnings.append("субтитры не выжжены в mp4 (стиль burned — задача адаптера captions)")

        artifact = Artifact(path=ctx.rel(output_path), role="video", meta={"format": "mp4"})
        return ExportResult(
            artifacts=[artifact],
            warnings=warnings,
            metrics=metrics,
            engine=engine_info("ffmpeg", ["ffmpeg", "-version"]),
        )


def _segments(plan: dict[str, Any], kind: str) -> list[tuple[dict[str, Any], dict[str, Any]]]:
    result: list[tuple[dict[str, Any], dict[str, Any]]] = []
    for track in tracks_of_kind(plan, kind):
        if track.get("muted"):
            continue
        for segment in track.get("segments") or []:
            result.append((segment, track))
    result.sort(key=lambda item: item[0]["timeline_in"])
    return result


def _include_source_audio(plan: dict[str, Any]) -> bool:
    """P0 carries speech inside video segments; clip/avatar use dedicated tracks."""
    video_tracks = tracks_of_kind(plan, "video")
    explicit = [track.get("source_audio") for track in video_tracks if "source_audio" in track]
    if explicit:
        return any(bool(value) for value in explicit)
    kind = str((plan.get("meta") or {}).get("kind") or "edit")
    return kind == "edit"


def _has_audio(path: Any, warnings: list[str], ctx: StageContext) -> bool:
    try:
        return bool(probe(path).get("has_audio"))
    except StageError as exc:
        warnings.append(f"не удалось проверить аудиодорожку {path.name}: {exc}")
        ctx.log(f"mp4: probe не удался для {path}: {exc}")
        return False


def _audio_chain(segment: dict[str, Any], source_index: dict[str, int], label: str) -> str:
    speed = float(segment.get("speed", 1.0))
    delay_ms = int(round(float(segment["timeline_in"]) * 1000))
    volume = float(segment.get("volume_db", 0.0) or 0.0)
    return (
        f"[{source_index[segment['src']]}:a]"
        f"atrim=start={segment['src_in']:.6f}:end={segment['src_out']:.6f},"
        "asetpts=PTS-STARTPTS,"
        f"{_atempo_chain(speed)},"
        f"volume={volume:.2f}dB,"
        f"adelay={delay_ms}:all=1,"
        "aresample=48000"
        f"[{label}]"
    )


def _build_command(
    input_paths: list[Any],
    filters: list[str],
    output_path: Any,
    *,
    with_audio: bool,
    audio_output: str = "[aout]",
) -> list[str]:
    command = ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error"]
    for path in input_paths:
        command.extend(["-i", str(path)])
    command.extend(
        ["-filter_complex_threads", "1", "-filter_complex", ";".join(filters), "-map", "[vout]"]
    )
    if with_audio:
        command.extend(["-map", audio_output, "-c:a", "aac", "-b:a", "192k", "-ar", "48000"])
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
            "-fflags",
            "+bitexact",
            "-flags:a",
            "+bitexact",
            str(output_path),
        ]
    )
    return command


def _measure_mix(
    ctx: StageContext, input_paths: list[Any], audio_filters: list[str]
) -> dict[str, Any] | None:
    """Render the audio mix once and measure it for the loudnorm second pass."""
    temp = ctx.ensure_dir("render") / "export_audio.wav"
    command = ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error"]
    for path in input_paths:
        command.extend(["-i", str(path)])
    command.extend(
        [
            "-filter_complex",
            ";".join(audio_filters),
            "-map",
            "[aout]",
            "-c:a",
            "pcm_s24le",
            "-ar",
            "48000",
            str(temp),
        ]
    )
    try:
        run_cmd(command, log=ctx.log)
        measured = loudness(temp)
    except StageError as exc:
        ctx.log(f"mp4: не удалось измерить микс ({exc}) — loudnorm одним проходом")
        return None
    finally:
        temp.unlink(missing_ok=True)
    if measured.get("silent") or measured.get("lufs") is None:
        return None
    return measured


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


def resolve_media(plan: dict[str, Any], run_dir: Any) -> list[Any]:
    return [run_dir / src for src in media_sources(plan)]
