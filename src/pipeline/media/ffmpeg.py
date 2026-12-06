"""Reusable ffmpeg/ffprobe helpers shared by the runtime stages.

Every external call goes through :func:`pipeline.media.process.run_cmd`, and all
failures are re-raised as :class:`pipeline.errors.StageError` with a short Russian
message so stages never format engine errors themselves.
"""

from __future__ import annotations

import json
import math
import re
import wave
from pathlib import Path
from typing import Any

from pipeline.errors import StageError
from pipeline.media.process import require_binary, run_cmd

_LOUDNORM_BLOCK = re.compile(r"\{[^{}]*\}")
_SILENCE_START = re.compile(r"silence_start:\s*(-?[0-9.]+)")
_SILENCE_END = re.compile(r"silence_end:\s*(-?[0-9.]+)")


def _round(value: float | None, digits: int = 3) -> float | None:
    return None if value is None else round(float(value), digits)


def _fraction(value: str | None) -> float | None:
    if not value or value in {"0/0", "N/A"}:
        return None
    if "/" in value:
        numerator, denominator = value.split("/", 1)
        try:
            divisor = float(denominator)
            return float(numerator) / divisor if divisor else None
        except ValueError:
            return None
    try:
        return float(value)
    except ValueError:
        return None


def _float(value: Any) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _db(value: Any) -> float | None:
    """Finite dB value; ``-inf``/``<= -99`` means digital silence (no signal)."""
    number = _float(value)
    if number is None or not math.isfinite(number) or number <= -99.0:
        return None
    return number


def probe(path: str | Path) -> dict[str, Any]:
    """Normalised ffprobe result for one file (JSON: streams + format)."""
    media_path = Path(path)
    if not media_path.is_file():
        raise StageError(f"файл для проверки не найден: {media_path}")
    ffprobe = require_binary("ffprobe", hint="brew install ffmpeg")
    result = run_cmd(
        [
            ffprobe,
            "-v",
            "error",
            "-print_format",
            "json",
            "-show_format",
            "-show_streams",
            str(media_path),
        ],
        quiet=True,
    )
    try:
        raw = json.loads(result.stdout or "{}")
    except json.JSONDecodeError as exc:
        raise StageError(f"ffprobe вернул некорректный JSON для «{media_path.name}»") from exc

    streams = raw.get("streams") or []
    video = next((stream for stream in streams if stream.get("codec_type") == "video"), None)
    audio = next((stream for stream in streams if stream.get("codec_type") == "audio"), None)
    container = raw.get("format") or {}

    duration = _float(container.get("duration"))
    if duration is None:
        durations = [_float(stream.get("duration")) for stream in streams]
        duration = max((item for item in durations if item is not None), default=None)

    fps = None
    if video:
        fps = _round(_fraction(video.get("avg_frame_rate") or video.get("r_frame_rate")))
    return {
        "path": str(media_path),
        "duration_sec": _round(duration),
        "fps": fps,
        "width": int(video["width"]) if video and video.get("width") else None,
        "height": int(video["height"]) if video and video.get("height") else None,
        "codec_video": (video or {}).get("codec_name"),
        "codec_audio": (audio or {}).get("codec_name"),
        "has_video": video is not None,
        "has_audio": audio is not None,
        "format": str(container.get("format_name") or "").split(",")[0] or None,
        "container": media_path.suffix.lower().lstrip("."),
        "size_bytes": int(container["size"]) if container.get("size") else None,
    }


def extract_audio(
    src: str | Path,
    dst: str | Path,
    *,
    sample_rate: int = 16000,
    channels: int = 1,
) -> Path:
    """Extract the first audio stream into a PCM WAV file (16 kHz mono by default)."""
    ffmpeg = require_binary("ffmpeg", hint="brew install ffmpeg")
    source = Path(src)
    target = Path(dst)
    if not source.is_file():
        raise StageError(f"аудиодорожка недоступна: файл не найден {source}")
    target.parent.mkdir(parents=True, exist_ok=True)
    run_cmd(
        [
            ffmpeg,
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-i",
            str(source),
            "-vn",
            "-ac",
            str(channels),
            "-ar",
            str(sample_rate),
            "-c:a",
            "pcm_s16le",
            str(target),
        ]
    )
    if not target.is_file() or target.stat().st_size == 0:
        raise StageError(f"не удалось извлечь аудио из «{source.name}»")
    return target


