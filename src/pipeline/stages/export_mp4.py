"""``export_mp4`` stage: render the neutral plan into a single mp4."""

from __future__ import annotations

from pipeline.contract import Stage, StageContext, StageReport
from pipeline.errors import StageError
from pipeline.exporters import get_exporter
from pipeline.registry import register


@register
class ExportMp4(Stage):
    name = "export_mp4"
    kind = None
    version = "1"
    requires = ("timeline_build", "compose")

    def run(self, ctx: StageContext) -> StageReport:
        if not ctx.plan_path().is_file():
            raise StageError("edit_plan.json не найден — экспорт невозможен")
        plan = ctx.load_plan()
        exporter = get_exporter("mp4")
        result = exporter.render(plan, ctx, options=ctx.options)
        return ctx.report(
            artifacts=result.artifacts,
            metrics=result.metrics,
            engine=result.engine,
            warnings=result.warnings,
        )
