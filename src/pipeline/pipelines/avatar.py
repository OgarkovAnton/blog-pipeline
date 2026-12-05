"""P2 — AI-аватар, фаза 3.1 talking head (docs/specs/pipelines/ai-avatar.md §4)."""

from __future__ import annotations

from pipeline.pipelines import PipelineDef

PIPELINE = PipelineDef(
    kind="avatar",
    title="AI-аватар: говорящая голова (P2.1)",
    stages=(
        "script",
        "tts",
        "lipsync",
        "compose",
        "normalize",
        "captions",
        "export",
    ),
    export_targets=("mp4", "capcut"),
    default_export="mp4",
    input_extensions=(".md", ".txt", ".png", ".jpg", ".jpeg", ".webp", ".mp4", ".mov"),
)