def loudness(path: str | Path) -> dict[str, Any]:
    """EBU R128 integrated loudness/true peak/LRA via ``loudnorm print_json``.

    Digital silence (``input_i == -inf``) is a valid measurement: it returns
    ``lufs/true_peak = None`` with ``silent: True`` instead of raising, so the
    caller can skip loudnorm (which rejects ``measured_I=-inf``).
    """
    ffmpeg = require_binary("ffmpeg", hint="brew install ffmpeg")
    media_path = Path(path)
    if not media_path.is_file():
        raise StageError(f"аудиофайл не найден: {media_path}")
    result = run_cmd(
        [
            ffmpeg,
            "-hide_banner",
            "-nostats",
            "-i",
            str(media_path),
            "-vn",
            "-af",
            "loudnorm=print_format=json",
            "-f",
            "null",
            "-",
        ],
        quiet=True,
    )
    payload = _json_block(result.stderr)
    raw_lufs = payload.get("input_i")
    lufs = _db(raw_lufs)
    true_peak = _db(payload.get("input_tp"))
    lra = _db(payload.get("input_lra"))
    threshold = _db(payload.get("input_thresh"))
    if lufs is None:
        if raw_lufs is not None:
            return {"lufs": None, "true_peak": None, "lra": 0.0, "silent": True}
        raise StageError(f"не удалось измерить громкость «{media_path.name}» (нет аудиопотока?)")
    if true_peak is None:
        raise StageError(f"не удалось измерить true peak «{media_path.name}»")
    return {
        "lufs": round(lufs, 2),
        "true_peak": round(true_peak, 2),
        "lra": round(lra, 2) if lra is not None else 0.0,
        "threshold": round(threshold, 2) if threshold is not None else -70.0,
        "silent": False,
    }


def silences(
    path: str | Path, noise_db: float = -35.0, min_silence_sec: float = 0.4
) -> list[tuple[float, float]]:
    """Silence intervals ``[(start, end)]`` detected with ffmpeg ``silencedetect``."""
    ffmpeg = require_binary("ffmpeg", hint="brew install ffmpeg")
    media_path = Path(path)
    if not media_path.is_file():
        raise StageError(f"аудиофайл не найден: {media_path}")
    result = run_cmd(
        [
            ffmpeg,
            "-hide_banner",
            "-nostats",
            "-i",
            str(media_path),
            "-vn",
            "-af",
            f"silencedetect=noise={float(noise_db):g}dB:d={float(min_silence_sec):g}",
            "-f",
            "null",
            "-",
        ],
        quiet=True,
    )
    starts = [float(match) for match in _SILENCE_START.findall(result.stderr)]
    ends = [float(match) for match in _SILENCE_END.findall(result.stderr)]
    if len(starts) > len(ends):
        duration = _float(probe(media_path).get("duration_sec")) or 0.0
        ends.extend([duration] * (len(starts) - len(ends)))
    found: list[tuple[float, float]] = []
    for start, end in zip(starts, ends, strict=False):
        start = max(0.0, start)
        if end > start:
            found.append((round(start, 3), round(end, 3)))
    return found


