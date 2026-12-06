"""``behavior_load``: persist the validated editing behaviour (P0).

The YAML is already read and validated by :mod:`pipeline.config`; this stage
freezes the resolved behaviour into ``edit/behavior.resolved.json`` so later
stages, ``regen`` and the report can point at exactly the rules that produced
the plan (spec: capcut-editing.md §4, video-editing.md §5).
"""

from __future__ import annotations

from typing import Any

from pipeline.contract import Stage, StageContext, StageReport
from pipeline.registry import register
from pipeline.util import atomic_write_json

BEHAVIOR_FILE = "behavior.resolved.json"


@register
class BehaviorLoad(Stage):
    name = "behavior_load"
    kind = "edit"
    version = "1"

    def run(self, ctx: StageContext) -> StageReport:
        behavior: dict[str, Any] = dict(ctx.behavior)
        target = _target(ctx)

        path = ctx.ensure_dir("edit") / BEHAVIOR_FILE
        payload = {
            "version": int(behavior.get("version", 1)),
            "source": str(getattr(ctx.config, "behavior_source", "defaults")),
            "config_sha256": str(getattr(ctx.config, "sha256", "") or ""),
            "target": target,
            "behavior": behavior,
        }
        atomic_write_json(path, payload)

        metrics = {
            "target": target,
            "speed_factor": _number(behavior, "speed", "factor", default=1.0),
            "min_segment_sec": _number(behavior, "cut", "min_segment_sec", default=1.0),
            "min_snr_db": _number(
                behavior, "duplicate_pick", "audio_clarity", "min_snr_db", default=12.0
            ),
            "min_match_score": _number(
                behavior, "duplicate_pick", "splice_quality", "min_match_score", default=0.6
            ),
            "keep_rejected": bool(behavior.get("duplicate_pick", {}).get("keep_rejected", True)),
            "transitions": str(behavior.get("transitions", {}).get("kind", "none")),
        }
        ctx.log(
            f"поведение монтажа зафиксировано: {ctx.rel(path)}, "
            f"формат {target}, порог склейки {metrics['min_match_score']}"
        )
        return ctx.report(
            artifacts=[ctx.artifact(path, "behavior", source=str(payload["source"]))],
            metrics=metrics,
        )


def _target(ctx: StageContext) -> str:
    export = getattr(ctx.config, "export", None) or {}
    target = export.get("target") if isinstance(export, dict) else None
    if not target:
        target = ctx.behavior.get("export", {}).get("target", "capcut")
    return str(target)


def _number(behavior: dict[str, Any], *keys: str, default: float) -> float:
    value: Any = behavior
    for key in keys:
        if not isinstance(value, dict) or key not in value:
            return float(default)
        value = value[key]
    try:
        return float(value)
    except (TypeError, ValueError):
        return float(default)
