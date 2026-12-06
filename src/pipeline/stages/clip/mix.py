"""``mix`` stage (P1): gain staging, ducking, crossfades → ``mix/mix.wav`` (§5).

One ffmpeg ``filter_complex`` pass does everything: every track is resampled to
48 kHz stereo and gain-staged to the LUFS target of its role, fragments of one
role are joined with ``acrossfade`` when there is more than one, music is ducked
under voice with a time-gated ``volume`` envelope derived from the voice activity
(``sidechaincompress`` is non-deterministic across runs, so it is not used) and
the buses are summed with ``amix``. The result is a deterministic 48 kHz /
24-bit PCM wav; ``mix/mix_report.json`` records what was done and what came out.
"""

from __future__ import annotations

import json
from typing import Any

from pipeline.contract import Stage, StageContext, StageReport
from pipeline.errors import StageError
from pipeline.media.process import engine_info, require_binary, run_cmd
from pipeline.registry import register
from pipeline.stages.clip.audio_analyze import measure_loudness, probe_media

SAMPLE_RATE = 48000
MAX_GAIN_DB = 30.0
DUCK_RATIO = 20.0
MUSIC_ROLES = ("music", "instrumental")
MAX_DUCK_EXPRESSION_CHARS = 4000


def _voice_activity(
    ctx: StageContext, tracks: list[dict[str, Any]], warnings: list[str]
) -> list[tuple[float, float]]:
    """Speech intervals of the first voice track (deterministic silencedetect)."""
    from pipeline.media.ffmpeg import silences

    voice = next((track for track in tracks if track.get("role") == "voice"), None)
    if voice is None:
        return []
    path = ctx.run.resolve(str(voice.get("path")))
    duration = float(voice.get("duration_sec") or 0.0)
    if not path.is_file() or duration <= 0:
        return []
    try:
        gaps = silences(path, -35.0, 0.3)
    except StageError as exc:
        warnings.append(f"ducking: анализ речи недоступен ({exc})")
        return []
    speech: list[tuple[float, float]] = []
    cursor = 0.0
    for start, end in sorted(gaps):
        start = max(0.0, float(start))
        end = min(duration, float(end))
        if start - cursor >= 0.15:
            speech.append((round(cursor, 3), round(start, 3)))
        cursor = max(cursor, end)
    if duration - cursor >= 0.15:
        speech.append((round(cursor, 3), round(duration, 3)))
    return speech


