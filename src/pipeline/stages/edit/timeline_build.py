"""``timeline_build``: assemble the neutral ``edit_plan.json`` (P0).

Selected segments become the ``v1`` video track (``timeline_in`` is computed
sequentially, ``speed = 1.0`` here — the ``speed`` stage retimes later). If
``duplicate_pick.keep_rejected`` is on, rejected takes land on muted adjacent
tracks (``v_rejected_N``) so they can be swapped manually in the editor. Audio
inputs (role ``audio``) become ``a_music``, captions live on ``t1`` (empty at
this point: the ``captions`` stage fills them). Spec: shared.md §7,
video-editing.md §4, capcut-editing.md §3.
"""

from __future__ import annotations

from typing import Any

from pipeline.contract import Stage, StageContext, StageReport
from pipeline.errors import ConfigError, StageError
from pipeline.media.process import run_cmd
from pipeline.pipelines import get_pipeline
from pipeline.registry import register
from pipeline.util import read_json

AUDIO_EXTENSIONS = (".m4a", ".wav", ".aiff", ".aif", ".mp3", ".aac", ".flac")
DEFAULT_FPS = 30.0
DEFAULT_WIDTH = 1920
DEFAULT_HEIGHT = 1080


@register
class TimelineBuild(Stage):
    name = "timeline_build"
    kind = "edit"
    version = "1"
    requires = ("ingest", "duplicate_pick", "eye_line")

    def run(self, ctx: StageContext) -> StageReport:
        behavior = ctx.behavior or {}
        pick = behavior.get("duplicate_pick") or {}
        keep_rejected = bool(pick.get("keep_rejected", True))
        mute_adjacent = str(pick.get("rejected_track_mode", "mute_adjacent")) == "mute_adjacent"

        media_info = _upstream_json(ctx, "ingest", ("media_info", "media"))
        segments_payload = _upstream_json(ctx, "duplicate_pick", ("segments",))
        selected, rejected = _split_segments(segments_payload, ctx)

        videos = _video_files(media_info)
        if not selected:
            selected = _fallback_selected(ctx, videos)
        if not selected:
            raise StageError(
                "нет ни выбранных сегментов, ни исходников — собирать видеодорожку не из чего"
            )

        source = _source_info(media_info, videos, selected, ctx)
        tracks: list[dict[str, Any]] = []

        video_track, placements = _video_track(selected)
        tracks.append(video_track)
        if keep_rejected and mute_adjacent and rejected:
            tracks.extend(_rejected_tracks(rejected, placements))

        audio_tracks = _audio_tracks(ctx, media_info, videos, timeline_duration_for(video_track))
        tracks.extend(audio_tracks)

        captions_style = str((behavior.get("captions") or {}).get("style", "capcut_text_track"))
        tracks.append(
            {
                "id": "t1",
                "kind": "text",
                "muted": False,
                "caption_style": captions_style,
                "segments": [],
            }
        )

        audio = behavior.get("audio") or {}
        plan = {
            "version": 1,
            "source": source,
            "tracks": tracks,
            "captions": [],
            "audio": {
                "target_lufs": float(audio.get("target_lufs", -14.0)),
                "true_peak_dbtp": -1.0,
            },
            "meta": {
                "created_by": "pipeline",
                "kind": "edit",
                "config_sha256": str(getattr(ctx.config, "sha256", "") or ""),
                "stages": _stage_names(ctx.kind),
            },
        }
        ctx.save_plan(plan)

        duration = timeline_duration_for(video_track)
        metrics = {
            "segments": len(selected),
            "rejected": len(rejected),
            "duration_sec": round(duration, 3),
            "tracks": len(tracks),
            "audio_segments": sum(len(track["segments"]) for track in audio_tracks),
            "fps": source["fps"],
        }
        ctx.log(
            f"таймлайн: {len(selected)} сегментов, {duration:.1f} с, "
            f"отклонённых дорожек {len(tracks) - 2 - len(audio_tracks)}"
        )
        return ctx.report(
            artifacts=[
                ctx.artifact(ctx.plan_path(), "edit_plan", segments=len(selected)),
            ],
            metrics=metrics,
        )


