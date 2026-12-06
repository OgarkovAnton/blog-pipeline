"""Tests for pipeline definitions and export stage resolution."""

from __future__ import annotations

import pytest

from pipeline import pipelines as pipelines_pkg
from pipeline.errors import ConfigError


def test_three_kinds() -> None:
    assert set(pipelines_pkg.list_kinds()) == {"edit", "clip", "avatar"}


def test_unknown_kind() -> None:
    with pytest.raises(ConfigError):
        pipelines_pkg.get_pipeline("cartoon")


def test_export_placeholder_resolution() -> None:
    edit = pipelines_pkg.resolve_stages("edit", "capcut")
    assert edit[-1] == "export_capcut"
    assert "export" not in edit
    clip = pipelines_pkg.resolve_stages("clip", "mp4")
    assert clip[-1] == "export_mp4"


def test_unsupported_target() -> None:
    with pytest.raises(ConfigError):
        pipelines_pkg.resolve_stages("avatar", "fcpxml")


@pytest.mark.parametrize(
    ("kind", "expected"),
    [
        ("edit", ["behavior_load", "ingest", "transcribe", "timeline_build"]),
        ("clip", ["ingest", "mix", "beat_map", "timeline_build"]),
        ("avatar", ["script", "tts", "lipsync", "compose"]),
    ],
)
def test_graphs_contain_spec_stages(kind: str, expected: list[str]) -> None:
    definition = pipelines_pkg.get_pipeline(kind)
    for name in expected:
        assert name in definition.stage_names, f"{kind}: нет этапа {name}"


def test_default_targets() -> None:
    assert pipelines_pkg.get_pipeline("edit").default_export == "capcut"
    assert pipelines_pkg.get_pipeline("clip").default_export == "mp4"
    assert pipelines_pkg.get_pipeline("avatar").default_export == "mp4"
