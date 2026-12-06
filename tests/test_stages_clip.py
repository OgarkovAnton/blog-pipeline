"""P1 clip stages: analysis, mix/master, beats, shots, timeline, speed, transitions."""

from __future__ import annotations

import importlib.util
import json
import math
import shutil
import subprocess
import wave
from pathlib import Path
from types import SimpleNamespace

import pytest

from pipeline.contract import Artifact, StageContext, StageReport
from pipeline.editplan import load_plan, save_plan, timeline_duration, validate_plan
from pipeline.errors import StageError
from pipeline.schemas import validate_behavior
from pipeline.stages.clip.audio_analyze import AudioAnalyze, probe_media
from pipeline.stages.clip.beat_map import BeatMap
from pipeline.stages.clip.master import Master
from pipeline.stages.clip.mix import Mix
from pipeline.stages.clip.shot_select import ShotSelect
from pipeline.stages.clip.speed_ramp import SpeedRamp
from pipeline.stages.clip.timeline_build import TimelineBuildClip
from pipeline.stages.clip.transitions import TransitionsClip
from pipeline.workdir import RunDir

pytestmark = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg не установлен")


# --- fixtures / helpers ----------------------------------------------------


def _write_tone(path: Path, seconds: float, frequency: float, amplitude: float = 0.2) -> None:
    rate = 48000
    frames = int(rate * seconds)
    samples = [
        int(32767 * amplitude * math.sin(2 * math.pi * frequency * index / rate))
        for index in range(frames)
    ]
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(rate)
        handle.writeframes(
            b"".join(sample.to_bytes(2, "little", signed=True) for sample in samples)
        )


def _write_metronome(path: Path, seconds: float = 4.0, bpm: float = 120.0) -> None:
    rate = 22050
    frames = int(rate * seconds)
    samples = [0] * frames
    period = 60.0 / bpm
    click = int(0.04 * rate)
    position = 0.0
    while position < seconds:
        start = int(position * rate)
        for index in range(click):
            if start + index >= frames:
                break
            decay = 1.0 - index / click
            samples[start + index] = int(
                20000 * decay * math.sin(2 * math.pi * 1000 * index / rate)
            )
        position += period
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(rate)
        handle.writeframes(
            b"".join(sample.to_bytes(2, "little", signed=True) for sample in samples)
        )


def _make_video(path: Path, *, with_audio: bool = False) -> None:
    scenes = (
        "testsrc=size=320x240:rate=30:duration=1.5",
        "smptebars=size=320x240:rate=30:duration=1.5",
    )
    argv = ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error"]
    for scene in scenes:
        argv.extend(["-f", "lavfi", "-i", scene])
    if with_audio:
        argv.extend(["-f", "lavfi", "-i", "sine=frequency=330:duration=3"])
    argv.extend(
        [
            "-filter_complex",
            "[0:v][1:v]concat=n=2:v=1:a=0,format=yuv420p[v]",
            "-map",
            "[v]",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
        ]
    )
    if with_audio:
        argv.extend(["-map", "2:a", "-c:a", "aac", "-shortest"])
    argv.append(str(path))
    subprocess.run(argv, check=True, capture_output=True)


@pytest.fixture(scope="module")
def assets(tmp_path_factory) -> dict[str, Path]:
    root = tmp_path_factory.mktemp("clip-assets")
    voice = root / "voice_a.wav"
    music = root / "track_a.wav"
    metronome = root / "metronome.wav"
    video = root / "scene.mp4"
    video_audio = root / "vlog.mp4"
    video_silent = root / "silent.mp4"
    _write_tone(voice, 1.5, 220.0, 0.18)
    _write_tone(music, 3.0, 440.0, 0.25)
    _write_metronome(metronome)
    _make_video(video)
    _make_video(video_audio, with_audio=True)
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc=size=320x240:rate=30:duration=2",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            str(video_silent),
        ],
        check=True,
        capture_output=True,
    )
    return {
        "voice": voice,
        "music": music,
        "metronome": metronome,
        "video": video,
        "video_audio": video_audio,
        "video_silent": video_silent,
    }