@register
class Mix(Stage):
    name = "mix"
    kind = "clip"
    version = "1"
    requires = ("ingest", "audio_analyze")

    def run(self, ctx: StageContext) -> StageReport:
        require_binary("ffmpeg", hint="brew install ffmpeg")
        behavior = ctx.behavior.get("mix") or {}
        info = _load_audio_info(ctx)
        tracks = list(info.get("tracks") or [])
        if not tracks:
            raise StageError("audio_analyze не нашёл аудиодорожек — сводить нечего")

        warnings: list[str] = []
        for track in tracks:
            if track.get("lufs") is None and track.get("gain_to_target_db") is None:
                warnings.append(f"{track['path']}: уровень не измерен — gain 0 dB")

        roles_present = {str(track.get("role")) for track in tracks}
        if "voice" not in roles_present:
            warnings.append("voice-дорожки нет: ducking не применяется")
        if not roles_present & set(MUSIC_ROLES):
            warnings.append("музыкальной дорожки нет: микс собран без музыки")

        crossfade = behavior.get("crossfade") or {}
        ducking = behavior.get("ducking") or {}
        speech = _voice_activity(ctx, tracks, warnings)
        graph = _build_graph(
            tracks,
            crossfade=crossfade,
            ducking=ducking,
            warnings=warnings,
            speech=speech,
        )
        if not graph.input_paths:
            raise StageError("не удалось собрать ни одного аудиобуса для микса")

        output = ctx.ensure_dir("mix") / "mix.wav"
        argv = ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error"]
        for path in graph.input_paths:
            argv.extend(["-i", str(ctx.run.resolve(path))])
        argv.extend(
            [
                "-filter_complex_threads",
                "1",
                "-filter_complex",
                ";".join(graph.filters),
                "-map",
                f"[{graph.output_label}]",
                "-ar",
                str(SAMPLE_RATE),
                "-ac",
                "2",
                "-c:a",
                "pcm_s24le",
                "-fflags",
                "+bitexact",
                "-flags:a",
                "+bitexact",
                str(output),
            ]
        )
        ctx.log(f"сведение: {len(graph.input_paths)} вход(ов), {len(graph.buses)} бус(ов)")
        run_cmd(argv, check=True, log=ctx.log)

        final = measure_loudness(output)
        duration = float(probe_media(output).get("duration_sec") or 0.0)
        lufs_out = final.get("input_i")
        peak_out = final.get("input_tp")
        if peak_out is not None and peak_out > -0.1:
            warnings.append(f"итоговый true peak {peak_out:.2f} dBTP близок к клиппингу")
        if lufs_out is not None:
            ctx.log(f"микс: {lufs_out:.2f} LUFS, true peak {peak_out} dBTP")

        report = {
            "tracks": [
                {
                    "path": track.get("path"),
                    "role": track.get("role"),
                    "lufs_in": track.get("lufs"),
                    "true_peak_in": track.get("true_peak"),
                    "gain_db": track.get("gain_to_target_db") or 0.0,
                    "target_lufs": track.get("target_lufs"),
                }
                for track in tracks
            ],
            "crossfades": graph.crossfades,
            "ducking": {
                **_ducking_report(tracks, ducking),
                "method": "gated_volume",
                "speech_intervals": len(speech),
            },
            "output": {
                "path": ctx.rel(output),
                "duration_sec": round(duration, 3),
                "lufs_out": lufs_out,
                "true_peak_dbtp": peak_out,
                "sample_rate": SAMPLE_RATE,
                "bit_depth": 24,
            },
            "warnings": warnings,
        }
        report_path = ctx.ensure_dir("mix") / "mix_report.json"
        report_path.write_text(
            json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        ctx.log(f"микс готов: {ctx.rel(output)} ({duration:.2f} с)")
        return ctx.report(
            artifacts=[
                ctx.artifact(output, "mix", duration_sec=round(duration, 3)),
                ctx.artifact(report_path, "mix_report"),
            ],
            metrics={
                "tracks": len(tracks),
                "buses": len(graph.buses),
                "crossfades": len(graph.crossfades),
                "duration_sec": round(duration, 3),
                "lufs_out": lufs_out,
                "true_peak_dbtp": peak_out,
            },
            engine=engine_info("ffmpeg", ["ffmpeg", "-version"]),
            warnings=warnings,
        )


class _Graph:
    def __init__(
        self,
        filters: list[str],
        input_paths: list[str],
        buses: list[tuple[str, str]],
        crossfades: list[dict[str, Any]],
        output_label: str,
    ) -> None:
        self.filters = filters
        self.input_paths = input_paths
        self.buses = buses
        self.crossfades = crossfades
        self.output_label = output_label


def _load_audio_info(ctx: StageContext) -> dict[str, Any]:
    try:
        path = ctx.upstream_artifact("audio_analyze", "audio_info")
    except StageError as exc:
        raise StageError(f"нет артефакта audio_info: {exc}") from exc
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise StageError(f"audio_info.json не читается: {exc}") from exc
    if not isinstance(payload, dict):
        raise StageError("audio_info.json: ожидался JSON-объект")
    return payload


def _build_graph(
    tracks: list[dict[str, Any]],
    *,
    crossfade: dict[str, Any],
    ducking: dict[str, Any],
    warnings: list[str],
    speech: list[tuple[float, float]] | None = None,
) -> _Graph:
    """Per-role chains → buses → ducking → final mix label."""
    filters: list[str] = []
    input_paths: list[str] = []
    source_index: dict[str, int] = {}
    by_role: dict[str, list[dict[str, Any]]] = {}
    for track in tracks:
        source = str(track.get("path") or "")
        if not source:
            continue
        by_role.setdefault(str(track.get("role") or "music"), []).append(track)
        if source not in source_index:
            source_index[source] = len(input_paths)
            input_paths.append(source)

    buses: list[tuple[str, str]] = []
    crossfade_points: list[dict[str, Any]] = []
    cf_enabled = bool(crossfade.get("enabled", True))
    cf_sec = float(crossfade.get("sec", 0.8) or 0.0)

    for role, role_tracks in by_role.items():
        labels: list[str] = []
        durations: list[float] = []
        for position, track in enumerate(role_tracks):
            source = str(track["path"])
            index = source_index[source]
            gain = float(track.get("gain_to_target_db") or 0.0)
            gain = max(-MAX_GAIN_DB, min(MAX_GAIN_DB, gain))
            label = f"{_label(role)}_{position}"
            filters.append(
                f"[{index}:a]aresample={SAMPLE_RATE},"
                f"aformat=sample_fmts=fltp:channel_layouts=stereo,"
                f"volume={gain:.2f}dB[{label}]"
            )
            labels.append(label)
            durations.append(float(track.get("duration_sec") or 0.0))

        if cf_enabled and len(labels) > 1 and cf_sec > 0:
            chain_filters, final_label, points = _crossfade_chain(role, labels, durations, cf_sec)
            filters.extend(chain_filters)
            crossfade_points.extend(points)
            buses.append((role, final_label))
        elif len(labels) == 1:
            buses.append((role, labels[0]))
        else:
            bus_label = f"{_label(role)}_bus"
            joined = "".join(f"[{label}]" for label in labels)
            filters.append(
                f"{joined}amix=inputs={len(labels)}:normalize=0:duration=longest[{bus_label}]"
            )
            buses.append((role, bus_label))

    # Ducking: music/instrumental buses get a static gain while the voice speaks.
    # A time-gated ``volume`` envelope is deterministic; ``sidechaincompress``
    # produced different bytes for the same input (review/recheck finding).
    voice = next((label for role, label in buses if role == "voice"), None)
    depth = float(ducking.get("depth_db", -18.0))
    speech = list(speech or [])
    ducked: list[tuple[str, str]] = []
    for role, label in buses:
        if role in MUSIC_ROLES and voice is not None and depth < 0 and speech:
            ducked_label = f"{_label(role)}_duck"
            gain = 10 ** (depth / 20.0)
            enable = "+".join(f"between(t,{start:.3f},{end:.3f})" for start, end in speech)
            if len(enable) <= MAX_DUCK_EXPRESSION_CHARS:
                filters.append(
                    f"[{label}]volume=volume='if(gt({enable},0),{gain:.6f},1)':eval=frame"
                    f"[{ducked_label}]"
                )
                ducked.append((role, ducked_label))
            else:
                warnings.append(
                    f"ducking: слишком дробная речь — музыка приглушена постоянно ({depth:.1f} dB)"
                )
                filters.append(f"[{label}]volume={gain:.6f}[{ducked_label}]")
                ducked.append((role, ducked_label))
        elif role in MUSIC_ROLES and voice is not None and depth < 0 and not speech:
            warnings.append("ducking не применён: в voice-дорожке не найдено речи")
            ducked.append((role, label))
        else:
            ducked.append((role, label))

    final_labels = [label for _, label in ducked]
    # No limiter here: ``alimiter`` is non-deterministic across runs (QA found
    # different mix.wav bytes for the same input). Peak control happens in
    # ``master`` (loudnorm), which keeps the mix reproducible.
    if len(final_labels) == 1:
        filters.append(f"[{final_labels[0]}]anull[mixout]")
    else:
        joined = "".join(f"[{label}]" for label in final_labels)
        filters.append(
            f"{joined}amix=inputs={len(final_labels)}:normalize=0:duration=longest[mixout]"
        )
    return _Graph(filters, input_paths, buses, crossfade_points, "mixout")


def _crossfade_chain(
    role: str, labels: list[str], durations: list[float], cf_sec: float
) -> tuple[list[str], str, list[dict[str, Any]]]:
    """Sequential ``acrossfade`` between fragments of one role."""
    filters: list[str] = []
    points: list[dict[str, Any]] = []
    current = labels[0]
    elapsed = durations[0] if durations else 0.0
    for position in range(1, len(labels)):
        duration = min(cf_sec, max(0.05, min(elapsed, durations[position]) * 0.5))
        label = f"{_label(role)}_x{position}"
        filters.append(f"[{current}][{labels[position]}]acrossfade=d={duration:.3f}[{label}]")
        points.append(
            {
                "role": role,
                "at": round(max(0.0, elapsed - duration), 3),
                "duration_sec": round(duration, 3),
            }
        )
        elapsed = elapsed + durations[position] - duration
        current = label
    return filters, current, points


def _label(role: str) -> str:
    return "".join(char if char.isalnum() else "_" for char in role)


def _duck_threshold(tracks: list[dict[str, Any]], warnings: list[str], depth: float) -> float:
    voice_levels = [
        float(track["lufs"])
        for track in tracks
        if track.get("role") == "voice" and track.get("lufs") is not None
    ]
    if not voice_levels:
        message = "уровень voice не измерен — порог ducking по умолчанию"
        if message not in warnings:
            warnings.append(message)
        return 0.05
    threshold_db = max(voice_levels) - depth
    threshold_db = min(threshold_db, -3.0)
    return 10 ** (threshold_db / 20.0)


def _ducking_report(tracks: list[dict[str, Any]], ducking: dict[str, Any]) -> dict[str, Any]:
    has_voice = any(track.get("role") == "voice" for track in tracks)
    has_music = any(track.get("role") in MUSIC_ROLES for track in tracks)
    depth = float(ducking.get("depth_db", -18.0))
    return {
        "enabled": bool(has_voice and has_music and depth < 0),
        "depth_db": depth,
        "attack_ms": float(ducking.get("attack_ms", 20.0)),
        "release_ms": float(ducking.get("release_ms", 300.0)),
        "ratio": DUCK_RATIO,
    }
