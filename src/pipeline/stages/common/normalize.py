"""``normalize`` stage: EBU R128 target applied to the timeline.

Design note (integration, 2026-12-06): the plan is the single source of truth and
the timeline is trimmed, so normalising a whole source file and layering it as an
extra audio track desynchronises from the cuts and doubles audio in the mp4
adapter. Instead the stage measures the program audio, computes one corrective
gain (bounded by the true-peak target) and writes it into the plan: every audio
segment gets ``volume_db`` and every video segment gets the same key, so adapters
that support per-segment volume inherit the normalisation.

Targets: ``edit.audio.target_lufs`` (-14), ``clip.mix.master.*`` and
``avatar.audio.target_lufs``.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from pipeline.contract import Stage, StageContext, StageReport
from pipeline.errors import PlanError, StageError
from pipeline.media.ffmpeg import loudness, probe
from pipeline.media.process import engine_info, run_cmd
from pipeline.registry import register
from pipeline.stages.common.ingest import media_entries

GAIN_MIN_DB = -30.0
GAIN_MAX_DB = 30.0
VOLUME_MIN_DB = -60.0
VOLUME_MAX_DB = 24.0


@register
class Normalize(Stage):
    name = "normalize"
    kind = None
    version = "1"
    requires = ("timeline_build", "compose")

    def run(self, ctx: StageContext) -> StageReport:
        target_lufs, target_peak = _targets(ctx)
        plan_path = ctx.plan_path()
        if not plan_path.is_file():
            ctx.warn("edit_plan.json ещё не построен — нормализация не применена")
            return ctx.report(metrics={"target_lufs": target_lufs, "applied": False})

        try:
            plan = ctx.load_plan()
        except PlanError as exc:
            raise StageError(f"не удалось прочитать edit_plan.json: {exc}") from exc

        previous = (plan.get("meta") or {}).get("normalization") or {}
        if previous.get("applied"):
            ctx.log("громкость уже нормализована — этап пропущен")
            return ctx.report(
                metrics={
                    "target_lufs": target_lufs,
                    "target_true_peak": target_peak,
                    "applied": True,
                    "reused": True,
                    "gain_db": previous.get("gain_db"),
                },
                status="skip",
            )

        program = _render_program_audio(ctx, plan)
        source = program or _source_audio(ctx)
        if source is None:
            ctx.warn("аудио для нормализации не найдено — этап пропущен")
            return ctx.report(metrics={"target_lufs": target_lufs, "applied": False})

        measured = loudness(source)
        program_is_temp = program is not None
        lufs_in = measured.get("lufs")
        true_peak = measured.get("true_peak")
        if measured.get("silent") or lufs_in is None:
            ctx.warn("аудио — цифровая тишина: нормализация пропущена")
            _store_normalization(ctx, plan, applied=True, gain_db=0.0, silent=True)
            return ctx.report(
                metrics={
                    "lufs_in": None,
                    "true_peak_dbtp": None,
                    "target_lufs": target_lufs,
                    "target_true_peak": target_peak,
                    "gain_db": 0.0,
                    "applied": False,
                    "silent": True,
                    "degraded": True,
                    "source": _rel_or_name(ctx, source),
                }
            )

        gain = float(target_lufs) - float(lufs_in)
        if true_peak is not None and true_peak is not None:
            peak_room = float(target_peak) - float(true_peak)
            if peak_room < gain:
                gain = peak_room
                ctx.log(
                    f"громкость: усиление ограничено true peak "
                    f"({float(true_peak):.1f} dBTP → цель {float(target_peak):.1f} dBTP)"
                )
        gain = max(GAIN_MIN_DB, min(GAIN_MAX_DB, gain))

        if program_is_temp:
            program.unlink(missing_ok=True)
        changed = _apply_gain(plan, gain)
        if changed == 0:
            ctx.warn("в edit_plan нет сегментов с аудио — громкость не изменена")
        _store_normalization(
            ctx,
            plan,
            applied=True,
            gain_db=round(gain, 3),
            silent=False,
            lufs_in=float(lufs_in),
            source=_rel_or_name(ctx, source),
            segments=changed,
        )
        if abs(gain) > 0.5:
            ctx.log(
                f"громкость: {float(lufs_in):.1f} LUFS + {gain:+.1f} dB → {target_lufs:.1f} LUFS"
            )

        return ctx.report(
            artifacts=[ctx.artifact(ctx.plan_path(), "edit_plan")],
            metrics={
                "lufs_in": round(float(lufs_in), 3),
                "true_peak_dbtp": true_peak,
                "target_lufs": target_lufs,
                "target_true_peak": target_peak,
                "gain_db": round(gain, 3),
                "expected_lufs": round(float(lufs_in) + gain, 3),
                "segments": changed,
                "applied": True,
                "silent": False,
                "degraded": False,
                "source": ctx.rel(source),
            },
            engine=engine_info("ffmpeg", ["ffmpeg", "-version"]),
        )


def _render_program_audio(ctx: StageContext, plan: dict[str, Any]) -> Path | None:
    """Render the audible timeline (trims, speed, positions) to measure it.

    Measuring the raw source over-estimates loudness: the edited timeline keeps
    only parts of it (trimmed speech, ducked music), and normalising against the
    source pushed P0 exports to −12.6 instead of −14 LUFS (QA report).
    """
    include_source_audio = _include_source_audio(plan)
    segments: list[dict[str, Any]] = []
    for track in plan.get("tracks") or []:
        if track.get("muted"):
            continue
        kind = track.get("kind")
        if kind == "audio" or (kind == "video" and include_source_audio):
            segments.extend(track.get("segments") or [])
    if not segments:
        return None
    sources: list[str] = []
    for segment in segments:
        if segment["src"] not in sources:
            sources.append(segment["src"])
    input_paths = [ctx.run.resolve(src) for src in sources]
    if not all(path.is_file() for path in input_paths):
        return None
    index = {src: position for position, src in enumerate(sources)}
    filters: list[str] = []
    labels: list[str] = []
    for position, segment in enumerate(segments):
        speed = float(segment.get("speed", 1.0))
        delay_ms = int(round(float(segment["timeline_in"]) * 1000))
        volume = float(segment.get("volume_db", 0.0) or 0.0)
        label = f"p{position}"
        filters.append(
            f"[{index[segment['src']]}:a]"
            f"atrim=start={segment['src_in']:.6f}:end={segment['src_out']:.6f},"
            "asetpts=PTS-STARTPTS,"
            f"atempo={max(0.5, min(2.0, speed)):.6f},"
            f"volume={volume:.2f}dB,"
            f"adelay={delay_ms}:all=1,"
            "aresample=48000"
            f"[{label}]"
        )
        labels.append(f"[{label}]")
    if len(labels) == 1:
        filters.append(f"{labels[0]}anull[aout]")
    else:
        filters.append(
            "".join(labels) + f"amix=inputs={len(labels)}:normalize=0,alimiter=limit=0.95[aout]"
        )
    output = ctx.ensure_dir("render") / "program_audio.wav"
    command = ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error"]
    for path in input_paths:
        command.extend(["-i", str(path)])
    command.extend(
        [
            "-filter_complex",
            ";".join(filters),
            "-map",
            "[aout]",
            "-c:a",
            "pcm_s24le",
            "-ar",
            "48000",
            str(output),
        ]
    )
    try:
        run_cmd(command, log=ctx.log)
    except StageError as exc:
        ctx.log(f"программный микс не отрендерен ({exc}) — измеряю исходник")
        return None
    return output


def _include_source_audio(plan: dict[str, Any]) -> bool:
    video_tracks = [track for track in plan.get("tracks") or [] if track.get("kind") == "video"]
    explicit = [track.get("source_audio") for track in video_tracks if "source_audio" in track]
    if explicit:
        return any(bool(value) for value in explicit)
    return str((plan.get("meta") or {}).get("kind") or "edit") == "edit"


def _rel_or_name(ctx: StageContext, path: Path) -> str:
    """Run-relative path when possible, otherwise the original input name."""
    try:
        return ctx.rel(path)
    except Exception:  # noqa: BLE001 - sources may be external user inputs
        resolved = Path(path).resolve()
        for entry in ctx.run.inputs:
            if Path(str(entry.get("src"))).resolve() == resolved:
                return str(entry.get("path"))
        return str(path)


def _targets(ctx: StageContext) -> tuple[float, float]:
    behavior = ctx.behavior
    kind = ctx.kind
    if kind == "clip":
        master = (behavior.get("mix") or {}).get("master") or {}
        return (
            float(master.get("target_lufs", -14.0)),
            float(master.get("true_peak_dbtp", -1.0)),
        )
    audio = behavior.get("audio") or {}
    return (
        float(audio.get("target_lufs", -14.0)),
        float(audio.get("true_peak_dbtp", -1.0)),
    )


def _source_audio(ctx: StageContext) -> Path | None:
    """First existing audio source: plan track → mix/tts artifacts → ingest → inputs."""
    candidates: list[Path] = []
    plan_path = ctx.plan_path()
    if plan_path.is_file():
        try:
            plan = ctx.load_plan()
        except PlanError:
            plan = {}
        for track in plan.get("tracks") or []:
            if track.get("kind") != "audio":
                continue
            for segment in track.get("segments") or []:
                candidates.append(ctx.run.resolve(str(segment.get("src"))))
    for rel in (
        "mix/master.wav",
        "mix/mix.wav",
        "tts/voice.wav",
        "lipsync/avatar.mp4",
        "render/avatar_scene.mp4",
    ):
        candidates.append(ctx.path(rel))
    try:
        candidates.extend(Path(entry["_abs"]) for entry in media_entries(ctx))
    except StageError:
        pass
    if not any(candidate.is_file() for candidate in candidates):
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


def _apply_gain(plan: dict[str, Any], gain_db: float) -> int:
    changed = 0
    for track in plan.get("tracks") or []:
        kind = track.get("kind")
        if kind not in ("audio", "video") or track.get("muted"):
            continue
        for segment in track.get("segments") or []:
            current = float(segment.get("volume_db", 0.0) or 0.0)
            segment["volume_db"] = max(VOLUME_MIN_DB, min(VOLUME_MAX_DB, current + gain_db))
            changed += 1
    return changed


def _store_normalization(
    ctx: StageContext,
    plan: dict[str, Any],
    *,
    applied: bool,
    gain_db: float,
    silent: bool,
    lufs_in: float | None = None,
    source: str | None = None,
    segments: int = 0,
) -> None:
    meta = plan.setdefault("meta", {})
    meta["normalization"] = {
        "applied": applied,
        "gain_db": round(gain_db, 3),
        "lufs_in": None if lufs_in is None else round(lufs_in, 3),
        "silent": silent,
        "source": source,
        "segments": segments,
    }
    ctx.save_plan(plan)