def _behavior(**overrides) -> dict:
    behavior, _ = validate_behavior("clip", overrides)
    return behavior


def _context(
    run: RunDir, behavior: dict, previous: dict[str, StageReport] | None = None
) -> StageContext:
    config = SimpleNamespace(
        kind="clip",
        behavior=behavior,
        threads=2,
        sha256="test-config-sha",
        llm=SimpleNamespace(enabled=False),
        retry=SimpleNamespace(max=1, backoff_sec=0.0),
    )
    return StageContext(
        run=run, config=config, previous=dict(previous or {}), stage_name="test", kind="clip"
    )


def _previous(stage: str, report: StageReport) -> dict[str, StageReport]:
    return {stage: report}


def _write_media_info(run: RunDir, entries: list[dict]) -> str:
    path = run.path("ingest", "media-info.json")
    path.write_text(json.dumps({"files": entries, "count": len(entries)}), encoding="utf-8")
    return "ingest/media-info.json"


def _media_entry(run: RunDir, rel: str, role: str) -> dict:
    info = probe_media(run.resolve(rel))
    return {
        "src": rel,
        "path": rel,
        "role": role,
        "duration_sec": info["duration_sec"],
        "fps": info["fps"],
        "width": info["width"],
        "height": info["height"],
        "has_audio": info["has_audio"],
        "normalized": False,
    }


def _prepare_audio(tmp_path: Path, assets: dict[str, Path], behavior: dict):
    run = RunDir.create(tmp_path / "work", "clip")
    mapping = run.link_inputs([assets["voice"], assets["music"]])
    entries = [
        _media_entry(run, mapping[0]["path"], "audio"),
        _media_entry(run, mapping[1]["path"], "audio"),
    ]
    media_rel = _write_media_info(run, entries)
    ingest_report = StageReport(
        status="ok", artifacts=[Artifact(path=media_rel, role="media_info")]
    )
    previous = {"ingest": ingest_report}
    analyze = AudioAnalyze().run(_context(run, behavior, previous))
    previous["audio_analyze"] = analyze
    mix_report = Mix().run(_context(run, behavior, previous))
    previous["mix"] = mix_report
    return run, previous, analyze, mix_report


# --- audio_analyze ---------------------------------------------------------


def test_audio_analyze_two_tracks(tmp_path, assets) -> None:
    behavior = _behavior()
    run = RunDir.create(tmp_path / "work", "clip")
    mapping = run.link_inputs([assets["voice"], assets["music"]])
    media_rel = _write_media_info(
        run,
        [
            _media_entry(run, mapping[0]["path"], "audio"),
            _media_entry(run, mapping[1]["path"], "audio"),
        ],
    )
    report = AudioAnalyze().run(
        _context(
            run,
            behavior,
            {"ingest": StageReport(status="ok", artifacts=[Artifact(media_rel, "media_info")])},
        )
    )
    assert report.status == "ok"
    payload = json.loads((run.root / "audio" / "audio_info.json").read_text(encoding="utf-8"))
    assert len(payload["tracks"]) == 2
    roles = {track["role"] for track in payload["tracks"]}
    assert roles == {"voice", "music"}
    for track in payload["tracks"]:
        assert track["path"].startswith("inputs/")
        assert track["lufs"] is not None and track["lufs"] < 0
        assert track["gain_to_target_db"] is not None
    assert payload["targets"]["voice"] == -16.0
    assert report.metrics["tracks"] == 2


