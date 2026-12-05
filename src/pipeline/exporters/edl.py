"""``edit_plan`` → CMX3600 EDL (plain text, no dependencies).

EDL carries cuts only: transitions, speed changes and captions cannot be
expressed, so the exporter reports them as warnings instead of silently losing
them (spec: shared.md §7, capcut-editing.md §2). Timecodes are frame based,
non-drop-frame; ``source.fps`` from the plan drives the timebase.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from pipeline.contract import Artifact, StageContext
from pipeline.editplan import timeline_duration
from pipeline.errors import StageError
from pipeline.exporters.base import Exporter, ExportResult, register_exporter
from pipeline.util import atomic_write_text


@register_exporter
class EdlExporter(Exporter):
    name = "edl"
    version = "1"

    def render(
        self, plan: dict[str, Any], ctx: StageContext, *, options: dict[str, Any]
    ) -> ExportResult:
        fps_raw = float(plan["source"]["fps"])
        fps = max(1, int(round(fps_raw)))
        warnings: list[str] = []
        if abs(fps_raw - fps) > 0.01:
            warnings.append(
                f"EDL: fps {fps_raw:g} не целый — таймкоды NDF {fps} fps, "
                "дробный таймкод не сохраняется"
            )

        events: list[dict[str, Any]] = []
        muted = 0
        for track in plan.get("tracks") or []:
            if track.get("kind") not in ("video", "audio"):
                continue
            if track.get("muted"):
                muted += 1
                continue
            for segment in track.get("segments") or []:
                events.append(
                    {
                        "channel": "V" if track["kind"] == "video" else "A",
                        "src": segment["src"],
                        "src_in": float(segment["src_in"]),
                        "src_out": float(segment["src_out"]),
                        "timeline_in": float(segment["timeline_in"]),
                        "speed": float(segment.get("speed", 1.0)),
                        "volume_db": float(segment.get("volume_db", 0.0)),
                    }
                )
        if not events:
            raise StageError("EDL: в edit_plan нет событий (видео/аудио дорожки пусты)")

        events.sort(key=lambda item: (item["timeline_in"], 0 if item["channel"] == "V" else 1))
        lines = [
            f"TITLE: pipeline-{ctx.run.run_id}",
            "FCM: NON-DROP FRAME",
            "",
        ]
        video_events = 0
        audio_events = 0
        for number, event in enumerate(events, start=1):
            src_in = _frames(event["src_in"], fps)
            src_out = _frames(event["src_out"], fps)
            if src_out <= src_in:
                src_out = src_in + 1
            rec_in = _frames(event["timeline_in"], fps)
            rec_out = rec_in + (src_out - src_in)
            reel = _reel_name(event["src"])
            channel = event["channel"]
            if channel == "V":
                video_events += 1
            else:
                audio_events += 1
            lines.append(
                f"{number:03d}  {reel:<8} {channel:<4} C        "
                f"{_timecode(src_in, fps)} {_timecode(src_out, fps)} "
                f"{_timecode(rec_in, fps)} {_timecode(rec_out, fps)}"
            )
            lines.append(f"* FROM CLIP NAME: {Path(event['src']).name}")
            if event["speed"] != 1.0:
                warnings.append(f"EDL: скорость {event['speed']:g} не выражена в CMX3600")
            if event["volume_db"] != 0.0:
                warnings.append(f"EDL: громкость {event['volume_db']:g} dB не выражена в CMX3600")

        transitions = sum(
            len(segment.get("transitions") or [])
            for track in plan.get("tracks") or []
            if track.get("kind") == "video" and not track.get("muted")
            for segment in track.get("segments") or []
        )
        if transitions:
            warnings.append(f"EDL: {transitions} переход(ов) не перенесены")
        if plan.get("captions"):
            warnings.append(f"EDL: {len(plan['captions'])} субтитр(ов) не перенесены")
        if muted:
            warnings.append(f"EDL: {muted} приглушённых дорожек (отклонённые дубли) не перенесены")
        warnings = _unique(warnings)

        output = ctx.ensure_dir("export") / f"{ctx.run.run_id}.edl"
        atomic_write_text(output, "\n".join(lines) + "\n")
        metrics = {
            "segments": len(events),
            "events": len(events),
            "video_events": video_events,
            "audio_events": audio_events,
            "duration_sec": timeline_duration(plan),
            "fps": fps,
        }
        ctx.log(f"EDL: {len(events)} событий, {metrics['duration_sec']:.1f} с")
        return ExportResult(
            artifacts=[Artifact(path=ctx.rel(output), role="edl", meta={"format": "cmx3600"})],
            warnings=warnings,
            metrics=metrics,
            engine={"name": "pipeline.edl", "version": self.version},
        )


def _frames(seconds: float, fps: int) -> int:
    return int(round(max(0.0, seconds) * fps))


def _timecode(frames: int, fps: int) -> str:
    frames = max(0, int(frames))
    rest = frames % fps
    total_seconds = frames // fps
    seconds = total_seconds % 60
    minutes = (total_seconds // 60) % 60
    hours = total_seconds // 3600
    return f"{hours:02d}:{minutes:02d}:{seconds:02d}:{rest:02d}"


_REEL_SANITIZE = re.compile(r"[^A-Z0-9]+")


def _reel_name(src: str) -> str:
    stem = Path(src).stem.upper()
    clean = _REEL_SANITIZE.sub("", stem)[:8]
    return clean or "AX"


def _unique(items: list[str]) -> list[str]:
    result: list[str] = []
    for item in items:
        if item not in result:
            result.append(item)
    return result
