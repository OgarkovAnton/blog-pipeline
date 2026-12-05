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
from pipeline.media.process import engine_info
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

        source = _source_audio(ctx)
        if source is None:
            ctx.warn("аудио для нормализации не найдено — этап пропущен")
            return ctx.report(metrics={"target_lufs": target_lufs, "applied": False})

        measured = loudness(source)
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
        ctx.save_plan(plan)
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
