"""P1 — сведение музыки и клип (docs/specs/pipelines/music-clip.md §4)."""

from __future__ import annotations

from pipeline.pipelines import PipelineDef

PIPELINE = PipelineDef(
    kind="clip",
    title="Сведение музыки и клип (P1)",
    stages=(
        "ingest",
        "audio_analyze",
        "mix",
        "master",
        "beat_map",
        "shot_select",
        "timeline_build",
        "speed_ramp",
        "transitions",
        "captions",
        "export",
    ),
    export_targets=("mp4", "capcut"),
    default_export="mp4",
    input_extensions=(
        ".mov",
        ".mp4",
        ".m4v",
        ".wav",
        ".aif",
        ".aiff",
        ".flac",
        ".mp3",
        ".m4a",
    ),
)
