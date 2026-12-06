"""Tests for the neutral timeline model (edit_plan v1)."""

from __future__ import annotations

import pytest

from pipeline.editplan import load_plan, media_sources, save_plan, timeline_duration, validate_plan
from pipeline.errors import PlanError


def _plan() -> dict:
    return {
        "version": 1,
        "source": {"media": ["inputs/a.mov"], "fps": 30, "width": 1080, "height": 1920},
        "tracks": [
            {
                "id": "v1",
                "kind": "video",
                "segments": [
                    {"src": "inputs/a.mov", "src_in": 0.0, "src_out": 2.0, "timeline_in": 0.0},
                    {"src": "inputs/a.mov", "src_in": 2.0, "src_out": 4.0, "timeline_in": 2.0},
                ],
            },
            {
                "id": "a1",
                "kind": "audio",
                "segments": [
                    {"src": "inputs/music.wav", "src_in": 0.0, "src_out": 4.0, "timeline_in": 0.0}
                ],
            },
            {"id": "t1", "kind": "text", "caption_style": "capcut_text_track", "segments": []},
        ],
        "captions": [{"start": 0.5, "end": 2.1, "text": "Привет"}],
        "audio": {"target_lufs": -14, "true_peak_dbtp": -1},
        "meta": {"created_by": "pipeline", "kind": "edit"},
    }


def test_valid_plan_normalises_defaults() -> None:
    plan = validate_plan(_plan())
    assert plan["tracks"][0]["segments"][0]["speed"] == 1.0
    assert plan["tracks"][1]["segments"][0]["volume_db"] == 0.0
    assert plan["tracks"][0]["muted"] is False
    assert plan["tracks"][2]["caption_style"] == "capcut_text_track"
    assert plan["audio"] == {"target_lufs": -14.0, "true_peak_dbtp": -1.0}


def test_absolute_paths_rejected() -> None:
    plan = _plan()
    plan["tracks"][0]["segments"][0]["src"] = "/Users/me/a.mov"
    with pytest.raises(PlanError, match="абсолютный"):
        validate_plan(plan)


def test_parent_escape_rejected() -> None:
    plan = _plan()
    plan["source"]["media"] = ["../a.mov"]
    with pytest.raises(PlanError, match=".."):
        validate_plan(plan)


def test_version_mismatch() -> None:
    plan = _plan()
    plan["version"] = 2
    with pytest.raises(PlanError, match="версия"):
        validate_plan(plan)


def test_bad_segment_bounds() -> None:
    plan = _plan()
    plan["tracks"][0]["segments"][0]["src_out"] = 0.0
    with pytest.raises(PlanError, match="src_out"):
        validate_plan(plan)


def test_bad_caption_range() -> None:
    plan = _plan()
    plan["captions"][0]["end"] = 0.1
    with pytest.raises(PlanError, match="end"):
        validate_plan(plan)


def test_timeline_duration_accounts_for_speed() -> None:
    plan = _plan()
    plan["tracks"][0]["segments"][1]["speed"] = 2.0
    plan["tracks"][1]["segments"][0]["src_out"] = 3.0
    assert timeline_duration(plan) == pytest.approx(3.0)


def test_media_sources_unique() -> None:
    plan = validate_plan(_plan())
    assert media_sources(plan) == ["inputs/a.mov", "inputs/music.wav"]


def test_save_load_roundtrip(tmp_path) -> None:
    path = tmp_path / "edit_plan.json"
    save_plan(path, _plan())
    loaded = load_plan(path)
    assert loaded["tracks"][0]["segments"][1]["timeline_in"] == 2.0


def test_load_missing_file(tmp_path) -> None:
    with pytest.raises(PlanError):
        load_plan(tmp_path / "nope.json")