def test_audio_analyze_uses_video_audio_as_voice(tmp_path, assets) -> None:
    behavior = _behavior()
    run = RunDir.create(tmp_path / "work", "clip")
    mapping = run.link_inputs([assets["video_audio"]])
    entry = _media_entry(run, mapping[0]["path"], "video")
    entry["has_audio"] = True
    media_rel = _write_media_info(run, [entry])
    report = AudioAnalyze().run(
        _context(
            run,
            behavior,
            {"ingest": StageReport(status="ok", artifacts=[Artifact(media_rel, "media_info")])},
        )
    )
    payload = json.loads((run.root / "audio" / "audio_info.json").read_text(encoding="utf-8"))
    assert [track["role"] for track in payload["tracks"]] == ["voice"]
    assert payload["tracks"][0]["source"] == "video"
    assert any("voice" in warning for warning in report.warnings)


def test_audio_analyze_without_audio_fails(tmp_path, assets) -> None:
    behavior = _behavior()
    run = RunDir.create(tmp_path / "work", "clip")
    mapping = run.link_inputs([assets["video_silent"]])
    media_rel = _write_media_info(run, [_media_entry(run, mapping[0]["path"], "video")])
    with pytest.raises(StageError, match="аудиодорожек"):
        AudioAnalyze().run(
            _context(
                run,
                behavior,
                {"ingest": StageReport(status="ok", artifacts=[Artifact(media_rel, "media_info")])},
            )
        )


# --- mix / master ----------------------------------------------------------


def test_mix_creates_48k_24bit_wav_and_report(tmp_path, assets) -> None:
    behavior = _behavior()
    run, _, _, mix_report = _prepare_audio(tmp_path, assets, behavior)
    mix_path = run.root / "mix" / "mix.wav"
    assert mix_path.is_file() and mix_path.stat().st_size > 0
    with wave.open(str(mix_path), "rb") as handle:
        assert handle.getframerate() == 48000
        assert handle.getnchannels() == 2
        assert handle.getsampwidth() == 3
    payload = json.loads((run.root / "mix" / "mix_report.json").read_text(encoding="utf-8"))
    assert len(payload["tracks"]) == 2
    assert payload["ducking"]["enabled"] is True
    assert payload["output"]["lufs_out"] is not None
    assert mix_report.metrics["duration_sec"] > 1.0


def test_master_brings_loudness_to_target(tmp_path, assets) -> None:
    behavior = _behavior()
    run, previous, _, _ = _prepare_audio(tmp_path, assets, behavior)
    report = Master().run(_context(run, behavior, previous))
    assert report.status == "ok"
    assert (run.root / "mix" / "master.wav").is_file()
    assert report.metrics["lufs_in"] is not None
    assert report.metrics["lufs_out"] is not None
    assert abs(float(report.metrics["lufs_out"]) - (-14.0)) <= 2.0


# --- beat_map --------------------------------------------------------------


def test_beat_map_fallback_on_metronome(tmp_path, assets) -> None:
    behavior = _behavior()
    run = RunDir.create(tmp_path / "work", "clip")
    master = run.path("mix", "master.wav")
    shutil.copyfile(assets["metronome"], master)
    previous = {
        "master": StageReport(
            status="ok", artifacts=[Artifact(path="mix/master.wav", role="master")]
        )
    }
    report = BeatMap().run(_context(run, behavior, previous))
    assert report.status == "ok"
    payload = json.loads((run.root / "beat" / "beat_map.json").read_text(encoding="utf-8"))
    assert payload["engine"] in {"fallback", "librosa", "aubio"}
    assert payload["bpm"] == pytest.approx(120.0, rel=0.05)
    assert len(payload["beats"]) >= 6
    assert payload["downbeats"]
    assert isinstance(payload["low_confidence"], list)
    assert payload["sections"] and payload["sections"][-1]["end"] <= 4.5


def test_beat_map_skips_without_master(tmp_path) -> None:
    behavior = _behavior()
    run = RunDir.create(tmp_path / "work", "clip")
    report = BeatMap().run(_context(run, behavior, {}))
    assert report.status == "skip"
    assert report.metrics["reason"] == "no_master"


# --- shot_select -----------------------------------------------------------