# -- inputs ------------------------------------------------------------------


def _upstream_json(ctx: StageContext, stage: str, roles: tuple[str, ...]) -> dict[str, Any] | None:
    if ctx.upstream(stage) is None:
        return None
    for role in roles:
        try:
            path = ctx.upstream_artifact(stage, role)
        except StageError:
            continue
        try:
            data = read_json(path)
        except (OSError, ValueError) as exc:
            ctx.warn(f"{stage}: не удалось прочитать {path.name}: {exc}")
            return None
        if isinstance(data, dict):
            return data
    return None


def _media_files(media_info: dict[str, Any] | None) -> list[dict[str, Any]]:
    if not media_info:
        return []
    return [
        dict(item)
        for item in media_info.get("files") or []
        if isinstance(item, dict) and item.get("path")
    ]


def _video_files(media_info: dict[str, Any] | None) -> list[dict[str, Any]]:
    files = _media_files(media_info)
    videos = [item for item in files if str(item.get("role") or "video") == "video"]
    if videos:
        return videos
    return [
        item for item in files if not str(item.get("path", "")).lower().endswith(AUDIO_EXTENSIONS)
    ]


def _audio_files(media_info: dict[str, Any] | None) -> list[dict[str, Any]]:
    files = _media_files(media_info)
    return [
        item
        for item in files
        if str(item.get("role") or "") == "audio"
        or str(item.get("path", "")).lower().endswith(AUDIO_EXTENSIONS)
    ]


