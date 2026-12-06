"""Stage packages (shared + per-pipeline) and their auto-discovery.

Layout:
    stages/common/   — ingest, transcribe, silence, eye_line, speed, normalize, captions
    stages/edit/     — P0: behavior_load, duplicate_pick, timeline_build, transitions, exports
    stages/clip/     — P1: audio_analyze, mix, master, beat_map, shot_select, ...
    stages/avatar/   — P2: script, tts, lipsync, compose

Every module is imported once; modules register their classes via
``pipeline.registry.register``. Import failures are collected so ``pipeline run``
can report which stages are unavailable instead of dying with a traceback.
"""

from __future__ import annotations

import importlib
import pkgutil

from pipeline.registry import get_stage, register, require_stage, stage_listing

_LOADED = False
_IMPORT_ERRORS: dict[str, str] = {}


def import_errors() -> dict[str, str]:
    return dict(_IMPORT_ERRORS)


def load_stages(*, reload: bool = False) -> dict[str, str]:
    """Import every stage module; returns the import errors (module → message)."""
    global _LOADED
    if _LOADED and not reload:
        return import_errors()
    _IMPORT_ERRORS.clear()
    package = importlib.import_module(__name__)
    for info in pkgutil.iter_modules(package.__path__):
        if info.name.startswith("_"):
            continue
        _import_module_tree(f"{__name__}.{info.name}")
    _LOADED = True
    return import_errors()


def _import_module_tree(module_id: str) -> None:
    try:
        module = importlib.import_module(module_id)
    except Exception as exc:  # noqa: BLE001 - collected for the CLI diagnostics
        _IMPORT_ERRORS[module_id] = f"{type(exc).__name__}: {exc}"
        return
    module_path = getattr(module, "__path__", None)
    if module_path is None:
        return
    for info in pkgutil.iter_modules(module_path):
        if info.name.startswith("_"):
            continue
        _import_module_tree(f"{module_id}.{info.name}")


__all__ = [
    "get_stage",
    "import_errors",
    "load_stages",
    "register",
    "require_stage",
    "stage_listing",
]
