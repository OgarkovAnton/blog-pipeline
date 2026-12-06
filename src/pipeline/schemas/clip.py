"""clip_behavior.yaml schema — defaults from docs/specs/music-clip.md §8."""

from __future__ import annotations

from typing import Any

from pipeline.schema import Field as F
from pipeline.schema import Schema

SCHEMA = Schema(
    "clip",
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
        "mix": F(
            "dict",
            default={},
            fields=Schema(
                "mix",
                fields={
                    "roles": F(
                        "dict",
                        default={},
                        fields=Schema(
                            "mix.roles",
                            fields={
                                "voice": F("list", default=[]),
                                "music": F("list", default=[]),
                                "instrumental": F("list", default=[]),
                                "sfx": F("list", default=[]),
                            },
                        ),
                    ),
                    "targets_lufs": F(
                        "dict",
                        default={},
                        fields=Schema(
                            "mix.targets_lufs",
                            fields={
                                "voice": F("number", default=-16.0),
                                "music": F("number", default=-20.0),
                                "instrumental": F("number", default=-20.0),
                                "sfx": F("number", default=-24.0),
                            },
                        ),
                    ),
                    "ducking": F(
                        "dict",
                        default={},
                        fields=Schema(
                            "mix.ducking",
                            fields={
                                "depth_db": F("number", default=-18.0, maximum=0.0),
                                "attack_ms": F("number", default=20.0, minimum=1.0),
                                "release_ms": F("number", default=300.0, minimum=1.0),
                            },
                        ),
                    ),
                    "crossfade": F(
                        "dict",
                        default={},
                        fields=Schema(
                            "mix.crossfade",
                            fields={
                                "enabled": F("bool", default=True),
                                "sec": F("number", default=0.8, minimum=0.0, maximum=10.0),
                            },
                        ),
                    ),
                    "eq_compression": F(
                        "dict",
                        default={},
                        fields=Schema(
                            "mix.eq_compression",
                            fields={"enabled": F("bool", default=False)},
                        ),
                    ),
                    "master": F(
                        "dict",
                        default={},
                        fields=Schema(
                            "mix.master",
                            fields={
                                "target_lufs": F("number", default=-14.0, maximum=0.0),
                                "true_peak_dbtp": F("number", default=-1.0, maximum=0.0),
                            },
                        ),
                    ),
                },
            ),
        ),
        "beat": F(
            "dict",
            default={},
            fields=Schema(
                "beat",
                fields={
                    "engine": F("str", default="librosa", choices=("librosa", "aubio")),
                    "min_confidence": F("number", default=0.6, minimum=0.0, maximum=1.0),
                    "cut_quantization": F("str", default="downbeat", choices=("downbeat", "beat")),
                },
            ),
        ),
        "clip": F(
            "dict",
            default={},
            fields=Schema(
                "clip",
                fields={
                    "duration_sec": F("any", default="auto"),
                    "min_shot_sec": F("number", default=1.0, minimum=0.1),
                    "min_beats_per_shot": F("int", default=2, minimum=1),
                    "speed_ramp": F(
                        "dict",
                        default={},
                        fields=Schema(
                            "clip.speed_ramp",
                            fields={"enabled": F("bool", default=False)},
                        ),
                    ),
                    "transitions": F(
                        "dict",
                        default={},
                        fields=Schema(
                            "clip.transitions",
                            fields={
                                "kind": F(
                                    "str", default="dissolve", choices=("dissolve", "wipe", "none")
                                ),
                                "duration_sec": F("number", default=0.2, minimum=0.0, maximum=2.0),
                            },
                        ),
                    ),
                    "captions": F(
                        "dict",
                        default={},
                        fields=Schema(
                            "clip.captions",
                            fields={
                                "enabled": F("bool", default=True),
                                "style": F("str", default="srt", choices=("srt", "burned")),
                            },
                        ),
                    ),
                },
            ),
        ),
    },
)


def post(data: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    warnings: list[str] = []
    duration = data["clip"]["duration_sec"]
    if isinstance(duration, str) and duration != "auto":
        try:
            data["clip"]["duration_sec"] = float(duration)
        except ValueError as exc:
            raise ValueError("clip.duration_sec: ожидалось «auto» или число секунд") from exc
    if isinstance(duration, (int, float)) and not isinstance(duration, bool) and duration <= 0:
        raise ValueError("clip.duration_sec: должно быть положительным")
    if data["mix"]["crossfade"]["sec"] >= data["clip"]["min_shot_sec"]:
        warnings.append(
            "мост кроссфейда длиннее минимального шота — часть склеек может не уложиться"
        )
    return data, warnings