def test_shot_select_scenes(tmp_path, assets) -> None:
    behavior = _behavior()
    run = RunDir.create(tmp_path / "work", "clip")
    mapping = run.link_inputs([assets["video"]])
    media_rel = _write_media_info(run, [_media_entry(run, mapping[0]["path"], "video")])
    report = ShotSelect().run(
        _context(
            run,
            behavior,
            {"ingest": StageReport(status="ok", artifacts=[Artifact(media_rel, "media_info")])},
        )
    )
    assert report.status == "ok"
    payload = json.loads((run.root / "edit" / "shots.json").read_text(encoding="utf-8"))
    assert payload["engine"] in {"scenedetect", "ffmpeg", "uniform"}
    assert len(payload["shots"]) >= 1
    assert any(shot["selected"] for shot in payload["shots"])
    covered = payload["shots"][-1]["end"]
    assert covered == pytest.approx(3.0, abs=0.2)
    assert all(shot["src"].startswith("inputs/") for shot in payload["shots"])


def test_shot_select_without_video_fails(tmp_path, assets) -> None:
    behavior = _behavior()
    run = RunDir.create(tmp_path / "work", "clip")
    mapping = run.link_inputs([assets["music"]])
    media_rel = _write_media_info(run, [_media_entry(run, mapping[0]["path"], "audio")])
    with pytest.raises(StageError, match="видео"):
        ShotSelect().run(
            _context(
                run,
                behavior,
                {"ingest": StageReport(status="ok", artifacts=[Artifact(media_rel, "media_info")])},
            )
        )


# --- timeline_build / speed_ramp / transitions -----------------------------


def test_timeline_speed_and_transitions_chain(tmp_path, assets) -> None:
    behavior = _behavior()
    run = RunDir.create(tmp_path / "work", "clip")
    mapping = run.link_inputs([assets["video"]])
    media_rel = _write_media_info(run, [_media_entry(run, mapping[0]["path"], "video")])
    ingest_report = StageReport(status="ok", artifacts=[Artifact(media_rel, "media_info")])

    master_path = run.path("mix", "master.wav")
    shutil.copyfile(assets["metronome"], master_path)
    master_report = StageReport(
        status="ok",
        artifacts=[Artifact("mix/master.wav", "master", {"duration_sec": 4.0})],
        metrics={"duration_sec": 4.0},
    )
    previous = {"ingest": ingest_report, "master": master_report}
    beat_report = BeatMap().run(_context(run, behavior, previous))
    previous["beat_map"] = beat_report
    shots_report = ShotSelect().run(_context(run, behavior, previous))
    previous["shot_select"] = shots_report

    timeline = TimelineBuildClip().run(_context(run, behavior, previous))
    assert timeline.status == "ok"
    plan = load_plan(run.path("edit", "edit_plan.json"))
    assert validate_plan(plan)["version"] == 1
    assert plan["meta"]["kind"] == "clip"
    assert plan["meta"]["config_sha256"] == "test-config-sha"
    video = [track for track in plan["tracks"] if track["kind"] == "video"][0]
    audio = [track for track in plan["tracks"] if track["kind"] == "audio"][0]
    assert audio["segments"][0]["src"] == "mix/master.wav"
    assert video["segments"], "видеодорожка не должна быть пустой"
    assert timeline_duration(plan) == pytest.approx(4.0, abs=0.05)
    covered = (
        video["segments"][-1]["timeline_in"]
        + (video["segments"][-1]["src_out"] - video["segments"][-1]["src_in"])
        / video["segments"][-1]["speed"]
    )
    assert covered == pytest.approx(4.0, abs=0.05)

    disabled = SpeedRamp().run(_context(run, behavior, previous))
    assert disabled.status == "skip"
    assert disabled.metrics["enabled"] is False

    enabled_behavior = _behavior(clip={"speed_ramp": {"enabled": True}})
    previous["timeline_build"] = timeline
    ramp = SpeedRamp().run(_context(run, enabled_behavior, previous))
    assert ramp.status == "ok"
    assert ramp.metrics["enabled"] is True
    ramped_plan = load_plan(run.path("edit", "edit_plan.json"))
    speeds = [
        segment["speed"]
        for track in ramped_plan["tracks"]
        if track["kind"] == "video"
        for segment in track["segments"]
    ]
    assert all(0.8 <= speed <= 1.25 for speed in speeds)
    assert timeline_duration(ramped_plan) == pytest.approx(4.0, abs=0.05)

    low_confidence_map = json.loads(
        (run.root / "beat" / "beat_map.json").read_text(encoding="utf-8")
    )
    low_confidence_map["low_confidence"] = [[0.0, 4.0]]
    bad_map_path = run.path("beat", "beat_map_low.json")
    bad_map_path.write_text(json.dumps(low_confidence_map), encoding="utf-8")
    previous["beat_map"] = StageReport(
        status="ok", artifacts=[Artifact("beat/beat_map_low.json", "beat_map")]
    )
    transitions = TransitionsClip().run(_context(run, enabled_behavior, previous))
    assert transitions.status == "ok"
    assert transitions.metrics["transitions"] >= 1
    assert transitions.metrics["risky"] == transitions.metrics["transitions"]
    report_payload = json.loads(
        (run.root / "edit" / "transitions_report.json").read_text(encoding="utf-8")
    )
    assert report_payload["kind"] == "dissolve"
    assert report_payload["warnings"], "рискованные склейки должны давать предупреждение"
    final_plan = load_plan(run.path("edit", "edit_plan.json"))
    assert final_plan["meta"]["transitions"]["count"] >= 1
    video_segments = [
        segment
        for track in final_plan["tracks"]
        if track["kind"] == "video"
        for segment in track["segments"]
    ]
    assert any(segment.get("transitions") for segment in video_segments)


