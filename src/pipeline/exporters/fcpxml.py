"""``edit_plan`` → FCPXML 1.9 (Final Cut Pro / DaVinci / Premiere).

Rendered with the standard library (``xml.etree.ElementTree``) so the adapter
needs no ``lxml``. Times are rational, frame based, driven by ``source.fps``
from the plan. Editor-specific features (effects, transitions, captions) are
reported as warnings — the plan stays the source of truth and CapCut keeps
them editable (spec: shared.md §7, capcut-editing.md §6.3).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any
from xml.etree import ElementTree as ET

from pipeline.contract import Artifact, StageContext
from pipeline.editplan import media_sources, timeline_duration, tracks_of_kind
from pipeline.errors import StageError
from pipeline.exporters.base import Exporter, ExportResult, register_exporter
from pipeline.util import atomic_write_text

SUPPORTED_VERSION = "1.9"
TARGETS = ("final-cut-pro", "davinci", "premiere")


@register_exporter
class FcpxmlExporter(Exporter):
    name = "fcpxml"
    version = "1"

    def render(
        self, plan: dict[str, Any], ctx: StageContext, *, options: dict[str, Any]
    ) -> ExportResult:
        fps = _Fps.from_float(float(plan["source"]["fps"]))
        settings = (ctx.behavior.get("export") or {}).get("fcpxml") or {}
        version = str(options.get("fcpxml_version") or settings.get("version") or SUPPORTED_VERSION)
        target = str(options.get("fcpxml_target") or settings.get("target") or "final-cut-pro")
        warnings: list[str] = []
        if version != SUPPORTED_VERSION:
            warnings.append(
                f"FCPXML: запрошена версия {version}, поддерживается {SUPPORTED_VERSION} — "
                "рендерю 1.9"
            )
            version = SUPPORTED_VERSION
        if target not in TARGETS:
            warnings.append(
                f"FCPXML: неизвестный целевой редактор «{target}» — рендерю FCP-совместимый"
            )
            target = "final-cut-pro"

        sources = _ordered_sources(plan)
        if not sources:
            raise StageError("FCPXML: в edit_plan нет медиа — экспорт невозможен")

        video_tracks = [track for track in tracks_of_kind(plan, "video") if not track.get("muted")]
        audio_tracks = [track for track in tracks_of_kind(plan, "audio") if not track.get("muted")]
        muted_tracks = [
            track
            for track in plan.get("tracks") or []
            if track.get("kind") in ("video", "audio") and track.get("muted")
        ]
        if not video_tracks and not audio_tracks:
            raise StageError("FCPXML: все дорожки приглушены — нечего экспортировать")

        width = int(plan["source"]["width"])
        height = int(plan["source"]["height"])
        root = ET.Element("fcpxml", {"version": version})
        resources = ET.SubElement(root, "resources")
        format_id = "r1"
        ET.SubElement(
            resources,
            "format",
            {
                "id": format_id,
                "name": f"FFVideoFormat{width}x{height}p{fps.display}",
                "frameDuration": fps.timecode(1),
                "width": str(width),
                "height": str(height),
                "colorSpace": "1-1-1 (Rec. 709)",
            },
        )

        asset_ids: dict[str, str] = {}
        durations: dict[str, float] = {}
        has_video: dict[str, bool] = {}
        has_audio: dict[str, bool] = {}
        for index, src in enumerate(sources, start=2):
            asset_id = f"r{index}"
            asset_ids[src] = asset_id
            durations[src] = _source_duration(plan, src)
            has_video[src] = _used_by_kind(plan, src, "video")
            # a video source carries its own audio unless the editor split it
            has_audio[src] = _used_by_kind(plan, src, "audio") or has_video[src]
            asset = ET.SubElement(
                resources,
                "asset",
                {
                    "id": asset_id,
                    "name": Path(src).name,
                    "start": fps.timecode(0),
                    "duration": fps.timecode(fps.frames(durations[src])),
                    "hasVideo": "1" if has_video[src] else "0",
                    "hasAudio": "1" if has_audio[src] else "0",
                    "format": format_id,
                },
            )
            ET.SubElement(
                asset,
                "media-rep",
                {
                    "kind": "original-media",
                    "src": _file_uri(ctx, src),
                },
            )

        duration_frames = fps.frames(timeline_duration(plan))
        library = ET.SubElement(root, "library")
        event = ET.SubElement(library, "event", {"name": f"pipeline-{ctx.run.run_id}"})
        suffix = "" if target == "final-cut-pro" else f"-{target}"
        project = ET.SubElement(event, "project", {"name": f"pipeline-{ctx.run.run_id}{suffix}"})
        sequence = ET.SubElement(
            project,
            "sequence",
            {
                "format": format_id,
                "duration": fps.timecode(duration_frames),
                "tcStart": fps.timecode(0),
                "tcFormat": "NDF",
            },
        )
        spine = ET.SubElement(sequence, "spine")

        video_segments = 0
        retimed = 0
        for segment, src in _segments(plan, video_tracks):
            asset_id = asset_ids[src]
            span, speed, timeline_span = _clip_timing(segment)
            if abs(speed - 1.0) > 1e-6:
                retimed += 1
            length = fps.frames(timeline_span)
            clip = ET.SubElement(
                spine,
                "clip",
                {
                    "name": Path(src).name,
                    "offset": fps.timecode(fps.frames(float(segment["timeline_in"]))),
                    "start": fps.timecode(fps.frames(float(segment["src_in"]))),
                    "duration": fps.timecode(length),
                    "format": format_id,
                    "tcFormat": "NDF",
                },
            )
            _add_time_map(clip, fps, span, timeline_span, speed)
            ET.SubElement(
                clip,
                "video",
                {
                    "ref": asset_id,
                    "offset": fps.timecode(0),
                    "duration": fps.timecode(length),
                },
            )
            if has_audio[src]:
                ET.SubElement(
                    clip,
                    "audio",
                    {
                        "ref": asset_id,
                        "lane": "-1",
                        "offset": fps.timecode(0),
                        "duration": fps.timecode(length),
                    },
                )
            video_segments += 1

        audio_segments = 0
        for segment, src in _segments(plan, audio_tracks):
            asset_id = asset_ids[src]
            span, speed, timeline_span = _clip_timing(segment)
            if abs(speed - 1.0) > 1e-6:
                retimed += 1
            length = fps.frames(timeline_span)
            clip = ET.SubElement(
                spine,
                "clip",
                {
                    "name": Path(src).name,
                    "offset": fps.timecode(fps.frames(float(segment["timeline_in"]))),
                    "start": fps.timecode(fps.frames(float(segment["src_in"]))),
                    "duration": fps.timecode(length),
                    "lane": "-1",
                    "format": format_id,
                    "tcFormat": "NDF",
                },
            )
            _add_time_map(clip, fps, span, timeline_span, speed)
            ET.SubElement(
                clip,
                "audio",
                {
                    "ref": asset_id,
                    "offset": fps.timecode(0),
                    "duration": fps.timecode(length),
                },
            )
            audio_segments += 1

        transitions = sum(
            len(segment.get("transitions") or [])
            for track in video_tracks
            for segment in track.get("segments") or []
        )
        if retimed:
            warnings.append(
                f"FCPXML: скорость изменена у {retimed} клип(ов) — перенесена через timeMap, "
                "проверьте ретайминг в редакторе"
            )
        if transitions:
            warnings.append(
                f"FCPXML: {transitions} переход(ов) не перенесены — настройте их в редакторе"
            )
        if plan.get("captions"):
            warnings.append(f"FCPXML: {len(plan['captions'])} субтитр(ов) не перенесены")
        if muted_tracks:
            warnings.append(
                f"FCPXML: {len(muted_tracks)} приглушённых дорожек (отклонённые дубли) "
                "не перенесены — они остаются в CapCut-черновике"
            )
        if audio_tracks:
            warnings.append(
                "FCPXML: аудиодорожки положены в spine с lane=-1 — проверьте в редакторе"
            )
        if target == "davinci":
            warnings.append(
                "DaVinci Resolve импортирует FCPXML 1.9 частично: проверьте дорожки и переходы"
            )
        elif target == "premiere":
            warnings.append(
                "Premiere Pro: FCPXML 1.9 переносится частично, предпочтителен EDL — "
                "проверьте таймкоды и дорожки"
            )
        warnings = list(dict.fromkeys(warnings))

        body = ET.tostring(root, encoding="unicode")
        text = f'<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE fcpxml>\n{body}\n'
        output = ctx.ensure_dir("export") / f"{ctx.run.run_id}.fcpxml"
        atomic_write_text(output, text)

        metrics = {
            "assets": len(asset_ids),
            "video_segments": video_segments,
            "audio_segments": audio_segments,
            "tracks": len(video_tracks) + len(audio_tracks),
            "duration_sec": timeline_duration(plan),
            "fps": float(plan["source"]["fps"]),
            "target": target,
            "version": version,
        }
        ctx.log(
            f"FCPXML {version} ({target}): {video_segments} видео + {audio_segments} аудио "
            f"сегментов, {metrics['duration_sec']:.1f} с"
        )
        return ExportResult(
            artifacts=[
                Artifact(
                    path=ctx.rel(output),
                    role="fcpxml",
                    meta={"format": "fcpxml", "version": version, "target": target},
                )
            ],
            warnings=warnings,
            metrics=metrics,
            engine={"name": "xml.etree.ElementTree", "version": "stdlib"},
        )


class _Fps:
    """Rational fps → frame counts and FCPXML rational timecodes."""

    def __init__(self, num: int, den: int) -> None:
        self.num = max(1, num)
        self.den = max(1, den)

    @classmethod
    def from_float(cls, fps: float) -> _Fps:
        known = {
            23.976: (24000, 1001),
            29.97: (30000, 1001),
            59.94: (60000, 1001),
            119.88: (120000, 1001),
        }
        for value, fraction in known.items():
            if abs(fps - value) < 0.01:
                return cls(*fraction)
        rounded = round(fps)
        if abs(fps - rounded) < 1e-3:
            return cls(int(rounded), 1)
        return cls(int(round(fps * 1000)), 1000)

    @property
    def display(self) -> str:
        return f"{self.num // self.den}" if self.den == 1 else f"{self.num / self.den:g}"

    def frames(self, seconds: float) -> int:
        return int(round(max(0.0, float(seconds)) * self.num / self.den))

    def timecode(self, frames: int) -> str:
        frames = max(0, int(frames))
        if frames == 0:
            return "0s"
        return f"{frames * self.den}/{self.num}s"


def _clip_timing(segment: dict[str, Any]) -> tuple[float, float, float]:
    span = float(segment["src_out"]) - float(segment["src_in"])
    speed = float(segment.get("speed", 1.0))
    if speed <= 0:
        speed = 1.0
    return span, speed, span / speed


def _add_time_map(
    clip: ET.Element, fps: _Fps, span: float, timeline_span: float, speed: float
) -> None:
    """Express ``speed`` as a linear FCPXML ``timeMap`` (skipped for 1.0)."""
    if abs(speed - 1.0) <= 1e-6:
        return
    time_map = ET.SubElement(clip, "timeMap", {"frameDuration": fps.timecode(1)})
    ET.SubElement(
        time_map,
        "timept",
        {"time": fps.timecode(0), "value": fps.timecode(0), "interp": "linear"},
    )
    ET.SubElement(
        time_map,
        "timept",
        {
            "time": fps.timecode(fps.frames(timeline_span)),
            "value": fps.timecode(fps.frames(span)),
            "interp": "linear",
        },
    )


def _ordered_sources(plan: dict[str, Any]) -> list[str]:
    return list(dict.fromkeys(media_sources(plan)))


def _source_duration(plan: dict[str, Any], src: str) -> float:
    duration = 0.0
    for track in plan.get("tracks") or []:
        for segment in track.get("segments") or []:
            if segment["src"] == src:
                duration = max(duration, float(segment["src_out"]))
    return duration if duration > 0 else 1.0


def _used_by_kind(plan: dict[str, Any], src: str, kind: str) -> bool:
    for track in plan.get("tracks") or []:
        if track.get("kind") != kind:
            continue
        for segment in track.get("segments") or []:
            if segment["src"] == src:
                return True
    return False


def _segments(
    plan: dict[str, Any], tracks: list[dict[str, Any]]
) -> list[tuple[dict[str, Any], str]]:
    items: list[tuple[dict[str, Any], str]] = []
    for track in tracks:
        for segment in track.get("segments") or []:
            items.append((segment, str(segment["src"])))
    items.sort(key=lambda item: float(item[0]["timeline_in"]))
    return items


def _file_uri(ctx: StageContext, src: str) -> str:
    path = ctx.run.resolve(src)
    return Path(path).as_uri()
