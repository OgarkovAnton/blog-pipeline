"""Neutral timeline model ``edit_plan.json`` v1 (spec: shared.md §7).

Validation is intentionally strict about the two things that break adapters:
unknown versions and absolute/non-run-relative media paths.
"""

from __future__ import annotations

from typing import Any

from pipeline.errors import PlanError

PLAN_VERSION = 1
TRACK_KINDS = ("video", "audio", "text")
SOURCE_KEYS = ("media", "fps", "width", "height")


def validate_plan(plan: Any) -> dict[str, Any]:
    if not isinstance(plan, dict):
        raise PlanError("edit_plan: ожидался JSON-объект")
    version = plan.get("version")
    if version != PLAN_VERSION:
        raise PlanError(
            f"edit_plan.version: ожидается {PLAN_VERSION}, получено {version!r} "
            "(несовместимая версия — нужна миграция в regen)"
        )

    source = _require_dict(plan, "source")
    media = source.get("media")
    if not isinstance(media, list) or not media:
        raise PlanError("source.media: ожидался непустой список путей")
    normalized_media: list[str] = []
    for index, item in enumerate(media):
        normalized_media.append(_relative_path(item, f"source.media[{index}]"))
    fps = _number(source.get("fps"), "source.fps", minimum=0.001)
    width = _integer(source.get("width"), "source.width", minimum=1)
    height = _integer(source.get("height"), "source.height", minimum=1)

    tracks_raw = plan.get("tracks")
    if not isinstance(tracks_raw, list):
        raise PlanError("tracks: ожидался список дорожек")
    tracks = [_validate_track(track, index) for index, track in enumerate(tracks_raw)]

    captions_raw = plan.get("captions", [])
    if not isinstance(captions_raw, list):
        raise PlanError("captions: ожидался список")
    captions = [_validate_caption(caption, index) for index, caption in enumerate(captions_raw)]

    audio = plan.get("audio", {})
    if not isinstance(audio, dict):
        raise PlanError("audio: ожидался объект")
    normalized_audio = {
        "target_lufs": _number(audio.get("target_lufs", -14.0), "audio.target_lufs"),
        "true_peak_dbtp": _number(audio.get("true_peak_dbtp", -1.0), "audio.true_peak_dbtp"),
    }

    meta = plan.get("meta", {})
    if meta is None:
        meta = {}
    if not isinstance(meta, dict):
        raise PlanError("meta: ожидался объект")

    return {
        "version": PLAN_VERSION,
        "source": {"media": normalized_media, "fps": fps, "width": width, "height": height},
        "tracks": tracks,
        "captions": captions,
        "audio": normalized_audio,
        "meta": dict(meta),
    }


def _validate_track(track: Any, index: int) -> dict[str, Any]:
    path = f"tracks[{index}]"
    if not isinstance(track, dict):
        raise PlanError(f"{path}: ожидался объект")
    track_id = track.get("id")
    if not isinstance(track_id, str) or not track_id:
        raise PlanError(f"{path}.id: ожидалась непустая строка")
    kind = track.get("kind")
    if kind not in TRACK_KINDS:
        raise PlanError(f"{path}.kind: ожидалось одно из {', '.join(TRACK_KINDS)}")
    muted = track.get("muted", False)
    if not isinstance(muted, bool):
        raise PlanError(f"{path}.muted: ожидалось true/false")
    segments_raw = track.get("segments", [])
    if not isinstance(segments_raw, list):
        raise PlanError(f"{path}.segments: ожидался список")
    segments = [
        _validate_segment(segment, kind, f"{path}.segments[{position}]")
        for position, segment in enumerate(segments_raw)
    ]
    result: dict[str, Any] = {"id": track_id, "kind": kind, "muted": muted, "segments": segments}
    if kind == "text":
        style = track.get("caption_style", "capcut_text_track")
        if not isinstance(style, str) or not style:
            raise PlanError(f"{path}.caption_style: ожидалась строка")
        result["caption_style"] = style
    extra = {key: value for key, value in track.items() if key not in result}
    result.update(extra)
    return result