def test_timeline_build_rejects_missing_shots(tmp_path, assets) -> None:
    behavior = _behavior()
    run = RunDir.create(tmp_path / "work", "clip")
    master_path = run.path("mix", "master.wav")
    shutil.copyfile(assets["music"], master_path)
    empty_shots = run.path("edit", "shots.json")
    empty_shots.write_text(json.dumps({"shots": []}), encoding="utf-8")
    previous = {
        "master": StageReport(status="ok", artifacts=[Artifact("mix/master.wav", "master")]),
        "shot_select": StageReport(status="ok", artifacts=[Artifact("edit/shots.json", "shots")]),
    }
    with pytest.raises(StageError, match="шот"):
        TimelineBuildClip().run(_context(run, behavior, previous))


def test_speed_ramp_disabled_on_plain_plan(tmp_path) -> None:
    behavior = _behavior()
    run = RunDir.create(tmp_path / "work", "clip")
    save_plan(
        run.path("edit", "edit_plan.json"),
        {
            "version": 1,
            "source": {"media": ["inputs/a.mp4"], "fps": 30, "width": 320, "height": 240},
            "tracks": [
                {
                    "id": "v1",
                    "kind": "video",
                    "segments": [
                        {"src": "inputs/a.mp4", "src_in": 0.0, "src_out": 1.0, "timeline_in": 0.0}
                    ],
                }
            ],
            "captions": [],
            "audio": {"target_lufs": -14, "true_peak_dbtp": -1},
            "meta": {},
        },
    )
    report = SpeedRamp().run(_context(run, behavior, {}))
    assert report.status == "skip"
    assert report.metrics == {"enabled": False, "ramped": 0}


