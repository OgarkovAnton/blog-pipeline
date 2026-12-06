"""``edit_plan`` → CapCut draft via ``pycapcut``.

``pycapcut`` is an optional dependency, so it is imported lazily and reached
through one small adapter (:func:`_build_with_pycapcut`). The real draft lives
in ``export.capcut.draft_dir`` (outside the run directory, where CapCut expects
it); the run keeps a small pointer artifact ``export/capcut_draft.json`` so the
stage contract (artifacts inside ``work/<run>``) still holds.

API contract (pycapcut 0.0.4, verified)::

    folder = cc.DraftFolder(draft_dir)
    script = folder.create_draft(name, width, height, fps, allow_replace=True)
    script.add_track(cc.TrackType.video | audio | text, track_name=..., mute=...)
    script.add_segment(cc.VideoSegment(path, target, source_timerange=..., speed=..., volume=...),
                       track_name=...)
    script.save()

``version_profile`` is informational: the draft format is defined by the
installed pycapcut/CapCut build, so an unknown profile only produces a warning.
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
    version = "2"

    def render(
        self, plan: dict[str, Any], ctx: StageContext, *, options: dict[str, Any]
    ) -> ExportResult:
        pycapcut = _import_pycapcut()
        settings = (ctx.behavior.get("export") or {}).get("capcut") or {}
        draft_dir = _draft_dir(settings)
        requested = str(
            options.get("capcut_version") or settings.get("version_profile") or DEFAULT_PROFILE
        )
        project_name = f"pipeline-{ctx.run.run_id}"
        project_dir = draft_dir / project_name
        warnings: list[str] = []
        if project_dir.exists():
            warnings.append(f"CapCut: черновик {project_name} уже существует — перезаписываю")
        missing = _missing_media(plan, ctx)
        if missing:
            warnings.append(
                f"CapCut: {len(missing)} медиафайл(ов) не найдены — черновик потребует relink"
            )

        metrics = _build_with_pycapcut(pycapcut, plan, ctx, draft_dir, project_name)
        if requested.lower() == "auto":
            warnings.append(
                "version_profile: auto — нужна ручная проверка открытия черновика в CapCut"
            )
        elif requested not in AUTO_PROFILES:
            warnings.append(
                f"version_profile {requested}: формат draft определяется установленным "
                f"pycapcut/CapCut, профиль не переключается — проверьте открытие вручную"
            )
        if any(
            segment.get("transitions")
            for track in plan.get("tracks") or []
            for segment in track.get("segments") or []
        ):
            warnings.append("CapCut: переходы из плана не переносятся (MVP адаптера)")

        pointer = ctx.ensure_dir("export") / "capcut_draft.json"
        atomic_write_json(
            pointer,
            {
                "kind": "capcut-draft",
                "project": str(project_dir),
                "draft_dir": str(draft_dir),
                "version_profile": requested,
                "tracks": metrics["tracks"],
                "segments": metrics["segments"],
            },
        )
        metrics = dict(metrics)
        metrics.update(
            {
                "version_profile": requested,
                "duration_sec": timeline_duration(plan),
                "auto_profile": requested.lower() == "auto",
            }
        )
        ctx.log(
            f"CapCut draft: {project_dir} (профиль {requested}), "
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
                        "version_profile": requested,
                    },
                )
            ],
            warnings=list(dict.fromkeys(warnings)),
            metrics=metrics,
            engine={"name": "pycapcut", "version": _pycapcut_version(pycapcut)},
        )


def _draft_dir(settings: dict[str, Any]) -> Path:
    """Explicit config wins; ``CAPCUT_DRAFT_DIR`` overrides the schema default."""
    import os

    configured = str(settings.get("draft_dir") or "").strip()
    explicit_env = os.environ.get("CAPCUT_DRAFT_DIR", "").strip()
    if configured and configured != DEFAULT_DRAFT_DIR:
        return expand_path(configured)
    return expand_path(explicit_env or configured or DEFAULT_DRAFT_DIR)


def _import_pycapcut() -> Any:
    try:
        module = importlib.import_module("pycapcut")
    except ImportError as exc:
        raise StageError(INSTALL_HINT) from exc
    if not hasattr(module, "DraftFolder") or not hasattr(module, "TrackType"):
        raise StageError("pycapcut: нужен API DraftFolder/TrackType (pycapcut>=0.0.4)")
    return module


def _pycapcut_version(pycapcut: Any) -> str:
    try:
        from importlib.metadata import version

        return version("pycapcut")
    except Exception:  # noqa: BLE001 - metadata is cosmetic
        return str(getattr(pycapcut, "__version__", "unknown"))


def _build_with_pycapcut(
    pycapcut: Any,
    plan: dict[str, Any],
    ctx: StageContext,
    draft_dir: Path,
    project_name: str,
) -> dict[str, int]:
    """Draft → tracks → media/text segments → save, against the real pycapcut API."""
    source = plan["source"]
    tracks = 0
    segments = 0
    text_segments = 0
    try:
        draft_dir.mkdir(parents=True, exist_ok=True)
        folder = pycapcut.DraftFolder(str(draft_dir))
        script = folder.create_draft(
            project_name,
            width=int(source["width"]),
            height=int(source["height"]),
            fps=int(round(float(source["fps"]))),
            allow_replace=True,
        )
        for track in plan.get("tracks") or []:
            kind = str(track.get("kind", "video"))
            muted = bool(track.get("muted", False))
            track_name = str(track.get("id") or f"{kind}{tracks + 1}")
            if kind == "video":
                script.add_track(pycapcut.TrackType.video, track_name=track_name, mute=muted)
                for segment in track.get("segments") or []:
                    script.add_segment(
                        pycapcut.VideoSegment(
                            str(ctx.run.resolve(segment["src"])),
                            _trange(
                                pycapcut,
                                float(segment["timeline_in"]),
                                float(segment["timeline_in"]) + _timeline_span(segment),
                            ),
                            source_timerange=pycapcut.trange_seconds(
                                float(segment["src_in"]), duration=_source_span(segment)
                            ),
                            speed=float(segment.get("speed", 1.0)),
                            volume=_db_to_linear(segment.get("volume_db", 0.0))
                            if _include_source_audio(plan)
                            else 0.0,
                        ),
                        track_name=track_name,
                    )
                    segments += 1
                tracks += 1
            elif kind == "audio":
                script.add_track(pycapcut.TrackType.audio, track_name=track_name, mute=muted)
                for segment in track.get("segments") or []:
                    script.add_segment(
                        pycapcut.AudioSegment(
                            str(ctx.run.resolve(segment["src"])),
                            _trange(
                                pycapcut,
                                float(segment["timeline_in"]),
                                float(segment["timeline_in"]) + _timeline_span(segment),
                            ),
                            source_timerange=pycapcut.trange_seconds(
                                float(segment["src_in"]), duration=_source_span(segment)
                            ),
                            speed=float(segment.get("speed", 1.0)),
                            volume=_db_to_linear(segment.get("volume_db", 0.0)),
                        ),
                        track_name=track_name,
                    )
                    segments += 1
                tracks += 1
            elif kind == "text":
                captions = plan.get("captions") or [
                    segment for segment in track.get("segments") or [] if "text" in segment
                ]
                if not captions:
                    continue
                script.add_track(pycapcut.TrackType.text, track_name=track_name, mute=muted)
                for caption in captions:
                    text = str(caption.get("text", "")).strip()
                    if not text:
                        continue
                    start = float(caption.get("start", 0.0))
                    end = float(caption.get("end", start + 1.0))
                    script.add_segment(
                        pycapcut.TextSegment(
                            text,
                            _trange(pycapcut, start, end),
                            font=_font(pycapcut, str(track.get("font") or "Arial")),
                        ),
                        track_name=track_name,
                    )
                    text_segments += 1
                tracks += 1
        script.save()
    except StageError:
        raise
    except Exception as exc:  # noqa: BLE001 - optional engine boundary
        raise StageError(f"pycapcut: {type(exc).__name__}: {exc}") from exc
    return {"tracks": tracks, "segments": segments, "text_segments": text_segments}


def _source_span(segment: dict[str, Any]) -> float:
    return max(0.0, float(segment["src_out"]) - float(segment["src_in"]))


def _timeline_span(segment: dict[str, Any]) -> float:
    return _source_span(segment) / max(float(segment.get("speed", 1.0)), 1e-6)


def _trange(pycapcut: Any, start: float, end: float) -> Any:
    return pycapcut.trange_seconds(start, duration=max(0.0, end - start))


def _db_to_linear(db: float | int | None) -> float:
    value = float(db or 0.0)
    return float(10 ** (value / 20.0))


def _font(pycapcut: Any, name: str) -> Any:
    font_type = getattr(pycapcut, "FontType", None)
    if font_type is None:
        return None
    candidate = name.replace(" ", "_")
    try:
        return getattr(font_type, candidate)
    except AttributeError:
        return getattr(font_type, "Arimo_Regular", None)


def _include_source_audio(plan: dict[str, Any]) -> bool:
    """Same rule as the mp4 adapter: only P0 keeps the audio embedded in video."""
    video_tracks = [track for track in plan.get("tracks") or [] if track.get("kind") == "video"]
    explicit = [track.get("source_audio") for track in video_tracks if "source_audio" in track]
    if explicit:
        return any(bool(value) for value in explicit)
    return str((plan.get("meta") or {}).get("kind") or "edit") == "edit"


def _missing_media(plan: dict[str, Any], ctx: StageContext) -> list[str]:
    missing: list[str] = []
    for track in plan.get("tracks") or []:
        for segment in track.get("segments") or []:
            src = str(segment["src"])
            if not ctx.run.resolve(src).is_file() and src not in missing:
                missing.append(src)
    return missing
