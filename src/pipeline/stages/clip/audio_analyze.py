"""``audio_analyze`` stage (P1): probe tracks, roles and loudness (music-clip §4–§5).

Roles come from ``mix.roles`` globs (explicit) or from the file-name convention
``voice_*`` / ``track_*`` / ``inst_*`` / ``sfx_*``. When no standalone audio files
exist but the input videos carry sound, the video audio is used as ``voice`` with
a warning — otherwise the pipeline would stop on a perfectly mixable run.

Loudness is measured with ffmpeg ``loudnorm`` (EBU R128, JSON print) and peaks
with the same pass; nothing here needs optional Python packages.
"""

from __future__ import annotations

import fnmatch
import json
import math
from pathlib import Path
from typing import Any

from pipeline.contract import Stage, StageContext, StageReport
from pipeline.errors import StageError
from pipeline.media.process import engine_info, require_binary, run_cmd
from pipeline.registry import register

ROLE_PREFIXES: tuple[tuple[str, str], ...] = (
    ("voice_", "voice"),
    ("track_", "music"),
    ("inst_", "instrumental"),
    ("sfx_", "sfx"),
)
AUDIO_EXTENSIONS = {".wav", ".aif", ".aiff", ".flac", ".mp3", ".m4a", ".aac", ".ogg", ".opus"}
VIDEO_EXTENSIONS = {".mov", ".mp4", ".m4v", ".mkv", ".webm"}
SILENCE_LUFS = -70.0


@register
class AudioAnalyze(Stage):
    name = "audio_analyze"
    kind = "clip"
    version = "1"
    requires = ("ingest",)

    def run(self, ctx: StageContext) -> StageReport:
        require_binary("ffmpeg", hint="brew install ffmpeg")
        require_binary("ffprobe", hint="brew install ffmpeg")
        targets = dict(ctx.behavior.get("mix", {}).get("targets_lufs") or {})
        warnings: list[str] = []

        tracks = self._collect_tracks(ctx, warnings)
        if not tracks:
            raise StageError(
                "в прогоне нет аудиодорожек: добавьте файлы в audio/ или видео со звуком"
            )

        analyzed: list[dict[str, Any]] = []
        for track in tracks:
            info = probe_media(track["path"])
            measured = measure_loudness(track["path"])
            duration = info.get("duration_sec") or 0.0
            lufs = measured.get("input_i")
            true_peak = measured.get("input_tp")
            target = float(targets.get(track["role"], targets.get("music", -20.0)))
            gain = None
            if lufs is not None and lufs > SILENCE_LUFS:
                gain = round(target - lufs, 2)
            else:
                warnings.append(
                    f"{track['rel']}: тишина или слишком тихий трек — gain не рассчитан"
                )
            if not info.get("has_audio", True):
                warnings.append(f"{track['rel']}: аудиопоток не найден")
            analyzed.append(
                {
                    "path": track["rel"],
                    "role": track["role"],
                    "duration_sec": round(duration, 3),
                    "lufs": _round_or_none(lufs),
                    "true_peak": _round_or_none(true_peak),
                    "gain_to_target_db": gain,
                    "target_lufs": round(target, 2),
                    "source": track["source"],
                }
            )

        roles = {item["role"] for item in analyzed}
        if "voice" not in roles:
            warnings.append("нет дорожки роли voice — микс будет без речи/вокала")
        if "music" not in roles and "instrumental" not in roles:
            warnings.append("нет музыкальной дорожки — микс будет без музыки")

        payload = {
            "tracks": analyzed,
            "targets": {key: float(value) for key, value in targets.items()},
            "warnings": warnings,
        }
        output = ctx.ensure_dir("audio") / "audio_info.json"
        output.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        ctx.log(f"проанализировано дорожек: {len(analyzed)} → {ctx.rel(output)}")
        for item in analyzed:
            ctx.log(
                f"  {item['path']} [{item['role']}]: {item['lufs']} LUFS, "
                f"пик {item['true_peak']} dBTP, gain {item['gain_to_target_db']} dB"
            )
        engine = engine_info("ffmpeg", ["ffmpeg", "-version"])
        return ctx.report(
            artifacts=[ctx.artifact(output, "audio_info")],
            metrics={
                "tracks": len(analyzed),
                "roles": sorted(roles),
                "duration_sec": max((item["duration_sec"] for item in analyzed), default=0.0),
            },
            engine=engine,
            warnings=warnings,
        )

    # -- inputs --------------------------------------------------------

    def _collect_tracks(self, ctx: StageContext, warnings: list[str]) -> list[dict[str, Any]]:
        files = _media_files(ctx, warnings)
        globs = dict(ctx.behavior.get("mix", {}).get("roles") or {})

        tracks: list[dict[str, Any]] = []
        for item in files:
            rel_path = item["rel"]
            suffix = Path(rel_path).suffix.lower()
            if suffix in AUDIO_EXTENSIONS:
                role = _role_for(rel_path, globs)
                if role is None:
                    role = "music"
                    warnings.append(f"{rel_path}: роль не определена — считаю music")
                tracks.append(
                    {"rel": rel_path, "path": item["abs"], "role": role, "source": "audio"}
                )

        if tracks:
            return tracks

        # Degradation: no standalone audio — use the sound of input videos as voice.
        video_tracks: list[dict[str, Any]] = []
        for item in files:
            suffix = Path(item["rel"]).suffix.lower()
            if suffix in VIDEO_EXTENSIONS and item.get("has_audio"):
                video_tracks.append(
                    {"rel": item["rel"], "path": item["abs"], "role": "voice", "source": "video"}
                )
        if video_tracks:
            warnings.append(
                "отдельных аудиодорожек нет — аудио видеозаписей используется как voice"
            )
        return video_tracks