def test_audio_roles_override_and_crossfade(tmp_path, assets) -> None:
    run = RunDir.create(tmp_path / "work", "clip")
    second = tmp_path / "track_b.wav"
    shutil.copyfile(assets["music"], second)
    mapping = run.link_inputs([assets["music"], second])
    media_rel = _write_media_info(
        run,
        [
            _media_entry(run, mapping[0]["path"], "audio"),
            _media_entry(run, mapping[1]["path"], "audio"),
        ],
    )
    behavior = _behavior(mix={"roles": {"music": ["track_*.wav"]}})
    previous = {"ingest": StageReport(status="ok", artifacts=[Artifact(media_rel, "media_info")])}
    analyze = AudioAnalyze().run(_context(run, behavior, previous))
    previous["audio_analyze"] = analyze
    mix_report = Mix().run(_context(run, behavior, previous))
    assert mix_report.status == "ok"
    payload = json.loads((run.root / "mix" / "mix_report.json").read_text(encoding="utf-8"))
    assert {track["role"] for track in payload["tracks"]} == {"music"}
    assert len(payload["crossfades"]) == 1
    assert payload["ducking"]["enabled"] is False
    assert payload["output"]["duration_sec"] == pytest.approx(5.2, abs=0.3)


def test_timeline_build_numeric_clip_duration(tmp_path, assets) -> None:
    run = RunDir.create(tmp_path / "work", "clip")
    shutil.copyfile(assets["music"], run.path("mix", "master.wav"))
    (run.path("edit", "shots.json")).write_text(
        json.dumps(
            {
                "shots": [
                    {
                        "src": "inputs/scene.mp4",
                        "start": 0.0,
                        "end": 1.5,
                        "duration_sec": 1.5,
                        "quality": 0.8,
                        "selected": True,
                    },
                    {
                        "src": "inputs/scene.mp4",
                        "start": 1.5,
                        "end": 3.0,
                        "duration_sec": 1.5,
                        "quality": 0.7,
                        "selected": True,
                    },
                ]
            }
        ),
        encoding="utf-8",
    )
    (run.path("beat", "beat_map.json")).write_text(
        json.dumps(
            {
                "bpm": 120.0,
                "beats": [index * 0.5 for index in range(8)],
                "downbeats": [0.0, 2.0],
                "sections": [{"start": 0.0, "end": 3.0, "label": "A"}],
            }
        ),
        encoding="utf-8",
    )
    previous = {
        "master": StageReport(status="ok", artifacts=[Artifact("mix/master.wav", "master")]),
        "beat_map": StageReport(
            status="ok", artifacts=[Artifact("beat/beat_map.json", "beat_map")]
        ),
        "shot_select": StageReport(status="ok", artifacts=[Artifact("edit/shots.json", "shots")]),
    }
    behavior = _behavior(clip={"duration_sec": 2, "min_beats_per_shot": 2})
    report = TimelineBuildClip().run(_context(run, behavior, previous))
    assert report.status == "ok"
    plan = load_plan(run.path("edit", "edit_plan.json"))
    assert timeline_duration(plan) == pytest.approx(2.0, abs=0.01)
    assert plan["tracks"][1]["segments"][0]["src_out"] == pytest.approx(2.0, abs=0.01)


def test_transitions_disabled_skips(tmp_path) -> None:
    behavior = _behavior(clip={"transitions": {"kind": "none"}})
    run = RunDir.create(tmp_path / "work", "clip")
    report = TransitionsClip().run(_context(run, behavior, {}))
    assert report.status == "skip"
    assert report.metrics["kind"] == "none"


