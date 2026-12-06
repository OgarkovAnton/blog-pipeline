"""``transitions``: put cuts between video segments (P0).

Every joint of a non-muted video track gets one transition. With
``transitions.eye_line_aware`` a joint flagged by ``eye_line`` (``risky`` or
``|shift_percent| > eye_line.max_shift_percent``) gets half the duration and
``meta.risky: true`` — the editor sees where the cut may jump. ``kind: none``
is a no-op. Spec: video-editing.md §5, capcut-editing.md §4.
"""

from __future__ import annotations

from typing import Any

from pipeline.contract import Stage, StageContext, StageReport
from pipeline.errors import StageError
from pipeline.registry import register
from pipeline.util import read_json

EYE_LINE_TOL_SEC = 0.35


@register
class Transitions(Stage):
    name = "transitions"
    kind = "edit"
    version = "1"
    requires = ("timeline_build", "eye_line")

    def run(self, ctx: StageContext) -> StageReport:
        behavior = ctx.behavior or {}
        settings = behavior.get("transitions") or {}
        kind = str(settings.get("kind", "dissolve"))
        duration = float(settings.get("duration_sec", 0.3))
        eye_line_aware = bool(settings.get("eye_line_aware", True))
        max_shift = float((behavior.get("eye_line") or {}).get("max_shift_percent", 25.0))

        plan = ctx.load_plan()
        if kind == "none" or duration <= 0:
            ctx.log("переходы отключены конфигом — план не меняется")
            return ctx.report(
                artifacts=[ctx.artifact(ctx.plan_path(), "edit_plan")],
                metrics={"count": 0, "risky_count": 0, "kind": kind},
            )

        signature = {
            "kind": kind,
            "duration_sec": round(duration, 4),
            "eye_line_aware": eye_line_aware,
            "max_shift": round(max_shift, 3),
        }
        previous = (plan.get("meta") or {}).get("transitions_applied") or {}
        if {key: previous.get(key) for key in signature} == signature:
            count = int(previous.get("count", 0))
            ctx.log("переходы уже добавлены в edit_plan — этап пропущен")
            return ctx.report(
                artifacts=[ctx.artifact(ctx.plan_path(), "edit_plan")],
                metrics={"count": count, "risky_count": 0, "kind": kind, "reused": True},
                status="skip",
            )

        cuts = _eye_line_cuts(ctx)
        count = 0
        risky_count = 0
        for track in plan.get("tracks") or []:
            if track.get("kind") != "video" or track.get("muted"):
                continue
            segments = sorted(track.get("segments") or [], key=lambda item: item["timeline_in"])
            for previous, following in zip(segments, segments[1:], strict=False):
                joint = float(following["timeline_in"])
                effective = min(
                    duration,
                    _span(previous) / 2.0,
                    _span(following) / 2.0,
                )
                if effective <= 0:
                    continue
                risky = eye_line_aware and _joint_is_risky(
                    cuts, joint, previous, following, max_shift
                )
                if risky:
                    effective *= 0.5
                    risky_count += 1
                transition: dict[str, Any] = {
                    "at": round(joint, 4),
                    "kind": kind,
                    "duration": round(effective, 4),
                }
                if risky:
                    transition["meta"] = {"risky": True}
                previous["transitions"] = [transition]
                count += 1

        if count:
            plan.setdefault("meta", {})["transitions_applied"] = {**signature, "count": count}
            ctx.save_plan(plan)
        else:
            ctx.log("в плане нет стыков видеосегментов — переходы не добавлены")
        metrics = {"count": count, "risky_count": risky_count, "kind": kind}
        ctx.log(f"переходы {kind}: {count}, из них рискованных {risky_count}")
        return ctx.report(
            artifacts=[ctx.artifact(ctx.plan_path(), "edit_plan")],
            metrics=metrics,
        )


def _span(segment: dict[str, Any]) -> float:
    return (float(segment["src_out"]) - float(segment["src_in"])) / max(
        float(segment.get("speed", 1.0)), 1e-6
    )


def _eye_line_cuts(ctx: StageContext) -> list[dict[str, Any]]:
    if ctx.upstream("eye_line") is None:
        ctx.warn("eye_line: нет отчёта — переходы без учёта линии глаз")
        return []
    try:
        path = ctx.upstream_artifact("eye_line", "eye_line")
    except StageError:
        ctx.warn("eye_line: артефакт не найден — переходы без учёта линии глаз")
        return []
    try:
        payload = read_json(path)
    except (OSError, ValueError) as exc:
        ctx.warn(f"eye_line: не удалось прочитать {path.name}: {exc}")
        return []
    cuts = payload.get("cuts") if isinstance(payload, dict) else None
    return [item for item in cuts or [] if isinstance(item, dict)]


def _joint_is_risky(
    cuts: list[dict[str, Any]],
    joint: float,
    previous: dict[str, Any],
    following: dict[str, Any],
    max_shift: float,
) -> bool:
    targets = (
        joint,
        float(previous["src_out"]),
        float(following["src_in"]),
    )
    for cut in cuts:
        try:
            cut_time = float(cut["time"])
        except (KeyError, TypeError, ValueError):
            continue
        if not any(abs(cut_time - target) <= EYE_LINE_TOL_SEC for target in targets):
            continue
        if bool(cut.get("risky")):
            return True
        try:
            shift = abs(float(cut.get("shift_percent") or 0.0))
        except (TypeError, ValueError):
            shift = 0.0
        if shift > max_shift:
            return True
    return False
