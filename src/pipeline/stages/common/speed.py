"""``speed`` stage: apply ``speed.factor`` to plan segments once.

The factor is multiplied into the existing segment speed for the track kinds
listed in ``speed.apply_to`` (``video``/``audio`` by default). Segment order and
``src_in``/``timeline_in`` are untouched, so the plan stays editable and the
exporter applies the speed at render time. A ``meta.applied_stages`` marker makes
a repeated run a no-op (``status: skip``) instead of squaring the factor.
"""

from __future__ import annotations

from pipeline.contract import STATUS_SKIP, Stage, StageContext, StageReport
from pipeline.editplan import timeline_duration
from pipeline.registry import register

MARKER = "speed"


def _retime_track(track: dict) -> None:
    """Keep ``timeline_in`` consistent with the new speeds (A/V must not drift)."""
    segments = sorted(track.get("segments") or [], key=lambda item: item["timeline_in"])
    cursor = 0.0
    for segment in segments:
        span = (float(segment["src_out"]) - float(segment["src_in"])) / max(
            float(segment.get("speed", 1.0)), 1e-6
        )
        segment["timeline_in"] = round(cursor, 6)
        cursor = round(cursor + span, 6)


@register
class Speed(Stage):
    name = "speed"
    kind = None
    version = "1"
    requires = ("timeline_build", "compose")

    def run(self, ctx: StageContext) -> StageReport:
        behavior = ctx.behavior.get("speed") or {}
        factor = float(behavior.get("factor", 1.05))
        apply_to = [str(item) for item in behavior.get("apply_to") or ["video", "audio"]]

        plan = ctx.load_plan()
        meta = plan.setdefault("meta", {})
        applied = meta.setdefault("applied_stages", [])
        if not isinstance(applied, list):
            applied = []
            meta["applied_stages"] = applied

        if MARKER in applied:
            ctx.log("ускорение уже применено к этому edit_plan — этап пропущен")
            return ctx.report(
                artifacts=[ctx.artifact(ctx.plan_path(), "edit_plan")],
                metrics={"factor": factor, "applied_to": apply_to, "segments": 0},
                status=STATUS_SKIP,
            )
        if factor == 1.0:
            applied.append(MARKER)
            ctx.save_plan(plan)
            return ctx.report(
                artifacts=[ctx.artifact(ctx.plan_path(), "edit_plan")],
                metrics={"factor": factor, "applied_to": apply_to, "segments": 0},
                status=STATUS_SKIP,
            )

        changed = 0
        for track in plan.get("tracks") or []:
            if track.get("kind") not in apply_to:
                continue
            for segment in track.get("segments") or []:
                segment["speed"] = round(float(segment.get("speed", 1.0)) * factor, 6)
                changed += 1
            if track.get("kind") == "video":
                _retime_track(track)

        applied.append(MARKER)
        meta["speed"] = {"factor": factor, "apply_to": apply_to, "segments": changed}
        ctx.save_plan(plan)
        ctx.log(
            f"ускорение ×{factor:g}: сегментов {changed}, "
            f"длительность таймлайна {timeline_duration(plan):.2f} с"
        )
        metrics = {
            "factor": factor,
            "apply_to": apply_to,
            "segments": changed,
            "tracks": len(
                [track for track in plan.get("tracks") or [] if track.get("kind") in apply_to]
            ),
            "timeline_duration_sec": timeline_duration(plan),
        }
        return ctx.report(
            artifacts=[ctx.artifact(ctx.plan_path(), "edit_plan")],
            metrics=metrics,
        )