def test_clip_plan_renders_with_mp4_exporter(tmp_path, assets) -> None:
    """The clip plan must be consumable by the shared mp4 adapter (non-empty v1)."""
    from pipeline.exporters.mp4 import Mp4Exporter

    run = RunDir.create(tmp_path / "work", "clip")
    mapping = run.link_inputs([assets["video_audio"], assets["music"]])
    media_rel = _write_media_info(
        run,
        [
            _media_entry(run, mapping[0]["path"], "video"),
            _media_entry(run, mapping[1]["path"], "audio"),
        ],
    )
    shutil.copyfile(assets["music"], run.path("mix", "master.wav"))
    previous = {"ingest": StageReport(status="ok", artifacts=[Artifact(media_rel, "media_info")])}
    analyze = AudioAnalyze().run(
        _context(
            run,
            _behavior(),
            {
                **previous,
            },
        )
    )
    previous["audio_analyze"] = analyze
    mix_report = Mix().run(_context(run, _behavior(), previous))
    previous["mix"] = mix_report
    previous["master"] = Master().run(_context(run, _behavior(), previous))
    previous["beat_map"] = BeatMap().run(_context(run, _behavior(), previous))
    previous["shot_select"] = ShotSelect().run(_context(run, _behavior(), previous))
    behavior = _behavior()
    TimelineBuildClip().run(_context(run, behavior, previous))
    plan = load_plan(run.path("edit", "edit_plan.json"))
    result = Mp4Exporter().render(plan, _context(run, behavior, previous), options={})
    output = run.root / result.artifacts[0].path
    assert output.is_file() and output.stat().st_size > 0
    assert probe_media(output)["duration_sec"] == pytest.approx(3.0, abs=0.3)


def test_speed_ramp_enabled_respects_material_and_slots(tmp_path) -> None:
    run = RunDir.create(tmp_path / "work", "clip")
    save_plan(
        run.path("edit", "edit_plan.json"),
        {
            "version": 1,
            "source": {"media": ["inputs/a.mp4"], "fps": 30, "width": 320, "height": 240},
            "tracks": [
                {
                    "id": "v1",
                    "kind": "video",
                    "segments": [
                        {
                            "src": "inputs/a.mp4",
                            "src_in": 0.0,
                            "src_out": 1.0,
                            "timeline_in": 0.0,
                            "shot_src_out": 2.0,
                        },
                        {
                            "src": "inputs/a.mp4",
                            "src_in": 2.0,
                            "src_out": 3.0,
                            "timeline_in": 1.0,
                            "shot_src_out": 3.0,
                        },
                    ],
                }
            ],
            "captions": [],
            "audio": {"target_lufs": -14, "true_peak_dbtp": -1},
            "meta": {},
        },
    )
    (run.path("beat", "beat_map.json")).write_text(
        json.dumps(
            {
                "bpm": 120.0,
                "beats": [index * 0.5 for index in range(8)],
                "downbeats": [0.0, 2.0],
            }
        ),
        encoding="utf-8",
    )
    previous = {
        "beat_map": StageReport(
            status="ok", artifacts=[Artifact("beat/beat_map.json", "beat_map")]
        ),
        "timeline_build": StageReport(status="ok"),
    }
    behavior = _behavior(clip={"speed_ramp": {"enabled": True}})
    report = SpeedRamp().run(_context(run, behavior, previous))
    assert report.status == "ok"
    assert report.metrics["ramped"] >= 1
    plan = load_plan(run.path("edit", "edit_plan.json"))
    first, second = plan["tracks"][0]["segments"]
    assert first["speed"] == pytest.approx(1.1, abs=0.01)  # downbeat: pushed forward
    assert second["speed"] == pytest.approx(0.9, abs=0.01)  # off-downbeat: slowed down
    assert timeline_duration(plan) == pytest.approx(2.0, abs=0.01)


@pytest.mark.skipif(importlib.util.find_spec("librosa") is None, reason="librosa не установлена")
def test_librosa_beat_analysis(tmp_path: Path) -> None:
    """librosa path: click track at 120 BPM → BPM within 5% and beats present."""
    import subprocess

    from pipeline.stages.clip.beat_map import _analyze_librosa

    click = tmp_path / "click.wav"
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=1000:duration=6",
            "-af",
            "volume='if(lt(mod(t,0.5),0.06),1,0.02)':eval=frame",
            "-ar",
            "48000",
            str(click),
        ],
        check=True,
    )
    data = _analyze_librosa(click)
    assert abs(float(data["bpm"]) - 120.0) <= 6.0
    assert len(data["beats"]) >= 8
    assert data["confidence"] > 0.0