def _validate_segment(segment: Any, track_kind: str, path: str) -> dict[str, Any]:
    if not isinstance(segment, dict):
        raise PlanError(f"{path}: ожидался объект")
    src = _relative_path(segment.get("src"), f"{path}.src")
    src_in = _number(segment.get("src_in", 0.0), f"{path}.src_in", minimum=0.0)
    src_out = _number(segment.get("src_out"), f"{path}.src_out", minimum=0.0)
    if src_out <= src_in:
        raise PlanError(f"{path}: src_out ({src_out}) должен быть больше src_in ({src_in})")
    timeline_in = _number(segment.get("timeline_in", 0.0), f"{path}.timeline_in", minimum=0.0)
    speed = _number(segment.get("speed", 1.0), f"{path}.speed", minimum=0.01)
    result: dict[str, Any] = {
        "src": src,
        "src_in": src_in,
        "src_out": src_out,
        "timeline_in": timeline_in,
        "speed": speed,
    }
    if track_kind == "audio":
        result["volume_db"] = _number(segment.get("volume_db", 0.0), f"{path}.volume_db")
    if track_kind == "video":
        effects = segment.get("effects", [])
        transitions = segment.get("transitions", [])
        if not isinstance(effects, list):
            raise PlanError(f"{path}.effects: ожидался список")
        if not isinstance(transitions, list):
            raise PlanError(f"{path}.transitions: ожидался список")
        result["effects"] = list(effects)
        result["transitions"] = [
            _validate_transition(item, f"{path}.transitions[{i}]")
            for i, item in enumerate(transitions)
        ]
    extra = {key: value for key, value in segment.items() if key not in result}
    result.update(extra)
    return result


def _validate_transition(item: Any, path: str) -> dict[str, Any]:
    if not isinstance(item, dict):
        raise PlanError(f"{path}: ожидался объект перехода")
    result: dict[str, Any] = {
        "at": _number(item.get("at"), f"{path}.at", minimum=0.0),
        "kind": str(item.get("kind", "dissolve")),
        "duration": _number(item.get("duration", 0.3), f"{path}.duration", minimum=0.0),
    }
    extra = {key: value for key, value in item.items() if key not in result}
    result.update(extra)
    return result


def _validate_caption(item: Any, index: int) -> dict[str, Any]:
    path = f"captions[{index}]"
    if not isinstance(item, dict):
        raise PlanError(f"{path}: ожидался объект")
    start = _number(item.get("start"), f"{path}.start", minimum=0.0)
    end = _number(item.get("end"), f"{path}.end", minimum=0.0)
    if end <= start:
        raise PlanError(f"{path}: end ({end}) должен быть больше start ({start})")
    text = item.get("text")
    if not isinstance(text, str):
        raise PlanError(f"{path}.text: ожидалась строка")
    return {"start": start, "end": end, "text": text}


def _require_dict(plan: dict[str, Any], key: str) -> dict[str, Any]:
    value = plan.get(key)
    if not isinstance(value, dict):
        raise PlanError(f"{key}: ожидался объект")
    return value


def _relative_path(value: Any, path: str) -> str:
    if not isinstance(value, str) or not value:
        raise PlanError(f"{path}: ожидался непустой путь")
    if value.startswith("/") or (len(value) > 1 and value[1] == ":"):
        raise PlanError(
            f"{path}: абсолютный путь запрещён («{value}»), нужен путь от каталога прогона"
        )
    parts = value.split("/")
    if ".." in parts:
        raise PlanError(f"{path}: выход за пределы каталога прогона запрещён («{value}»)")
    return value


def _number(value: Any, path: str, *, minimum: float | None = None) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise PlanError(f"{path}: ожидалось число")
    number = float(value)
    if minimum is not None and number < minimum:
        raise PlanError(f"{path}: значение {number} меньше {minimum}")
    return number


def _integer(value: Any, path: str, *, minimum: int | None = None) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise PlanError(f"{path}: ожидалось целое число")
    if minimum is not None and value < minimum:
        raise PlanError(f"{path}: значение {value} меньше {minimum}")
    return value


# --- helpers used by stages and exporters -----------------------------------


def timeline_duration(plan: dict[str, Any]) -> float:
    """End of the last segment on any track, in seconds."""
    duration = 0.0
    for track in plan.get("tracks", []):
        for segment in track.get("segments", []):
            span = (segment["src_out"] - segment["src_in"]) / max(segment.get("speed", 1.0), 1e-6)
            duration = max(duration, segment["timeline_in"] + span)
    return round(duration, 6)


def media_sources(plan: dict[str, Any]) -> list[str]:
    sources = list(plan.get("source", {}).get("media", []))
    for track in plan.get("tracks", []):
        for segment in track.get("segments", []):
            if segment["src"] not in sources:
                sources.append(segment["src"])
    return sources


def tracks_of_kind(plan: dict[str, Any], kind: str) -> list[dict[str, Any]]:
    return [track for track in plan.get("tracks", []) if track.get("kind") == kind]
