"""P0 — редактирование видео (docs/specs/pipelines/video-editing.md §4)."""

from __future__ import annotations

from pipeline.pipelines import PipelineDef

PIPELINE = PipelineDef(
    kind="edit",
    title="Редактирование видео (P0)",
    stages=(
        "behavior_load",
        "ingest",
        "transcribe",
        "silence",
        "duplicate_pick",
        "eye_line",
        "timeline_build",
        "normalize",
        "speed",
        "transitions",
        "captions",
        "export",
    ),
    export_targets=("capcut", "fcpxml", "edl", "mp4"),
    default_export="capcut",
    input_extensions=(".mov", ".mp4", ".m4v", ".m4a", ".wav", ".aif", ".aiff", ".mp3"),
)
