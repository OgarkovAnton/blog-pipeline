"""P0 edit stages: behaviour, duplicate pick, timeline, transitions."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from pipeline.config import LLMConfig, RetryConfig
from pipeline.contract import Artifact, StageContext, StageReport
from pipeline.editplan import load_plan, save_plan
from pipeline.schemas import validate_behavior
from pipeline.stages.edit import duplicate_pick, timeline_build, transitions
from pipeline.stages.edit.behavior_load import BehaviorLoad
from pipeline.util import atomic_write_json, read_json
from pipeline.workdir import RunDir

MEDIA_INFO = {
    "files": [
        {
            "src": "inputs/a.mov",
            "path": "ingest/a.mov",
            "role": "video",
            "duration_sec": 40.0,
            "fps": 30.0,
            "width": 1080,
            "height": 1920,
            "has_audio": True,
        },
        {
            "src": "inputs/music.wav",
            "path": "ingest/music.wav",
            "role": "audio",
            "duration_sec": 60.0,
            "fps": None,
            "width": None,
            "height": None,
            "has_audio": True,
        },
    ],
    "count": 2,
}


def _behavior(overrides: dict | None = None) -> dict:
    value, _ = validate_behavior("edit", overrides or {})
    return value


def _config(behavior: dict | None = None) -> SimpleNamespace:
    return SimpleNamespace(
        kind="edit",
        sha256="config-sha",
        behavior=behavior or _behavior(),
        behavior_source="inline",
        threads=1,
        llm=LLMConfig(enabled=False),
        retry=RetryConfig(max=1, backoff_sec=0.0),
        export={"target": "capcut"},
    )


def _run(tmp_path) -> RunDir:
    run = RunDir.create(tmp_path / "work", "edit")
    (run.root / "ingest" / "a.mov").write_bytes(b"")
    (run.root / "ingest" / "music.wav").write_bytes(b"")
    return run


def _ctx(run, previous: dict[str, StageReport] | None = None, behavior: dict | None = None):
    return StageContext(
        run=run,
        config=_config(behavior),
        previous=previous or {},
        stage_name="test",
        kind="edit",
    )


def _fake_stats(ctx, src, start, end):  # noqa: ARG001 - monkeypatched DSP probe
    return {"rms_db": -20.0, "noise_db": -35.0, "peak_db": -3.0}


def _write_transcript(run: RunDir, segments: list[dict]) -> None:
    atomic_write_json(
        run.root / "transcript" / "transcript.json",
        {"lang": "ru", "duration_sec": 40.0, "segments": segments},
    )


def _write_silences(run: RunDir, payload: dict) -> None:
    atomic_write_json(run.root / "edit" / "silences.json", payload)


def _previous() -> dict[str, StageReport]:
    return {
        "ingest": StageReport(artifacts=[Artifact("ingest/media-info.json", "media_info")]),
        "transcribe": StageReport(artifacts=[Artifact("transcript/transcript.json", "transcript")]),
        "silence": StageReport(artifacts=[Artifact("edit/silences.json", "silences")]),
    }


def test_behavior_load_freezes_resolved_behavior(tmp_path) -> None:
    run = _run(tmp_path)
    report = BehaviorLoad().run(_ctx(run))
    payload = read_json(run.root / "edit" / "behavior.resolved.json")
    assert report.metrics["target"] == "capcut"
    assert report.metrics["min_match_score"] == pytest.approx(0.6)
    assert payload["behavior"]["speed"]["factor"] == pytest.approx(1.05)
    assert report.artifacts[0].role == "behavior"


def test_duplicate_pick_selects_one_of_two_takes(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(duplicate_pick, "_measure_fragment", _fake_stats)
    run = _run(tmp_path)
    _write_transcript(
        run,
        [
            {"id": 0, "start": 0.0, "end": 2.0, "text": "привет как дела"},
            {"id": 1, "start": 2.5, "end": 4.5, "text": "привет как дела"},
            {"id": 2, "start": 30.0, "end": 32.0, "text": "совсем другой текст"},
        ],
    )
    atomic_write_json(run.root / "ingest" / "media-info.json", MEDIA_INFO)
    _write_silences(run, {"silences": [{"start": 4.5, "end": 5.0}], "speech": []})

    report = duplicate_pick.DuplicatePick().run(_ctx(run, _previous()))
    payload = read_json(run.root / "edit" / "segments.json")
    assert payload["threshold"] == pytest.approx(0.6)
    assert payload["selected_count"] >= 1
    rejected = [item for item in payload["segments"] if not item["selected"]]
    assert rejected and rejected[0]["rejected_reason"]
    assert all(item["score"] >= 0 for item in payload["segments"])
    assert report.artifacts[0].role == "segments"
    assert any("LLM" in warning or "DSP" in warning for warning in report.warnings)


def test_duplicate_pick_falls_back_to_speech_when_transcript_empty(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(duplicate_pick, "_measure_fragment", _fake_stats)
    run = _run(tmp_path)
    _write_transcript(run, [])
    atomic_write_json(run.root / "ingest" / "media-info.json", MEDIA_INFO)
    _write_silences(
        run,
        {"silences": [], "speech": [{"start": 0.0, "end": 2.0}, {"start": 3.0, "end": 6.0}]},
    )

    report = duplicate_pick.DuplicatePick().run(_ctx(run, _previous()))
    payload = read_json(run.root / "edit" / "segments.json")
    assert payload["selected_count"] >= 1
    assert any("транскрипт пуст" in warning for warning in report.warnings)


def test_duplicate_pick_falls_back_to_full_source(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(duplicate_pick, "_measure_fragment", _fake_stats)
    run = _run(tmp_path)
    atomic_write_json(run.root / "ingest" / "media-info.json", MEDIA_INFO)

    previous = {"ingest": StageReport(artifacts=[Artifact("ingest/media-info.json", "media_info")])}
    report = duplicate_pick.DuplicatePick().run(_ctx(run, previous))
    payload = read_json(run.root / "edit" / "segments.json")
    assert payload["selected_count"] == 1
    assert payload["segments"][0]["src"] == "ingest/a.mov"
    assert payload["segments"][0]["src_out"] == pytest.approx(40.0)
    assert any("один сегмент" in warning for warning in report.warnings)


def _segments_payload(*items: dict) -> dict:
    return {
        "segments": list(items),
        "selected_count": sum(1 for item in items if item.get("selected")),
        "rejected_count": sum(1 for item in items if not item.get("selected")),
        "threshold": 0.6,
    }


def _segment(index: int, src_in: float, src_out: float, *, selected: bool) -> dict:
    return {
        "id": index,
        "src": "ingest/a.mov",
        "src_in": src_in,
        "src_out": src_out,
        "text": f"фраза {index}",
        "score": 0.8,
        "selected": selected,
        "rejected_reason": None if selected else "дубль",
    }


def test_timeline_build_makes_valid_plan(tmp_path) -> None:
    run = _run(tmp_path)
    atomic_write_json(run.root / "ingest" / "media-info.json", MEDIA_INFO)
    atomic_write_json(
        run.root / "edit" / "segments.json",
        _segments_payload(
            _segment(0, 0.0, 2.0, selected=True), _segment(1, 2.0, 4.0, selected=False)
        ),
    )
    previous = _previous()
    previous["duplicate_pick"] = StageReport(artifacts=[Artifact("edit/segments.json", "segments")])

    report = timeline_build.TimelineBuild().run(_ctx(run, previous))
    plan = load_plan(run.root / "edit" / "edit_plan.json")
    tracks = {track["id"]: track for track in plan["tracks"]}
    assert set(tracks) == {"v1", "v_rejected_1", "a_music", "t1"}
    assert tracks["v1"]["segments"][0]["timeline_in"] == 0.0
    assert tracks["v1"]["segments"][0]["speed"] == 1.0
    assert tracks["v_rejected_1"]["muted"] is True
    assert tracks["a_music"]["segments"][0]["volume_db"] == pytest.approx(-18.0)
    assert tracks["t1"]["caption_style"] == "capcut_text_track"
    assert plan["source"]["fps"] == pytest.approx(30.0)
    assert plan["source"]["width"] == 1080
    assert plan["audio"]["target_lufs"] == pytest.approx(-14.0)
    assert plan["meta"]["config_sha256"] == "config-sha"
    assert "timeline_build" in plan["meta"]["stages"]
    assert report.metrics["segments"] == 1


def test_timeline_build_falls_back_when_no_selected(tmp_path) -> None:
    run = _run(tmp_path)
    atomic_write_json(run.root / "ingest" / "media-info.json", MEDIA_INFO)
    atomic_write_json(
        run.root / "edit" / "segments.json",
        _segments_payload(_segment(0, 0.0, 2.0, selected=False)),
    )
    _write_silences(run, {"silences": [], "speech": [{"start": 0.0, "end": 2.0}]})
    previous = _previous()
    previous["duplicate_pick"] = StageReport(artifacts=[Artifact("edit/segments.json", "segments")])

    report = timeline_build.TimelineBuild().run(_ctx(run, previous))
    plan = load_plan(run.root / "edit" / "edit_plan.json")
    assert plan["tracks"][0]["segments"], "v1 не должна быть пустой"
    assert any("speech" in warning for warning in report.warnings)


def _plan_with_three_segments(run: RunDir) -> dict:
    plan = {
        "version": 1,
        "source": {"media": ["ingest/a.mov"], "fps": 30, "width": 1080, "height": 1920},
        "tracks": [
            {
                "id": "v1",
                "kind": "video",
                "muted": False,
                "segments": [
                    {
                        "src": "ingest/a.mov",
                        "src_in": start,
                        "src_out": start + 2.0,
                        "timeline_in": start,
                        "speed": 1.0,
                        "effects": [],
                        "transitions": [],
                    }
                    for start in (0.0, 2.0, 4.0)
                ],
            }
        ],
        "captions": [],
        "audio": {"target_lufs": -14, "true_peak_dbtp": -1},
        "meta": {},
    }
    save_plan(run.root / "edit" / "edit_plan.json", plan)
    return plan


def _eye_line(run: RunDir) -> StageReport:
    atomic_write_json(
        run.root / "edit" / "eye_line.json",
        {
            "cuts": [
                {"time": 2.0, "shift_percent": 40.0, "risky": False},
                {"time": 4.0, "shift_percent": 3.0, "risky": False},
            ],
            "method": "single_face",
            "max_shift_percent": 25.0,
        },
    )
    return StageReport(artifacts=[Artifact("edit/eye_line.json", "eye_line")])


def test_transitions_shrink_risky_joint(tmp_path) -> None:
    run = _run(tmp_path)
    _plan_with_three_segments(run)
    previous = {"timeline_build": StageReport(), "eye_line": _eye_line(run)}
    report = transitions.Transitions().run(_ctx(run, previous))
    plan = load_plan(run.root / "edit" / "edit_plan.json")
    segments = plan["tracks"][0]["segments"]

    assert segments[0]["transitions"][0]["duration"] == pytest.approx(0.15)
    assert segments[0]["transitions"][0]["meta"]["risky"] is True
    assert segments[1]["transitions"][0]["duration"] == pytest.approx(0.3)
    assert "meta" not in segments[1]["transitions"][0]
    assert report.metrics == {"count": 2, "risky_count": 1, "kind": "dissolve"}


def test_transitions_none_is_noop(tmp_path) -> None:
    run = _run(tmp_path)
    _plan_with_three_segments(run)
    previous = {"timeline_build": StageReport(), "eye_line": _eye_line(run)}
    behavior = _behavior({"transitions": {"kind": "none"}})
    report = transitions.Transitions().run(_ctx(run, previous, behavior=behavior))
    plan = load_plan(run.root / "edit" / "edit_plan.json")
    assert report.metrics["count"] == 0
    assert plan["tracks"][0]["segments"][0]["transitions"] == []


def test_duplicate_pick_uses_configured_similarity_threshold() -> None:
    from pipeline.stages.edit.duplicate_pick import _similar_text

    assert _similar_text("привет мир", "привет мир", 0.99)
    assert not _similar_text("привет мир", "совсем другое", 0.6)
