"""``compose`` stage: avatar + background + voice → render/avatar_scene.mp4.

The scene is rendered with ffmpeg (scale/crop/overlay; optional Ken Burns zoom and
a breathing offset) and the neutral ``edit/edit_plan.json`` v1 is built right
after: one ``v1`` video segment for the whole scene and one ``a1`` audio segment
with ``tts/voice.wav``. ``export_mp4`` then renders the final file from that plan.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from pipeline.contract import Stage, StageContext, StageReport
from pipeline.errors import StageError
from pipeline.media.process import engine_info, require_binary, run_cmd
from pipeline.registry import register
from pipeline.stages.avatar.script import pick_background
from pipeline.stages.avatar.tts import probe_duration

IMAGE_SUFFIXES = (".png", ".jpg", ".jpeg", ".webp", ".bmp")
DEFAULT_WIDTH = 1080
DEFAULT_HEIGHT = 1920
DEFAULT_FPS = 30
DEFAULT_COLOR = "0x101820"
AVATAR_MARGIN_RATIO = 0.02
AVATAR_FIT_RATIO = 0.94
BREATH_AMPLITUDE_RATIO = 0.006
BREATH_PERIOD_SEC = 4.0


@register
class Compose(Stage):
    name = "compose"
    kind = "avatar"
    version = "1"
    requires = ("lipsync",)

    def run(self, ctx: StageContext) -> StageReport:
        behavior = dict(ctx.behavior.get("compose") or {})
        audio_behavior = dict(ctx.behavior.get("audio") or {})
        width = int(behavior.get("width", DEFAULT_WIDTH))
        height = int(behavior.get("height", DEFAULT_HEIGHT))
        fps = int(behavior.get("fps", DEFAULT_FPS))
        fit = str(behavior.get("fit", "cover"))
        zoom = dict(behavior.get("zoom") or {})
        zoom_enabled = bool(zoom.get("enabled", False))
        zoom_amount = float(zoom.get("amount", 0.05))
        breathing = bool(behavior.get("breathing", False))
        background_color = str(behavior.get("background_color") or DEFAULT_COLOR)
        target_lufs = float(audio_behavior.get("target_lufs", -14.0))

        avatar_path = ctx.upstream_artifact("lipsync", "avatar_raw")
        voice_path = ctx.upstream_artifact("tts", "voice")
        voice_duration = probe_duration(voice_path)
        if voice_duration <= 0:
            raise StageError(f"compose: не удалось определить длительность {voice_path.name}")

        background = pick_background(ctx)
        background_kind = _background_kind(background)
        if background is None:
            ctx.log("compose: фон не найден — использую однотонный фон")

        scene_path = ctx.ensure_dir("render") / "avatar_scene.mp4"
        _render_scene(
            ctx,
            avatar=avatar_path,
            voice=voice_path,
            background=background,
            background_kind=background_kind,
            background_color=background_color,
            output_path=scene_path,
            duration=voice_duration,
            width=width,
            height=height,
            fps=fps,
            fit=fit,
            zoom_enabled=zoom_enabled,
            zoom_amount=zoom_amount,
            breathing=breathing,
        )

        scene_duration = probe_duration(scene_path)
        if scene_duration <= 0:
            raise StageError(f"compose: сцена пустая: {scene_path}")
        timeline = round(min(scene_duration, voice_duration), 3)
        if timeline <= 0:
            raise StageError("compose: нулевая длительность сцены")

        plan = _build_plan(
            ctx,
            scene_path=scene_path,
            voice_path=voice_path,
            duration=timeline,
            voice_duration=voice_duration,
            width=width,
            height=height,
            fps=fps,
            target_lufs=target_lufs,
        )
        ctx.save_plan(plan)

        ctx.log(
            f"compose: сцена {timeline:.2f} с, {width}x{height}@{fps}, "
            f"фон: {background_kind}, зум: {'да' if zoom_enabled else 'нет'}, "
            f"дыхание: {'да' if breathing else 'нет'}"
        )
        return ctx.report(
            artifacts=[
                ctx.artifact(
                    scene_path,
                    "video",
                    format="mp4",
                    width=width,
                    height=height,
                    fps=fps,
                    background=background_kind,
                )
            ],
            metrics={
                "duration_sec": timeline,
                "width": width,
                "height": height,
                "fps": fps,
                "fit": fit,
                "background": background_kind,
                "zoom": zoom_enabled,
                "breathing": breathing,
                "size_bytes": scene_path.stat().st_size,
                "plan": ctx.rel(ctx.plan_path()),
            },
            engine=engine_info("ffmpeg", ["ffmpeg", "-version"]),
        )


def _background_kind(path: Path | None) -> str:
    if path is None:
        return "color"
    return "image" if path.suffix.lower() in IMAGE_SUFFIXES else "video"


def _even(value: int) -> int:
    return max(2, int(value) // 2 * 2)


def _render_scene(
    ctx: StageContext,
    *,
    avatar: Path,
    voice: Path,
    background: Path | None,
    background_kind: str,
    background_color: str,
    output_path: Path,
    duration: float,
    width: int,
    height: int,
    fps: int,
    fit: str,
    zoom_enabled: bool,
    zoom_amount: float,
    breathing: bool,
) -> None:
    require_binary("ffmpeg", hint="brew install ffmpeg")
    command = ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error"]
    command.extend(["-stream_loop", "-1", "-i", str(avatar)])

    if background is None:
        command.extend(
            [
                "-f",
                "lavfi",
                "-t",
                f"{duration:.3f}",
                "-i",
                f"color=c={background_color}:s={width}x{height}:r={fps}",
            ]
        )
    elif background_kind == "image":
        command.extend(
            [
                "-loop",
                "1",
                "-framerate",
                str(fps),
                "-t",
                f"{duration:.3f}",
                "-i",
                str(background),
            ]
        )
    else:
        command.extend(["-stream_loop", "-1", "-i", str(background)])

    filters: list[str] = []
    filters.append(
        f"{_background_chain(width, height, fps, fit, zoom_enabled, zoom_amount, duration)}[bg]"
    )

    avatar_width = _even(width * AVATAR_FIT_RATIO)
    avatar_height = _even(height * AVATAR_FIT_RATIO)
    filters.append(
        f"[0:v]scale={avatar_width}:{avatar_height}:force_original_aspect_ratio=decrease,"
        f"setsar=1,fps={fps},format=yuv420p[av]"
    )

    margin = max(2, int(round(height * AVATAR_MARGIN_RATIO)))
    overlay_y = f"H-h-{margin}"
    if breathing:
        amplitude = max(2, int(round(height * BREATH_AMPLITUDE_RATIO)))
        overlay_y = f"{overlay_y}+{amplitude}*sin(2*PI*t/{BREATH_PERIOD_SEC})"
    filters.append(
        f"[bg][av]overlay=x=(W-w)/2:y={overlay_y}:eval=frame:format=auto,format=yuv420p[vout]"
    )

    command.extend(
        [
            "-filter_complex",
            ";".join(filters),
            "-map",
            "[vout]",
            "-an",
            "-t",
            f"{duration:.3f}",
            "-c:v",
            "libx264",
            "-preset",
            "veryfast",
            "-crf",
            "20",
            "-pix_fmt",
            "yuv420p",
            "-r",
            str(fps),
            "-movflags",
            "+faststart",
            str(output_path),
        ]
    )
    run_cmd(command, log=ctx.log)


def _background_chain(
    width: int,
    height: int,
    fps: int,
    fit: str,
    zoom_enabled: bool,
    zoom_amount: float,
    duration: float,
) -> str:
    if fit == "contain":
        base = (
            f"scale={width}:{height}:force_original_aspect_ratio=decrease,"
            f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2:color=black"
        )
    else:
        base = f"scale={width}:{height}:force_original_aspect_ratio=increase,crop={width}:{height}"
    chain = f"[1:v]{base},setsar=1,fps={fps}"
    if zoom_enabled:
        total_frames = max(1, round(duration * fps))
        amount = max(0.0, min(0.5, zoom_amount))
        chain += (
            f",zoompan=z='min(1+{amount:.4f}*on/{total_frames},1+{amount:.4f})':"
            "x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':"
            f"d=1:s={width}x{height}:fps={fps}"
        )
    return chain


def _build_plan(
    ctx: StageContext,
    *,
    scene_path: Path,
    voice_path: Path,
    duration: float,
    voice_duration: float,
    width: int,
    height: int,
    fps: int,
    target_lufs: float,
) -> dict[str, Any]:
    scene_rel = ctx.rel(scene_path)
    voice_rel = ctx.rel(voice_path)
    audio_out = round(min(duration, voice_duration), 3)
    if audio_out <= 0:
        raise StageError("compose: нулевая длительность аудиодорожки")
    return {
        "version": 1,
        "source": {"media": [scene_rel], "fps": fps, "width": width, "height": height},
        "tracks": [
            {
                "id": "v1",
                "kind": "video",
                "muted": False,
                "segments": [
                    {
                        "src": scene_rel,
                        "src_in": 0.0,
                        "src_out": round(duration, 3),
                        "timeline_in": 0.0,
                        "speed": 1.0,
                        "effects": [],
                        "transitions": [],
                    }
                ],
            },
            {
                "id": "a1",
                "kind": "audio",
                "muted": False,
                "segments": [
                    {
                        "src": voice_rel,
                        "src_in": 0.0,
                        "src_out": audio_out,
                        "timeline_in": 0.0,
                        "speed": 1.0,
                        "volume_db": 0.0,
                    }
                ],
            },
        ],
        "captions": [],
        "audio": {"target_lufs": target_lufs, "true_peak_dbtp": -1.0},
        "meta": {
            "created_by": "pipeline",
            "kind": "avatar",
            "config_sha256": getattr(ctx.config, "sha256", None),
        },
    }


__all__ = ["Compose"]
