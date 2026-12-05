"""``edit_plan`` → CapCut draft via ``pycapcut``.

``pycapcut`` is an optional dependency, so it is imported lazily and reached
through one small adapter (:func:`_build_with_pycapcut`). The real draft lives
in ``export.capcut.draft_dir`` (outside the run directory, where CapCut expects
it); the run keeps a small pointer artifact ``export/capcut_draft.json`` so the
stage contract (artifacts inside ``work/<run>``) still holds.
"""

from __future__ import annotations

import importlib
from pathlib import Path
from typing import Any

from pipeline.contract import Artifact, StageContext
from pipeline.editplan import timeline_duration
from pipeline.errors import StageError
from pipeline.exporters.base import Exporter, ExportResult, register_exporter
from pipeline.util import atomic_write_json, expand_path

INSTALL_HINT = (
    "pycapcut не установлен: pip install pycapcut==0.0.4 в .venv; `pipeline doctor` покажет статус"
)
DEFAULT_DRAFT_DIR = "~/Movies/CapCut/User Data/Projects/com.lveditor.draft"
DEFAULT_PROFILE = "9.5"
AUTO_PROFILES = ("9.5", "8.2")


@register_exporter
class CapcutExporter(Exporter):
    name = "capcut"
    version = "1"

    def render(
        self, plan: dict[str, Any], ctx: StageContext, *, options: dict[str, Any]
    ) -> ExportResult:
        pycapcut = _import_pycapcut()
        settings = (ctx.behavior.get("export") or {}).get("capcut") or {}
        draft_dir = expand_path(str(settings.get("draft_dir") or DEFAULT_DRAFT_DIR))
        requested = str(
            options.get("capcut_version") or settings.get("version_profile") or DEFAULT_PROFILE
        )
        project_dir = draft_dir / f"pipeline-{ctx.run.run_id}"
        warnings: list[str] = []
        if project_dir.exists():
            warnings.append(f"CapCut: черновик {project_dir.name} уже существует — перезаписываю")
        missing = _missing_media(plan, ctx)
        if missing:
            warnings.append(
                f"CapCut: {len(missing)} медиафайл(ов) не найдены — черновик потребует relink"
            )

        profiles = AUTO_PROFILES if requested.lower() == "auto" else (requested,)
        failures: list[str] = []
        used_profile = requested
        metrics: dict[str, Any] | None = None
        for profile in profiles:
            try:
                metrics = _build_with_pycapcut(pycapcut, plan, ctx, project_dir, profile)
            except StageError as exc:
                failures.append(f"{profile}: {exc}")
                ctx.log(f"CapCut: профиль {profile} не подошёл: {exc}")
                continue
            used_profile = profile
            break
        if metrics is None:
            raise StageError(
                "CapCut: не удалось построить черновик ни одним профилем — "
                + "; ".join(failures or ["pycapcut не вернул результат"])
            )
        if requested.lower() == "auto":
            warnings.append(
                "version_profile: auto — нужна ручная проверка открытия черновика в CapCut"
            )

        pointer = ctx.ensure_dir("export") / "capcut_draft.json"
        atomic_write_json(
            pointer,
            {
                "kind": "capcut-draft",
                "project": str(project_dir),
                "draft_dir": str(draft_dir),
                "version_profile": used_profile,
                "tracks": metrics["tracks"],
                "segments": metrics["segments"],
            },
        )
        metrics = dict(metrics)
        metrics.update(
            {
                "version_profile": used_profile,
                "duration_sec": timeline_duration(plan),
                "auto_profile": requested.lower() == "auto",
            }
        )
        ctx.log(
            f"CapCut draft: {project_dir} (профиль {used_profile}), "
            f"дорожек {metrics['tracks']}, сегментов {metrics['segments']}"
        )
        return ExportResult(
            artifacts=[
                Artifact(
                    path=ctx.rel(pointer),
                    role="draft",
                    meta={
                        "format": "capcut",
                        "project": str(project_dir),
                        "version_profile": used_profile,
                    },
                )
            ],
            warnings=list(dict.fromkeys(warnings)),
            metrics=metrics,
            engine={
                "name": "pycapcut",
                "version": str(getattr(pycapcut, "__version__", "unknown")),
            },
        )


def _import_pycapcut() -> Any:
    try:
        module = importlib.import_module("pycapcut")
    except ImportError as exc:
        raise StageError(INSTALL_HINT) from exc
    if not hasattr(module, "create_draft"):
        raise StageError("pycapcut: модуль не предоставляет create_draft — обновите пакет")
    return module


def _build_with_pycapcut(
    pycapcut: Any,
    plan: dict[str, Any],
    ctx: StageContext,
    project_dir: Path,
    version: str,
) -> dict[str, int]:
    """Minimal pycapcut adapter: draft → tracks → mediа/text segments → save.

    Real pycapcut API is intentionally reached only here; tests replace
    ``sys.modules['pycapcut']`` with a fake exposing the same few objects.
    """
    project_dir.mkdir(parents=True, exist_ok=True)
    source = plan["source"]
    try:
        draft = pycapcut.create_draft(
            str(project_dir),
            width=int(source["width"]),
            height=int(source["height"]),
            fps=float(source["fps"]),
            version=version,
        )
        tracks = 0
        segments = 0
        text_segments = 0
        for track in plan.get("tracks") or []:
            kind = str(track.get("kind", "video"))
            api_track = pycapcut.Track(
                kind=kind, track_id=str(track.get("id")), muted=bool(track.get("muted", False))
            )
            if hasattr(api_track, "caption_style"):
                api_track.caption_style = track.get("caption_style")
            if kind in ("video", "audio"):
                factory = (
                    pycapcut.VideoSegment
                    if kind == "video"
                    else getattr(pycapcut, "AudioSegment", pycapcut.VideoSegment)
                )
                for segment in track.get("segments") or []:
                    kwargs: dict[str, Any] = {
                        "src": str(ctx.run.resolve(segment["src"])),
                        "start": float(segment["src_in"]),
                        "end": float(segment["src_out"]),
                        "timeline_start": float(segment["timeline_in"]),
                        "speed": float(segment.get("speed", 1.0)),
                    }
                    if kind == "audio":
                        kwargs["volume_db"] = float(segment.get("volume_db", 0.0))
                    else:
                        kwargs["volume_db"] = 0.0
                        kwargs["transitions"] = list(segment.get("transitions") or [])
                    api_track.add_segment(factory(**kwargs))
                    segments += 1
            elif kind == "text":
                for caption in plan.get("captions") or []:
                    api_track.add_segment(
                        pycapcut.TextSegment(
                            text=str(caption["text"]),
                            start=float(caption["start"]),
                            end=float(caption["end"]),
                            style=track.get("caption_style"),
                        )
                    )
                    text_segments += 1
            draft.add_track(api_track)
            tracks += 1
        draft.save()
    except StageError:
        raise
    except Exception as exc:  # noqa: BLE001 - optional engine boundary
        raise StageError(f"pycapcut: {type(exc).__name__}: {exc}") from exc
    return {"tracks": tracks, "segments": segments, "text_segments": text_segments}


def _missing_media(plan: dict[str, Any], ctx: StageContext) -> list[str]:
    missing: list[str] = []
    for track in plan.get("tracks") or []:
        for segment in track.get("segments") or []:
            src = str(segment["src"])
            if not ctx.run.resolve(src).is_file() and src not in missing:
                missing.append(src)
    return missing
