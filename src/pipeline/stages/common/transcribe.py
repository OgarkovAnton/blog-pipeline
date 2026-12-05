"""``transcribe`` stage: speech → ``transcript/transcript.json`` + SRT.

Whisper.cpp is optional at runtime: a missing binary, missing model or missing
audio produces empty segments, a warning and ``status: ok`` (the pipeline keeps
going on deterministic rules). Rerunning with the same input reuses the existing
transcript instead of calling whisper again.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from pipeline.contract import Stage, StageContext, StageReport
from pipeline.errors import StageError
from pipeline.media.ffmpeg import extract_audio, probe, wav_duration
from pipeline.media.process import engine_info, run_cmd, which
from pipeline.registry import register
from pipeline.stages.common.ingest import entry_path, first_media
from pipeline.util import atomic_write_json, atomic_write_text, read_json

TRANSCRIPT_DIR = "transcript"
TRANSCRIPT_NAME = "transcript.json"
SRT_NAME = "transcript.srt"
AUDIO_NAME = "ingest/audio16k.wav"
MODEL_ENV = "MAKEMYCLIP_WHISPER_MODEL"


@register
class Transcribe(Stage):
    name = "transcribe"
    kind = None
    version = "1"
    requires = ("ingest",)

    def cache_material(self, ctx: StageContext) -> dict[str, Any]:
        """Whisper model/binary changes must invalidate an empty cached transcript."""
        material = super().cache_material(ctx)
        model_value = ctx.env(MODEL_ENV) or ""
        fingerprint: dict[str, Any] | None = None
        if model_value:
            model_path = Path(model_value)
            if model_path.is_file():
                stat = model_path.stat()
                fingerprint = {
                    "path": str(model_path),
                    "size": stat.st_size,
                    "mtime_ns": stat.st_mtime_ns,
                }
        material["whisper"] = {
            "model_env": model_value,
            "model": fingerprint,
            "binary": which("whisper-cli"),
        }
        return material

    def run(self, ctx: StageContext) -> StageReport:
        transcript_dir = ctx.ensure_dir(TRANSCRIPT_DIR)
        json_path = transcript_dir / TRANSCRIPT_NAME
        srt_path = transcript_dir / SRT_NAME
        warnings: list[str] = []

        cached = _read_existing(json_path)
        if cached is not None:
            ctx.log("транскрипт уже существует — повторно whisper не запускаю")
            payload = cached
        else:
            payload, warnings = _transcribe(ctx)

        for message in warnings:
            ctx.warn(message)
        atomic_write_json(json_path, payload)
        atomic_write_text(srt_path, segments_to_srt(payload.get("segments") or []))

        segments = payload.get("segments") or []
        metrics = {
            "segments": len(segments),
            "lang": payload.get("lang"),
            "duration_sec": payload.get("duration_sec"),
            "model": payload.get("model"),
            "chars": sum(len(str(segment.get("text") or "")) for segment in segments),
        }
        return ctx.report(
            artifacts=[
                ctx.artifact(json_path, "transcript", segments=len(segments)),
                ctx.artifact(srt_path, "srt"),
            ],
            metrics=metrics,
            engine=payload.get("engine") or {},
        )


def _transcribe(ctx: StageContext) -> tuple[dict[str, Any], list[str]]:
    warnings: list[str] = []
    entry = first_media(ctx)
    duration = float(entry.get("duration_sec") or 0.0) if entry else 0.0
    if entry is None:
        warnings.append("транскрипция недоступна: в ingest нет видео- или аудиофайлов")
        return _empty_payload("no_audio", duration), warnings

    source = entry_path(entry)
    return transcribe_source(ctx, source, duration)


def transcribe_source(
    ctx: StageContext,
    source: Path,
    duration: float = 0.0,
    audio_name: str = AUDIO_NAME,
) -> tuple[dict[str, Any], list[str]]:
    """Run whisper.cpp on one audio/video file; returns payload + warnings.

    Used by ``transcribe`` and reused by ``captions`` when the transcript is
    missing but the plan already has audio (clip/avatar pipelines).
    """
    warnings: list[str] = []
    try:
        audio = _prepare_audio(ctx, source, audio_name)
    except StageError as exc:
        warnings.append(f"транскрипция недоступна: {exc}")
        return _empty_payload("no_audio", duration), warnings
    duration = duration or wav_duration(audio)

    whisper = which("whisper-cli")
    if whisper is None:
        warnings.append("транскрипция недоступна: не найден whisper-cli")
        return _empty_payload("no_whisper", duration), warnings
    model = ctx.env(MODEL_ENV)
    if not model:
        warnings.append(
            f"транскрипция недоступна: не задана переменная {MODEL_ENV} (путь к ggml-модели)"
        )
        return _empty_payload("no_model", duration), warnings
    model_path = Path(model)
    if not model_path.is_file():
        warnings.append(f"транскрипция недоступна: модель whisper не найдена — {model_path}")
        return _empty_payload("no_model", duration), warnings

    ctx.log(f"whisper.cpp: {source.name} → текст (модель {model_path.name})")
    raw_path = ctx.ensure_dir(TRANSCRIPT_DIR) / "whisper-raw.json"
    if raw_path.exists():
        raw_path.unlink()
    try:
        run_cmd(
            [
                whisper,
                "-m",
                str(model_path),
                "-f",
                str(audio),
                "-oj",
                "-of",
                str(raw_path.with_suffix("")),
                "-l",
                "ru",
            ],
            log=ctx.log,
        )
    except StageError as exc:
        warnings.append(f"транскрипция недоступна: whisper-cli завершился с ошибкой ({exc})")
        return _empty_payload("whisper_failed", duration), warnings

    produced = raw_path.with_suffix(".json")
    if not produced.is_file():
        warnings.append("транскрипция недоступна: whisper-cli не создал JSON-файл")
        return _empty_payload("whisper_failed", duration), warnings
    try:
        raw = read_json(produced)
    except (OSError, ValueError) as exc:
        warnings.append(f"транскрипция недоступна: JSON whisper не читается ({exc})")
        return _empty_payload("whisper_failed", duration), warnings

    segments = _parse_segments(raw)
    lang = str((raw.get("params") or {}).get("language") or "ru")
    engine = engine_info("whisper.cpp", [whisper, "--version"])
    payload = {
        "lang": lang,
        "duration_sec": round(duration, 3),
        "segments": segments,
        "engine": engine,
        "model": model_path.stem,
    }
    ctx.log(f"транскрипт: сегментов {len(segments)}, язык {lang}")
    return payload, warnings


def _prepare_audio(ctx: StageContext, source: Path, audio_name: str = AUDIO_NAME) -> Path:
    audio = ctx.path(*audio_name.split("/"))
    if audio.is_file() and audio.stat().st_size > 0 and _is_wav(audio):
        return audio
    info = probe(source)
    if not info.get("has_audio"):
        raise StageError(f"у файла «{source.name}» нет аудиодорожки")
    try:
        return extract_audio(source, audio, sample_rate=16000, channels=1)
    except StageError as exc:
        raise StageError(str(exc)) from exc


def _is_wav(path: Path) -> bool:
    try:
        with path.open("rb") as handle:
            return handle.read(4) == b"RIFF"
    except OSError:
        return False


def _parse_segments(raw: dict[str, Any]) -> list[dict[str, Any]]:
    items = raw.get("transcription")
    if not isinstance(items, list):
        items = raw.get("segments")
    if not isinstance(items, list):
        return []
    segments: list[dict[str, Any]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        text = str(item.get("text") or "").strip()
        if not text:
            continue
        offsets = item.get("offsets") or {}
        timestamps = item.get("timestamps") or {}
        start = _seconds(offsets.get("from"), item.get("start"), timestamps.get("from"))
        end = _seconds(offsets.get("to"), item.get("end"), timestamps.get("to"))
        if end <= start:
            continue
        segments.append(
            {
                "id": len(segments),
                "start": round(start, 3),
                "end": round(end, 3),
                "text": text,
            }
        )
    return segments


def _seconds(*values: Any) -> float:
    for value in values:
        if value is None:
            continue
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            # whisper offsets are milliseconds; plain seconds are usually < 3600
            return float(value) / 1000.0 if float(value) > 3600 else float(value)
        if isinstance(value, str):
            parsed = _parse_timestamp(value)
            if parsed is not None:
                return parsed
    return 0.0


def _parse_timestamp(value: str) -> float | None:
    text = value.strip().replace(",", ".")
    if not text or ":" not in text:
        return None
    parts = text.split(":")
    try:
        numbers = [float(part) for part in parts]
    except ValueError:
        return None
    if len(numbers) == 3:
        return numbers[0] * 3600 + numbers[1] * 60 + numbers[2]
    if len(numbers) == 2:
        return numbers[0] * 60 + numbers[1]
    return None


def _empty_payload(reason: str, duration: float) -> dict[str, Any]:
    return {
        "lang": "ru",
        "duration_sec": round(duration, 3),
        "segments": [],
        "engine": {"name": "unavailable", "reason": reason},
        "model": None,
    }


def _read_existing(path: Path) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(payload, dict) or not isinstance(payload.get("segments"), list):
        return None
    return payload


def segments_to_srt(segments: list[dict[str, Any]]) -> str:
    from pipeline.media.ffmpeg import srt_timestamp

    blocks: list[str] = []
    for index, segment in enumerate(segments, start=1):
        start = float(segment.get("start") or 0.0)
        end = float(segment.get("end") or 0.0)
        text = str(segment.get("text") or "").strip()
        if end <= start or not text:
            continue
        blocks.append(f"{index}\n{srt_timestamp(start)} --> {srt_timestamp(end)}\n{text}\n")
    return "\n".join(blocks)
