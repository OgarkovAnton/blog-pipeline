"""editing_behavior.yaml schema — defaults from docs/specs/capcut-editing.md §4."""

from __future__ import annotations

from pipeline.schema import Field as F
from pipeline.schema import Schema

SCHEMA = Schema(
    "edit",
    allow_extra=True,
    fields={
        "version": F("int", default=1),
        "export": F(
            "dict",
            default={},
            fields=Schema(
                "export",
                fields={
                    "target": F(
                        "str", default="capcut", choices=("capcut", "fcpxml", "edl", "mp4")
                    ),
                    "capcut": F(
                        "dict",
                        default={},
                        fields=Schema(
                            "export.capcut",
                            fields={
                                "version_profile": F("str", default="9.5"),
                                "draft_dir": F(
                                    "str",
                                    default="~/Movies/CapCut/User Data/Projects/com.lveditor.draft",
                                ),
                            },
                        ),
                    ),
                    "fcpxml": F(
                        "dict",
                        default={},
                        fields=Schema(
                            "export.fcpxml",
                            fields={
                                "version": F("str", default="1.9"),
                                "target": F(
                                    "str",
                                    default="final-cut-pro",
                                    choices=("final-cut-pro", "davinci", "premiere"),
                                ),
                            },
                        ),
                    ),
                },
            ),
        ),
        "cut": F(
            "dict",
            default={},
            fields=Schema(
                "cut",
                fields={
                    "mode": F("str", default="transcript", choices=("transcript", "silence")),
                    "min_segment_sec": F("number", default=1.0, minimum=0.1),
                    "keep_tail_sec": F("number", default=0.25, minimum=0.0),
                },
            ),
        ),
        "silence": F(
            "dict",
            default={},
            fields=Schema(
                "silence",
                fields={
                    "noise_db": F("number", default=-35.0, maximum=0.0),
                    "min_silence_sec": F("number", default=0.4, minimum=0.05),
                },
            ),
        ),
        "duplicate_pick": F(
            "dict",
            default={},
            fields=Schema(
                "duplicate_pick",
                fields={
                    "strategy": F("str", default="clarity_and_splice"),
                    "audio_clarity": F(
                        "dict",
                        default={},
                        fields=Schema(
                            "duplicate_pick.audio_clarity",
                            fields={
                                "min_snr_db": F("number", default=12.0),
                                "reject_clipping": F("bool", default=True),
                            },
                        ),
                    ),
                    "splice_quality": F(
                        "dict",
                        default={},
                        fields=Schema(
                            "duplicate_pick.splice_quality",
                            fields={
                                "min_match_score": F(
                                    "number", default=0.6, minimum=0.0, maximum=1.0
                                ),
                                "prefer_continuity": F("bool", default=True),
                            },
                        ),
                    ),
                    "keep_rejected": F("bool", default=True),
                    "rejected_track_mode": F(
                        "str", default="mute_adjacent", choices=("mute_adjacent", "drop")
                    ),
                    "llm": F("str", default="deepseek-chat"),
                },
            ),
        ),
        "eye_line": F(
            "dict",
            default={},
            fields=Schema(
                "eye_line",
                fields={
                    "enabled": F("bool", default=True),
                    "method": F("str", default="single_face"),
                    "detector": F(
                        "str",
                        default="mediapipe_short_range",
                        choices=("mediapipe_short_range", "opencv_haar"),
                    ),
                    "sample_frames_per_cut": F("int", default=3, minimum=1, maximum=10),
                    "max_shift_percent": F("number", default=25.0, minimum=0.0, maximum=100.0),
                },
            ),
        ),
        "transitions": F(
            "dict",
            default={},
            fields=Schema(
                "transitions",
                fields={
                    "kind": F("str", default="dissolve", choices=("dissolve", "wipe", "none")),
                    "duration_sec": F("number", default=0.3, minimum=0.0, maximum=2.0),
                    "eye_line_aware": F("bool", default=True),
                },
            ),
        ),
        "audio": F(
            "dict",
            default={},
            fields=Schema(
                "audio",
                fields={
                    "target_lufs": F("number", default=-14.0, maximum=0.0),
                    "music": F(
                        "dict",
                        default={},
                        fields=Schema(
                            "audio.music",
                            fields={
                                "ducking_db": F("number", default=-18.0, maximum=0.0),
                                "fade_in_out_sec": F("number", default=0.5, minimum=0.0),
                            },
                        ),
                    ),
                },
            ),
        ),
        "speed": F(
            "dict",
            default={},
            fields=Schema(
                "speed",
                fields={
                    "factor": F("number", default=1.05, minimum=0.5, maximum=2.0),
                    "apply_to": F("list", default=["video", "audio"]),
                },
            ),
        ),
        "overlays": F(
            "dict",
            default={},
            fields=Schema(
                "overlays",
                fields={
                    "enabled": F("bool", default=False),
                    "items": F("list", default=[]),
                },
            ),
        ),
        "captions": F(
            "dict",
            default={},
            fields=Schema(
                "captions",
                fields={
                    "style": F(
                        "str",
                        default="capcut_text_track",
                        choices=("capcut_text_track", "srt", "burned"),
                    ),
                    "font": F("str", default="Arial"),
                    "position": F("str", default="bottom", choices=("bottom", "top", "center")),
                },
            ),
        ),
    },
)
