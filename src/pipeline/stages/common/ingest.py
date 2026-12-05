"""``ingest`` stage: classify inputs, probe media, normalise containers.

Artifacts (stable contract used by the other shared stages):

``ingest/media-info.json``::

    {"files": [{"src": "inputs/a.mov", "path": "ingest/a.mov", "role": "video",
                "duration_sec": 12.3, "fps": 30.0, "width": 1080, "height": 1920,
                "has_audio": true, "codec_video": "h264", "codec_audio": "aac",
                "normalized": false}],
     "count": 1, "warnings": []}

Pass-through inputs are symlinked (copy is the fallback); only a video whose
codec/container is outside H.264/HEVC + MP4/MOV is transcoded.
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path
from typing import Any

from pipeline.contract import Stage, StageContext, StageReport
from pipeline.errors import StageError
from pipeline.media.ffmpeg import probe
from pipeline.media.process import engine_info, require_binary, run_cmd
from pipeline.registry import register
from pipeline.util import atomic_write_json, read_json

MEDIA_INFO_NAME = "media-info.json"
MEDIA_INFO_REL = ("ingest", MEDIA_INFO_NAME)
MEDIA_ROLES = ("video", "audio")
IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".tiff"}
TEXT_SUFFIXES = {".md", ".txt", ".markdown", ".srt", ".json"}
VIDEO_CONTAINERS = {"mp4", "mov", "m4v"}
VIDEO_CODECS = {"h264", "hevc"}


@register
class Ingest(Stage):
    name = "ingest"
    kind = None
    version = "1"

    def run(self, ctx: StageContext) -> StageReport:
        warnings: list[str] = []
        files: list[dict[str, Any]] = []
        used_names: set[str] = set()
        transcoded = 0
        input_map = _input_path_map(ctx)
        entries = _paired_inputs(ctx)

        for source, rel_src in entries:
            role, info = _classify(source, warnings)
            target = _target_path(ctx, source, role, info, used_names)
            normalized = False
            if role == "video" and _needs_transcode(info):
                _transcode_video(source, target, ctx)
                normalized = True
                transcoded += 1
                info = probe(target)
            else:
                _link_or_copy(source, target)
            entry = {
                "src": rel_src or input_map.get(str(source.resolve()), source.name),
                "path": ctx.rel(target),
                "role": role,
                "duration_sec": info.get("duration_sec"),
                "fps": info.get("fps"),
                "width": info.get("width"),
                "height": info.get("height"),
                "has_audio": bool(info.get("has_audio", False)),
                "codec_video": info.get("codec_video"),
                "codec_audio": info.get("codec_audio"),
                "normalized": normalized,
            }
            files.append(entry)
            ctx.log(
                f"{rel_src or source.name}: роль {role}, "
                f"{'транскод' if normalized else 'pass-through'}"
            )

        path = ctx.ensure_dir("ingest") / MEDIA_INFO_NAME
        payload = {"files": files, "count": len(files), "warnings": warnings}
        atomic_write_json(path, payload)

        counts: dict[str, int] = {}
        for item in files:
            counts[item["role"]] = counts.get(item["role"], 0) + 1
        metrics = {"count": len(files), "transcoded": transcoded, **counts}
        artifacts = [ctx.artifact(path, "media_info", count=len(files))]
        for item in files:
            artifacts.append(
                ctx.artifact(
                    ctx.path(*str(item["path"]).split("/")),
                    "media",
                    input_role=item["role"],
                    normalized=item["normalized"],
                )
            )
        for message in warnings:
            ctx.warn(message)
        ctx.log(f"ingest: файлов {len(files)}, транскодировано {transcoded}")
        return ctx.report(
            artifacts=artifacts,
            metrics=metrics,
            engine=engine_info("ffmpeg", ["ffmpeg", "-version"]),
        )


# -- helpers shared with other common stages ---------------------------------


def media_info_file(ctx: StageContext) -> Path | None:
    """``ingest/media-info.json`` from the upstream report or directly on disk."""
    try:
        return ctx.upstream_artifact("ingest", "media_info")
    except StageError:
        path = ctx.path(*MEDIA_INFO_REL)
        return path if path.is_file() else None


def load_media_info(ctx: StageContext) -> dict[str, Any]:
    path = media_info_file(ctx)
    if path is None:
        raise StageError("media-info.json не найден — сначала выполните этап ingest")
    try:
        payload = read_json(path)
    except (OSError, ValueError) as exc:
        raise StageError(f"media-info.json не читается: {exc}") from exc
    if not isinstance(payload, dict) or not isinstance(payload.get("files"), list):
        raise StageError("media-info.json: ожидался объект с полем files")
    return payload


def media_entries(ctx: StageContext, roles: tuple[str, ...] = MEDIA_ROLES) -> list[dict[str, Any]]:
    """Media-info entries of the requested roles with an existing in-run file."""
    result: list[dict[str, Any]] = []
    for item in load_media_info(ctx).get("files") or []:
        if not isinstance(item, dict) or item.get("role") not in roles:
            continue
        rel_path = item.get("path")
        if not rel_path:
            continue
        absolute = ctx.run.resolve(str(rel_path))
        if not absolute.is_file():
            continue
        result.append({**item, "_abs": str(absolute)})
    return result


def first_media(ctx: StageContext, roles: tuple[str, ...] = MEDIA_ROLES) -> dict[str, Any] | None:
    entries = media_entries(ctx, roles)
    return entries[0] if entries else None


def first_video_file(ctx: StageContext) -> Path | None:
    entry = first_media(ctx, ("video",))
    return Path(entry["_abs"]) if entry else None


def entry_path(entry: dict[str, Any]) -> Path:
    return Path(str(entry["_abs"]))


# -- internals ---------------------------------------------------------------


def _paired_inputs(ctx: StageContext) -> list[tuple[Path, str]]:
    pairs: list[tuple[Path, str]] = []
    for item in ctx.input_media():
        source = Path(str(item.get("src") or ""))
        if source.is_file():
            pairs.append((source, str(item.get("path") or source.name)))
    if pairs:
        return pairs
    return [(path, path.name) for path in ctx.input_files() if path.is_file()]


def _input_path_map(ctx: StageContext) -> dict[str, str]:
    return {
        str(Path(str(item.get("src"))).resolve()): str(item.get("path"))
        for item in ctx.input_media()
        if item.get("src") and item.get("path")
    }


def _classify(source: Path, warnings: list[str]) -> tuple[str, dict[str, Any]]:
    suffix = source.suffix.lower()
    if suffix in IMAGE_SUFFIXES:
        return "image", {}
    if suffix in TEXT_SUFFIXES:
        return "text", {}
    try:
        info = probe(source)
    except StageError as exc:
        warnings.append(f"«{source.name}» не прочитан ffprobe: {exc}")
        return "unknown", {}
    if info.get("has_video"):
        return "video", info
    if info.get("has_audio"):
        return "audio", info
    warnings.append(f"«{source.name}»: нет видео- или аудиопотока — роль не определена")
    return "unknown", info


def _target_path(
    ctx: StageContext,
    source: Path,
    role: str,
    info: dict[str, Any],
    used_names: set[str],
) -> Path:
    name = source.name
    counter = 2
    while name.lower() in used_names:
        name = f"{source.stem}-{counter}{source.suffix}"
        counter += 1
    if role == "video" and _needs_transcode(info):
        stem = Path(name).stem
        name = f"{stem}.mp4"
        counter = 2
        while name.lower() in used_names:
            name = f"{stem}-{counter}.mp4"
            counter += 1
    used_names.add(name.lower())
    return ctx.ensure_dir("ingest") / name


def _needs_transcode(info: dict[str, Any]) -> bool:
    codec = str(info.get("codec_video") or "").lower()
    container = str(info.get("container") or "").lower()
    return codec not in VIDEO_CODECS or container not in VIDEO_CONTAINERS


def _transcode_video(source: Path, target: Path, ctx: StageContext) -> None:
    ffmpeg = require_binary("ffmpeg", hint="brew install ffmpeg")
    if target.exists():
        ctx.log(f"нормализованная копия уже есть: {ctx.rel(target)}")
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    ctx.log(f"транскод в H.264/AAC: {source.name} → {target.name}")
    run_cmd(
        [
            ffmpeg,
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-i",
            str(source),
            "-c:v",
            "libx264",
            "-crf",
            "20",
            "-c:a",
            "aac",
            "-ar",
            "48000",
            "-movflags",
            "+faststart",
            str(target),
        ],
        log=ctx.log,
    )


def _link_or_copy(source: Path, target: Path) -> None:
    if target.exists() or target.is_symlink():
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.symlink(source.resolve(), target)
    except OSError:
        shutil.copy2(source, target)