def normalize_loudness(
    src: str | Path,
    dst: str | Path,
    target_lufs: float = -14.0,
    true_peak: float = -1.0,
) -> dict[str, Any]:
    """Two-pass ``loudnorm`` into a 48 kHz / 24-bit WAV; returns measured values."""
    ffmpeg = require_binary("ffmpeg", hint="brew install ffmpeg")
    source = Path(src)
    target = Path(dst)
    if not source.is_file():
        raise StageError(f"аудиофайл не найден: {source}")
    target.parent.mkdir(parents=True, exist_ok=True)
    base_filter = (
        f"loudnorm=I={float(target_lufs):g}:TP={float(true_peak):g}:LRA=11:print_format=json"
    )
    measured = run_cmd(
        [
            ffmpeg,
            "-hide_banner",
            "-nostats",
            "-i",
            str(source),
            "-vn",
            "-af",
            base_filter,
            "-f",
            "null",
            "-",
        ],
        quiet=True,
    )
    first = _json_block(measured.stderr)
    required = ("input_i", "input_tp", "input_lra", "input_thresh")
    if any(key not in first for key in required):
        raise StageError(f"loudnorm не смог измерить «{source.name}» (нет аудиопотока?)")

    raw_lufs = first.get("input_i")
    if _db(raw_lufs) is None and raw_lufs is not None:
        # Digital silence: loudnorm rejects measured_I=-inf, so render a silent
        # 48 kHz / 24-bit WAV of the same duration instead of failing the stage.
        return _write_silence(ffmpeg, source, target, target_lufs, true_peak)

    second_filter = (
        f"loudnorm=I={float(target_lufs):g}:TP={float(true_peak):g}:LRA=11"
        f":measured_I={first['input_i']}:measured_TP={first['input_tp']}"
        f":measured_LRA={first['input_lra']}:measured_thresh={first['input_thresh']}"
        f":offset={first.get('target_offset', '0.0')}:linear=true:print_format=json"
    )
    normalized = run_cmd(
        [
            ffmpeg,
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-i",
            str(source),
            "-vn",
            "-af",
            second_filter,
            "-ar",
            "48000",
            "-c:a",
            "pcm_s24le",
            str(target),
        ]
    )
    if not target.is_file() or target.stat().st_size == 0:
        raise StageError(f"loudnorm не создал файл «{target.name}»")

    second = _json_block(normalized.stderr)
    lufs_in = _db(first.get("input_i")) or 0.0
    lufs_out = _db(second.get("output_i"))
    peak_out = _db(second.get("output_tp"))
    if lufs_out is None or peak_out is None:
        result = loudness(target)
        lufs_out = result["lufs"]
        peak_out = result["true_peak"]
    if lufs_out is None or peak_out is None:
        return _silence_result(target, target_lufs, true_peak, _safe_duration(target))
    return {
        "lufs_in": round(lufs_in, 2),
        "lufs_out": round(lufs_out, 2),
        "true_peak_dbtp": round(peak_out, 2),
        "gain_db": round(lufs_out - lufs_in, 2),
        "target_lufs": float(target_lufs),
        "target_true_peak": float(true_peak),
        "silent": False,
        "degraded": False,
        "duration_sec": _safe_duration(target),
        "path": str(target),
    }


def _write_silence(
    ffmpeg: str,
    source: Path,
    target: Path,
    target_lufs: float,
    true_peak: float,
) -> dict[str, Any]:
    duration = _safe_duration(source)
    run_cmd(
        [
            ffmpeg,
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "anullsrc=r=48000:cl=stereo",
            "-t",
            f"{max(duration, 0.01):.3f}",
            "-c:a",
            "pcm_s24le",
            str(target),
        ]
    )
    if not target.is_file() or target.stat().st_size == 0:
        raise StageError(f"не удалось создать файл тишины «{target.name}»")
    return _silence_result(target, target_lufs, true_peak, duration)


def _silence_result(
    target: Path, target_lufs: float, true_peak: float, duration: float
) -> dict[str, Any]:
    return {
        "lufs_in": None,
        "lufs_out": None,
        "true_peak_dbtp": None,
        "gain_db": 0.0,
        "target_lufs": float(target_lufs),
        "target_true_peak": float(true_peak),
        "silent": True,
        "degraded": True,
        "duration_sec": round(max(duration, 0.0), 3),
        "path": str(target),
    }


def _safe_duration(path: Path) -> float:
    try:
        return float(probe(path).get("duration_sec") or 0.0)
    except StageError:
        return 0.0


def wav_duration(path: str | Path) -> float:
    """Duration of a WAV file from its header (falls back to ffprobe)."""
    media_path = Path(path)
    try:
        with wave.open(str(media_path), "rb") as handle:
            rate = handle.getframerate()
            frames = handle.getnframes()
            if rate:
                return round(frames / rate, 3)
    except (wave.Error, EOFError, OSError):
        pass
    return float(probe(media_path).get("duration_sec") or 0.0)


def srt_timestamp(seconds: float) -> str:
    """``12.345`` → ``00:00:12,345`` (SRT format)."""
    total_ms = max(0, int(round(float(seconds) * 1000)))
    hours, remainder = divmod(total_ms, 3_600_000)
    minutes, remainder = divmod(remainder, 60_000)
    secs, millis = divmod(remainder, 1000)
    return f"{hours:02d}:{minutes:02d}:{secs:02d},{millis:03d}"


def _json_block(text: str) -> dict[str, Any]:
    """Last JSON object in ffmpeg stderr (loudnorm prints a flat JSON block)."""
    matches = _LOUDNORM_BLOCK.findall(text or "")
    for candidate in reversed(matches):
        try:
            payload = json.loads(candidate)
        except json.JSONDecodeError:
            continue
        if isinstance(payload, dict):
            return payload
    return {}