def _media_files(ctx: StageContext, warnings: list[str]) -> list[dict[str, Any]]:
    """Media list from ``ingest/media-info.json`` or, if absent, from the run inputs."""
    media_info_path = _upstream_media_info(ctx)
    files: list[dict[str, Any]] = []
    if media_info_path is not None:
        try:
            payload = json.loads(media_info_path.read_text(encoding="utf-8"))
            for item in payload.get("files") or []:
                rel_path = str(item.get("path") or item.get("src") or "")
                if not rel_path:
                    continue
                absolute = ctx.run.resolve(rel_path)
                if not absolute.is_file():
                    warnings.append(f"{rel_path}: файл из media-info не найден — пропущен")
                    continue
                has_audio = item.get("has_audio")
                if has_audio is None:
                    has_audio = probe_media(absolute).get("has_audio", False)
                files.append(
                    {"rel": rel_path, "abs": absolute, "has_audio": bool(has_audio), "meta": item}
                )
        except (OSError, ValueError) as exc:
            warnings.append(f"media-info.json не читается ({exc}) — работаю от входов прогона")
        if files:
            return files
    else:
        warnings.append(
            "ingest/media-info.json не найден — параметры медиа определяю через ffprobe"
        )

    for path in ctx.input_files():
        absolute = path
        rel_path = _try_rel(ctx, absolute)
        if rel_path is None:
            continue
        info = probe_media(absolute)
        files.append(
            {
                "rel": rel_path,
                "abs": absolute,
                "has_audio": bool(info.get("has_audio")),
                "meta": {},
            }
        )
    return files


def _upstream_media_info(ctx: StageContext) -> Path | None:
    try:
        path = ctx.upstream_artifact("ingest", "media_info")
    except StageError:
        return None
    return path if path.is_file() else None


def _try_rel(ctx: StageContext, path: Path) -> str | None:
    try:
        return ctx.rel(path)
    except Exception:  # noqa: BLE001 - path outside the run dir is simply skipped
        return None


def _role_for(rel_path: str, globs: dict[str, Any]) -> str | None:
    name = Path(rel_path).name
    for role, patterns in globs.items():
        if not patterns:
            continue
        for pattern in patterns:
            if fnmatch.fnmatch(name, str(pattern)) or fnmatch.fnmatch(rel_path, str(pattern)):
                return str(role)
    lowered = name.lower()
    for prefix, role in ROLE_PREFIXES:
        if lowered.startswith(prefix):
            return role
    return None


def _round_or_none(value: float | None) -> float | None:
    if value is None or not math.isfinite(float(value)):
        return None
    return round(float(value), 2)


# --- helpers shared by mix / master / beat_map -----------------------------


def probe_media(path: Path | str) -> dict[str, Any]:
    """ffprobe summary: duration, fps, size, codecs, presence of audio."""
    result = run_cmd(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "format=duration:stream=codec_type,codec_name,width,height,r_frame_rate",
            "-of",
            "json",
            str(path),
        ],
        check=False,
        quiet=True,
    )
    info: dict[str, Any] = {
        "duration_sec": 0.0,
        "fps": 0.0,
        "width": 0,
        "height": 0,
        "has_audio": False,
        "has_video": False,
        "codec_audio": None,
        "codec_video": None,
    }
    if not result.ok:
        return info
    try:
        payload = json.loads(result.stdout or "{}")
    except ValueError:
        return info
    try:
        info["duration_sec"] = round(float((payload.get("format") or {}).get("duration") or 0.0), 3)
    except (TypeError, ValueError):
        pass
    for stream in payload.get("streams") or []:
        kind = stream.get("codec_type")
        if kind == "audio":
            info["has_audio"] = True
            info["codec_audio"] = stream.get("codec_name")
        elif kind == "video":
            info["has_video"] = True
            info["codec_video"] = stream.get("codec_name")
            info["width"] = int(stream.get("width") or 0)
            info["height"] = int(stream.get("height") or 0)
            info["fps"] = _parse_rate(stream.get("r_frame_rate"))
    return info


def _parse_rate(value: Any) -> float:
    if not isinstance(value, str) or "/" not in value:
        return 0.0
    numerator, _, denominator = value.partition("/")
    try:
        rate = float(numerator) / float(denominator or 1)
    except (ValueError, ZeroDivisionError):
        return 0.0
    return round(rate, 3) if math.isfinite(rate) else 0.0


def measure_loudness(path: Path | str) -> dict[str, float | None]:
    """EBU R128 integrated loudness / true peak / LRA via ``loudnorm`` print_json."""
    empty: dict[str, float | None] = {
        "input_i": None,
        "input_tp": None,
        "input_lra": None,
        "input_thresh": None,
    }
    result = run_cmd(
        [
            "ffmpeg",
            "-hide_banner",
            "-nostats",
            "-i",
            str(path),
            "-vn",
            "-af",
            "loudnorm=I=-16:TP=-1.5:LRA=11:print_format=json",
            "-f",
            "null",
            "-",
        ],
        check=False,
        quiet=True,
    )
    payload = _extract_json(result.stderr)
    if payload is None:
        payload = _extract_json(result.stdout)
    if payload is None:
        return empty
    for key in list(empty):
        try:
            value = float(payload.get(key))
        except (TypeError, ValueError):
            continue
        empty[key] = value if math.isfinite(value) else None
    return empty


def _extract_json(text: str) -> dict[str, Any] | None:
    if not text:
        return None
    start = text.rfind("{")
    end = text.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        value = json.loads(text[start : end + 1])
    except ValueError:
        return None
    return value if isinstance(value, dict) else None
