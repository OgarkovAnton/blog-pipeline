"""``silence`` stage: speech/silence map via ffmpeg ``silencedetect``.

Writes ``edit/silences.json`` with detected silence spans, their complement
(``speech``) and the parameters used. Missing audio is a warning, not a failure.
"""

from __future__ import annotations

from typing import Any

from pipeline.contract import Stage, StageContext, StageReport
from pipeline.media.ffmpeg import probe, silences
from pipeline.media.process import engine_info
from pipeline.registry import register
from pipeline.stages.common.ingest import entry_path, media_entries
from pipeline.util import atomic_write_json

OUTPUT_NAME = "silences.json"


@register
class Silence(Stage):
    name = "silence"
    kind = None
    version = "1"
    requires = ("ingest",)

    def run(self, ctx: StageContext) -> StageReport:
        params = _params(ctx)
        duration = 0.0
        found: list[tuple[float, float]] = []
        entry = _audio_entry(ctx)
        if entry is None:
            ctx.warn("аудиодорожек нет — карта тишины пустая")
        else:
            path = entry_path(entry)
            duration = float(entry.get("duration_sec") or probe(path).get("duration_sec") or 0.0)
            try:
                found = silences(path, params["noise_db"], params["min_silence_sec"])
            except Exception as exc:  # noqa: BLE001 - degrade to an empty map
                ctx.warn(f"silencedetect недоступен: {exc}")
            ctx.log(
                f"тишина: {len(found)} интервалов, параметры "
                f"noise_db={params['noise_db']}, min_silence_sec={params['min_silence_sec']}"
            )

        spans = _clamp(found, duration)
        payload = {
            "silences": [
                {"start": start, "end": end, "duration": round(end - start, 3)}
                for start, end in spans
            ],
            "speech": _speech(spans, duration),
            "params": params,
            "duration_sec": round(duration, 3),
        }
        path = ctx.ensure_dir("edit") / OUTPUT_NAME
        atomic_write_json(path, payload)
        silence_sec = round(sum(end - start for start, end in spans), 3)
        metrics = {
            "silences": len(spans),
            "speech_segments": len(payload["speech"]),
            "silence_sec": silence_sec,
            "duration_sec": payload["duration_sec"],
            "noise_db": params["noise_db"],
            "min_silence_sec": params["min_silence_sec"],
        }
        return ctx.report(
            artifacts=[ctx.artifact(path, "silences")],
            metrics=metrics,
            engine=engine_info("ffmpeg", ["ffmpeg", "-version"]),
        )


def _params(ctx: StageContext) -> dict[str, float]:
    block = ctx.behavior.get("silence") or {}
    return {
        "noise_db": float(block.get("noise_db", -35.0)),
        "min_silence_sec": float(block.get("min_silence_sec", 0.4)),
    }


def _audio_entry(ctx: StageContext) -> dict[str, Any] | None:
    for entry in media_entries(ctx):
        if entry.get("has_audio"):
            return entry
    return None


def _clamp(spans: list[tuple[float, float]], duration: float) -> list[tuple[float, float]]:
    if duration <= 0:
        return [(start, end) for start, end in spans if end > start]
    result: list[tuple[float, float]] = []
    for start, end in spans:
        start = min(max(0.0, start), duration)
        end = min(max(0.0, end), duration)
        if end - start > 0.001:
            result.append((round(start, 3), round(end, 3)))
    return result


def _speech(spans: list[tuple[float, float]], duration: float) -> list[dict[str, float]]:
    if duration <= 0:
        return []
    result: list[dict[str, float]] = []
    cursor = 0.0
    for start, end in spans:
        if start - cursor > 0.001:
            result.append({"start": round(cursor, 3), "end": round(start, 3)})
        cursor = max(cursor, end)
    if duration - cursor > 0.001:
        result.append({"start": round(cursor, 3), "end": round(duration, 3)})
    return result
