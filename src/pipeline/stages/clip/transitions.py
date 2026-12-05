"""``transitions`` stage, kind=clip: dissolve/wipe on beat-aligned cuts (§7).

Every join between video segments gets the configured transition; the stage
records how far the cut is from the nearest beat/downbeat and flags cuts that
fall into ``beat_map.low_confidence`` intervals as risky. The report lives in
``edit/transitions_report.json``; a compact summary (including risky cuts) goes
into ``edit_plan.meta.transitions`` so exporters and the lead can see it.
"""

from __future__ import annotations

import json
from typing import Any

from pipeline.contract import STATUS_SKIP, Stage, StageContext, StageReport
from pipeline.editplan import tracks_of_kind
from pipeline.errors import StageError
from pipeline.registry import register

BEAT_TOLERANCE_SEC = 0.12
MIN_GAP_SEC = 0.05


@register
class TransitionsClip(Stage):
    name = "transitions"
    kind = "clip"
    version = "1"
    requires = ("timeline_build", "beat_map")

    def run(self, ctx: StageContext) -> StageReport:
        clip_cfg = ctx.behavior.get("clip") or {}
        cfg = clip_cfg.get("transitions") or {}
        kind = str(cfg.get("kind", "dissolve"))
        duration = float(cfg.get("duration_sec", 0.2))
        if kind == "none" or duration <= 0:
            ctx.log("переходы отключены конфигом — этап пропущен")
            return ctx.report(
                status=STATUS_SKIP,
                metrics={"kind": kind, "duration_sec": duration, "transitions": 0},
            )
        if not ctx.plan_path().is_file():
            raise StageError("edit_plan.json не найден — переходы некуда расставить")
        plan = ctx.load_plan()
        previous_meta = (plan.get("meta") or {}).get("transitions") or {}
        if (
            previous_meta.get("kind") == kind
            and abs(float(previous_meta.get("duration_sec", -1)) - duration) < 1e-9
            and previous_meta.get("count")
        ):
            ctx.log("переходы уже расставлены в edit_plan — этап пропущен")
            return ctx.report(
                status=STATUS_SKIP,
                artifacts=[ctx.artifact(ctx.plan_path(), "edit_plan")],
                metrics={"transitions": int(previous_meta.get("count", 0)), "reused": True},
            )
        video_tracks = tracks_of_kind(plan, "video")
        if not video_tracks:
            raise StageError("edit_plan не содержит видеодорожек — переходы неприменимы")

        beats = _load_beats(ctx)
        grid = sorted({float(value) for value in (beats.get("beats") or [])})
        downbeats = {round(float(value), 3) for value in beats.get("downbeats") or []}
        low_confidence = [
            (float(start), float(end)) for start, end in beats.get("low_confidence") or []
        ]

        entries: list[dict[str, Any]] = []
        applied = 0
        for track in video_tracks:
            segments = track.get("segments") or []
            for index in range(len(segments) - 1):
                current = segments[index]
                following = segments[index + 1]
                cut = round(
                    float(current["timeline_in"])
                    + (float(current["src_out"]) - float(current["src_in"]))
                    / max(float(current.get("speed", 1.0)), 1e-6),
                    6,
                )
                if abs(cut - float(following["timeline_in"])) > MIN_GAP_SEC:
                    continue
                if following.get("cut_on_beat") is False:
                    # A shot ran out inside a beat slot: this join is not a beat cut.
                    continue
                nearest = min(grid, key=lambda point: abs(point - cut)) if grid else None
                offset_ms = round((cut - nearest) * 1000.0, 1) if nearest is not None else None
                on_beat = bool(
                    offset_ms is not None and abs(offset_ms) <= BEAT_TOLERANCE_SEC * 1000
                )
                risky, reason = _risk(cut, low_confidence)
                entry = {
                    "at": cut,
                    "kind": kind,
                    "duration_sec": duration,
                    "on_beat": on_beat,
                    "beat_offset_ms": offset_ms,
                    "downbeat": round(nearest, 3) in downbeats if nearest is not None else False,
                    "risky": risky,
                    "reason": reason,
                }
                entries.append(entry)
                current["transitions"] = [{"at": cut, "kind": kind, "duration": duration}]
                applied += 1

        if applied:
            plan.setdefault("meta", {})["transitions"] = {
                "kind": kind,
                "duration_sec": duration,
                "count": applied,
                "on_beat": sum(1 for entry in entries if entry["on_beat"]),
                "risky": [entry["at"] for entry in entries if entry["risky"]],
            }
            ctx.save_plan(plan)

        on_beat_ratio = (
            round(sum(1 for entry in entries if entry["on_beat"]) / applied, 3) if applied else 1.0
        )
        report = {
            "transitions": entries,
            "kind": kind,
            "duration_sec": duration,
            "engine": "python",
            "on_beat_ratio": on_beat_ratio,
            "risky": [entry["at"] for entry in entries if entry["risky"]],
            "warnings": [],
        }
        if applied and on_beat_ratio < 0.9:
            report["warnings"].append(
                f"только {on_beat_ratio:.0%} склеек ближе "
                f"±{int(BEAT_TOLERANCE_SEC * 1000)} мс к биту — проверьте карту битов"
            )
        if report["risky"]:
            report["warnings"].append(
                f"рискованных склеек в low_confidence-участках: {len(report['risky'])}"
            )
        output = ctx.ensure_dir("edit") / "transitions_report.json"
        output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        ctx.log(
            f"переходы: {applied} на склейках, на бите {on_beat_ratio:.0%}, "
            f"рискованных {len(report['risky'])}"
        )
        return ctx.report(
            artifacts=[
                ctx.artifact(output, "transitions_report"),
                *([ctx.artifact(ctx.plan_path(), "edit_plan")] if applied else []),
            ],
            metrics={
                "transitions": applied,
                "kind": kind,
                "on_beat_ratio": on_beat_ratio,
                "risky": len(report["risky"]),
            },
            engine={"name": "python", "version": "1"},
            warnings=report["warnings"],
        )


def _risk(cut: float, low_confidence: list[tuple[float, float]]) -> tuple[bool, str]:
    for start, end in low_confidence:
        if start - 1e-6 <= cut <= end + 1e-6:
            return True, f"склейка в low_confidence-участке {start:.2f}–{end:.2f} с"
    return False, ""


def _load_beats(ctx: StageContext) -> dict[str, Any]:
    try:
        path = ctx.upstream_artifact("beat_map", "beat_map")
    except StageError:
        return {}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return payload if isinstance(payload, dict) else {}
