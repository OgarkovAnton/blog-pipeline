"""Import an editor project into ``edit_plan.json`` (``pipeline convert``).

FCPXML is the common denominator (Final Cut Pro, DaVinci Resolve, Premiere);
a simple CMX3600 EDL is accepted as a fallback. Standard library only. The
parser keeps cuts and timings and reports everything it cannot carry over
(effects, transitions, multicam, compound clips) instead of failing silently
(spec: capcut-editing.md §6.3).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse
from xml.etree import ElementTree as ET

from pipeline.errors import InputError

DEFAULT_FPS = 30.0
DEFAULT_WIDTH = 1920
DEFAULT_HEIGHT = 1080
CLIP_TAGS = ("clip", "asset-clip", "ref-clip", "video", "audio", "sync-clip")


def parse_project(path: str | Path) -> tuple[dict[str, Any], list[str], dict[str, Any]]:
    """Return ``(plan, warnings, metrics)`` for an FCPXML/EDL project."""
    project_path = Path(path)
    if not project_path.is_file():
        raise InputError(f"файл проекта не найден: {project_path}")
    suffix = project_path.suffix.lower()
    if suffix == ".edl":
        return _parse_edl(project_path)
    if suffix in (".fcpxml", ".xml"):
        return _parse_fcpxml(project_path)
    raise InputError(f"импорт поддерживает .fcpxml/.xml/.edl, получено «{project_path.suffix}»")


# -- FCPXML ------------------------------------------------------------------


def _parse_fcpxml(path: Path) -> tuple[dict[str, Any], list[str], dict[str, Any]]:
    try:
        tree = ET.parse(path)  # noqa: S314 - local file chosen by the user
    except ET.ParseError as exc:
        raise InputError(f"не удалось прочитать FCPXML {path.name}: {exc}") from exc
    root = tree.getroot()
    if _local(root.tag) != "fcpxml":
        raise InputError(
            f"{path.name}: ожидался корневой элемент <fcpxml>, получен <{_local(root.tag)}>"
        )

    warnings: list[str] = []
    assets = _read_assets(root, warnings)
    formats = _read_formats(root)
    sequence = _main_sequence(root)
    if sequence is None:
        raise InputError(f"{path.name}: FCPXML не содержит <sequence>")

    format_name = _attr(sequence, "format")
    fps, width, height = _format_info(formats, format_name)
    if fps is None:
        fps = DEFAULT_FPS
        warnings.append(f"FCPXML: не удалось определить fps формата — принят {DEFAULT_FPS:g}")
    spine = _first_of(sequence, "spine")
    if spine is None:
        raise InputError(f"{path.name}: FCPXML не содержит <spine>")

    segments: list[dict[str, Any]] = []
    running = 0.0
    clip_count = 0
    compound = 0
    for node in list(spine):
        tag = _local(node.tag)
        if tag == "transition":
            continue
        if tag in ("title", "text"):
            warnings.append("FCPXML: текстовые клипы/титры не перенесены")
            continue
        if tag == "gap":
            continue
        if tag not in CLIP_TAGS and tag not in ("multicam", "compound", "clip"):
            continue
        clip_count += 1
        offset = _parse_time(_attr(node, "offset"))
        start = _parse_time(_attr(node, "start")) or 0.0
        duration = _parse_time(_attr(node, "duration")) or 0.0
        offset = 0.0 if offset is None else offset
        ref = _attr(node, "ref")
        if not ref:
            ref = _first_media_ref(node)
        if not ref:
            warnings.append(f"FCPXML: клип без ссылки на ассет пропущен ({tag})")
            continue
        asset = assets.get(ref)
        if asset is None:
            if _is_compound_ref(root, ref):
                compound += 1
                warnings.append("FCPXML: compound clip упрощён/пропущен")
            else:
                warnings.append(f"FCPXML: ссылка на неизвестный ассет «{ref}» пропущена")
            continue
        src = asset["src"]
        if duration <= 0:
            duration = (asset.get("duration") or 0.0) - start
            if duration <= 0:
                warnings.append(f"FCPXML: клип «{asset['name']}» без длительности пропущен")
                continue
            warnings.append(
                f"FCPXML: у клипа «{asset['name']}» не задана длительность — взята из ассета"
            )
        segments.append(
            {
                "src": src,
                "src_in": round(max(0.0, start), 4),
                "src_out": round(max(0.0, start) + duration, 4),
                "timeline_in": round(max(0.0, offset), 4),
                "speed": 1.0,
                "effects": [],
                "transitions": [],
            }
        )
        running = max(running, offset + duration)

    if not segments:
        raise InputError(f"{path.name}: в FCPXML не найдено ни одного клипа на таймлайне")

    transitions = len(_find_all(root, "transition"))
    effects = sum(len(_find_all(root, tag)) for tag in ("filter-video", "filter-audio", "effect"))
    if transitions:
        warnings.append(f"FCPXML: {transitions} переход(ов) не перенесены")
    if effects:
        warnings.append(f"FCPXML: {effects} эффект(ов) не перенесены")
    if _find_all(root, "multicam"):
        warnings.append("FCPXML: мультикамера не поддерживается — перенесены только клипы")
    if _find_all(root, "timeMap"):
        warnings.append("FCPXML: ретайминг/скорость не перенесены (speed = 1.0)")
    if compound:
        warnings.append(f"FCPXML: {compound} compound clip(ов) упрощены")
    warnings = list(dict.fromkeys(warnings))

    sources = list(dict.fromkeys(segment["src"] for segment in segments))
    plan = _plan(
        path,
        sources=sources,
        fps=fps,
        width=width or DEFAULT_WIDTH,
        height=height or DEFAULT_HEIGHT,
        segments=segments,
    )
    metrics = {
        "assets": len(assets),
        "clips": clip_count,
        "segments": len(segments),
        "duration_sec": round(max(running, 0.0), 3),
        "fps": float(fps),
        "width": int(width or DEFAULT_WIDTH),
        "height": int(height or DEFAULT_HEIGHT),
        "warnings": len(warnings),
    }
    return plan, warnings, metrics


# -- EDL ---------------------------------------------------------------------


def _parse_edl(path: Path) -> tuple[dict[str, Any], list[str], dict[str, Any]]:
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        raise InputError(f"не удалось прочитать EDL {path.name}: {exc}") from exc
    fps = DEFAULT_FPS
    warnings: list[str] = [f"EDL: fps не указан — принят {fps:g} (проверьте таймкоды)"]
    segments: list[dict[str, Any]] = []
    pending_name: str | None = None
    last_was_event = False
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("* FROM CLIP NAME:"):
            name = stripped.split(":", 1)[1].strip()
            if last_was_event and segments:
                segments[-1]["src"] = name
            else:
                pending_name = name
            last_was_event = False
            continue
        tokens = stripped.split()
        if len(tokens) < 8 or not tokens[0].isdigit():
            last_was_event = False
            continue
        try:
            src_in = _parse_tc(tokens[4], fps)
            src_out = _parse_tc(tokens[5], fps)
            rec_in = _parse_tc(tokens[6], fps)
        except ValueError:
            warnings.append(f"EDL: строка события «{stripped[:40]}» пропущена")
            continue
        if src_out <= src_in:
            continue
        source = pending_name or tokens[1]
        pending_name = None
        if source.isdigit():
            warnings.append("EDL: имя клипа не найдено, остаётся reel — путь к медиа неизвестен")
        segments.append(
            {
                "src": source,
                "src_in": round(src_in, 4),
                "src_out": round(src_out, 4),
                "timeline_in": round(rec_in, 4),
                "speed": 1.0,
                "effects": [],
                "transitions": [],
            }
        )
        last_was_event = True
    if not segments:
        raise InputError(f"{path.name}: не удалось разобрать EDL — события не найдены")
    warnings.append(
        "EDL: перенесены только тайминги; эффекты, переходы и громкость не поддерживаются"
    )
    warnings.append("EDL: convert ищет медиа по именам клипов — положите файлы рядом")
    warnings = list(dict.fromkeys(warnings))
    duration = max(
        segment["timeline_in"] + segment["src_out"] - segment["src_in"] for segment in segments
    )
    sources = list(dict.fromkeys(segment["src"] for segment in segments))
    plan = _plan(
        path,
        sources=sources,
        fps=fps,
        width=DEFAULT_WIDTH,
        height=DEFAULT_HEIGHT,
        segments=segments,
    )
    metrics = {
        "assets": len(sources),
        "clips": len(segments),
        "segments": len(segments),
        "duration_sec": round(duration, 3),
        "fps": fps,
        "width": DEFAULT_WIDTH,
        "height": DEFAULT_HEIGHT,
        "warnings": len(warnings),
    }
    return plan, warnings, metrics


# -- shared helpers ----------------------------------------------------------


def _plan(
    path: Path,
    *,
    sources: list[str],
    fps: float,
    width: int,
    height: int,
    segments: list[dict[str, Any]],
) -> dict[str, Any]:
    return {
        "version": 1,
        "source": {
            "media": sources,
            "fps": float(fps),
            "width": int(width),
            "height": int(height),
        },
        "tracks": [
            {"id": "v1", "kind": "video", "muted": False, "segments": segments},
        ],
        "captions": [],
        "audio": {"target_lufs": -14.0, "true_peak_dbtp": -1.0},
        "meta": {
            "created_by": "pipeline.convert",
            "kind": "edit",
            "source_project": path.name,
            "imported": True,
        },
    }


def _read_assets(root: ET.Element, warnings: list[str]) -> dict[str, dict[str, Any]]:
    assets: dict[str, dict[str, Any]] = {}
    for asset in _find_all(root, "asset"):
        asset_id = _attr(asset, "id")
        if not asset_id:
            continue
        src = None
        for child in asset.iter():
            if _local(child.tag) == "media-rep":
                src = _attr(child, "src")
                if src:
                    break
        src = src or _attr(asset, "src")
        if not src:
            warnings.append(f"FCPXML: ассет «{_attr(asset, 'name') or asset_id}» без src пропущен")
            continue
        duration = _parse_time(_attr(asset, "duration"))
        if _find_all(asset, "sequence"):
            warnings.append(
                f"FCPXML: ассет «{_attr(asset, 'name') or asset_id}» — compound clip, упрощён"
            )
        assets[asset_id] = {
            "src": _path_from_src(src),
            "name": _attr(asset, "name") or Path(_path_from_src(src)).name,
            "duration": duration,
        }
    return assets


def _read_formats(root: ET.Element) -> dict[str, dict[str, Any]]:
    formats: dict[str, dict[str, Any]] = {}
    for node in _find_all(root, "format"):
        format_id = _attr(node, "id")
        if not format_id:
            continue
        frame_duration = _parse_time(_attr(node, "frameDuration"))
        fps = 1.0 / frame_duration if frame_duration else None
        formats[format_id] = {
            "fps": fps,
            "width": _int_attr(node, "width"),
            "height": _int_attr(node, "height"),
        }
    return formats


def _format_info(
    formats: dict[str, dict[str, Any]], format_name: str | None
) -> tuple[float | None, int | None, int | None]:
    info = formats.get(format_name or "") or next(iter(formats.values()), {})
    return info.get("fps"), info.get("width"), info.get("height")


def _path_from_src(src: str) -> str:
    if src.startswith("file:"):
        parsed = urlparse(src)
        return unquote(parsed.path)
    return src


def _first_media_ref(node: ET.Element) -> str | None:
    for child in node.iter():
        if _local(child.tag) in ("video", "audio"):
            ref = _attr(child, "ref")
            if ref:
                return ref
    return None


def _is_compound_ref(root: ET.Element, ref: str) -> bool:
    for asset in _find_all(root, "asset"):
        if _attr(asset, "id") == ref and _find_all(asset, "sequence"):
            return True
    return False


def _parse_time(value: str | None) -> float | None:
    if value is None:
        return None
    text = value.strip()
    if not text:
        return None
    if text.endswith("s"):
        text = text[:-1]
    if "/" in text:
        num, _, den = text.partition("/")
        try:
            denominator = float(den)
            if denominator == 0:
                return None
            return float(num) / denominator
        except ValueError:
            return None
    try:
        return float(text)
    except ValueError:
        return None


def _parse_tc(value: str, fps: float) -> float:
    parts = value.split(":")
    if len(parts) != 4:
        raise ValueError(f"не таймкод: {value}")
    hours, minutes, seconds, frames = (int(part) for part in parts)
    return hours * 3600 + minutes * 60 + seconds + frames / fps


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _attr(node: ET.Element, name: str) -> str | None:
    return node.attrib.get(name)


def _int_attr(node: ET.Element, name: str) -> int | None:
    try:
        return int(node.attrib[name])
    except (KeyError, TypeError, ValueError):
        return None


def _find_all(node: ET.Element, name: str) -> list[ET.Element]:
    return [item for item in node.iter() if _local(item.tag) == name]


def _main_sequence(root: ET.Element) -> ET.Element | None:
    """The project sequence, not a compound clip's nested sequence."""
    for project in _find_all(root, "project"):
        for child in list(project):
            if _local(child.tag) == "sequence":
                return child
    return _first_of(root, "sequence")


def _first_of(node: ET.Element, name: str) -> ET.Element | None:
    for child in node.iter():
        if child is not node and _local(child.tag) == name:
            return child
    return None
