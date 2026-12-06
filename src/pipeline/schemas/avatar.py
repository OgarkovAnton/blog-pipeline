"""avatar_behavior.yaml schema — provisional defaults from docs/specs/ai-avatar.md §9.

The P2 pipeline spec fixes style (2D-stylised) and the bake-off candidates, but
not the full YAML block: these defaults are the operating baseline until the P2
lead confirms them in the spec.
"""

from __future__ import annotations

from pipeline.schema import Field as F
from pipeline.schema import Schema

SCHEMA = Schema(
    "avatar",
    allow_extra=True,
    fields={
        "version": F("int", default=1),
        "export": F(
            "dict",
            default={},
            fields=Schema(
                "export",
                fields={
                    "target": F("str", default="mp4", choices=("mp4", "capcut")),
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
                },
            ),
        ),
        "script": F(
            "dict",
            default={},
            fields=Schema(
                "script",
                fields={
                    "enabled": F("bool", default=True),
                    "model": F("str", default="deepseek-chat"),
                    "max_duration_sec": F("number", default=60.0, minimum=5.0, maximum=180.0),
                    "emphasis": F("bool", default=True),
                },
            ),
        ),
        "tts": F(
            "dict",
            default={},
            fields=Schema(
                "tts",
                fields={
                    "engine": F("str", default="piper", choices=("piper", "silero", "xtts")),
                    "voice": F("str", default="ru_RU-irina-medium"),
                    "speed": F("number", default=1.0, minimum=0.5, maximum=2.0),
                    "sample_rate": F("int", default=48000, minimum=16000, maximum=48000),
                    "device": F("str", default="auto", choices=("auto", "cpu", "mps")),
                },
            ),
        ),
        "lipsync": F(
            "dict",
            default={},
            fields=Schema(
                "lipsync",
                fields={
                    "model": F(
                        "str",
                        default="sadtalker",
                        choices=("sadtalker", "wav2lip", "echomimic", "liveportrait"),
                    ),
                    "fps": F("int", default=30, minimum=15, maximum=60),
                    "max_offset_ms": F("number", default=80.0, minimum=0.0),
                    "device": F("str", default="auto", choices=("auto", "cpu", "mps")),
                },
            ),
        ),
        "compose": F(
            "dict",
            default={},
            fields=Schema(
                "compose",
                fields={
                    "width": F("int", default=1080, minimum=64),
                    "height": F("int", default=1920, minimum=64),
                    "fps": F("int", default=30, minimum=15, maximum=60),
                    "fit": F("str", default="cover", choices=("cover", "contain")),
                    "zoom": F(
                        "dict",
                        default={},
                        fields=Schema(
                            "compose.zoom",
                            fields={
                                "enabled": F("bool", default=False),
                                "amount": F("number", default=0.05, minimum=0.0, maximum=0.5),
                            },
                        ),
                    ),
                    "breathing": F("bool", default=False),
                },
            ),
        ),
        "captions": F(
            "dict",
            default={},
            fields=Schema(
                "captions",
                fields={
                    "enabled": F("bool", default=False),
                    "style": F("str", default="srt", choices=("srt", "burned")),
                    "font": F("str", default="Arial"),
                },
            ),
        ),
        "audio": F(
            "dict",
            default={},
            fields=Schema(
                "audio",
                fields={"target_lufs": F("number", default=-14.0, maximum=0.0)},
            ),
        ),
    },
)
