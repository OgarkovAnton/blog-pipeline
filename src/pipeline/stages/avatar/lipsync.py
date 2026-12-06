"""``lipsync`` stage: portrait + voice → lipsync/avatar.mp4 (ai-avatar.md §5).

One adapter, model from ``LIPSYNC_MODEL`` (env wins) or
``ctx.behavior["lipsync"]["model"]``. A real engine is called through
``LIPSYNC_CMD`` / ``<MODEL>_CMD`` (argv template with ``{portrait}``, ``{voice}``,
``{output}`` placeholders) or a binary named after the model.

Without an installed model the stage degrades to a static portrait with a subtle
ffmpeg ``zoompan`` and a warning — the pipeline still reaches the export (exit 3).
"""

from __future__ import annotations

import shlex
from pathlib import Path
from typing import Any

from pipeline.contract import Stage, StageContext, StageReport
from pipeline.errors import StageError
from pipeline.media.process import engine_info, require_binary, run_cmd, which
from pipeline.registry import register
from pipeline.stages.avatar.script import pick_avatar
from pipeline.stages.avatar.tts import probe_duration

DEGRADED_WARNING = "lip-sync-модель не установлена: статичный портрет (заглушка)"
DEFAULT_MODEL = "sadtalker"
DEFAULT_FPS = 30
ZOOM_AMOUNT = 0.04


@register
class Lipsync(Stage):
    name = "lipsync"
    kind = "avatar"
    version = "1"
    requires = ("tts",)

    def cache_material(self, ctx: StageContext) -> dict[str, Any]:
        material = super().cache_material(ctx)
        material["model_env"] = ctx.env("LIPSYNC_MODEL")
        material["command_env"] = ctx.env("LIPSYNC_CMD")
        return material

    def run(self, ctx: StageContext) -> StageReport:
        behavior = dict(ctx.behavior.get("lipsync") or {})
        compose = dict(ctx.behavior.get("compose") or {})
        model = str(ctx.env("LIPSYNC_MODEL") or behavior.get("model") or DEFAULT_MODEL)
        fps = int(behavior.get("fps", DEFAULT_FPS))
        width = int(compose.get("width", 1080))
        height = int(compose.get("height", 1920))

        voice_path = ctx.upstream_artifact("tts", "voice")
        duration = probe_duration(voice_path)
        if duration <= 0:
            raise StageError(f"lipsync: не удалось определить длительность {voice_path.name}")
        portrait = pick_avatar(ctx)
        if portrait is None:
            raise StageError("lipsync: нет портрета (avatar.png/jpg) — добавьте его в inputs")

        output_path = ctx.ensure_dir("lipsync") / "avatar.mp4"
        degraded = False
        reason = ""
        command = _engine_command(ctx, model, portrait, voice_path, output_path)
        if command is None:
            reason = f"движок «{model}» не найден (нет LIPSYNC_CMD / <MODEL>_CMD и бинаря в PATH)"
            degraded = True
        else:
            try:
                output_path.unlink(missing_ok=True)
                run_cmd(command, log=ctx.log)
                if not _ensure_output(output_path, ctx):
                    raise StageError("движок не создал avatar.mp4")
                if probe_duration(output_path) <= 0:
                    raise StageError("движок создал пустой avatar.mp4")
            except StageError as exc:
                reason = f"{model}: {exc}"
                degraded = True

        if degraded:
            ctx.log(f"lipsync: деградация — {reason}")
            ctx.warn(DEGRADED_WARNING)
            _render_static_portrait(
                ctx,
                portrait=portrait,
                output_path=output_path,
                duration=duration,
                width=width,
                height=height,
                fps=fps,
            )

        actual_duration = probe_duration(output_path)
        if actual_duration <= 0:
            raise StageError(f"lipsync: avatar.mp4 пустой: {output_path}")
        ctx.log(
            f"lipsync: {model}, {actual_duration:.2f} с, {width}x{height}@{fps}, "
            f"{'заглушка' if degraded else 'инференс модели'}"
        )
        return ctx.report(
            artifacts=[
                ctx.artifact(
                    output_path,
                    "avatar_raw",
                    format="mp4",
                    model=model,
                    degraded=degraded,
                )
            ],
            metrics={
                "model": model,
                "duration_sec": actual_duration,
                "fps": fps,
                "degraded": degraded,
                "offset_ms_estimate": 0.0,
                "portrait": portrait.name,
            },
            engine=(
                engine_info("ffmpeg", ["ffmpeg", "-version"])
                if degraded
                else {"name": model, "version": "external"}
            ),
        )


def _engine_command(
    ctx: StageContext,
    model: str,
    portrait: Path,
    voice: Path,
    output: Path,
) -> list[str] | None:
    """Resolve the engine invocation; ``None`` means the model is not installed."""
    template = ctx.env("LIPSYNC_CMD") or ctx.env(f"{model.upper()}_CMD")
    if template:
        replacements = {
            "portrait": str(portrait),
            "voice": str(voice),
            "output": str(output),
            "outdir": str(output.parent),
        }
        return [token.format(**replacements) for token in shlex.split(template)]
    binary = which(model)
    if binary:
        return [
            binary,
            "--source_image",
            str(portrait),
            "--driven_audio",
            str(voice),
            "--output",
            str(output),
        ]
    return None


def _ensure_output(output_path: Path, ctx: StageContext) -> bool:
    """Some engines write a generated name into the directory; adopt the newest mp4."""
    if output_path.is_file() and output_path.stat().st_size > 0:
        return True
    candidates = sorted(
        output_path.parent.glob("*.mp4"),
        key=lambda path: path.stat().st_mtime_ns,
        reverse=True,
    )
    if candidates:
        ctx.log(f"lipsync: движок записал {candidates[0].name} — переименовываю в avatar.mp4")
        candidates[0].replace(output_path)
        return True
    return False


def _render_static_portrait(
    ctx: StageContext,
    *,
    portrait: Path,
    output_path: Path,
    duration: float,
    width: int,
    height: int,
    fps: int,
) -> None:
    require_binary("ffmpeg", hint="brew install ffmpeg")
    total_frames = max(1, round(duration * fps))
    zoom_filter = (
        f"scale={width}:{height}:force_original_aspect_ratio=increase,"
        f"crop={width}:{height},"
        f"zoompan=z='min(1+{ZOOM_AMOUNT}*on/{total_frames},1+{ZOOM_AMOUNT})':"
        "x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':"
        f"d=1:s={width}x{height}:fps={fps},format=yuv420p"
    )
    run_cmd(
        [
            "ffmpeg",
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-loop",
            "1",
            "-framerate",
            str(fps),
            "-t",
            f"{duration:.3f}",
            "-i",
            str(portrait),
            "-vf",
            zoom_filter,
            "-an",
            "-c:v",
            "libx264",
            "-preset",
            "veryfast",
            "-crf",
            "20",
            "-pix_fmt",
            "yuv420p",
            "-movflags",
            "+faststart",
            "-t",
            f"{duration:.3f}",
            str(output_path),
        ],
        log=ctx.log,
    )


__all__ = ["DEGRADED_WARNING", "Lipsync"]
