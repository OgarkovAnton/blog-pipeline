"""Export stage wrappers: ``export_capcut`` / ``export_fcpxml`` / ``export_edl``.

The adapters themselves live in :mod:`pipeline.exporters`; the stages only load
the neutral plan and hand it to the registered exporter (spec: shared.md §6).
They are shared stages (``kind = None``) so P1/P2 may reuse them.
"""

from __future__ import annotations

from pipeline.contract import Stage, StageContext, StageReport
from pipeline.errors import StageError
from pipeline.exporters import get_exporter
from pipeline.registry import register


def _run_exporter(ctx: StageContext, name: str) -> StageReport:
    if not ctx.plan_path().is_file():
        raise StageError(f"edit_plan.json не найден — экспорт «{name}» невозможен")
    plan = ctx.load_plan()
    result = get_exporter(name).render(plan, ctx, options=ctx.options)
    return ctx.report(
        artifacts=result.artifacts,
        metrics=result.metrics,
        engine=result.engine,
        warnings=result.warnings,
    )


@register
class ExportCapcut(Stage):
    name = "export_capcut"
    kind = None
    version = "1"
    requires = ("timeline_build", "compose")

    def run(self, ctx: StageContext) -> StageReport:
        return _run_exporter(ctx, "capcut")


@register
class ExportFcpxml(Stage):
    name = "export_fcpxml"
    kind = None
    version = "1"
    requires = ("timeline_build", "compose")

    def run(self, ctx: StageContext) -> StageReport:
        return _run_exporter(ctx, "fcpxml")


@register
class ExportEdl(Stage):
    name = "export_edl"
    kind = None
    version = "1"
    requires = ("timeline_build", "compose")

    def run(self, ctx: StageContext) -> StageReport:
        return _run_exporter(ctx, "edl")