def _split_segments(
    payload: dict[str, Any] | None, ctx: StageContext
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    if payload is None:
        ctx.warn("нет edit/segments.json — собираю таймлайн из доступных данных")
        return [], []
    selected: list[dict[str, Any]] = []
    rejected: list[dict[str, Any]] = []
    for item in payload.get("segments") or []:
        if not isinstance(item, dict):
            continue
        try:
            segment = {
                "src": str(item["src"]),
                "src_in": float(item["src_in"]),
                "src_out": float(item["src_out"]),
                "text": str(item.get("text") or ""),
                "score": float(item.get("score") or 0.0),
            }
        except (KeyError, TypeError, ValueError):
            continue
        if segment["src_out"] <= segment["src_in"]:
            continue
        (selected if item.get("selected") else rejected).append(segment)
    return selected, rejected


def _fallback_selected(ctx: StageContext, videos: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """No selected takes: fall back to speech spans, then the full first source."""
    silences = _upstream_json(ctx, "silence", ("silences",))
    speech = _spans(silences, "speech")
    aligned = _video_files_with_offsets(videos)
    selected: list[dict[str, Any]] = []
    if speech and aligned:
        for start, end in speech:
            source = _locate(aligned, start)
            if source is None:
                continue
            item, local = source
            selected.append(
                {
                    "src": str(item.get("path")),
                    "src_in": round(max(0.0, local), 4),
                    "src_out": round(max(0.0, local) + (end - start), 4),
                    "text": "",
                    "score": 0.0,
                }
            )
        if selected:
            ctx.warn("сегментов не осталось — собрал v1 из speech-сегментов")
            return selected
    if videos:
        first = videos[0]
        duration = _duration(first)
        if duration is None:
            duration = _probe_duration(ctx, str(first.get("path")))
        if duration is None or duration <= 0:
            ctx.warn("длительность исходника неизвестна — беру 1 с")
            duration = 1.0
        ctx.warn("сегментов не осталось — собрал v1 из полного исходника")
        return [
            {
                "src": str(first.get("path")),
                "src_in": 0.0,
                "src_out": round(float(duration), 4),
                "text": "",
                "score": 0.0,
            }
        ]
    inputs = [str(item.get("path")) for item in ctx.run.inputs if item.get("path")]
    if inputs:
        duration = _probe_duration(ctx, inputs[0])
        if duration is None or duration <= 0:
            ctx.warn("длительность входа неизвестна — беру 1 с")
            duration = 1.0
        ctx.warn("media-info нет — собрал v1 из первого входа прогона")
        return [
            {
                "src": inputs[0],
                "src_in": 0.0,
                "src_out": round(float(duration), 4),
                "text": "",
                "score": 0.0,
            }
        ]
    return []


def _spans(payload: dict[str, Any] | None, key: str) -> list[tuple[float, float]]:
    if not payload:
        return []
    spans: list[tuple[float, float]] = []
    for item in payload.get(key) or []:
        if not isinstance(item, dict):
            continue
        try:
            start = float(item["start"])
            end = float(item["end"])
        except (KeyError, TypeError, ValueError):
            continue
        if end > start:
            spans.append((start, end))
    return sorted(spans)


def _duration(item: dict[str, Any]) -> float | None:
    try:
        value = float(item.get("duration_sec"))
    except (TypeError, ValueError):
        return None
    return value if value > 0 else None


def _probe_duration(ctx: StageContext, rel_path: str) -> float | None:
    path = ctx.run.resolve(rel_path)
    if not path.is_file():
        return None
    try:
        result = run_cmd(
            [
                "ffprobe",
                "-v",
                "error",
                "-show_entries",
                "format=duration",
                "-of",
                "default=nw=1:nk=1",
                str(path),
            ],
            check=False,
            quiet=True,
        )
    except StageError:
        return None
    try:
        return float(result.stdout.strip().splitlines()[0])
    except (IndexError, ValueError):
        return None


# -- plan pieces -------------------------------------------------------------


def _source_info(
    media_info: dict[str, Any] | None,
    videos: list[dict[str, Any]],
    selected: list[dict[str, Any]],
    ctx: StageContext,
) -> dict[str, Any]:
    media: list[str] = [str(item["path"]) for item in videos]
    fps = _first_number(videos, "fps")
    width = _first_int(videos, "width")
    height = _first_int(videos, "height")
    if not media:
        media = _unique_sources(selected) or [str(item["path"]) for item in ctx.run.inputs]
        ctx.warn("ingest: нет media-info.json — fps/размер кадра по умолчанию")
    if not media:
        raise StageError("не из чего собрать source.media")
    if fps is None:
        fps = DEFAULT_FPS
    if width is None:
        width = DEFAULT_WIDTH
    if height is None:
        height = DEFAULT_HEIGHT
    return {"media": media, "fps": float(fps), "width": int(width), "height": int(height)}


def _unique_sources(selected: list[dict[str, Any]]) -> list[str]:
    sources: list[str] = []
    for item in selected:
        if item["src"] not in sources:
            sources.append(item["src"])
    return sources


def _first_number(items: list[dict[str, Any]], key: str) -> float | None:
    for item in items:
        try:
            return float(item[key])
        except (KeyError, TypeError, ValueError):
            continue
    return None


def _first_int(items: list[dict[str, Any]], key: str) -> int | None:
    for item in items:
        try:
            return int(item[key])
        except (KeyError, TypeError, ValueError):
            continue
    return None


def _source_order(selected: list[dict[str, Any]]) -> dict[str, int]:
    order: dict[str, int] = {}
    for item in selected:
        order.setdefault(item["src"], len(order))
    return order


def _video_track(
    selected: list[dict[str, Any]],
) -> tuple[dict[str, Any], list[tuple[str, float, float]]]:
    order = _source_order(selected)
    ordered = sorted(selected, key=lambda item: (order[item["src"]], item["src_in"]))
    segments: list[dict[str, Any]] = []
    placements: list[tuple[str, float, float]] = []
    cursor = 0.0
    for item in ordered:
        segments.append(
            {
                "src": item["src"],
                "src_in": round(item["src_in"], 4),
                "src_out": round(item["src_out"], 4),
                "timeline_in": round(cursor, 4),
                "speed": 1.0,
                "effects": [],
                "transitions": [],
            }
        )
        placements.append((item["src"], item["src_in"], cursor))
        cursor += item["src_out"] - item["src_in"]
    return {"id": "v1", "kind": "video", "muted": False, "segments": segments}, placements


def _rejected_tracks(
    rejected: list[dict[str, Any]], placements: list[tuple[str, float, float]]
) -> list[dict[str, Any]]:
    """One muted track per rejected take, placed next to its replacement."""
    tracks: list[dict[str, Any]] = []
    for number, item in enumerate(rejected, start=1):
        timeline_in = _nearest_position(item, placements)
        tracks.append(
            {
                "id": f"v_rejected_{number}",
                "kind": "video",
                "muted": True,
                "segments": [
                    {
                        "src": item["src"],
                        "src_in": round(item["src_in"], 4),
                        "src_out": round(item["src_out"], 4),
                        "timeline_in": round(timeline_in, 4),
                        "speed": 1.0,
                        "effects": [],
                        "transitions": [],
                    }
                ],
            }
        )
    return tracks


def _nearest_position(item: dict[str, Any], placements: list[tuple[str, float, float]]) -> float:
    if not placements:
        return max(0.0, item["src_in"])
    same_source = [entry for entry in placements if entry[0] == item["src"]] or placements
    return min(same_source, key=lambda entry: abs(entry[1] - item["src_in"]))[2]


def _audio_tracks(
    ctx: StageContext,
    media_info: dict[str, Any] | None,
    videos: list[dict[str, Any]],
    video_duration: float,
) -> list[dict[str, Any]]:
    audio_files = _audio_files(media_info)
    if not audio_files:
        return []
    ducking = float(((ctx.behavior.get("audio") or {}).get("music") or {}).get("ducking_db", -18.0))
    segments: list[dict[str, Any]] = []
    cursor = 0.0
    for item in audio_files:
        if video_duration > 0 and cursor >= video_duration:
            break
        duration = _duration(item)
        if duration is None and audio_files:
            duration = max(0.0, video_duration - cursor)
            ctx.warn(f"audio: длительность {item.get('path')} неизвестна — беру остаток таймлайна")
        if duration is None or duration <= 0:
            continue
        length = min(duration, video_duration - cursor) if video_duration > 0 else duration
        if length <= 0:
            break
        segments.append(
            {
                "src": str(item["path"]),
                "src_in": 0.0,
                "src_out": round(length, 4),
                "timeline_in": round(cursor, 4),
                "volume_db": ducking,
            }
        )
        cursor += length
    if not segments:
        return []
    return [{"id": "a_music", "kind": "audio", "muted": False, "segments": segments}]


def timeline_duration_for(track: dict[str, Any]) -> float:
    duration = 0.0
    for segment in track.get("segments") or []:
        span = (segment["src_out"] - segment["src_in"]) / max(
            float(segment.get("speed", 1.0)), 1e-6
        )
        duration = max(duration, float(segment["timeline_in"]) + span)
    return duration


def _stage_names(kind: str) -> list[str]:
    try:
        names = list(get_pipeline(kind).stage_names)
    except ConfigError:
        return ["timeline_build"]
    if "timeline_build" in names:
        names = names[: names.index("timeline_build") + 1]
    return names


def _video_files_with_offsets(
    videos: list[dict[str, Any]],
) -> list[tuple[dict[str, Any], float]]:
    result: list[tuple[dict[str, Any], float]] = []
    cursor = 0.0
    for item in videos:
        result.append((item, cursor))
        cursor += _duration(item) or 0.0
    return result


def _locate(
    aligned: list[tuple[dict[str, Any], float]], time_sec: float
) -> tuple[dict[str, Any], float] | None:
    if not aligned:
        return None
    if len(aligned) == 1:
        return aligned[0][0], time_sec
    for item, offset in reversed(aligned):
        if time_sec >= offset:
            return item, time_sec - offset
    return aligned[0]
